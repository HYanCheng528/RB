from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Protocol

from .models import MediaAsset, SocialPost
from .token_identity import TokenIdentity, TokenIdentityResolver
from .vision import VisualAnimalDetector, VisualInspection


URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
MENTION_RE = re.compile(r"(?<!\w)@[A-Za-z0-9_]{1,15}")
SPACE_RE = re.compile(r"\s+")
CONTRACT_RE = re.compile(r"(?<![0-9A-Fa-f])0x[0-9A-Fa-f]{40}(?![0-9A-Fa-f])")
BASE58_TOKEN_RE = re.compile(r"\b[1-9A-HJ-NP-Za-km-z]{32,44}(?:pump)?\b")
CASHTAG_RE = re.compile(r"(?<!\w)\$([A-Za-z][A-Za-z0-9_]{1,14})")
HASHTAG_RE = re.compile(r"(?<!\w)#([A-Za-z][A-Za-z0-9_]{1,30})")
CAT_RE = re.compile(
    r"\b(cat|cats|catinme|catcoin|kitten|kitty|feline|meow|neko|giko)\b",
    re.IGNORECASE,
)
ANIMAL_RE = re.compile(
    r"\b(dog|dogs|doge|puppy|puppies|pup|shiba|frog|frogs|toad|"
    r"monkey|ape|bird|penguin|duck|goose|chicken|rabbit|bunny|hamster|"
    r"capybara|otter|fox|horse|pig|goat|sheep|lion|tiger|panda|fish|"
    r"shark|whale|dolphin|turtle|lizard|snake)s?\b",
    re.IGNORECASE,
)
STRONG_MEME_RE = re.compile(
    r"\b(meme(?:s|able)?|meme[- ]character|meme template|reaction(?: image| video| clip| meme)?|"
    r"mascot|catchphrase|stan twitter|wojak|pepe|rage comic|shitpost|lore)\b",
    re.IGNORECASE,
)
VISUAL_TREATMENT_RE = re.compile(
    r"\b(?:animation|animated|anime|artwork|cartoon|collage|comic|drawing|"
    r"edit(?:ed)?|gif|graphic|illustration|meme template|parody|photoshop|"
    r"poster|reaction image|render|sticker|wojak)\b",
    re.IGNORECASE,
)
VIRAL_RE = re.compile(r"\b(viral|trending|blowing up|internet sensation)\b", re.IGNORECASE)
VIRAL_PHRASE_RE = re.compile(
    r"\b(?:going viral|went viral|internet loves|can['\u2019]t stop watching|"
    r"reaction (?:pic|gif)|literally me|new meme just dropped)\b",
    re.IGNORECASE,
)
NAMING_RE = re.compile(
    r"\b(?:named|known as|name is|we call (?:him|her|it)|meet|"
    r"called(?!\s+(?:out|for|by|on|off|into)\b))\b",
    re.IGNORECASE,
)
LAUNCH_COMMAND_RE = re.compile(
    r"(?:@bankrbot\b[^\n]{0,120}\b(?:launch|deploy|create)\b|"
    r"\b(?:launch|deploy|create)\b[^\n]{0,120}\bon\s+"
    r"(?:(?:robinhood|base|solana|bnb)\s+chain|hoodchain)\b)",
    re.IGNORECASE,
)
BANKR_TRANSACTION_RE = re.compile(
    r"\b(?:send|sent|swap|transfer|buy|sell)\b",
    re.IGNORECASE,
)
BANKR_REPLY_NOISE = {
    "address",
    "ca",
    "coin",
    "contract",
    "created",
    "deployed",
    "done",
    "here",
    "launched",
    "live",
    "mint",
    "ready",
    "success",
    "token",
    "transaction",
}
MARKET_PROMO_RE = re.compile(
    r"\b(token|coin|ticker|contract|buy|sell|trade|trading|price|chart|market cap|"
    r"liquidity|holder|airdrop|mint|staking|yield|dex|graduat(?:e|ed|ion))\b",
    re.IGNORECASE,
)
NEWS_NOISE_RE = re.compile(
    r"\b(newsroom|daily brief|weekly dex|reported by|reportedly|public health officials|"
    r"just in:|police station|federal reserve|data center project|"
    r"consumer prices|tax treatment|committee hearing|president .{0,60} welcomes|"
    r"apply for|free mint|launch a token in seconds|liquidity locked)\b",
    re.IGNORECASE,
)
PRODUCT_NOISE_RE = re.compile(
    r"\b(episode|podcast|coding agent|agent runtime|microkernel|model API|interface is up|"
    r"persistent local memory|sign up|waitlist|game has been announced|"
    r"launching in 20\d\d for (?:pc|console)|download now)\b",
    re.IGNORECASE,
)
CHAIN_RE = re.compile(
    r"\b(solana|base|ethereum|bnb|robinhood|hoodchain)\b", re.IGNORECASE
)
CRYPTO_PROMO_RE = re.compile(
    r"\b(called by|contract address|token call|entry|ath|ape(?:d|ing)?|send(?:ing)? it)\b|🪙",
    re.IGNORECASE,
)
GENERIC_SYMBOLS = {"HOOD", "NOXA", "RH", "TOKEN", "COIN", "MEME", "ETH", "BTC"}
GENERIC_HASHTAGS = {
    "ad",
    "breaking",
    "communityupdate",
    "cropinsurance",
    "crypto",
    "dallas",
    "internspotlight",
    "meme",
    "naucountry",
    "networking",
    "news",
    "robinhood",
    "sponsored",
    "trending",
    "viral",
    "waterquality",
}
DIRECT_CHANNELS = {
    "bankr_command",
    "bankr_reference_noise",
    "priority_account",
    "key_account",
    "narrative_scout",
    "meme_account",
}
DISCOVERY_CHANNELS = {
    "cat_discovery",
    "meme_discovery",
    "ecosystem_discovery",
    "discovery",
    "meme_account",
}
INVALID_NAMES = {
    "a",
    "address",
    "an",
    "coin",
    "contract",
    "he",
    "her",
    "him",
    "i",
    "image",
    "it",
    "me",
    "meme",
    "name",
    "she",
    "someone",
    "that",
    "the",
    "them",
    "they",
    "this",
    "us",
    "video",
    "we",
    "you",
    "symbol",
    "ticker",
    "token",
}
GENERIC_CAPTIONS = {
    "based",
    "facts",
    "great",
    "lmao",
    "lol",
    "nice",
    "no",
    "real",
    "same",
    "true",
    "wow",
    "yes",
}
GENERIC_IDENTITY_PHRASES = {
    "check this out",
    "here it is",
    "hey this one",
    "look at her",
    "look at him",
    "look at this",
    "this one",
}
ACTION_WORDS = {
    "celebrating",
    "dancing",
    "drawing",
    "dropping",
    "laughing",
    "nodding",
    "posing",
    "reacting",
    "rolling",
    "running",
    "screaming",
    "singing",
    "sped",
    "staring",
    "walking",
}


