from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable
from urllib.parse import urlsplit

from .models import SocialPost


EVM_ADDRESS_RE = re.compile(r"\b0x[a-fA-F0-9]{40}\b")
CASHTAG_RE = re.compile(r"(?<![A-Za-z0-9_])\$([A-Za-z][A-Za-z0-9]{1,9})\b")
ISO_DATE_RE = re.compile(
    r"\b(20\d{2})[-/.](0?[1-9]|1[0-2])[-/.](0?[1-9]|[12]\d|3[01])"
    r"(?:[ T](\d{1,2})(?::(\d{2}))?\s*(UTC|GMT|Z)?)?\b",
    re.IGNORECASE,
)
MONTH_DATE_RE = re.compile(
    r"\b("
    r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|"
    r"nov(?:ember)?|dec(?:ember)?"
    r")\s+([0-3]?\d)(?:st|nd|rd|th)?(?:,?\s+(20\d{2}))?"
    r"(?:\s+(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(UTC|GMT|Z)?)?\b",
    re.IGNORECASE,
)
RELATIVE_RE = re.compile(
    r"\bin\s+(\d{1,3})\s*(minute|minutes|hour|hours|day|days)\b",
    re.IGNORECASE,
)

UPCOMING_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "launch_intent",
        re.compile(
            r"\b(?:token\s+launch|launching\s+(?:our|the)\s+token|"
            r"launch\s+date|trading\s+starts|claim\s+opens)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "launching_soon",
        re.compile(
            r"\b(?:launch(?:ing|es)?|go(?:ing|es)?\s+live)\s+soon\b",
            re.IGNORECASE,
        ),
    ),
    (
        "scheduled_launch",
        re.compile(
            r"\b(?:launch(?:es|ing)?|go(?:es|ing)?\s+live)\s+"
            r"(?:on|at|in|this|next|today|tomorrow)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "will_launch",
        re.compile(
            r"\b(?:will|set\s+to|ready\s+to|about\s+to)\s+"
            r"(?:launch|go\s+live)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "coming_soon",
        re.compile(r"\bcoming\s+soon\b", re.IGNORECASE),
    ),
    (
        "countdown",
        re.compile(
            r"\b(?:countdown|save\s+the\s+date|mark\s+your\s+calendar)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "tge",
        re.compile(
            r"\b(?:TGE|token\s+generation\s+event)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "sale",
        re.compile(
            r"\b(?:presale|pre-sale|public\s+sale|fair\s+launch|"
            r"token\s+sale|whitelist)\b",
            re.IGNORECASE,
        ),
    ),
)

TOKEN_CONTEXT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "token",
        re.compile(
            r"\b(?:token|coin|memecoin|meme\s+coin|ticker|liquidity|"
            r"contract\s+address|bonding\s+curve)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "launchpad",
        re.compile(r"\b(?:launchpad|token\s+launcher)\b", re.IGNORECASE),
    ),
)

ALREADY_LIVE_RE = re.compile(
    r"\b(?:is|now|just)\s+(?:live|launched|trading)\b|"
    r"\btrading\s+(?:is\s+)?(?:open|enabled)\b|"
    r"\b(?:pool|pair|liquidity)\s+(?:is\s+)?live\b|"
    r"\bnew\s+(?:pair|pool)\s+detected\b|"
    r"\bliquidity\s+(?:was\s+)?added\b|"
    r"\btoken\s+(?:was\s+)?deployed\b|"
    r"\blaunched\s+\d+\s+(?:minutes?|hours?|days?)\s+ago\b",
    re.IGNORECASE,
)

BANKR_BOT_ACCOUNTS = frozenset({"bankrbot"})
BANKR_COMMAND_ACTION_RE = re.compile(
    r"@bankrbot\b[\s,:;\-]{0,12}"
    r"(?:(?:please|pls)\s+|(?:can|could|would)\s+you\s+)?"
    r"(?:launch|deploy|create|mint|make)\b",
    re.IGNORECASE,
)
BANKR_DIRECT_ADDRESS_RE = re.compile(
    r"(?im)^\s*(?:hey[\s,:;\-]+)?"
    r"(?:@[A-Za-z0-9_]{1,15}[\s,:;\-]+){0,4}@bankrbot\b",
)
PROJECT_SELF_ANNOUNCEMENT_RE = re.compile(
    r"\b(?:"
    r"we(?:'re|\s+are|\s+will|'ll)?\s+"
    r"(?:launch|launching|announce|announcing)|"
    r"our\s+(?:new\s+)?(?:token|coin|TGE|project)|"
    r"introducing\s+our"
    r")\b",
    re.IGNORECASE,
)

RISK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "account_compromised",
        re.compile(
        r"\b(?:account|profile)\s+(?:was\s+|is\s+)?"
        r"(?:compromised|hacked|taken\s+over)\b",
        re.IGNORECASE,
        ),
    ),
    (
        "fake_token_warning",
        re.compile(
        r"\b(?:fake|fraudulent|scam)\s+"
        r"(?:token|coin|promotion|launch|contract)\b",
        re.IGNORECASE,
        ),
    ),
    (
        "official_disavowal",
        re.compile(
        r"\b(?:token|coin|contract)\s+(?:has|had|is|was)\s+"
        r"(?:no\s+connection|not\s+(?:connected|affiliated|associated))\b",
        re.IGNORECASE,
        ),
    ),
    (
        "post_removed",
        re.compile(
        r"\b(?:post|announcement|promotion)\s+"
        r"(?:was\s+|has\s+been\s+)?(?:removed|deleted)\b",
        re.IGNORECASE,
        ),
    ),
    (
        "do_not_interact_warning",
        re.compile(
        r"\b(?:do\s+not|don't|never)\s+"
        r"(?:interact|buy|trade|connect|click)\b",
        re.IGNORECASE,
        ),
    ),
)

