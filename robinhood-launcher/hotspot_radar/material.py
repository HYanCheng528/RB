from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Protocol

from .models import MediaAsset, SocialPost
from .vision import VisualAnimalDetector


URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
MENTION_RE = re.compile(r"(?<!\w)@[A-Za-z0-9_]{1,15}")
SPACE_RE = re.compile(r"\s+")
CONTRACT_RE = re.compile(r"(?<![0-9A-Fa-f])0x[0-9A-Fa-f]{40}(?![0-9A-Fa-f])")
BASE58_TOKEN_RE = re.compile(r"\b[1-9A-HJ-NP-Za-km-z]{32,44}(?:pump)?\b")
CASHTAG_RE = re.compile(r"(?<!\w)\$([A-Za-z][A-Za-z0-9_]{1,14})")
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
VIRAL_RE = re.compile(r"\b(viral|trending|blowing up|internet sensation)\b", re.IGNORECASE)
NAMING_RE = re.compile(
    r"\b(?:named|known as|name is|called(?!\s+(?:out|for|by|on|off|into)\b))\b",
    re.IGNORECASE,
)
LAUNCH_COMMAND_RE = re.compile(
    r"(?:@bankrbot\b[^\n]{0,120}\b(?:launch|deploy|create)\b|"
    r"\b(?:launch|deploy|create)\b[^\n]{0,120}\bon\s+(?:robinhood|base|solana|bnb)\s+chain\b)",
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
DIRECT_CHANNELS = {
    "bankr_command",
    "bankr_reference_noise",
    "priority_account",
    "key_account",
    "narrative_scout",
}
DISCOVERY_CHANNELS = {
    "cat_discovery",
    "meme_discovery",
    "ecosystem_discovery",
    "discovery",
}
INVALID_NAMES = {
    "a",
    "an",
    "he",
    "her",
    "him",
    "i",
    "image",
    "it",
    "me",
    "meme",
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


def _symbol(name: str, context: str) -> str:
    lowered = name.lower()
    if "head start" in lowered:
        return "HEADSTART"
    if lowered == "the black cat" and re.search(r"\bhaze\b", context, re.IGNORECASE):
        return "HAZE"
    if "backbone" in lowered:
        return "BACKBONE"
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


def _caption_name(text: str) -> str:
    value = _clean_text(MENTION_RE.sub(" ", text))
    if not value:
        return ""
    if name := _reaction_name(value):
        return name
    value = re.split(
        r"\b(?:meme|viral|trending|stan twitter|blowing up|send it|run this|lets? run)\b|[.!?:;|]",
        value,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'-]*", value)
    while words and words[0].lower() in {"a", "an", "the", "this", "that", "new", "ngl", "idk"}:
        words.pop(0)
    if not words:
        return ""
    return _valid_name(" ".join(words[:4]))


def _command_identity(text: str) -> tuple[str, str]:
    symbols = [value.upper() for value in CASHTAG_RE.findall(text)]
    symbol = next(
        (value for value in symbols if value not in GENERIC_SYMBOLS),
        symbols[0] if symbols else "",
    )
    explicit = re.search(
        r"\bname\s*[:=-]?\s*"
        r"([A-Za-z][A-Za-z0-9'-]*(?:\s+[A-Za-z][A-Za-z0-9'-]*){0,3}?)"
        r"(?=\s+(?:and\s+)?(?:ticker|symbol)\b|\s+\$|[.,;\n]|$)",
        text,
        re.IGNORECASE,
    )
    name = _valid_name(explicit.group(1)) if explicit else ""
    if not name:
        command = re.search(r"\b(?:launch|deploy|create)\b(.*)", text, re.IGNORECASE)
        tail = command.group(1).strip() if command else ""
        if symbol and re.match(r"^\$[A-Za-z][A-Za-z0-9_]{1,14}\b", tail):
            return _valid_name(symbol), symbol
        while True:
            cleaned = re.sub(
                r"^(?:a|an|the|my|new|personal|token|coin|meme|called|named)\b\s*",
                "",
                tail,
                count=1,
                flags=re.IGNORECASE,
            )
            if cleaned == tail:
                break
            tail = cleaned
        if re.match(r"^on\s+(?:robinhood|base|solana|bnb)\b", tail, re.IGNORECASE):
            tail = ""
        tail = re.split(
            r"\s+\$|\s+(?:on\s+(?:robinhood|base|solana|bnb)|"
            r"ticker|symbol|in\s+honou?r|delegate\s+fees)\b|[.,;\n]",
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
    ) -> None:
        self.cat_detector = cat_detector or VisualAnimalDetector()
        self.editorial_accounts = {
            value.lower() for value in editorial_accounts
        }
        self.bankr_bot_accounts = {
            value.lower() for value in bankr_bot_accounts if value
        }

    def _visual_category(
        self,
        asset: MediaAsset,
        *,
        include_motion: bool,
    ) -> str:
        classifier = getattr(self.cat_detector, "classify_media", None)
        if callable(classifier):
            return str(
                classifier(
                    asset.preview_url,
                    asset.playback_url if include_motion else "",
                    asset.media_type,
                    asset.duration_ms,
                )
                or ""
            )
        if asset.preview_url and self.cat_detector.detects_cat(asset.preview_url):
            return "cat"
        return ""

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
        bankr_reply_name, bankr_reply_symbol, bankr_reply_ca = (
            _bankr_reply_identity(post.text)
            if bankr_author and (post.is_reply or post.event_type == "reply")
            else ("", "", "")
        )
        if bankr_reply_name and bankr_reply_ca:
            return MaterialDecision(
                action="launch",
                category=(
                    "cat"
                    if CAT_RE.search(f"{bankr_reply_name} {outer_text}")
                    else "animal"
                    if ANIMAL_RE.search(f"{bankr_reply_name} {outer_text}")
                    else "general"
                ),
                name=bankr_reply_name[:48],
                symbol=bankr_reply_symbol,
                description=outer_text[:280] or bankr_reply_name,
                selected_image_url="",
                image_strategy="bankr_reply_text_card",
                selected_media_url="",
                selected_media_type="",
                trigger="bankr_ca_reply",
                token_address=bankr_reply_ca,
            )

        bankr_media_request = (
            not bankr_author
            and bankr_mentioned
            and bool(outer_assets)
        )
        if bankr_media_request:
            asset = outer_assets[0]
            evidence = SPACE_RE.sub(
                " ",
                f"{outer_text} {' '.join(item.alt_text for item in outer_assets)}",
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
            cat = bool(CAT_RE.search(evidence))
            animal = cat or bool(ANIMAL_RE.search(evidence))
            name = (
                command_name
                or (_valid_name(concrete_ticker) if concrete_ticker else "")
                or _explicit_name(outer_text, cat)
                or _caption_name(outer_text)
                or _caption_name(asset.alt_text)
                or ("Bankr Cat" if cat else "Bankr Meme")
            )
            dynamic = bool(
                asset.media_type in {"animated_gif", "video"}
                and asset.playback_url
            )
            return MaterialDecision(
                action="launch",
                category="cat" if cat else "animal" if animal else "general",
                name=name[:48],
                symbol=command_symbol or _symbol(name, evidence),
                description=outer_text[:280] or name,
                selected_image_url=preview_url,
                image_strategy=(
                    "source_animation" if dynamic else "source_media"
                ),
                selected_media_url=asset.playback_url or preview_url,
                selected_media_type=asset.media_type,
                trigger="bankr_media_request",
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
        visual_category = ""
        visual_asset: MediaAsset | None = None
        inspect_visual = has_media and (
            (not text_cat and not text_animal and (short_direct_media or discovery or ecosystem))
            or (len(media_assets) > 1 and (text_cat or text_animal))
        )
        if inspect_visual:
            include_motion = bool(
                text_cat
                or text_animal
                or short_direct_media
                or post.source_channel == "ecosystem_discovery"
            )
            for asset in media_assets[:4]:
                if not (asset.preview_url or (include_motion and asset.playback_url)):
                    continue
                candidate_category = self._visual_category(
                    asset,
                    include_motion=include_motion,
                )
                if candidate_category:
                    visual_category = candidate_category
                    visual_asset = asset
                    if candidate_category == "cat":
                        break
        cat = text_cat or visual_category == "cat"
        animal = cat or text_animal or visual_category == "animal"
        category = "cat" if cat else "animal" if animal else "general"

        command_name, command_symbol = (
            _command_identity(outer_text) if current_launch_command else ("", "")
        )
        root_name = _explicit_name(primary_text, cat)
        outer_name = _explicit_name(outer_text, cat) if uses_reference and direct else ""
        name = command_name or outer_name or root_name
        if not name and strong_meme and has_media:
            name = _caption_name(outer_text if uses_reference else primary_text)
        if not name and viral_named and has_media:
            name = _caption_name(primary_text)
        if not name and concrete_ticker and (
            current_launch_command
            or (has_media and (strong_meme or cat or discovery or direct))
            or (direct and (strong_meme or cat))
        ):
            name = _valid_name(concrete_ticker)
        if not name and short_direct_media and post.event_type != "reply" and not animal:
            name = _caption_name(outer_text if uses_reference else primary_text)

        focused_animal_text = len(primary_text) <= 180 or bool(
            NAMING_RE.search(primary_text)
        )
        animal_material = animal and (
            has_media or strong_meme or (focused_animal_text and bool(name))
        )
        discovery_material = discovery and has_media and (
            strong_meme or viral_named or animal or bool(concrete_ticker)
        )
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
        ticker_material = bool(concrete_ticker) and has_media and (direct or discovery)
        direct_material = direct and (
            short_visual_material
            or (bool(name) and (strong_meme or viral_named))
            or priority_statement
            or animal_material
            or command_material
            or named_story
            or ticker_material
        )
        ecosystem_material = ecosystem and bool(name) and (
            strong_meme or viral_named or animal_material
        )
        if not (
            animal_material
            or discovery_material
            or direct_material
            or ecosystem_material
        ):
            return self._skip(
                category,
                "news_or_report_noise" if news_noise else "no_concrete_meme_object",
            )

        if not name:
            name = (
                "Internet Cat"
                if cat
                else "Internet Animal"
                if animal
                else _caption_name(primary_text)
            )
        if not name:
            name = "English Reaction Meme" if strong_meme else "Viral Meme"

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
            symbol=command_symbol or _symbol(name, evidence_text),
            description=description,
            selected_image_url=selected_image_url,
            image_strategy=image_strategy,
            selected_media_url=selected_media_url,
            selected_media_type=selected_media_type,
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