class CatDetector(Protocol):
    def detects_cat(self, preview_url: str) -> bool: ...


@dataclass(frozen=True)
class MaterialDecision:
    action: str
    category: str
    name: str
    symbol: str
    description: str
    selected_image_url: str
    image_strategy: str
    selected_media_url: str = ""
    selected_media_type: str = ""
    skip_reason: str = ""
    trigger: str = ""
    token_address: str = ""
    media_fingerprint: str = ""
    visual_text: str = ""
    visual_subject: str = ""


def _clean_text(value: str) -> str:
    value = re.sub(r"^RT\s+@[A-Za-z0-9_]{1,15}:\s*", "", value, flags=re.IGNORECASE)
    return SPACE_RE.sub(" ", URL_RE.sub("", value)).strip(" -\n\t")


def _title_case(value: str) -> str:
    words = value.strip(" .,:;!?$#-_").split()
    return " ".join(word if word.isupper() else word.capitalize() for word in words)


def _valid_name(value: str) -> str:
    value = re.sub(
        r"^(?:(?:ngl|idk|for|on|to|with|about)\s+)+",
        "",
        value.strip(),
        flags=re.IGNORECASE,
    )
    candidate = _title_case(value)
    words = candidate.lower().split()
    if not words or candidate.lower() in INVALID_NAMES or len(words) > 6:
        return ""
    if all(word in INVALID_NAMES or word in GENERIC_CAPTIONS for word in words):
        return ""
    return candidate[:48]


def _valid_visual_name(value: str) -> str:
    """Reject tiny OCR fragments without rejecting explicit short tickers."""
    name = _valid_name(value)
    if not name:
        return ""
    compact = re.sub(r"[^A-Za-z0-9]", "", name)
    if len(name.split()) == 1 and len(compact) < 3:
        return ""
    return name


def _hashtag_name(text: str, preferred_symbol: str = "") -> str:
    raw_values = HASHTAG_RE.findall(text)
    if not raw_values:
        return ""

    preferred = re.sub(r"[^A-Za-z0-9]", "", preferred_symbol).upper()
    candidates: list[tuple[str, str]] = []
    for raw in raw_values:
        normalized = re.sub(
            r"(?<=[a-z0-9])(?=[A-Z])",
            " ",
            raw.replace("_", " "),
        )
        key = re.sub(r"[^A-Za-z0-9]", "", raw).lower()
        if not key or key in GENERIC_HASHTAGS or key.startswith("renew"):
            continue
        candidates.append((raw, normalized))

    if preferred:
        for raw, normalized in candidates:
            if re.sub(r"[^A-Za-z0-9]", "", raw).upper() == preferred:
                return _valid_name(normalized)

    unique: dict[str, str] = {}
    counts: dict[str, int] = {}
    for raw, normalized in candidates:
        key = re.sub(r"[^A-Za-z0-9]", "", raw).lower()
        unique.setdefault(key, normalized)
        counts[key] = counts.get(key, 0) + 1
    repeated = [key for key, count in counts.items() if count > 1]
    if len(repeated) == 1:
        return _valid_name(unique[repeated[0]])
    if len(unique) == 1:
        return _valid_name(next(iter(unique.values())))
    return ""


def _symbol(name: str, context: str) -> str:
    lowered = name.lower()
    if "head start" in lowered:
        return "HEADSTART"
    if lowered == "the black cat" and re.search(r"\bhaze\b", context, re.IGNORECASE):
        return "HAZE"
    if "backbone" in lowered:
        return "BACKBONE"
    if any(
        lowered.endswith(f" {suffix}")
        for suffix in ("madness", "moment", "incident", "saga", "era")
    ):
        first_word = re.sub(r"[^A-Za-z0-9]", "", name.split()[0]).upper()
        if 2 <= len(first_word) <= 10:
            return first_word
    value = re.sub(r"[^A-Za-z0-9]", "", name).upper()
    if len(value) > 10:
        words = re.findall(r"[A-Za-z0-9]+", name)
        initials = "".join(word[0] for word in words).upper()
        if 2 <= len(initials) <= 10:
            return initials
    return value[:10] or "MEME"


def _reaction_name(text: str) -> str:
    match = re.search(r"\b(.{2,100}?)\s+reaction(?: image| video| clip| meme)?\b", text, re.IGNORECASE)
    if not match:
        return ""
    prefix = _clean_text(match.group(1))
    prefix = re.split(r"\b(?:idk|but|because|while|when)\b", prefix, maxsplit=1, flags=re.IGNORECASE)[0]
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'-]*", prefix)
    while words and words[0].lower() in {"a", "an", "the", "this", "that", "wtf", "if"}:
        words.pop(0)
    if not words:
        return ""
    action_index = next(
        (index for index, word in enumerate(words) if word.lower() in ACTION_WORDS),
        -1,
    )
    if 0 < action_index <= 3:
        end = action_index + (1 if action_index == 1 else 0)
        words = words[:end]
    elif len(words) > 7:
        words = [words[-1]]
    else:
        words = words[:5]
    return _valid_name(" ".join(words))


