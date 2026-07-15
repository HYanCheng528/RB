from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from typing import Any, Callable, Iterable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .http import HttpClient, SourceError
from .models import SocialPost


CHANNEL_PRIORITY = (
    "priority",
    "monitored",
    "discovery_account",
    "discovery_query",
    "discovery",
)


def _epoch(value: Any) -> int:
    if not value:
        return 0
    try:
        return int(
            datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
        )
    except (TypeError, ValueError):
        return 0


def _tweet_text(tweet: dict[str, Any]) -> str:
    note = tweet.get("note_tweet")
    if isinstance(note, dict) and note.get("text"):
        return str(note["text"])
    return str(tweet.get("text", ""))


def _tweet_entities(tweet: dict[str, Any]) -> dict[str, Any]:
    note = tweet.get("note_tweet")
    if isinstance(note, dict) and isinstance(note.get("entities"), dict):
        return note["entities"]
    entities = tweet.get("entities")
    return entities if isinstance(entities, dict) else {}


def _media_urls(tweet: dict[str, Any], media: Mapping[str, str]) -> tuple[str, ...]:
    attachments = tweet.get("attachments")
    attachments = attachments if isinstance(attachments, dict) else {}
    return tuple(
        value
        for key in attachments.get("media_keys", [])
        if (value := media.get(str(key)))
    )


def source_channel_for(
    author: str,
    text: str,
    mentions: Iterable[str],
    matched_rule_tags: Iterable[str],
    account_channels: Mapping[str, str] | None,
) -> str:
    del text, mentions
    tags = tuple(str(tag).lower() for tag in matched_rule_tags)
    if account_channels:
        channel = account_channels.get(author.lower())
        if channel:
            return channel
    for channel in CHANNEL_PRIORITY:
        if any(f":{channel}:" in tag for tag in tags):
            return channel
    return "discovery"


def parse_stream_post(
    payload: dict[str, Any],
    fetched_at: int,
    account_channels: Mapping[str, str] | None = None,
) -> SocialPost | None:
    data = payload.get("data")
    if not isinstance(data, dict) or not data.get("id"):
        return None

    includes = payload.get("includes")
    includes = includes if isinstance(includes, dict) else {}
    users = {
        str(item.get("id")): str(item.get("username", ""))
        for item in includes.get("users", [])
        if isinstance(item, dict)
    }
    media = {
        str(item.get("media_key")): str(
            item.get("url") or item.get("preview_image_url") or ""
        )
        for item in includes.get("media", [])
        if isinstance(item, dict)
    }
    entities = _tweet_entities(data)
    metrics = data.get("public_metrics")
    metrics = metrics if isinstance(metrics, dict) else {}
    references = [
        item for item in data.get("referenced_tweets", []) if isinstance(item, dict)
    ]
    post_id = str(data["id"])
    author = users.get(str(data.get("author_id", "")), "")
    text = _tweet_text(data)
    repost_reference = next(
        (item for item in references if item.get("type") == "retweeted"), None
    )
    included_tweets = {
        str(item.get("id")): item
        for item in includes.get("tweets", [])
        if isinstance(item, dict) and item.get("id")
    }
    reference = next(
        (
            item
            for reference_type in ("quoted", "retweeted", "replied_to")
            for item in references
            if item.get("type") == reference_type
        ),
        None,
    )
    original = (
        included_tweets.get(str(reference.get("id"))) if reference is not None else None
    )
    original_author = (
        users.get(str(original.get("author_id", "")), "")
        if original is not None
        else ""
    )
    original_text = _tweet_text(original) if original is not None else ""
    if (
        repost_reference is not None
        and not text.upper().startswith("RT @")
        and original_author
        and original_text
    ):
        text = f"RT @{original_author}: {original_text}"

    mentions = tuple(
        dict.fromkeys(
            str(item.get("username", "")).lower()
            for item in entities.get("mentions", [])
            if isinstance(item, dict) and item.get("username")
        )
    )
    expanded_urls = tuple(
        dict.fromkeys(
            str(
                item.get("unwound_url")
                or item.get("expanded_url")
                or item.get("url")
                or ""
            )
            for item in entities.get("urls", [])
            if isinstance(item, dict)
            and (item.get("unwound_url") or item.get("expanded_url") or item.get("url"))
        )
    )
    matched_rule_tags = tuple(
        str(item.get("tag", ""))
        for item in payload.get("matching_rules", [])
        if isinstance(item, dict) and item.get("tag")
    )
    reference_id = str(reference.get("id", "")) if reference else ""
    event_type = (
        "repost"
        if any(item.get("type") == "retweeted" for item in references)
        else "quote"
        if any(item.get("type") == "quoted" for item in references)
        else "reply"
        if any(item.get("type") == "replied_to" for item in references)
        else "post"
    )
    return SocialPost(
        post_id=post_id,
        author=author.lower() or "unknown",
        text=text,
        created_at=_epoch(data.get("created_at")) or fetched_at,
        fetched_at=fetched_at,
        url=f"https://x.com/{author or 'i'}/status/{post_id}",
        media_urls=_media_urls(data, media),
        hashtags=tuple(
            str(item.get("tag", "")).lower()
            for item in entities.get("hashtags", [])
            if isinstance(item, dict) and item.get("tag")
        ),
        likes=int(metrics.get("like_count", 0) or 0),
        reposts=int(metrics.get("retweet_count", 0) or 0),
        replies=int(metrics.get("reply_count", 0) or 0),
        quotes=int(metrics.get("quote_count", 0) or 0),
        views=int(metrics.get("impression_count", 0) or 0),
        is_reply=any(item.get("type") == "replied_to" for item in references),
        is_repost=any(item.get("type") == "retweeted" for item in references),
        source_kind="x",
        source_channel=source_channel_for(
            author,
            f"{text}\n{original_text}",
            mentions,
            matched_rule_tags,
            account_channels,
        ),
        event_type=event_type,
        conversation_id=str(data.get("conversation_id", "")),
        referenced_post_id=reference_id,
        referenced_author=original_author.lower(),
        referenced_text=original_text,
        referenced_url=(
            f"https://x.com/{original_author or 'i'}/status/{reference_id}"
            if reference_id
            else ""
        ),
        referenced_media_urls=(
            _media_urls(original, media) if original is not None else ()
        ),
        mentions=mentions,
        expanded_urls=expanded_urls,
        matched_rule_tags=matched_rule_tags,
    )


