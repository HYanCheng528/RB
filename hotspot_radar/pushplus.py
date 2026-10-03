from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit, urlunsplit
from urllib.request import Request, urlopen

from .launch_radar import launch_notification_reasons


PUSHPLUS_SEND_URL = "https://www.pushplus.plus/send"
PUSHPLUS_USER_AGENT = "RobinhoodLaunchRadar/1.0"
RISK_LABELS = {
    "account_compromised": "账号疑似被盗",
    "fake_token_warning": "假币/诈骗警告",
    "official_disavowal": "官方否认关联",
    "post_removed": "帖子已删除/移除",
    "do_not_interact_warning": "不要交互警告",
}
EVM_ADDRESS_RE = re.compile(r"^0x[a-fA-F0-9]{40}$")
X_POST_PATH_RE = re.compile(
    r"^/[A-Za-z0-9_]{1,15}/status/[0-9]+(?:/.*)?$"
)
MARKDOWN_SPECIAL_RE = re.compile(r"([\\`*_\[\]{}()#+\-.!|>])")


class PushPlusError(RuntimeError):
    pass


def _safe_error(error: BaseException, token: str) -> str:
    value = re.sub(r"[\r\n\t]+", " ", str(error)).strip()
    if token:
        value = value.replace(token, "[redacted]")
    return value[:240] or error.__class__.__name__