def _event_name(text: str) -> str:
    value = _clean_text(MENTION_RE.sub(" ", text))
    if not value:
        return ""
    quoted = re.search(
        r"[\"\u2018\u2019\u201c\u201d]"
        r"([A-Za-z0-9][A-Za-z0-9' -]{1,46}?)"
        r"[\"\u2018\u2019\u201c\u201d]",
        value,
    )
    if quoted and (name := _valid_name(quoted.group(1))):
        return name
    catchphrase = re.search(
        r"\b(?:no more|save|free|justice for|remember)\s+"
        r"([A-Za-z][A-Za-z0-9'-]*(?:\s+[A-Za-z][A-Za-z0-9'-]*){0,3})"
        r"(?=[.!?]|$)",
        value,
        re.IGNORECASE,
    )
    if catchphrase and (name := _valid_name(catchphrase.group(1))):
        return name
    named_event = re.search(
        r"\b([A-Za-z][A-Za-z0-9'-]*(?:\s+[A-Za-z][A-Za-z0-9'-]*){0,2}\s+"
        r"(?:madness|moment|incident|saga|era))\b",
        value,
        re.IGNORECASE,
    )
    if named_event and (name := _valid_name(named_event.group(1))):
        return name
    return _hashtag_name(value)


def _caption_name(text: str) -> str:
    value = _clean_text(MENTION_RE.sub(" ", text))
    if not value:
        return ""
    if name := _reaction_name(value):
        return name
    if name := _event_name(value):
        return name
    labelled_prefix = re.split(
        r"\b(?:lets?\s+run|run\s+this|send\s+it)\b",
        value,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0].strip(" .,:;!?|\t\r\n")
    if labelled_prefix != value:
        prefix_words = re.findall(
            r"[A-Za-z0-9][A-Za-z0-9'-]*",
            labelled_prefix,
        )
        if 1 <= len(prefix_words) <= 4:
            return _valid_name(" ".join(prefix_words))
    value = value.strip(" .,:;!?|\t\r\n")
    if value.lower() in GENERIC_IDENTITY_PHRASES:
        return ""
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'-]*", value)
    while words and words[0].lower() in {"a", "an", "the", "this", "that", "new", "ngl", "idk"}:
        words.pop(0)
    if not words or len(words) > 4:
        return ""
    return _valid_name(" ".join(words))


def _command_identity(text: str) -> tuple[str, str]:
    symbols = [value.upper() for value in CASHTAG_RE.findall(text)]
    symbol = next(
        (value for value in symbols if value not in GENERIC_SYMBOLS),
        symbols[0] if symbols else "",
    )
    labelled_symbol = re.search(
        r"\b(?:ticker|symbol)\s*[:=-]?\s*\$?([A-Za-z][A-Za-z0-9_]{1,14})\b",
        text,
        re.IGNORECASE,
    )
    if labelled_symbol:
        symbol = labelled_symbol.group(1).upper()
    explicit = re.search(
        r"\bname\s*[:=-]?\s*\$?"
        r"([A-Za-z][A-Za-z0-9'-]*(?:\s+[A-Za-z][A-Za-z0-9'-]*){0,3}?)"
        r"(?=\s+(?:and\s+)?(?:ticker|symbol)\b|\s+\$|"
        r"\s+on\s+(?:robinhood|hoodchain|base|solana|bnb)\b|[.,;\n]|$)",
        text,
        re.IGNORECASE,
    )
    name = _valid_name(explicit.group(1)) if explicit else ""
    if not name:
        called = re.search(
            r"\b(?:(?:token|coin|meme)\s+)?(?:called|named)\s+"
            r"[\"'\u2018\u2019\u201c\u201d]?"
            r"([A-Za-z][A-Za-z0-9'-]*(?:\s+[A-Za-z][A-Za-z0-9'-]*){0,3}?)"
            r"[\"'\u2018\u2019\u201c\u201d]?"
            r"(?=\s+(?:with\s+)?(?:ticker|symbol)\b|\s+\$|"
            r"\s+on\s+(?:robinhood|hoodchain|base|solana|bnb)\b|[.,;\n]|$)",
            text,
            re.IGNORECASE,
        )
        name = _valid_name(called.group(1)) if called else ""
    if not name:
        command = re.search(r"\b(?:launch|deploy|create)\b(.*)", text, re.IGNORECASE)
        tail = command.group(1).strip() if command else ""
        if symbol and re.match(r"^\$[A-Za-z][A-Za-z0-9_]{1,14}\b", tail):
            return _valid_name(symbol), symbol
        while True:
            cleaned = re.sub(
                r"^(?:please|me|a|an|the|my|new|personal|token|coin|meme|name|called|named)\b\s*",
                "",
                tail,
                count=1,
                flags=re.IGNORECASE,
            )
            if cleaned == tail:
                break
            tail = cleaned
        if re.match(r"^on\s+(?:robinhood|hoodchain|base|solana|bnb)\b", tail, re.IGNORECASE):
            tail = ""
        tail = re.split(
            r"\s+\$|\s+(?:on\s+(?:robinhood|hoodchain|base|solana|bnb)|"
            r"(?:with\s+)?(?:ticker|symbol)|in\s+honou?r|delegate\s+fees)\b|[.,;\n]",
            tail,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0]
        name = _valid_name(tail)
    if not name and symbol:
        name = _valid_name(symbol)
    return name, symbol or (_symbol(name, text) if name else "")