# Backwards-compatible export for callers that only need the regexes. Risk
# signals are metadata, not a reason to suppress an otherwise relevant post.
MISINFORMATION_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    pattern for _, pattern in RISK_PATTERNS
)

FUTURE_LAUNCH_EVIDENCE = frozenset(
    {
        "launch_intent",
        "launching_soon",
        "scheduled_launch",
        "will_launch",
        "coming_soon",
        "countdown",
        "tge",
        "sale",
    }
)

GENERIC_SYMBOLS = {
    "BTC",
    "ETH",
    "WETH",
    "USDC",
    "USDT",
    "USDG",
    "USD",
    "SOL",
    "BNB",
    "ARB",
}

CHAIN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Robinhood Chain", re.compile(r"\brobinhood(?:\s+chain)?\b", re.I)),
    ("Base", re.compile(r"\bbase(?:\s+chain)?\b", re.I)),
    ("Solana", re.compile(r"\bsolana\b", re.I)),
    ("Ethereum", re.compile(r"\bethereum\b|\bmainnet\b", re.I)),
    ("Arbitrum", re.compile(r"\barbitrum\b", re.I)),
    ("BNB Chain", re.compile(r"\b(?:bnb|bsc)(?:\s+chain)?\b", re.I)),
    ("HyperEVM", re.compile(r"\bhyper(?:evm|liquid)\b", re.I)),
)

PLATFORM_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Noxa", re.compile(r"\bnoxa\b", re.I)),
    ("Flap", re.compile(r"\bflap(?:\.sh)?\b", re.I)),
    ("Bankr", re.compile(r"\bbankr\b", re.I)),
    ("Pump.fun", re.compile(r"\bpump(?:\.fun|fun)\b", re.I)),
    ("Ape.store", re.compile(r"\bape(?:\.store|\s+store)\b", re.I)),
    ("Uniswap", re.compile(r"\buniswap\b", re.I)),
)

MONTHS = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}