def _compact(value: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _markdown_text(value: Any, limit: int) -> str:
    """Render untrusted X text as literal Markdown, never active markup."""

    escaped_html = html.escape(_compact(value, limit), quote=True)
    return MARKDOWN_SPECIAL_RE.sub(r"\\\1", escaped_html)


def _plain_text(value: Any, limit: int) -> str:
    return html.escape(_compact(value, limit), quote=True)


def _normalized_http_url(value: Any) -> str:
    raw = str(value or "").strip()
    if (
        not raw
        or len(raw) > 2_048
        or "\\" in raw
        or any(ord(character) < 0x20 for character in raw)
    ):
        return ""
    try:
        parsed = urlsplit(raw)
        scheme = parsed.scheme.lower()
        hostname = parsed.hostname
        port = parsed.port
    except (UnicodeError, ValueError):
        return ""
    if (
        scheme not in {"http", "https"}
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        return ""
    try:
        normalized_host = hostname.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return ""
    if not normalized_host or any(
        character.isspace() for character in normalized_host
    ):
        return ""
    display_host = (
        f"[{normalized_host}]"
        if ":" in normalized_host
        else normalized_host
    )
    netloc = (
        f"{display_host}:{port}"
        if port is not None
        else display_host
    )
    path = quote(
        parsed.path or "/",
        safe="/:@-._~!$&'*+,;=%",
    )
    query = quote(
        parsed.query,
        safe="=&?/:@-._~!$'*+,;%",
    )
    fragment = quote(
        parsed.fragment,
        safe="=&?/:@-._~!$'*+,;%",
    )
    return urlunsplit((scheme, netloc, path, query, fragment))


def _normalized_x_post_url(value: Any) -> str:
    normalized = _normalized_http_url(value)
    if not normalized:
        return ""
    parsed = urlsplit(normalized)
    if (parsed.hostname or "").lower() not in {
        "x.com",
        "www.x.com",
        "twitter.com",
        "www.twitter.com",
    }:
        return ""
    if not X_POST_PATH_RE.fullmatch(parsed.path):
        return ""
    return normalized


def _contract_addresses(project: dict[str, Any]) -> list[str]:
    raw_values: list[Any] = [
        project.get("contract_address"),
        project.get("token_address"),
        project.get("important_contract_address"),
    ]
    for key in (
        "contract_addresses",
        "important_contract_addresses",
    ):
        value = project.get(key)
        if isinstance(value, str):
            raw_values.append(value)
        elif isinstance(value, (list, tuple)):
            raw_values.extend(value)
    result: list[str] = []
    seen: set[str] = set()
    for value in raw_values:
        if isinstance(value, dict):
            value = (
                value.get("address")
                or value.get("contract_address")
                or value.get("token_address")
            )
        address = str(value or "").strip()
        lowered = address.lower()
        if EVM_ADDRESS_RE.fullmatch(address) and lowered not in seen:
            seen.add(lowered)
            result.append(address)
    return result


def launch_project_message(
    project: dict[str, Any],
) -> tuple[str, str]:
    raw_name = (
        project.get("name")
        or project.get("project_name")
        or "待确认项目"
    )
    name = _markdown_text(raw_name, 60)
    title_name = _plain_text(raw_name, 60)
    raw_account = _compact(project.get("source_account"), 40).lstrip("@")
    account = (
        raw_account
        if re.fullmatch(r"[A-Za-z0-9_]{1,15}", raw_account)
        else ""
    )
    summary = _markdown_text(project.get("summary"), 500)
    chain = _markdown_text(project.get("chain"), 60) or "待确认"
    platform = _markdown_text(
        project.get("platform") or project.get("protocol"),
        60,
    ) or "待确认"
    launch_time = (
        _markdown_text(project.get("launch_time_text"), 100)
        or "待确认"
    )
    source_url = _normalized_x_post_url(project.get("source_url"))
    contract_addresses = _contract_addresses(project)
    reasons = launch_notification_reasons(project)
    trigger_labels = [
        label
        for reason, label in (
            ("official_contract_address", "项目方 / 平台官方 CA"),
            ("important_contract_address", "行业重点人物 CA"),
            ("important_account_contract_address", "行业重点人物 CA"),
            ("important_ca", "行业重点人物 CA"),
            ("official_future_launch", "项目方 / 平台发币预告"),
        )
        if reason in reasons
    ]
    trigger_labels = list(dict.fromkeys(trigger_labels))
    raw_risk_flags = project.get("risk_flags") or []
    if isinstance(raw_risk_flags, str):
        raw_risk_flags = [raw_risk_flags]
    risk_labels = [
        _markdown_text(RISK_LABELS.get(str(flag), str(flag)), 100)
        for flag in raw_risk_flags
        if str(flag)
    ]
    title_parts = [
        "[发币雷达]",
        title_name,
        " / ".join(trigger_labels),
    ]
    if risk_labels:
        title_parts.append("风险异常")
    title = " · ".join(part for part in title_parts if part)
    lines = [
        f"### {name}",
        "",
        f"- 触发：**{' / '.join(trigger_labels)}**",
        f"- 第一方账号：@{account}" if account else "- 第一方账号：待确认",
        f"- 预计发币：{launch_time}",
        f"- 链：{chain}",
        f"- 平台/协议：{platform}",
    ]
    if contract_addresses:
        lines.extend(("", "**CA**"))
        lines.extend(f"- `{address}`" for address in contract_addresses)
    if risk_labels:
        lines.extend(
            (
                "",
                "### ⚠️ 风险异常",
                f"- {'；'.join(risk_labels)}",
                "- 风险标签只负责提示，不会把该项目从监控中隐藏。",
            )
        )
    if summary:
        lines.extend(("", f"> {summary}"))
    if source_url:
        lines.extend(("", f"[查看 X 原帖]({source_url})"))
    lines.extend(
        (
            "",
            "> 这是监控提醒，不代表真伪或安全性；不会自动 ARM、签名或买入。",
        )
    )
    return title, "\n".join(lines)


@dataclass
class PushPlusClient:
    token: str = field(repr=False)
    timeout_seconds: float = 6.0
    url: str = PUSHPLUS_SEND_URL

    def __post_init__(self) -> None:
        self.token = str(self.token or "").strip()
        self.timeout_seconds = min(
            6.0,
            max(0.1, float(self.timeout_seconds)),
        )
        normalized_url = _normalized_http_url(self.url)
        if not normalized_url.lower().startswith("https://"):
            raise ValueError("PushPlus endpoint must use HTTPS")
        self.url = normalized_url

    @property
    def configured(self) -> bool:
        return bool(self.token)

    def send(self, title: str, content: str) -> dict[str, Any]:
        if not self.configured:
            raise PushPlusError("PushPlus is not configured")
        payload = json.dumps(
            {
                "token": self.token,
                "title": str(title)[:200],
                "content": str(content)[:20_000],
                "template": "markdown",
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        request = Request(
            self.url,
            data=payload,
            method="POST",
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "User-Agent": PUSHPLUS_USER_AGENT,
            },
        )
        try:
            with urlopen(
                request,
                timeout=self.timeout_seconds,
            ) as response:
                raw = response.read(64 * 1024)
                status = int(getattr(response, "status", 0) or 0)
                if status < 200 or status >= 300:
                    raise PushPlusError(
                        f"PushPlus HTTP status {status}"
                    )
            reply = json.loads(raw.decode("utf-8", errors="replace"))
            code = reply.get("code") if isinstance(reply, dict) else None
            if (
                isinstance(code, bool)
                or not isinstance(code, int)
                or code not in {0, 200}
            ):
                raise PushPlusError(
                    f"PushPlus rejected response code {code}"
                )
            return dict(reply)
        except PushPlusError:
            raise
        except (
            HTTPError,
            URLError,
            TimeoutError,
            OSError,
            ValueError,
            json.JSONDecodeError,
        ) as exc:
            raise PushPlusError(
                f"PushPlus delivery failed: "
                f"{_safe_error(exc, self.token)}"
            ) from None