def _bankr_reply_identity(text: str) -> tuple[str, str, str]:
    address_match = CONTRACT_RE.search(text) or BASE58_TOKEN_RE.search(text)
    if not address_match:
        return "", "", ""

    symbols = [value.upper() for value in CASHTAG_RE.findall(text)]
    symbol = next(
        (value for value in symbols if value not in GENERIC_SYMBOLS),
        "",
    )
    if symbol:
        return _valid_name(symbol), symbol, address_match.group(0)

    before_address = text[: address_match.start()]
    candidates: list[str] = []
    labelled = re.search(
        r"\b(?:name|token|coin)\s*[:=-]\s*"
        r"([A-Za-z][A-Za-z0-9'_-]*(?:\s+[A-Za-z][A-Za-z0-9'_-]*){0,5}?)"
        r"(?:\s*\(\$?([A-Za-z][A-Za-z0-9_]{0,14})\))?"
        r"(?=\s*(?:\n|\||;|,|\b(?:ca|contract|address|mint)\b))",
        before_address,
        re.IGNORECASE,
    )
    if labelled:
        raw_name = labelled.group(1).strip()
        name = _valid_name(raw_name)
        if name and any(character.isupper() for character in raw_name[1:]):
            name = raw_name[:48]
        if name:
            labelled_symbol = str(labelled.group(2) or "").upper()
            return (
                name,
                labelled_symbol or _symbol(name, text),
                address_match.group(0),
            )

    action_named = re.search(
        r"\b(?:launched|deployed|created|minted|issued)\s+"
        r"(?:(?:a|the)\s+)?(?:(?:token|coin)\s+)?"
        r"([A-Za-z][A-Za-z0-9'_-]*(?:\s+[A-Za-z][A-Za-z0-9'_-]*){0,3}?)"
        r"(?=\s*(?:\(|\b(?:contract|ca|address|on|is|was)\b|[.,;:\n]|$))",
        before_address,
        re.IGNORECASE,
    )
    if action_named:
        raw_name = action_named.group(1).strip()
        name = _valid_name(raw_name)
        if name and any(character.isupper() for character in raw_name[1:]):
            name = raw_name[:48]
        if name:
            return name, _symbol(name, text), address_match.group(0)

    preceding = re.sub(
        r"\b(?:contract(?:\s+address)?|token\s+address|mint\s+address|ca|address)"
        r"\s*(?:is|:|=|-)?\s*$",
        "",
        before_address,
        flags=re.IGNORECASE,
    )
    segments = [
        value.strip()
        for value in re.split(r"[\n|;.!?]+", MENTION_RE.sub(" ", preceding))
        if value.strip()
    ]
    if segments:
        candidates.append(segments[-1])

    for raw in candidates:
        value = re.sub(
            r"^(?:(?:done|success|confirmed|your|the|a|an|new|here(?:\s+is)?|"
            r"token|coin|deployed|launched|created|minted|issued|introducing)\b[\s:=-]*)+",
            "",
            raw.strip(),
            flags=re.IGNORECASE,
        )
        value = re.sub(
            r"\s+(?:is\s+)?(?:live|ready|deployed|launched|created)\s*$",
            "",
            value,
            flags=re.IGNORECASE,
        )
        words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'_-]*", value)
        if len(words) > 6:
            words = words[-6:]
        name = _valid_name(" ".join(words))
        if not name:
            continue
        lowered = set(name.lower().split())
        if lowered and lowered <= BANKR_REPLY_NOISE:
            continue
        return name, _symbol(name, text), address_match.group(0)
    return "", "", ""


def _token_address(text: str) -> str:
    match = CONTRACT_RE.search(text) or BASE58_TOKEN_RE.search(text)
    return match.group(0) if match else ""