@dataclass(frozen=True)
class LaunchRadarProject:
    project_id: str
    name: str
    symbol: str
    summary: str
    stage: str
    score: int
    confidence: str
    source_kind: str
    source_provider: str
    source_account: str
    source_post_id: str
    source_url: str
    source_posted_at: int
    website_url: str
    launch_at: int
    launch_time_text: str
    chain: str
    platform: str
    contract_address: str
    contract_addresses: tuple[str, ...]
    contract_address_ambiguous: bool
    evidence: tuple[str, ...]
    risk_flags: tuple[str, ...]
    risk_level: str
    priority: str
    priority_reasons: tuple[str, ...]
    future_launch_signal: bool
    expired: bool
    notification_eligible: bool
    first_seen_at: int
    last_seen_at: int
    media_url: str = ""
    status: str = "new"

    def public_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["evidence"] = list(self.evidence)
        value["contract_addresses"] = list(self.contract_addresses)
        value["risk_flags"] = list(self.risk_flags)
        value["priority_reasons"] = list(self.priority_reasons)
        value["id"] = self.project_id
        value["title"] = self.name
        value["handle"] = self.source_account
        value["post_url"] = self.source_url
        value["x_url"] = self.source_url
        value["scheduled_at"] = self.launch_at
        value["detected_at"] = self.first_seen_at
        value["created_at"] = self.source_posted_at
        value["event_at"] = self.source_posted_at
        value["source"] = self.source_provider
        value["reason"] = "、".join(self.evidence)
        source = {
            "post_id": self.source_post_id,
            "author": self.source_account,
            "handle": self.source_account,
            "url": self.source_url,
            "post_url": self.source_url,
            "summary": self.summary,
            "provider": self.source_provider,
            "source_kind": self.source_kind,
            "seen_at": self.last_seen_at,
            "created_at": self.source_posted_at,
            "source_posted_at": self.source_posted_at,
            "contract_addresses": list(self.contract_addresses),
            "future_launch_signal": self.future_launch_signal,
            "expired": self.expired,
            "notification_eligible": self.notification_eligible,
            "priority": self.priority,
            "risk_flags": list(self.risk_flags),
            "risk_level": self.risk_level,
        }
        value["source_posts"] = [source]
        value["sources"] = [source]
        value["official_x"] = {
            "handle": (
                self.source_account if self.source_kind == "official" else ""
            ),
            "post_url": (
                self.source_url if self.source_kind == "official" else ""
            ),
            "posted_at_ms": (
                self.source_posted_at * 1_000
                if self.source_kind == "official"
                else 0
            ),
            "summary": (
                self.summary if self.source_kind == "official" else ""
            ),
            "account_mapping_confirmed": self.source_kind == "official",
        }
        value["third_party_evidence"] = (
            [source] if self.source_kind == "third_party" else []
        )
        value["expected_launch"] = {
            "start_at_ms": self.launch_at * 1_000 if self.launch_at else 0,
            "end_at_ms": self.launch_at * 1_000 if self.launch_at else 0,
            "precision": (
                "official_exact"
                if self.launch_at and self.source_kind == "official"
                else "inferred"
                if self.launch_at
                else "unknown"
            ),
            "timezone": "Asia/Shanghai",
        }
        missing = []
        if self.source_kind != "official":
            missing.append("等待第一方账号确认")
        if not self.launch_at:
            missing.append("缺少明确发币时间")
        if not self.contract_addresses:
            missing.append("等待 CA")
        elif self.contract_address_ambiguous:
            missing.append("多个 CA，需人工确认")
        if not self.chain:
            missing.append("链待确认")
        value["confidence_tier"] = self.confidence
        value["confidence_scope"] = "source_relevance_not_safety"
        value["confidence"] = {
            "tier": self.confidence,
            "reasons": list(self.evidence),
            "missing": missing,
        }
        value["protocol"] = self.platform
        value["quote_symbol"] = ""
        value["token_address"] = self.contract_address
        value["description"] = self.summary
        value["updated_at"] = self.last_seen_at
        return value


