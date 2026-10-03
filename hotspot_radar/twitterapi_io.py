from __future__ import annotations

import json
import logging
import re
import socket
import threading
import time
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Iterable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import websocket

from .http import SourceError
from .models import MediaAsset, SocialPost
from .xstream import CHANNEL_PRIORITY, source_channel_for


MANAGED_RULE_PREFIX = "noxa-radar:"


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _rows(value: Any) -> list[dict[str, Any]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _first(value: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        item = value.get(key)
        if item not in (None, ""):
            return item
    return None


def _integer(value: Any) -> int:
    try:
        return int(float(value or 0))
    except (TypeError, ValueError):
        return 0


def _epoch(value: Any) -> int:
    if value in (None, ""):
        return 0
    if isinstance(value, (int, float)) or str(value).isdigit():
        number = _integer(value)
        return number // 1_000 if number > 10_000_000_000 else number
    text = str(value).strip()
    try:
        return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())
    except (TypeError, ValueError):
        pass
    try:
        return int(parsedate_to_datetime(text).timestamp())
    except (TypeError, ValueError, OverflowError):
        return 0


def _author(tweet: Mapping[str, Any]) -> str:
    author = _mapping(tweet.get("author"))
    return str(
        _first(author, "userName", "username", "screen_name")
        or _first(tweet, "screen_name", "userName", "username")
        or ""
    ).lstrip("@").lower()


def _author_id(tweet: Mapping[str, Any]) -> str:
    author = _mapping(tweet.get("author"))
    return str(
        _first(author, "id", "id_str", "rest_id", "userId", "user_id")
        or _first(
            tweet,
            "author_id",
            "authorId",
            "user_id",
            "userId",
            "user_id_str",
        )
        or ""
    )


def _entities(tweet: Mapping[str, Any]) -> dict[str, Any]:
    return _mapping(_first(tweet, "entities", "extendedEntities"))


def _media_rows(tweet: Mapping[str, Any]) -> list[dict[str, Any]]:
    extended = _mapping(
        _first(tweet, "extendedEntities", "extended_entities")
    )
    media = _first(extended, "media")
    if not isinstance(media, list):
        media = _first(_entities(tweet), "media")
    if not isinstance(media, list):
        media = tweet.get("media")
    return _rows(media)


def _media_asset(item: Mapping[str, Any]) -> MediaAsset:
    video_info = _mapping(_first(item, "video_info", "videoInfo"))
    variants = [
        variant
        for variant in _rows(video_info.get("variants"))
        if str(_first(variant, "content_type", "contentType") or "").lower()
        == "video/mp4"
        and variant.get("url")
    ]
    selected = (
        min(
            variants,
            key=lambda variant: abs(
                _integer(_first(variant, "bitrate", "bit_rate")) - 1_000_000
            ),
        )
        if variants
        else {}
    )
    sizes = _mapping(item.get("sizes"))
    large = _mapping(sizes.get("large"))
    return MediaAsset(
        media_type=str(_first(item, "type", "media_type") or "photo"),
        preview_url=str(
            _first(
                item,
                "media_url_https",
                "mediaUrlHttps",
                "media_url",
                "mediaUrl",
                "url",
            )
            or ""
        ),
        playback_url=str(selected.get("url") or ""),
        alt_text=str(_first(item, "ext_alt_text", "alt_text", "altText") or ""),
        width=_integer(_first(item, "width") or large.get("w")),
        height=_integer(_first(item, "height") or large.get("h")),
        duration_ms=_integer(
            _first(video_info, "duration_millis", "durationMillis", "duration_ms")
        ),
    )


def _media_assets(tweet: Mapping[str, Any]) -> tuple[MediaAsset, ...]:
    return tuple(_media_asset(item) for item in _media_rows(tweet))


def _metrics(tweet: Mapping[str, Any]) -> dict[str, int]:
    public = _mapping(_first(tweet, "public_metrics", "publicMetrics"))

    def metric(*keys: str) -> int:
        return _integer(_first(tweet, *keys) or _first(public, *keys))

    return {
        "likes": metric("likeCount", "like_count", "favorite_count"),
        "reposts": metric("retweetCount", "retweet_count"),
        "replies": metric("replyCount", "reply_count"),
        "quotes": metric("quoteCount", "quote_count"),
        "views": metric("viewCount", "view_count", "impression_count"),
    }


def _tweet_id(tweet: Mapping[str, Any]) -> str:
    return str(_first(tweet, "id", "id_str", "tweet_id", "tweetId") or "")


def _tweet_text(tweet: Mapping[str, Any]) -> str:
    note = _mapping(_first(tweet, "note_tweet", "noteTweet"))
    return str(_first(note, "text") or _first(tweet, "text", "full_text") or "")


def _reference(tweet: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    for event_type, keys in (
        ("repost", ("retweeted_tweet", "retweetedTweet")),
        ("quote", ("quoted_tweet", "quotedTweet")),
        ("reply", ("replied_tweet", "repliedTweet", "inReplyToTweet")),
    ):
        value = _mapping(_first(tweet, *keys))
        if value:
            return event_type, value
    if bool(_first(tweet, "isReply", "is_reply")) or _first(
        tweet,
        "inReplyToId",
        "in_reply_to_status_id",
        "inReplyToStatusId",
    ):
        return "reply", {}
    return "post", {}


def _mentions(tweet: Mapping[str, Any], text: str) -> tuple[str, ...]:
    entities = _entities(tweet)
    rows = _rows(_first(entities, "user_mentions", "mentions"))
    values = [
        str(_first(item, "screen_name", "username", "userName") or "")
        .lstrip("@")
        .lower()
        for item in rows
    ]
    values.extend(match.lower() for match in re.findall(r"@([A-Za-z0-9_]{1,15})", text))
    return tuple(dict.fromkeys(item for item in values if item))


def _hashtags(tweet: Mapping[str, Any], text: str) -> tuple[str, ...]:
    values = [
        str(_first(item, "text", "tag") or "").lstrip("#").lower()
        for item in _rows(_entities(tweet).get("hashtags"))
    ]
    values.extend(match.lower() for match in re.findall(r"#([A-Za-z0-9_]+)", text))
    return tuple(dict.fromkeys(item for item in values if item))


def _expanded_urls(tweet: Mapping[str, Any]) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            str(
                _first(item, "expanded_url", "expandedUrl", "unwound_url", "url")
                or ""
            )
            for item in _rows(_entities(tweet).get("urls"))
            if _first(item, "expanded_url", "expandedUrl", "unwound_url", "url")
        )
    )