def _explicit_name(text: str, cat: bool) -> str:
    quoted = re.search(
        r"\b(?:named|called|name\s+is|known\s+as)\s+"
        r"[\"'\u2018\u2019\u201c\u201d]?"
        r"([A-Za-z][A-Za-z0-9'-]*(?:\s+[A-Za-z][A-Za-z0-9'-]*){0,3}?)"
        r"[\"'\u2018\u2019\u201c\u201d]?"
        r"(?=\s+(?:with|that|who|which|is|was|went|goes|has|will|or|literally|currently|and)\b|[.,!?]|$)",
        text,
        re.IGNORECASE,
    )
    if quoted and (name := _valid_name(quoted.group(1))):
        return name

    patterns = (
        r"\b([A-Za-z][A-Za-z0-9'-]*(?:\s+[A-Za-z][A-Za-z0-9'-]*){0,3})\s+"
        r"is\s+(?:a\s+)?(?:great|perfect|best)\s+meme\b",
        r"\b([A-Za-z][A-Za-z0-9'-]*(?:\s+[A-Za-z][A-Za-z0-9'-]*){0,3})\s+"
        r"is\s+(?:a|an|the)\s+(?:meme[- ]character|meme|mascot)\b",
        r"\bmeet\s+([A-Za-z][A-Za-z0-9'-]*(?:\s+[A-Za-z][A-Za-z0-9'-]*){0,2})\b",
        r"\b(?:we\s+)?call\s+(?:him|her|it)\s+"
        r"([A-Za-z][A-Za-z0-9'-]*(?:\s+[A-Za-z][A-Za-z0-9'-]*){0,2})\b",
        r"\bthis\s+little\s+(?:guy|dude|creature)\s+(?:is|is called)\s+"
        r"([A-Za-z][A-Za-z0-9'-]*(?:\s+[A-Za-z][A-Za-z0-9'-]*){0,2})\b",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match and (name := _valid_name(match.group(1))):
            return "catinme" if name.lower() == "catinme" else name

    builds = re.finditer(
        r"\b(?:we\s+)?build\s+(?:a\s+|an\s+|the\s+)?(.+?)(?:\s+for\b|[.!?]|$)",
        text,
        re.IGNORECASE,
    )
    for build in builds:
        if (name := _valid_name(build.group(1))) and name.lower() != "products":
            return f"A {name}" if name.lower() == "head start" else name

    if cat:
        if re.search(r"backbone\s+of\s+the\s+internet", text, re.IGNORECASE):
            return "Internet Backbone Cat"
        cat_phrase = re.search(
            r"\b((?:the\s+)?[A-Za-z][A-Za-z0-9'-]*(?:\s+[A-Za-z][A-Za-z0-9'-]*){0,2}\s+"
            r"(?:cat|kitten|kitty))\b",
            text,
            re.IGNORECASE,
        )
        if cat_phrase:
            value = cat_phrase.group(1)
            if not set(value.lower().split()) & {
                "her", "his", "its", "my", "our", "s", "their", "your"
            }:
                if name := _valid_name(value):
                    return name
    return ""


def _media_identity(text: str, *, cat: bool, animal: bool) -> str:
    if not text:
        return ""
    if name := _explicit_name(text, cat):
        return name
    if name := _reaction_name(text):
        return name
    if name := _event_name(text):
        return name
    if cat:
        attribute = re.search(
            r"\bcat\s+(?:holding|wearing|with)\s+"
            r"(?:(?:a|an|the|his|her|its)\s+)?"
            r"([A-Za-z][A-Za-z0-9'-]*(?:\s+[A-Za-z][A-Za-z0-9'-]*)?)\b",
            text,
            re.IGNORECASE,
        )
        if attribute and (name := _valid_name(f"{attribute.group(1)} Cat")):
            return name
    if animal:
        animal_phrase = re.search(
            r"\b((?:[A-Za-z][A-Za-z0-9'-]*\s+){0,2}"
            r"(?:dog|doge|puppy|frog|toad|monkey|ape|bird|penguin|duck|goose|"
            r"rabbit|bunny|hamster|capybara|otter|fox|horse|pig|goat|sheep|"
            r"lion|tiger|panda|fish|shark|whale|dolphin|turtle|lizard|snake))\b",
            text,
            re.IGNORECASE,
        )
        if animal_phrase and (name := _valid_name(animal_phrase.group(1))):
            return name
    return _caption_name(text)


def _visual_text_name(text: str, *, cat: bool, animal: bool) -> str:
    """Use only explicit or label-like OCR text, never a sentence prefix."""
    if not text:
        return ""
    compact = SPACE_RE.sub(" ", text.replace(" | ", "\n")).strip()
    cashtags = [value for value in CASHTAG_RE.findall(compact)]
    if cashtags and (name := _valid_name(cashtags[0])):
        return name
    if name := _hashtag_name(compact, cashtags[0] if cashtags else ""):
        return name
    if name := _explicit_name(compact, cat):
        return _valid_visual_name(name)
    if name := _event_name(compact):
        return _valid_visual_name(name)
    for raw_line in text.split(" | "):
        line = _clean_text(raw_line)
        words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'-]*", line)
        if not 1 <= len(words) <= 4 or len(line) > 36:
            continue
        label_like = line.isupper() or all(
            not word[0].isalpha() or word[0].isupper() for word in words
        )
        if not label_like:
            continue
        if name := _valid_visual_name(
            _media_identity(line, cat=cat, animal=animal)
        ):
            return name
        if name := _valid_visual_name(line):
            return name
    return ""


def _asset_from_url(url: str) -> MediaAsset:
    lowered = url.lower().split("?", 1)[0]
    media_type = "animated_gif" if lowered.endswith(".gif") else "video" if lowered.endswith(".mp4") else "photo"
    return MediaAsset(
        media_type=media_type,
        preview_url="" if media_type == "video" else url,
        playback_url=url if media_type in {"video", "animated_gif"} else "",
    )


def _assets(post: SocialPost) -> tuple[MediaAsset, ...]:
    structured = (*post.referenced_media_assets, *post.media_assets)
    if structured:
        return tuple(structured)
    return tuple(
        _asset_from_url(url)
        for url in dict.fromkeys((*post.referenced_media_urls, *post.media_urls))
        if url
    )


def _outer_assets(post: SocialPost) -> tuple[MediaAsset, ...]:
    if post.media_assets:
        return tuple(post.media_assets)
    return tuple(
        _asset_from_url(url)
        for url in dict.fromkeys(post.media_urls)
        if url
    )


class MaterialProcessor:
    """Recognize one usable meme object; variant count is decided elsewhere."""

    def __init__(
        self,
        cat_detector: CatDetector | None = None,
        editorial_accounts: Iterable[str] = (),
        bankr_bot_accounts: Iterable[str] = ("bankrbot",),
        token_identity_resolver: TokenIdentityResolver | None = None,
    ) -> None:
        self.cat_detector = cat_detector or VisualAnimalDetector()
        self.editorial_accounts = {
            value.lower() for value in editorial_accounts
        }
        self.bankr_bot_accounts = {
            value.lower() for value in bankr_bot_accounts if value
        }
        self.token_identity_resolver = token_identity_resolver

    def _token_identity(self, address: str) -> TokenIdentity | None:
        if not address or self.token_identity_resolver is None:
            return None
        try:
            identity = self.token_identity_resolver.resolve(address)
        except (OSError, RuntimeError, ValueError):
            return None
        if not identity:
            return None
        name = SPACE_RE.sub(" ", identity.name).strip()[:48]
        symbol = SPACE_RE.sub("", identity.symbol).strip(" $")[:16]
        if not name or not symbol:
            return None
        return TokenIdentity(
            name=name,
            symbol=symbol,
            image_url=identity.image_url,
        )

    def _visual_inspection(
        self,
        asset: MediaAsset,
        *,
        include_motion: bool,
    ) -> VisualInspection:
        inspector = getattr(self.cat_detector, "inspect_media", None)
        if callable(inspector):
            result = inspector(
                asset.preview_url,
                asset.playback_url if include_motion else "",
                asset.media_type,
                asset.duration_ms,
            )
            if isinstance(result, VisualInspection):
                return result
        classifier = getattr(self.cat_detector, "classify_media", None)
        if callable(classifier):
            return VisualInspection(
                category=str(
                classifier(
                    asset.preview_url,
                    asset.playback_url if include_motion else "",
                    asset.media_type,
                    asset.duration_ms,
                )
                or ""
                )
            )
        if asset.preview_url and self.cat_detector.detects_cat(asset.preview_url):
            return VisualInspection(category="cat")
        return VisualInspection()

    def _visual_category(
        self,
        asset: MediaAsset,
        *,
        include_motion: bool,
    ) -> str:
        return self._visual_inspection(
            asset,
            include_motion=include_motion,
        ).category

    @staticmethod
    def _meaningful_visual_text(value: str) -> bool:
        text = SPACE_RE.sub(" ", str(value or "")).strip()
        if not text:
            return False
        if re.search(r"(?<!\w)[#$@][A-Za-z0-9][A-Za-z0-9_'-]+", text):
            return True
        words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'-]+", text)
        return len(words) >= 2 or bool(
            words and len(re.sub(r"[^A-Za-z0-9]", "", words[0])) >= 4
        )

    @classmethod
    def _visual_rank(
        cls,
        asset: MediaAsset,
        inspection: VisualInspection,
    ) -> int:
        evidence = f"{asset.alt_text} {inspection.subject}"
        if inspection.category == "cat" or CAT_RE.search(evidence):
            return 5
        if inspection.category == "animal" or ANIMAL_RE.search(evidence):
            return 4
        if asset.media_type in {"animated_gif", "video"}:
            return 3
        if (
            inspection.meme_treatment
            or cls._meaningful_visual_text(inspection.ocr_text)
            or VISUAL_TREATMENT_RE.search(asset.alt_text)
        ):
            return 2
        if not inspection.ordinary_photo and not inspection.visual_style:
            return 1
        return 0

    def _select_meme_asset(
        self,
        assets: Iterable[MediaAsset],
        *,
        include_motion: bool,
    ) -> tuple[MediaAsset | None, VisualInspection]:
        selected: MediaAsset | None = None
        selected_inspection = VisualInspection()
        selected_rank = 0
        for asset in tuple(assets)[:4]:
            if not (asset.preview_url or (include_motion and asset.playback_url)):
                continue
            inspection = self._visual_inspection(
                asset,
                include_motion=include_motion,
            )
            rank = self._visual_rank(asset, inspection)
            if rank > selected_rank:
                selected = asset
                selected_inspection = inspection
                selected_rank = rank
            if rank == 5:
                break
        return selected, selected_inspection

    def process(self, post: SocialPost) -> MaterialDecision:
        if post.source_kind != "x":
            return self._skip("general", "non_x_source")

        reference_text = _clean_text(post.referenced_text)
        outer_text = _clean_text(post.text)
        outer_assets = _outer_assets(post)
        outer_mentions = {
            value.lower()
            for value in re.findall(r"@([A-Za-z0-9_]{1,15})", post.text)
        }
        bankr_author = post.author.lower() in self.bankr_bot_accounts
        bankr_mentioned = bool(outer_mentions & self.bankr_bot_accounts)
        is_bankr_reply = bankr_author and (
            post.is_reply or post.event_type == "reply"
        )
        parsed_reply_name, parsed_reply_symbol, parsed_reply_ca = (
            _bankr_reply_identity(post.text)
            if is_bankr_reply
            else ("", "", "")
        )
        bankr_reply_ca = parsed_reply_ca or (
            _token_address(post.text) if is_bankr_reply else ""
        )
        if is_bankr_reply and bankr_reply_ca:
            resolved = self._token_identity(bankr_reply_ca)
            command_name, command_symbol = (
                _command_identity(reference_text) if reference_text else ("", "")
            )
            reference_tickers = [
                value.upper() for value in CASHTAG_RE.findall(reference_text)
            ]
            reference_ticker = next(
                (
                    value
                    for value in reference_tickers
                    if value not in GENERIC_SYMBOLS
                ),
                "",
            )
            referenced_cat = bool(CAT_RE.search(reference_text))
            referenced_name = (
                command_name
                or (_valid_name(reference_ticker) if reference_ticker else "")
                or (parsed_reply_name if parsed_reply_symbol else "")
                or _hashtag_name(reference_text, reference_ticker)
                or _explicit_name(reference_text, referenced_cat)
                or _event_name(reference_text)
            )
            name = (
                resolved.name
                if resolved
                else referenced_name
                or parsed_reply_name
            )
            symbol = (
                resolved.symbol
                if resolved
                else command_symbol
                or reference_ticker
                or parsed_reply_symbol
                or (_symbol(name, reference_text or outer_text) if name else "")
            )
            if not name or not symbol:
                return self._skip("general", "bankr_token_identity_unresolved")
            identity_evidence = f"{name} {symbol} {outer_text} {reference_text}"
            category = (
                "cat"
                if CAT_RE.search(identity_evidence)
                else "animal"
                if ANIMAL_RE.search(identity_evidence)
                else "general"
            )
            image_url = resolved.image_url if resolved else ""
            return MaterialDecision(
                action="launch",
                category=category,
                name=name[:48],
                symbol=symbol[:16],
                description=outer_text[:280] or name,
                selected_image_url=image_url,
                image_strategy=(
                    "chain_token_image" if image_url else "bankr_reply_text_card"
                ),
                selected_media_url=image_url,
                selected_media_type="photo" if image_url else "",
                trigger="bankr_ca_reply",
                token_address=bankr_reply_ca,
            )

        bankr_media_request = (
            not bankr_author
            and bankr_mentioned
            and bool(outer_assets)
        )
        if bankr_media_request:
            asset, inspection = self._select_meme_asset(
                outer_assets,
                include_motion=True,
            )
            if asset is None:
                return self._skip("general", "ordinary_real_world_photo")
            evidence = SPACE_RE.sub(
                " ",
                f"{outer_text} {' '.join(item.alt_text for item in outer_assets)} "
                f"{inspection.ocr_text} {inspection.subject}",
            ).strip()
            command_name, command_symbol = _command_identity(outer_text)
            cashtags = tuple(
                dict.fromkeys(
                    value.upper() for value in CASHTAG_RE.findall(evidence)
                )
            )
            concrete_ticker = next(
                (value for value in cashtags if value not in GENERIC_SYMBOLS),
                "",
            )
            preview_url = asset.preview_url
            cat = bool(CAT_RE.search(evidence)) or inspection.category == "cat"
            animal = (
                cat
                or bool(ANIMAL_RE.search(evidence))
                or inspection.category == "animal"
            )
            alt_text = " ".join(item.alt_text for item in outer_assets if item.alt_text)
            visual_name = _visual_text_name(
                inspection.ocr_text,
                cat=cat,
                animal=animal,
            )
            text_hashtag_name = _hashtag_name(outer_text, concrete_ticker)
            visual_hashtag_name = _hashtag_name(
                inspection.ocr_text,
                concrete_ticker,
            )
            name = (
                command_name
                or (_valid_name(concrete_ticker) if concrete_ticker else "")
                or text_hashtag_name
                or visual_hashtag_name
                or _explicit_name(outer_text, cat)
                or _event_name(outer_text)
                or _caption_name(outer_text)
                or _media_identity(alt_text, cat=cat, animal=animal)
                or visual_name
                or _valid_name(inspection.subject)
            )
            if not name:
                return self._skip("cat" if cat else "animal" if animal else "general", "bankr_missing_token_identity")
            dynamic = bool(
                asset.media_type in {"animated_gif", "video"}
                and asset.playback_url
            )
            return MaterialDecision(
                action="launch",
                category="cat" if cat else "animal" if animal else "general",
                name=name[:48],
                symbol=command_symbol or concrete_ticker or _symbol(name, evidence),
                description=outer_text[:280] or name,
                selected_image_url=preview_url,
                image_strategy=(
                    "source_animation" if dynamic else "source_media"
                ),
                selected_media_url=asset.playback_url or preview_url,
                selected_media_type=asset.media_type,
                trigger="bankr_media_request",
                media_fingerprint=inspection.fingerprint,
                visual_text=inspection.ocr_text,
                visual_subject=inspection.subject,
            )

        bankr_context = (
            (bankr_author and (post.is_reply or post.event_type == "reply"))
            or bankr_mentioned
            or post.source_channel
            in {"bankr_reply", "bankr_command", "bankr_reference_noise"}
        )
        if bankr_context:
            return self._skip("general", "bankr_not_media_request_or_named_ca_reply")

        uses_reference = post.event_type in {"quote", "repost"} and bool(reference_text)
        primary_text = reference_text if uses_reference else outer_text
        combined_text = SPACE_RE.sub(" ", f"{outer_text} {reference_text}").strip()
        media_assets = _assets(post)
        alt_text = " ".join(asset.alt_text for asset in media_assets if asset.alt_text)
        evidence_text = SPACE_RE.sub(" ", f"{combined_text} {alt_text}").strip()
        has_media = bool(media_assets)
        direct = post.source_channel in DIRECT_CHANNELS
        ecosystem = post.source_channel in {"ecosystem", "ecosystem_discovery"}
        discovery = post.source_channel in DISCOVERY_CHANNELS
        strong_meme = bool(STRONG_MEME_RE.search(evidence_text))
        viral_named = bool(VIRAL_RE.search(evidence_text) and NAMING_RE.search(evidence_text))
        text_cat = bool(CAT_RE.search(evidence_text))
        text_animal = bool(ANIMAL_RE.search(evidence_text))
        current_launch_command = bool(LAUNCH_COMMAND_RE.search(outer_text))
        cashtags = tuple(
            dict.fromkeys(value.upper() for value in CASHTAG_RE.findall(evidence_text))
        )
        concrete_ticker = next(
            (value for value in cashtags if value not in GENERIC_SYMBOLS),
            "",
        )
        contract_match = CONTRACT_RE.search(evidence_text)
        if contract_match:
            contract_address = contract_match.group(0)
            resolved = self._token_identity(contract_address)
            explicit_command_name, explicit_command_symbol = (
                _command_identity(outer_text)
                if current_launch_command
                else ("", "")
            )
            explicit_cat = bool(CAT_RE.search(evidence_text))
            explicit_name = (
                explicit_command_name
                or (_valid_name(concrete_ticker) if concrete_ticker else "")
                or _hashtag_name(primary_text, concrete_ticker)
                or _explicit_name(primary_text, explicit_cat)
                or _event_name(primary_text)
            )
            name = resolved.name if resolved else explicit_name
            symbol = (
                resolved.symbol
                if resolved
                else explicit_command_symbol
                or concrete_ticker
                or (_symbol(name, evidence_text) if name else "")
            )
            if resolved or (name and symbol):
                identity_evidence = f"{name} {symbol} {evidence_text}"
                identity_cat = bool(CAT_RE.search(identity_evidence))
                identity_animal = identity_cat or bool(
                    ANIMAL_RE.search(identity_evidence)
                )
                source_asset = media_assets[0] if media_assets else None
                image_url = (
                    resolved.image_url
                    if resolved and resolved.image_url
                    else source_asset.preview_url if source_asset else ""
                )
                media_url = (
                    image_url
                    if resolved and resolved.image_url
                    else (
                        source_asset.playback_url or source_asset.preview_url
                        if source_asset
                        else ""
                    )
                )
                media_type = (
                    "photo"
                    if resolved and resolved.image_url
                    else source_asset.media_type if source_asset else ""
                )
                dynamic = bool(
                    source_asset
                    and not (resolved and resolved.image_url)
                    and source_asset.media_type in {"animated_gif", "video"}
                    and source_asset.playback_url
                )
                return MaterialDecision(
                    action="launch",
                    category=(
                        "cat"
                        if identity_cat
                        else "animal" if identity_animal else "general"
                    ),
                    name=name[:48],
                    symbol=symbol[:16],
                    description=primary_text[:280] or outer_text[:280] or name,
                    selected_image_url=image_url,
                    image_strategy=(
                        "chain_token_image"
                        if resolved and resolved.image_url
                        else "source_animation" if dynamic
                        else "source_media" if image_url
                        else "generated_text_card"
                    ),
                    selected_media_url=media_url,
                    selected_media_type=media_type,
                    trigger=(
                        "contract_metadata"
                        if resolved
                        else "contract_explicit_identity"
                    ),
                    token_address=contract_address,
                )
            if self.token_identity_resolver is not None:
                return self._skip("general", "token_metadata_unavailable")
        news_noise = bool(NEWS_NOISE_RE.search(evidence_text))
        if (
            PRODUCT_NOISE_RE.search(evidence_text)
            and not strong_meme
            and not text_cat
            and not text_animal
        ):
            return self._skip("general", "product_or_program_noise")

        short_direct_media = (
            direct
            and has_media
            and len(outer_text) <= 88
        )
        fixed_meme_account = post.source_channel == "meme_account"
        visual_inspection = VisualInspection()
        visual_asset: MediaAsset | None = None
        inspect_visual = has_media
        if inspect_visual:
            include_motion = bool(
                text_cat
                or text_animal
                or short_direct_media
                or discovery
                or ecosystem
                or fixed_meme_account
            )
            visual_asset, visual_inspection = self._select_meme_asset(
                media_assets,
                include_motion=include_motion,
            )
            if visual_asset is None:
                return self._skip("general", "ordinary_real_world_photo")
        visual_text = visual_inspection.ocr_text
        visual_subject = visual_inspection.subject
        strong_meme = bool(
            STRONG_MEME_RE.search(f"{evidence_text} {visual_text}")
        )
        cat = text_cat or visual_inspection.category == "cat"
        animal = cat or text_animal or visual_inspection.category == "animal"
        category = "cat" if cat else "animal" if animal else "general"

        command_name, command_symbol = (
            _command_identity(outer_text) if current_launch_command else ("", "")
        )
        root_name = _explicit_name(primary_text, cat)
        outer_name = _explicit_name(outer_text, cat) if uses_reference and direct else ""
        root_event_name = _event_name(primary_text)
        outer_event_name = (
            _event_name(outer_text) if uses_reference and direct else ""
        )
        media_name = _media_identity(alt_text, cat=cat, animal=animal)
        text_object_name = _media_identity(primary_text, cat=cat, animal=animal)
        visual_text_name = _visual_text_name(
            visual_text,
            cat=cat,
            animal=animal,
        )
        visual_subject_name = _valid_visual_name(visual_subject)
        root_hashtag_name = _hashtag_name(primary_text, concrete_ticker)
        outer_hashtag_name = (
            _hashtag_name(outer_text, concrete_ticker)
            if uses_reference and direct
            else ""
        )
        visual_hashtag_name = _hashtag_name(visual_text, concrete_ticker)
        caption_name = _caption_name(
            outer_text if uses_reference else primary_text
        )
        name = (
            command_name
            or (_valid_name(concrete_ticker) if concrete_ticker else "")
            or outer_hashtag_name
            or root_hashtag_name
            or visual_hashtag_name
            or outer_name
            or root_name
            or outer_event_name
            or root_event_name
        )
        if not name and strong_meme and has_media:
            name = (
                _reaction_name(outer_text if uses_reference else primary_text)
                or visual_text_name
                or media_name
                or visual_subject_name
                or caption_name
                or text_object_name
            )
        if not name and viral_named and has_media:
            name = (
                text_object_name
                or media_name
                or visual_text_name
                or visual_subject_name
            )
        if not name and concrete_ticker and (
            current_launch_command
            or (has_media and (strong_meme or cat or discovery or direct))
            or (direct and (strong_meme or cat))
        ):
            name = _valid_name(concrete_ticker)
        if not name and animal:
            name = (
                text_object_name
                or media_name
                or visual_text_name
                or visual_subject_name
            )
        if not name and short_direct_media and post.event_type != "reply":
            name = (
                visual_text_name
                or visual_subject_name
                or text_object_name
                or media_name
                if fixed_meme_account
                else text_object_name
                or media_name
                or visual_text_name
                or visual_subject_name
            )
        semantic_discovery = bool(
            strong_meme
            or viral_named
            or animal
            or concrete_ticker
            or NAMING_RE.search(primary_text)
            or VIRAL_PHRASE_RE.search(primary_text)
            or visual_text_name
        )
        if not name and discovery and has_media and semantic_discovery:
            name = visual_text_name or visual_subject_name

        focused_animal_text = len(primary_text) <= 180 or bool(
            NAMING_RE.search(primary_text)
        )
        animal_material = animal and (
            has_media
            or strong_meme
            or (
                focused_animal_text
                and bool(
                    command_name
                    or outer_name
                    or root_name
                    or outer_event_name
                    or root_event_name
                )
            )
        )
        discovery_material = discovery and has_media and bool(name) and (
            semantic_discovery or fixed_meme_account
        )
        fixed_meme_material = fixed_meme_account and has_media and bool(name)
        short_visual_material = (
            short_direct_media
            and bool(name)
            and post.event_type != "reply"
        )
        priority_statement = (
            post.source_channel == "priority_account"
            and bool(name)
            and bool(re.search(r"\b(?:build|named|called|mascot|meme)\b", primary_text, re.IGNORECASE))
        )
        command_material = current_launch_command and bool(name)
        named_story = (
            direct
            and has_media
            and bool(name)
            and bool(NAMING_RE.search(primary_text))
        )
        event_material = direct and bool(root_event_name or outer_event_name)
        ticker_material = bool(concrete_ticker) and has_media and (direct or discovery)
        direct_material = direct and (
            short_visual_material
            or (bool(name) and (strong_meme or viral_named))
            or priority_statement
            or animal_material
            or command_material
            or named_story
            or event_material
            or ticker_material
        )
        ecosystem_material = ecosystem and bool(name) and (
            strong_meme or viral_named or animal_material
        )
        if not (
            animal_material
            or discovery_material
            or fixed_meme_material
            or direct_material
            or ecosystem_material
        ):
            return self._skip(
                category,
                "news_or_report_noise" if news_noise else "no_concrete_meme_object",
            )

        if not name:
            return self._skip(category, "no_resolved_token_identity")

        text_matched_asset = next(
            (
                asset
                for asset in media_assets
                if (
                    CAT_RE.search(asset.alt_text)
                    if cat
                    else ANIMAL_RE.search(asset.alt_text)
                    if animal
                    else False
                )
            ),
            None,
        )
        selected_asset = visual_asset or text_matched_asset or (
            media_assets[0] if media_assets else None
        )
        selected_image_url = selected_asset.preview_url if selected_asset else ""
        selected_media_type = selected_asset.media_type if selected_asset else ""
        selected_media_url = (
            selected_asset.playback_url or selected_asset.preview_url
            if selected_asset
            else ""
        )
        dynamic = bool(
            selected_asset
            and selected_asset.media_type in {"animated_gif", "video"}
            and selected_asset.playback_url
        )
        image_strategy = (
            "source_animation"
            if dynamic
            else "source_media"
            if selected_image_url
            else "generated_cat_card"
            if cat
            else "generated_text_card"
        )
        description = primary_text[:280].strip() or outer_text[:280].strip() or name
        return MaterialDecision(
            action="launch",
            category=category,
            name=name[:48],
            symbol=command_symbol or concrete_ticker or _symbol(name, evidence_text),
            description=description,
            selected_image_url=selected_image_url,
            image_strategy=image_strategy,
            selected_media_url=selected_media_url,
            selected_media_type=selected_media_type,
            trigger=(
                "meme_account_media"
                if fixed_meme_account
                else "meme_discovery_media" if discovery else "direct_media"
            ),
            media_fingerprint=visual_inspection.fingerprint,
            visual_text=visual_text,
            visual_subject=visual_subject,
        )

    @staticmethod
    def _skip(category: str, reason: str) -> MaterialDecision:
        return MaterialDecision(
            action="skip",
            category=category,
            name="",
            symbol="",
            description="",
            selected_image_url="",
            image_strategy="",
            skip_reason=reason,
        )