def launch_notification_reasons(
    project: dict[str, Any],
) -> tuple[str, ...]:
    """Return explicit reasons for an official or important-account alert."""

    source_kind = str(project.get("source_kind", "")).strip().lower()
    if source_kind not in {"official", "important"}:
        return ()
    reasons: list[str] = []
    raw_addresses = project.get("contract_addresses") or ()
    if isinstance(raw_addresses, str):
        raw_addresses = (raw_addresses,)
    addresses = tuple(
        str(value).strip()
        for value in raw_addresses
        if EVM_ADDRESS_RE.fullmatch(str(value).strip())
    )
    if not addresses:
        single = str(
            project.get("contract_address")
            or project.get("token_address")
            or ""
        ).strip()
        if EVM_ADDRESS_RE.fullmatch(single):
            addresses = (single,)
    if addresses:
        reasons.append(
            "official_contract_address"
            if source_kind == "official"
            else "important_contract_address"
        )
    if source_kind == "official" and bool(
        project.get("future_launch_signal")
    ):
        reasons.append("official_future_launch")
    return tuple(reasons)


def _normalized_accounts(values: Iterable[str]) -> frozenset[str]:
    return frozenset(
        str(value).strip().lstrip("@").lower()
        for value in values
        if str(value).strip().lstrip("@")
    )


def _evm_addresses(text: str) -> tuple[str, ...]:
    values: dict[str, str] = {}
    for match in EVM_ADDRESS_RE.finditer(text):
        address = match.group(0)
        values.setdefault(address.lower(), address)
    return tuple(values.values())


def launch_radar_exclusion_reason(
    post: SocialPost,
    bankr_bot_accounts: Iterable[str] = BANKR_BOT_ACCOUNTS,
) -> str:
    """Identify launch-automation traffic that is not a project announcement."""

    author = post.author.strip().lstrip("@").lower()
    channel = str(post.source_channel or "").strip().lower()
    bot_accounts = _normalized_accounts(bankr_bot_accounts)
    tags = tuple(str(value).lower() for value in post.matched_rule_tags)
    if (
        author in bot_accounts
        or channel == "bankr_reply"
        or any(":bankr_reply:" in value for value in tags)
    ):
        return "bankr_bot_receipt"

    # Only the outer post can be a user's command. Referenced text is ignored
    # here so a real project announcement quoting old setup context is not
    # mistaken for a fresh Bankr instruction.
    text = str(post.text or "").strip()
    if "@bankrbot" not in text.lower():
        return ""
    if BANKR_COMMAND_ACTION_RE.search(text):
        return "bankr_launch_command"
    if BANKR_DIRECT_ADDRESS_RE.search(text) and (
        channel == "bankr_command"
        or any(":bankr_command:" in value for value in tags)
        or bool(CASHTAG_RE.search(text))
        or any(pattern.search(text) for _, pattern in TOKEN_CONTEXT_PATTERNS)
    ):
        return "bankr_launch_command"
    return ""


def _non_x_url(post: SocialPost) -> str:
    for raw in post.expanded_urls:
        value = str(raw or "").strip()
        if not value.startswith(("http://", "https://")):
            continue
        host = (urlsplit(value).hostname or "").lower()
        if host in {
            "x.com",
            "www.x.com",
            "twitter.com",
            "www.twitter.com",
            "t.co",
            "pic.twitter.com",
        }:
            continue
        return value
    return ""


