from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlencode

from .http import HttpClient, SourceError

from .models import SocialPost, Trend


class TikHubError(SourceError):
    pass


def _walk_dicts(value: Any) -> Iterable[dict[str, Any]]:
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk_dicts(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_dicts(child)


def _dig(value: Any, *path: str) -> Any:
    current = value
    for key in path:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def _first(*values: Any, default: Any = None) -> Any:
    for value in values:
        if value is not None and value != "":
            return value
    return default


def _integer(value: Any) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value or "").replace(",", "").strip().upper()
    if not text:
        return 0
    multiplier = 1
    if text.endswith("K"):
        multiplier, text = 1_000, text[:-1]
    elif text.endswith("M"):
        multiplier, text = 1_000_000, text[:-1]
    try:
        return int(float(text) * multiplier)
    except ValueError:
        return 0


def _epoch(value: Any) -> int:
    if isinstance(value, (int, float)):
        number = int(value)
        return number // 1_000 if number > 10_000_000_000 else number
    text = str(value or "").strip()
    if not text:
        return 0
    if text.isdigit():
        return _epoch(int(text))
    for parser in (
        lambda item: datetime.fromisoformat(item.replace("Z", "+00:00")),
        lambda item: datetime.strptime(item, "%a %b %d %H:%M:%S %z %Y"),
    ):
        try:
            return int(parser(text).timestamp())
        except ValueError:
            continue
    return 0


def _author(node: dict[str, Any], legacy: dict[str, Any]) -> str:
    author = node.get("author")
    user = node.get("user")
    candidates = (
        _dig(author, "screen_name"),
        _dig(author, "username"),
        _dig(author, "legacy", "screen_name"),
        _dig(user, "screen_name"),
        _dig(user, "username"),
        _dig(user, "legacy", "screen_name"),
        _dig(node, "core", "user_results", "result", "legacy", "screen_name"),
        _dig(node, "core", "user_results", "result", "core", "screen_name"),
        legacy.get("screen_name"),
        node.get("screen_name"),
        node.get("username"),
    )
    return str(_first(*candidates, default="")).lstrip("@").lower()


def _media_urls(node: dict[str, Any], legacy: dict[str, Any]) -> tuple[str, ...]:
    urls: list[str] = []
    containers = (
        _dig(legacy, "extended_entities", "media"),
        _dig(legacy, "entities", "media"),
        node.get("media"),
        _dig(node, "attachments", "media"),
    )
    for container in containers:
        if isinstance(container, dict):
            container = [container]
        if not isinstance(container, list):
            continue
        for media in container:
            if not isinstance(media, dict):
                continue
            url = _first(
                media.get("media_url_https"),
                media.get("media_url"),
                media.get("url"),
                media.get("preview_image_url"),
            )
            if url and str(url) not in urls:
                urls.append(str(url))
    return tuple(urls)


def _hashtags(node: dict[str, Any], legacy: dict[str, Any]) -> tuple[str, ...]:
    values = _first(
        _dig(legacy, "entities", "hashtags"),
        _dig(node, "entities", "hashtags"),
        default=[],
    )
    result: list[str] = []
    if isinstance(values, list):
        for value in values:
            text = value.get("text") if isinstance(value, dict) else value
            if text and str(text).lower() not in result:
                result.append(str(text).lower())
    return tuple(result)