def parse_twitterapi_post(
    tweet: dict[str, Any],
    fetched_at: int,
    matched_rule_tags: Iterable[str] = (),
    account_channels: Mapping[str, str] | None = None,
) -> SocialPost | None:
    post_id = _tweet_id(tweet)
    if not post_id:
        return None
    author = _author(tweet)
    text = _tweet_text(tweet)
    event_type, referenced = _reference(tweet)
    referenced_id = _tweet_id(referenced)
    if not referenced_id and event_type == "reply":
        referenced_id = str(
            _first(
                tweet,
                "inReplyToId",
                "in_reply_to_status_id",
                "inReplyToStatusId",
            )
            or ""
        )
    referenced_author = _author(referenced)
    referenced_text = _tweet_text(referenced)
    if (
        event_type == "repost"
        and not text.upper().startswith("RT @")
        and referenced_author
        and referenced_text
    ):
        text = f"RT @{referenced_author}: {referenced_text}"
    tags = tuple(str(tag) for tag in matched_rule_tags if str(tag))
    outer_mentions = _mentions(tweet, text)
    referenced_mentions = _mentions(referenced, referenced_text)
    mentions = tuple(dict.fromkeys((*outer_mentions, *referenced_mentions)))
    assets = _media_assets(tweet)
    referenced_assets = _media_assets(referenced)
    metrics = _metrics(tweet)
    referenced_metrics = _metrics(referenced)
    created_at = _epoch(
        _first(tweet, "createdAt", "created_at", "created_ms", "timestamp")
    )
    referenced_created_at = _epoch(
        _first(
            referenced,
            "createdAt",
            "created_at",
            "created_ms",
            "timestamp",
        )
    )
    return SocialPost(
        post_id=post_id,
        author=author or "unknown",
        text=text,
        created_at=created_at or fetched_at,
        fetched_at=fetched_at,
        url=f"https://x.com/{author or 'i'}/status/{post_id}",
        media_urls=tuple(
            item.preview_url or item.playback_url for item in assets
        ),
        media_assets=assets,
        hashtags=_hashtags(tweet, text),
        likes=metrics["likes"],
        reposts=metrics["reposts"],
        replies=metrics["replies"],
        quotes=metrics["quotes"],
        views=metrics["views"],
        is_reply=event_type == "reply",
        is_repost=event_type == "repost",
        source_kind="x",
        source_channel=source_channel_for(
            author,
            text,
            outer_mentions,
            tags,
            account_channels,
        ),
        event_type=event_type,
        conversation_id=str(
            _first(tweet, "conversationId", "conversation_id") or ""
        ),
        referenced_post_id=referenced_id,
        referenced_author=referenced_author,
        referenced_text=referenced_text,
        referenced_url=(
            f"https://x.com/{referenced_author or 'i'}/status/{referenced_id}"
            if referenced_id
            else ""
        ),
        referenced_media_urls=tuple(
            item.preview_url or item.playback_url for item in referenced_assets
        ),
        referenced_media_assets=referenced_assets,
        referenced_created_at=referenced_created_at,
        referenced_likes=referenced_metrics["likes"],
        referenced_reposts=referenced_metrics["reposts"],
        referenced_replies=referenced_metrics["replies"],
        referenced_quotes=referenced_metrics["quotes"],
        referenced_views=referenced_metrics["views"],
        mentions=mentions,
        expanded_urls=_expanded_urls(tweet),
        matched_rule_tags=tags,
        author_id=_author_id(tweet),
    )