def _launch_time(text: str, now: int) -> tuple[int, str]:
    iso = ISO_DATE_RE.search(text)
    if iso:
        year, month, day = (int(iso.group(index)) for index in range(1, 4))
        hour = int(iso.group(4) or 0)
        minute = int(iso.group(5) or 0)
        try:
            value = datetime(
                year,
                month,
                day,
                hour,
                minute,
                tzinfo=timezone.utc,
            )
        except ValueError:
            return 0, ""
        return int(value.timestamp()), iso.group(0)

    month_match = MONTH_DATE_RE.search(text)
    if month_match:
        current = datetime.fromtimestamp(now, tz=timezone.utc)
        month = MONTHS[month_match.group(1).lower()]
        day = int(month_match.group(2))
        year = int(month_match.group(3) or current.year)
        hour = int(month_match.group(4) or 0)
        minute = int(month_match.group(5) or 0)
        try:
            value = datetime(
                year,
                month,
                day,
                hour,
                minute,
                tzinfo=timezone.utc,
            )
        except ValueError:
            return 0, ""
        return int(value.timestamp()), month_match.group(0)

    relative = RELATIVE_RE.search(text)
    if relative:
        count = int(relative.group(1))
        unit = relative.group(2).lower()
        delta = (
            timedelta(minutes=count)
            if unit.startswith("minute")
            else timedelta(hours=count)
            if unit.startswith("hour")
            else timedelta(days=count)
        )
        return now + int(delta.total_seconds()), relative.group(0)

    lowered = text.lower()
    current = datetime.fromtimestamp(now, tz=timezone.utc)
    if "tomorrow" in lowered:
        tomorrow = (current + timedelta(days=1)).replace(
            hour=0,
            minute=0,
            second=0,
            microsecond=0,
        )
        return int(tomorrow.timestamp()), "tomorrow"
    if re.search(r"\btoday\b|\btonight\b", lowered):
        return now, "today"
    return 0, ""


def _first_match(
    text: str,
    patterns: tuple[tuple[str, re.Pattern[str]], ...],
) -> str:
    return next((name for name, pattern in patterns if pattern.search(text)), "")