def _tweet_from_node(node: dict[str, Any], fetched_at: int) -> SocialPost | None:
    legacy_value = node.get("legacy")
    legacy = legacy_value if isinstance(legacy_value, dict) else node
    post_id = _first(
        node.get("tweet_id"),
        node.get("rest_id"),
        node.get("id_str"),
        legacy.get("id_str"),
        node.get("id"),
    )
    text = _first(
        node.get("text"),
        node.get("full_text"),
        legacy.get("full_text"),
        legacy.get("text"),
        _dig(node, "note_tweet", "note_tweet_results", "result", "text"),
    )
    if not post_id or not text:
        return None
    post_id = str(post_id)
    if not post_id.isdigit():
        return None
    author = _author(node, legacy)
    if not author:
        return None
    created_at = _epoch(
        _first(node.get("created_at"), legacy.get("created_at"), default=0)
    )
    metrics = node.get("public_metrics")
    metrics = metrics if isinstance(metrics, dict) else {}
    views = _first(
        node.get("views"),
        node.get("view_count"),
        _dig(node, "views", "count"),
        metrics.get("impression_count"),
        default=0,
    )
    if isinstance(views, dict):
        views = views.get("count", 0)
    return SocialPost(
        post_id=post_id,
        author=author,
        text=str(text).strip(),
        created_at=created_at or fetched_at,
        fetched_at=fetched_at,
        url=f"https://x.com/{author}/status/{post_id}",
        media_urls=_media_urls(node, legacy),
        hashtags=_hashtags(node, legacy),
        likes=_integer(
            _first(
                node.get("favorite_count"),
                legacy.get("favorite_count"),
                metrics.get("like_count"),
                default=0,
            )
        ),
        reposts=_integer(
            _first(
                node.get("retweet_count"),
                legacy.get("retweet_count"),
                metrics.get("retweet_count"),
                default=0,
            )
        ),
        replies=_integer(
            _first(
                node.get("reply_count"),
                legacy.get("reply_count"),
                metrics.get("reply_count"),
                default=0,
            )
        ),
        quotes=_integer(
            _first(
                node.get("quote_count"),
                legacy.get("quote_count"),
                metrics.get("quote_count"),
                default=0,
            )
        ),
        views=_integer(views),
        is_reply=bool(
            _first(
                legacy.get("in_reply_to_status_id_str"),
                node.get("in_reply_to_user_id"),
                default=False,
            )
        ),
        is_repost=str(text).startswith("RT @"),
    )


def parse_posts(payload: Any, fetched_at: int | None = None) -> list[SocialPost]:
    fetched_at = fetched_at or int(time.time())
    result: dict[str, SocialPost] = {}
    for node in _walk_dicts(payload):
        post = _tweet_from_node(node, fetched_at)
        if post is not None:
            existing = result.get(post.post_id)
            if existing is None or len(post.text) > len(existing.text):
                result[post.post_id] = post
    return sorted(result.values(), key=lambda post: post.created_at, reverse=True)


def parse_trends(payload: Any, country: str = "") -> list[Trend]:
    result: dict[str, Trend] = {}
    for node in _walk_dicts(payload):
        name = _first(node.get("name"), node.get("trend_name"))
        if not isinstance(name, str) or not name.strip():
            continue
        if not any(
            key in node
            for key in ("tweet_volume", "volume", "trend_name", "query", "url")
        ):
            continue
        normalized = name.strip()
        key = normalized.lower()
        result[key] = Trend(
            name=normalized,
            country=country,
            volume=(
                _integer(_first(node.get("tweet_volume"), node.get("volume")))
                or None
            ),
            url=str(node.get("url") or ""),
        )
    return list(result.values())


@dataclass
class TikHubClient:
    api_key: str
    api_base: str = "https://api.tikhub.io"
    timeout: int = 25

    def __post_init__(self) -> None:
        self.http = HttpClient(timeout=self.timeout, retries=2)

    def _get(self, path: str, params: dict[str, Any]) -> Any:
        if not self.api_key:
            raise TikHubError("TIKHUB_API_KEY is not configured")
        query = urlencode(
            {key: value for key, value in params.items() if value not in (None, "")}
        )
        return self.http.json(
            f"{self.api_base.rstrip('/')}{path}?{query}",
            headers={"Authorization": f"Bearer {self.api_key}"},
        )

    def search(self, query: str, search_type: str = "Latest") -> list[SocialPost]:
        payload = self._get(
            "/api/v1/twitter/web/fetch_search_timeline",
            {"keyword": query, "search_type": search_type},
        )
        return parse_posts(payload)

    def trending(self, country: str) -> list[Trend]:
        payload = self._get(
            "/api/v1/twitter/web/fetch_trending",
            {"country": country},
        )
        return parse_trends(payload, country)


def load_fixture(path: str | Path) -> tuple[list[SocialPost], list[Trend]]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    posts_payload = payload.get("posts", payload) if isinstance(payload, dict) else payload
    trends_payload = payload.get("trends", []) if isinstance(payload, dict) else []
    return parse_posts(posts_payload), parse_trends(trends_payload, "fixture")