class XFilteredStream:
    def __init__(
        self,
        bearer_token: str,
        base_url: str,
        rules: Iterable[str | tuple[str, str]],
        timeout: int = 20,
        account_channels: Mapping[str, str] | None = None,
    ) -> None:
        self.bearer_token = bearer_token.strip()
        self.base_url = base_url.rstrip("/")
        specs: list[tuple[str, str]] = []
        for index, rule in enumerate(rules):
            if isinstance(rule, tuple):
                value, tag = rule
            else:
                value, tag = rule, f"rb-launcher:legacy:{index}"
            value = value.strip()
            if value and value not in {item[0] for item in specs}:
                specs.append((value, tag.strip() or f"rb-launcher:legacy:{index}"))
        self.rule_specs = tuple(specs)
        self.rules = tuple(value for value, _ in self.rule_specs)
        self.account_channels = {
            key.lower(): value for key, value in (account_channels or {}).items()
        }
        self.timeout = timeout
        self.http = HttpClient(timeout=timeout, retries=1)
        self.connected = False
        self.last_event_at = 0
        self.last_delivery_lag_seconds: int | None = None
        self.last_error = ""
        self.reconnects = 0
        self._rules_ready = False
        self._response: Any | None = None
        self._lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return bool(self.bearer_token and self.rules)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.bearer_token}"}

    def configure_rules(self) -> None:
        if not self.configured or self._rules_ready:
            return
        url = f"{self.base_url}/2/tweets/search/stream/rules"
        payload = self.http.json(url, headers=self._headers())
        rows = [item for item in (payload.get("data") or []) if isinstance(item, dict)]
        desired = set(self.rule_specs)
        delete_ids = [
            str(item.get("id"))
            for item in rows
            if str(item.get("tag", "")).startswith("rb-launcher:")
            and (str(item.get("value", "")), str(item.get("tag", ""))) not in desired
            and item.get("id")
        ]
        if delete_ids:
            self.http.json(
                url,
                method="POST",
                headers=self._headers(),
                body={"delete": {"ids": delete_ids}},
            )
        existing = {
            (str(item.get("value", "")), str(item.get("tag", "")))
            for item in rows
            if str(item.get("id", "")) not in delete_ids
        }
        additions = [
            {"value": value, "tag": tag}
            for value, tag in self.rule_specs
            if (value, tag) not in existing
        ]
        if additions:
            self.http.json(
                url,
                method="POST",
                headers=self._headers(),
                body={"add": additions},
            )
        self._rules_ready = True

    def _stream_url(self) -> str:
        params = {
            "tweet.fields": "created_at,author_id,conversation_id,in_reply_to_user_id,public_metrics,entities,referenced_tweets,attachments,note_tweet",
            "expansions": "author_id,attachments.media_keys,referenced_tweets.id,referenced_tweets.id.author_id",
            "user.fields": "username",
            "media.fields": "url,preview_image_url,type,alt_text,height,width",
        }
        return f"{self.base_url}/2/tweets/search/stream?{urlencode(params)}"

    def run(
        self,
        on_post: Callable[[SocialPost], None],
        stop: threading.Event,
    ) -> None:
        if not self.configured:
            return
        backoff = 1
        while not stop.is_set():
            try:
                self.configure_rules()
                request = Request(self._stream_url(), headers=self._headers())
                response = urlopen(request, timeout=max(90, self.timeout))
                with self._lock:
                    self._response = response
                    self.connected = True
                    self.last_error = ""
                backoff = 1
                with response:
                    for raw_line in response:
                        if stop.is_set():
                            break
                        line = raw_line.strip()
                        if not line:
                            continue
                        payload = json.loads(line.decode("utf-8"))
                        post = parse_stream_post(
                            payload,
                            int(time.time()),
                            self.account_channels,
                        )
                        if post is not None:
                            self.last_event_at = int(time.time())
                            self.last_delivery_lag_seconds = max(
                                0, self.last_event_at - post.created_at
                            )
                            on_post(post)
                if not stop.is_set():
                    self.reconnects += 1
            except (
                HTTPError,
                URLError,
                TimeoutError,
                OSError,
                ValueError,
                json.JSONDecodeError,
                SourceError,
            ) as exc:
                with self._lock:
                    self.connected = False
                    self.last_error = str(exc)
                    self.reconnects += 1
                if stop.wait(backoff):
                    break
                backoff = min(backoff * 2, 30)
            finally:
                with self._lock:
                    self.connected = False
                    self._response = None

    def close(self) -> None:
        with self._lock:
            response = self._response
        if response is not None:
            response.close()

    def state(self) -> dict[str, Any]:
        return {
            "configured": self.configured,
            "connected": self.connected,
            "last_event_at": self.last_event_at,
            "last_delivery_lag_seconds": self.last_delivery_lag_seconds,
            "last_error": self.last_error,
            "reconnects": self.reconnects,
            "rules": len(self.rules),
            "rule_tags": [tag for _, tag in self.rule_specs],
        }