def _display_name(author: str, symbol: str, website_url: str) -> str:
    if symbol:
        return f"${symbol}"
    host = (urlsplit(website_url).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host:
        label = host.split(".", 1)[0].replace("-", " ").replace("_", " ")
        if label:
            return label.title()
    label = author.strip().lstrip("@").replace("_", " ")
    return label.title() if label else "待确认项目"


def _project_id(
    post: SocialPost,
    symbol: str,
    website_url: str,
    contract_addresses: tuple[str, ...],
) -> str:
    if contract_addresses:
        identity = "contracts:" + ",".join(
            sorted(address.lower() for address in contract_addresses)
        )
    elif website_url:
        parsed = urlsplit(website_url)
        host = (parsed.hostname or "").lower()
        path = parsed.path.rstrip("/").lower()
        identity = f"website:{host}{path}"
    elif symbol:
        identity = f"symbol:{symbol.upper()}:{post.author.lower()}"
    else:
        identity = f"post:{post.author.lower()}:{post.post_id}"
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
    return f"launch-{digest}"


class LaunchRadarDetector:
    """Pure, side-effect-free classifier for token-launch watch candidates."""

    def __init__(
        self,
        official_accounts: Iterable[str] = (),
        third_party_accounts: Iterable[str] = (),
        important_accounts: Iterable[str] = (),
        bankr_bot_accounts: Iterable[str] = BANKR_BOT_ACCOUNTS,
    ) -> None:
        self.official_accounts = _normalized_accounts(official_accounts)
        self.third_party_accounts = (
            _normalized_accounts(third_party_accounts)
            - self.official_accounts
        )
        self.important_accounts = (
            _normalized_accounts(important_accounts)
            - self.official_accounts
            - self.third_party_accounts
        )
        self.bankr_bot_accounts = _normalized_accounts(bankr_bot_accounts)

    def detect_post(
        self,
        post: SocialPost,
        *,
        now: int,
        provider: str = "",
    ) -> LaunchRadarProject | None:
        text = " ".join(
            value.strip()
            for value in (post.text, post.referenced_text)
            if value and value.strip()
        )
        if not text:
            return None

        first_seen_at = post.fetched_at or now
        raw_created_at = int(post.created_at or 0)
        source_posted_at = (
            raw_created_at
            if 0 < raw_created_at <= now + 300
            else first_seen_at
        )
        author_key = post.author.strip().lstrip("@").lower()
        if author_key in self.official_accounts:
            source_kind = "official"
        elif author_key in self.third_party_accounts:
            source_kind = "third_party"
        elif author_key in self.important_accounts:
            source_kind = "important"
        else:
            source_kind = "discovery"

        if launch_radar_exclusion_reason(
            post,
            self.bankr_bot_accounts,
        ):
            return None

        contract_addresses = _evm_addresses(text)
        contract_address = (
            contract_addresses[0] if len(contract_addresses) == 1 else ""
        )
        contract_address_ambiguous = len(contract_addresses) > 1
        risk_flags = [
            name for name, pattern in RISK_PATTERNS if pattern.search(text)
        ]
        if contract_address_ambiguous:
            risk_flags.append("ambiguous_contract_addresses")
        risk_flags_tuple = tuple(risk_flags)
        risk_level = (
            "high"
            if any(
                flag
                not in {"post_removed", "ambiguous_contract_addresses"}
                for flag in risk_flags_tuple
            )
            else "medium"
            if risk_flags_tuple
            else "none"
        )

        evidence: list[str] = []
        for name, pattern in UPCOMING_PATTERNS:
            if pattern.search(text):
                evidence.append(name)
        upcoming = bool(evidence)

        # These rules already contain token-specific language. Requiring a
        # second generic keyword would miss concise posts such as "TGE Jul 30".
        token_context = any(
            name in {"launch_intent", "tge", "sale"} for name in evidence
        )
        for name, pattern in TOKEN_CONTEXT_PATTERNS:
            if pattern.search(text):
                token_context = True
                evidence.append(name)
        cashtags = [
            value.upper()
            for value in CASHTAG_RE.findall(text)
            if value.upper() not in GENERIC_SYMBOLS
        ]
        if cashtags:
            token_context = True
            evidence.append("cashtag")
        if contract_addresses:
            token_context = True
            evidence.append(
                "contract_addresses"
                if contract_address_ambiguous
                else "contract_address"
            )
        evidence.extend(
            f"risk_signal:{flag}" for flag in risk_flags_tuple
        )

        launch_tags = tuple(
            tag for tag in post.matched_rule_tags if "launch_radar" in tag.lower()
        )
        if post.is_reply and source_kind == "discovery":
            return None

        if source_kind == "official":
            evidence.append("official_account")
        elif source_kind == "important":
            evidence.append("important_account")
        elif source_kind == "third_party":
            evidence.append("third_party_account")

        if launch_tags:
            evidence.append("launch_radar_query")

        launch_at, launch_time_text = _launch_time(
            text,
            source_posted_at,
        )
        if launch_at:
            evidence.append("launch_time")

        chain = _first_match(text, CHAIN_PATTERNS)
        platform = _first_match(text, PLATFORM_PATTERNS)
        if chain:
            evidence.append("chain_named")
        if platform:
            evidence.append("platform_named")

        website_url = _non_x_url(post)
        if website_url:
            evidence.append("website")
        project_self_announcement = bool(
            PROJECT_SELF_ANNOUNCEMENT_RE.search(post.text or "")
        )
        if project_self_announcement:
            evidence.append("project_self_announcement")

        already_live = bool(ALREADY_LIVE_RE.search(text))
        expired = bool(launch_at and launch_at <= now)
        future_launch_signal = bool(
            launch_at > now
            if launch_at
            else (
                not already_live
                and any(
                    value in FUTURE_LAUNCH_EVIDENCE
                    for value in evidence
                )
            )
        )
        if expired:
            evidence.append("launch_time_expired")

        # Project/platform accounts and curated industry figures may surface a
        # CA at the moment of launch, so their CA posts remain actionable even
        # when the wording says "live". Everyone else must provide explicit
        # future-launch evidence; CA-only DEX alerts and promotional chatter
        # are not upcoming-project announcements.
        trusted_ca_signal = bool(
            contract_addresses
            and source_kind in {"official", "important"}
        )
        future_project_signal = bool(
            upcoming
            and token_context
            and future_launch_signal
        )
        if not (trusted_ca_signal or future_project_signal):
            return None
        if (
            source_kind == "discovery"
            and not (website_url or project_self_announcement)
        ):
            return None

        priority_reasons: list[str] = []
        if source_kind == "official" and contract_addresses:
            priority = "urgent"
            priority_reasons.append("official_contract_address")
        elif source_kind == "important" and contract_addresses:
            priority = "urgent"
            priority_reasons.append("important_contract_address")
        elif source_kind == "official" and future_launch_signal:
            priority = "high"
            priority_reasons.append("official_future_launch")
        elif contract_addresses:
            priority = "high"
            priority_reasons.append("contract_address")
        elif source_kind in {"important", "third_party"}:
            priority = "normal"
            priority_reasons.append(f"monitored_{source_kind}")
        else:
            priority = "watch"
            priority_reasons.append("discovery_query")

        symbol = cashtags[0] if cashtags else ""
        name = _display_name(post.author, symbol, website_url)
        stage = (
            "expired"
            if expired
            else "scheduled"
            if launch_at > 0
            else "countdown"
            if "countdown" in evidence
            else "announced"
        )
        confidence = (
            "high"
            if source_kind == "official"
            else "medium"
            if source_kind in {"important", "third_party"}
            else "low"
        )
        source_provider = str(provider or post.source_kind or "x").lower()
        source_url = (
            post.url
            or (
                f"https://x.com/{post.author}/status/{post.post_id}"
                if post.post_id
                else ""
            )
        )
        media_url = next(iter(post.media_urls), "")
        notification_reasons = tuple(
            reason
            for reason in (
                (
                    "official_contract_address"
                    if source_kind == "official" and contract_addresses
                    else ""
                ),
                (
                    "important_contract_address"
                    if source_kind == "important" and contract_addresses
                    else ""
                ),
                (
                    "official_future_launch"
                    if source_kind == "official" and future_launch_signal
                    else ""
                ),
            )
            if reason
        )
        return LaunchRadarProject(
            project_id=_project_id(
                post,
                symbol,
                website_url,
                contract_addresses,
            ),
            name=name,
            symbol=symbol,
            summary=text[:600],
            stage=stage,
            score=0,
            confidence=confidence,
            source_kind=source_kind,
            source_provider=source_provider,
            source_account=post.author,
            source_post_id=post.post_id,
            source_url=source_url,
            source_posted_at=source_posted_at,
            website_url=website_url,
            launch_at=launch_at,
            launch_time_text=launch_time_text,
            chain=chain,
            platform=platform,
            contract_address=contract_address,
            contract_addresses=contract_addresses,
            contract_address_ambiguous=contract_address_ambiguous,
            evidence=tuple(dict.fromkeys(evidence)),
            risk_flags=risk_flags_tuple,
            risk_level=risk_level,
            priority=priority,
            priority_reasons=tuple(priority_reasons),
            future_launch_signal=future_launch_signal,
            expired=expired,
            notification_eligible=bool(notification_reasons),
            first_seen_at=first_seen_at,
            last_seen_at=first_seen_at,
            media_url=media_url,
        )

    def detect(
        self,
        posts: Iterable[SocialPost],
        *,
        now: int,
        provider: str = "",
    ) -> list[LaunchRadarProject]:
        priority_rank = {"watch": 0, "normal": 1, "high": 2, "urgent": 3}

        def order_key(project: LaunchRadarProject) -> tuple[int, int, int]:
            return (
                priority_rank.get(project.priority, 0),
                project.source_posted_at,
                project.last_seen_at,
            )

        projects: dict[str, LaunchRadarProject] = {}
        for post in posts:
            project = self.detect_post(post, now=now, provider=provider)
            if project is None:
                continue
            previous = projects.get(project.project_id)
            if previous is None or order_key(project) > order_key(previous):
                projects[project.project_id] = project
        return sorted(
            projects.values(),
            key=order_key,
            reverse=True,
        )