class TwitterApiIoStream:
    def __init__(
        self,
        api_key: str,
        api_base: str,
        wss_url: str,
        rules: Iterable[str | tuple[str, str]],
        timeout: int = 20,
        rule_interval_seconds: float = 1.0,
        backfill_seconds: int = 120,
        account_channels: Mapping[str, str] | None = None,
        managed_rule_prefix: str = MANAGED_RULE_PREFIX,
    ) -> None:
        self.api_key = api_key.strip()
        self.api_base = api_base.rstrip("/")
        self.wss_url = wss_url.strip()
        specs: list[tuple[str, str]] = []
        for index, rule in enumerate(rules):
            if isinstance(rule, tuple):
                value, tag = rule
            else:
                value, tag = rule, f"noxa-radar:twitterapi_io:{index}"
            value = value.strip()
            tag = tag.strip() or f"noxa-radar:twitterapi_io:{index}"
            if value and (value, tag) not in specs:
                if len(value) > 255:
                    raise ValueError(
                        f"TwitterAPI.io rule exceeds 255 characters: {tag}"
                    )
                specs.append((value, tag))
        self.rule_specs = tuple(specs)
        self.rules = tuple(value for value, _ in specs)
        self.timeout = max(5, int(timeout))
        self.rule_interval_seconds = max(1.0, float(rule_interval_seconds))
        self.backfill_seconds = max(0, int(backfill_seconds))
        self.managed_rule_prefix = managed_rule_prefix.strip()
        if not self.managed_rule_prefix:
            raise ValueError("managed_rule_prefix cannot be empty")
        if any(
            not tag.startswith(self.managed_rule_prefix)
            for _, tag in specs
        ):
            raise ValueError(
                "TwitterAPI.io managed rule tags must start with "
                f"{self.managed_rule_prefix}"
            )
        self.account_channels = {
            key.lower(): value for key, value in (account_channels or {}).items()
        }
        self.connected = False
        self.last_event_at = 0
        self.last_delivery_lag_seconds: int | None = None
        self.last_heartbeat_at = 0
        self.last_error = ""
        self.last_backfill_error = ""
        self.last_rule_sync_at = 0
        self.reconnects = 0
        self.handler_errors = 0
        self.last_handler_error = ""
        self.received_posts = 0
        self.delivered_posts = 0
        self.duplicate_posts = 0
        self.backfilled_posts = 0
        self.deactivating = False
        self.last_deactivate_at = 0
        self.last_deactivate_error = ""
        self._rules_ready = False
        self._rules_inactive_confirmed = False
        self._rule_tags_by_id: dict[str, str] = {}
        self._seen: dict[str, tuple[int, int]] = {}
        self._socket: websocket.WebSocket | None = None
        self._lock = threading.Lock()
        self._disconnected_at = 0
        self._ever_connected = False

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.wss_url and self.rule_specs)

    @property
    def needs_deactivation(self) -> bool:
        return self.configured and not self._rules_inactive_confirmed

    def _headers(self) -> dict[str, str]:
        return {
            "X-API-Key": self.api_key,
            "Content-Type": "application/json",
        }

    def _api_json(
        self,
        path: str,
        *,
        method: str = "GET",
        body: dict[str, Any] | None = None,
        query: Mapping[str, Any] | None = None,
        stop: threading.Event | None = None,
    ) -> dict[str, Any]:
        url = self.api_base + path
        if query:
            url += "?" + urlencode(query)
        data = json.dumps(body).encode("utf-8") if body is not None else None
        for attempt in range(5):
            request = Request(
                url,
                data=data,
                method=method,
                headers=self._headers(),
            )
            try:
                with urlopen(request, timeout=self.timeout) as response:
                    payload = response.read()
                if not payload:
                    return {}
                value = json.loads(payload.decode("utf-8"))
                if not isinstance(value, dict):
                    raise SourceError("TwitterAPI.io returned a non-object response")
                return value
            except HTTPError as exc:
                retryable = exc.code == 429 or 500 <= exc.code < 600
                if not retryable or attempt == 4:
                    detail = exc.read().decode("utf-8", "replace")[:300]
                    raise SourceError(
                        f"TwitterAPI.io HTTP {exc.code}: {detail or exc.reason}"
                    ) from exc
                delay = _integer(exc.headers.get("Retry-After")) or min(
                    5 * (attempt + 1), 20
                )
            except (URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                if attempt == 4:
                    raise SourceError(f"TwitterAPI.io request failed: {exc}") from exc
                delay = min(2 ** attempt, 10)
            if stop is not None:
                if stop.wait(delay):
                    raise SourceError("TwitterAPI.io request stopped")
            else:
                time.sleep(delay)
        raise SourceError("TwitterAPI.io request failed")

    @staticmethod
    def _rule_rows(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
        value = payload.get("rules")
        if not isinstance(value, list):
            value = payload.get("data")
        if isinstance(value, dict):
            value = value.get("rules") or value.get("data")
        return _rows(value)

    @staticmethod
    def _rule_id(row: Mapping[str, Any]) -> str:
        return str(_first(row, "rule_id", "ruleId", "id") or "")

    def _delete_rule(
        self, rule_id: str, stop: threading.Event | None = None
    ) -> None:
        self._api_json(
            "/oapi/tweet_filter/delete_rule",
            method="DELETE",
            body={"rule_id": rule_id},
            stop=stop,
        )

    def _update_rule(
        self,
        rule_id: str,
        value: str,
        tag: str,
        stop: threading.Event | None = None,
        *,
        effective: bool = True,
    ) -> None:
        self._api_json(
            "/oapi/tweet_filter/update_rule",
            method="POST",
            body={
                "rule_id": rule_id,
                "tag": tag,
                "value": value,
                "interval_seconds": self.rule_interval_seconds,
                "is_effect": 1 if effective else 0,
            },
            stop=stop,
        )

    @staticmethod
    def _rule_active(row: Mapping[str, Any]) -> bool:
        value = row.get("is_effect", row.get("isEffect", 1))
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() not in {"", "0", "false", "none"}

    def configure_rules(self, stop: threading.Event | None = None) -> None:
        if not self.configured or self._rules_ready:
            return
        self._rules_inactive_confirmed = False
        payload = self._api_json(
            "/oapi/tweet_filter/get_rules",
            stop=stop,
        )
        rows = self._rule_rows(payload)
        desired = {tag: value for value, tag in self.rule_specs}
        managed: dict[str, dict[str, Any]] = {}
        for row in rows:
            tag = str(row.get("tag") or "")
            rule_id = self._rule_id(row)
            if not tag.startswith(self.managed_rule_prefix) or not rule_id:
                continue
            if tag in managed or tag not in desired:
                self._delete_rule(rule_id, stop)
                continue
            managed[tag] = row

        rule_tags: dict[str, str] = {}
        for tag, value in desired.items():
            row = managed.get(tag)
            if row is None:
                created = self._api_json(
                    "/oapi/tweet_filter/add_rule",
                    method="POST",
                    body={
                        "tag": tag,
                        "value": value,
                        "interval_seconds": self.rule_interval_seconds,
                    },
                    stop=stop,
                )
                rule_id = str(
                    _first(created, "rule_id", "ruleId", "id") or ""
                )
                if not rule_id:
                    raise SourceError(
                        f"TwitterAPI.io did not return a rule id for {tag}"
                    )
                self._update_rule(rule_id, value, tag, stop, effective=True)
            else:
                rule_id = self._rule_id(row)
                current_value = str(row.get("value") or "")
                interval = float(
                    row.get(
                        "interval_seconds",
                        row.get(
                            "intervalSeconds",
                            self.rule_interval_seconds,
                        ),
                    )
                    or self.rule_interval_seconds
                )
                if (
                    current_value != value
                    or not self._rule_active(row)
                    or abs(interval - self.rule_interval_seconds) > 0.001
                ):
                    self._update_rule(
                        rule_id,
                        value,
                        tag,
                        stop,
                        effective=True,
                    )
            rule_tags[rule_id] = tag
        self._rule_tags_by_id = rule_tags
        self._rules_ready = True
        self.last_rule_sync_at = int(time.time())
        logging.info(
            "TwitterAPI.io rules ready prefix=%s count=%s",
            self.managed_rule_prefix,
            len(rule_tags),
        )

    def deactivate_rules(self) -> None:
        if not self.configured or self._rules_inactive_confirmed:
            return
        self.deactivating = True
        self.last_deactivate_error = ""
        try:
            payload = self._api_json("/oapi/tweet_filter/get_rules")
            for row in self._rule_rows(payload):
                tag = str(row.get("tag") or "")
                rule_id = self._rule_id(row)
                if (
                    not tag.startswith(self.managed_rule_prefix)
                    or not rule_id
                    or not self._rule_active(row)
                ):
                    continue
                value = str(row.get("value") or "")
                if not value:
                    continue
                self._update_rule(
                    rule_id,
                    value,
                    tag,
                    effective=False,
                )
            self._rules_ready = False
            self._rule_tags_by_id = {}
            self._rules_inactive_confirmed = True
            self.last_deactivate_at = int(time.time())
        except SourceError as exc:
            self.last_deactivate_error = str(exc)
            raise
        finally:
            self.deactivating = False

    @staticmethod
    def _tweets(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
        value = payload.get("tweets")
        if not isinstance(value, list):
            data = payload.get("data")
            if isinstance(data, dict):
                value = data.get("tweets")
            elif isinstance(data, list):
                value = data
        if not isinstance(value, list):
            tweet = payload.get("tweet")
            value = [tweet] if isinstance(tweet, dict) else []
        return _rows(value)

    @staticmethod
    def _channel_rank(channel: str) -> int:
        try:
            return CHANNEL_PRIORITY.index(channel)
        except ValueError:
            return len(CHANNEL_PRIORITY)

    def _deliver(
        self,
        post: SocialPost,
        on_post: Callable[[SocialPost], None],
        *,
        backfill: bool = False,
    ) -> None:
        now = int(time.time())
        rank = self._channel_rank(post.source_channel)
        seen = self._seen.get(post.post_id)
        if seen and now - seen[0] < 3_600 and seen[1] <= rank:
            self.duplicate_posts += 1
            return
        self._seen[post.post_id] = (now, rank)
        if len(self._seen) > 10_000:
            cutoff = now - 3_600
            self._seen = {
                key: value for key, value in self._seen.items() if value[0] >= cutoff
            }
        self.last_event_at = now
        self.last_delivery_lag_seconds = max(0, now - post.created_at)
        try:
            on_post(post)
            self.delivered_posts += 1
            if backfill:
                self.backfilled_posts += 1
        except Exception as exc:
            self.last_handler_error = str(exc)
            self.handler_errors += 1

    def _backfill(
        self,
        on_post: Callable[[SocialPost], None],
        stop: threading.Event,
        since: int,
    ) -> None:
        if self.backfill_seconds <= 0:
            return
        errors: list[str] = []
        for value, tag in self.rule_specs:
            if stop.is_set():
                return
            try:
                payload = self._api_json(
                    "/twitter/tweet/advanced_search",
                    query={
                        "query": f"{value} since_time:{since}",
                        "queryType": "Latest",
                    },
                    stop=stop,
                )
                for tweet in reversed(self._tweets(payload)):
                    post = parse_twitterapi_post(
                        tweet,
                        int(time.time()),
                        (tag,),
                        self.account_channels,
                    )
                    if post is not None:
                        self._deliver(post, on_post, backfill=True)
            except SourceError as exc:
                if stop.is_set():
                    return
                errors.append(f"{tag}: {exc}")
        self.last_backfill_error = "; ".join(errors)

    def _payload_tag(self, payload: Mapping[str, Any]) -> str:
        rule_id = str(_first(payload, "rule_id", "ruleId") or "")
        return self._rule_tags_by_id.get(
            rule_id,
            "noxa-radar:twitterapi_io:unknown",
        )

    def run(
        self,
        on_post: Callable[[SocialPost], None],
        stop: threading.Event,
    ) -> None:
        if not self.configured:
            return
        backoff = 1
        while not stop.is_set():
            connection: websocket.WebSocket | None = None
            try:
                self.configure_rules(stop)
                connection = websocket.create_connection(
                    self.wss_url,
                    header=[f"x-api-key: {self.api_key}"],
                    timeout=self.timeout,
                )
                connection.settimeout(min(self.timeout, 10))
                with self._lock:
                    self._socket = connection
                    self.connected = True
                    self.last_error = ""
                logging.info(
                    "TwitterAPI.io WebSocket connected prefix=%s",
                    self.managed_rule_prefix,
                )
                now = int(time.time())
                gap_start = (
                    self._disconnected_at
                    if self._ever_connected and self._disconnected_at
                    else now - self.backfill_seconds
                )
                since = max(now - self.backfill_seconds, gap_start - 5)
                self._backfill(on_post, stop, since)
                self._ever_connected = True
                backoff = 1
                while not stop.is_set():
                    try:
                        raw = connection.recv()
                    except (
                        socket.timeout,
                        TimeoutError,
                        websocket.WebSocketTimeoutException,
                    ):
                        continue
                    if not raw:
                        raise SourceError("TwitterAPI.io WebSocket closed")
                    payload = json.loads(raw)
                    if not isinstance(payload, dict):
                        continue
                    event_type = str(payload.get("event_type") or "").lower()
                    if event_type in {"connected", "ping", "heartbeat"}:
                        self.last_heartbeat_at = int(time.time())
                        continue
                    tag = self._payload_tag(payload)
                    for tweet in self._tweets(payload):
                        self.received_posts += 1
                        post = parse_twitterapi_post(
                            tweet,
                            int(time.time()),
                            (tag,),
                            self.account_channels,
                        )
                        if post is not None:
                            self._deliver(post, on_post)
            except (
                HTTPError,
                URLError,
                TimeoutError,
                OSError,
                ValueError,
                json.JSONDecodeError,
                SourceError,
                websocket.WebSocketException,
            ) as exc:
                if stop.is_set():
                    break
                with self._lock:
                    self.connected = False
                    self.last_error = str(exc)
                    self.reconnects += 1
                logging.warning(
                    "TwitterAPI.io stream error prefix=%s error=%s",
                    self.managed_rule_prefix,
                    exc,
                )
                if stop.wait(backoff):
                    break
                backoff = min(backoff * 2, 30)
            finally:
                self._disconnected_at = int(time.time())
                with self._lock:
                    self.connected = False
                    if self._socket is connection:
                        self._socket = None
                if connection is not None:
                    try:
                        connection.close()
                    except OSError:
                        pass
        if stop.is_set():
            try:
                self.deactivate_rules()
            except SourceError:
                pass

    def close(self) -> None:
        with self._lock:
            connection = self._socket
        if connection is not None:
            try:
                connection.close()
            except OSError:
                pass

    def state(self) -> dict[str, Any]:
        return {
            "configured": self.configured,
            "connected": self.connected,
            "last_event_at": self.last_event_at,
            "last_delivery_lag_seconds": self.last_delivery_lag_seconds,
            "last_heartbeat_at": self.last_heartbeat_at,
            "last_error": self.last_error,
            "last_backfill_error": self.last_backfill_error,
            "last_rule_sync_at": self.last_rule_sync_at,
            "reconnects": self.reconnects,
            "last_handler_error": self.last_handler_error,
            "handler_errors": self.handler_errors,
            "received_posts": self.received_posts,
            "delivered_posts": self.delivered_posts,
            "duplicate_posts": self.duplicate_posts,
            "backfilled_posts": self.backfilled_posts,
            "deactivating": self.deactivating,
            "rules_inactive_confirmed": self._rules_inactive_confirmed,
            "last_deactivate_at": self.last_deactivate_at,
            "last_deactivate_error": self.last_deactivate_error,
            "rules": len(self.rule_specs),
            "rule_tags": [tag for _, tag in self.rule_specs],
        }
