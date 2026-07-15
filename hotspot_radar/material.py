from __future__ import annotations

import re
from dataclasses import dataclass

from .models import SocialPost


URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
MENTION_RE = re.compile(r"(?<!\w)@[A-Za-z0-9_]{1,15}")
SPACE_RE = re.compile(r"\s+")
CONTRACT_RE = re.compile(r"(?<![0-9A-Fa-f])0x[0-9A-Fa-f]{40}(?![0-9A-Fa-f])")
CASHTAG_RE = re.compile(r"(?<!\w)\$([A-Za-z][A-Za-z0-9_]{1,14})")
ANIMAL_RE = re.compile(
    r"\b(cat|kitten|kitty|dog|puppy|frog|bird|duck|bear|bull|monkey|ape|"
    r"hamster|penguin|rabbit|bunny|fish|shark|whale|goat|chicken|fox)\b",
    re.IGNORECASE,
)
CJK_ANIMAL_RE = re.compile(
    r"猫|狗|犬|青蛙|鸟|鸭|熊|牛|猴|猿|企鹅|兔|鱼|鲨|鲸|羊|鸡|狐狸"
)
MEME_CUE_RE = re.compile(
    r"\b(meme|memeable|mascot|lore|character|viral|launch|deploy|coin|token)\b|"
    r"梗|表情包|迷因|吉祥物|角色|发币|发行",
    re.IGNORECASE,
)
GENERIC_SYMBOLS = {"TOKEN", "COIN", "MEME", "CRYPTO"}
DIRECT_CHANNELS = {"priority", "monitored", "discovery_account"}
NAME_STOPWORDS = {
    "about",
    "after",
    "and",
    "are",
    "called",
    "create",
    "deploy",
    "from",
    "have",
    "launch",
    "meme",
    "named",
    "that",
    "the",
    "this",
    "token",
    "with",
    "your",
}


@dataclass(frozen=True)
class MaterialDecision:
    action: str
    category: str
    name: str
    symbol: str
    description: str
    selected_image_url: str
    image_strategy: str
    skip_reason: str = ""


def _clean_text(value: str) -> str:
    return SPACE_RE.sub(" ", URL_RE.sub("", value)).strip(" -\n\t")


def _title_case(value: str) -> str:
    words = value.strip(" .,:;!?$#-_").split()
    return " ".join(word if word.isupper() else word.capitalize() for word in words)


def _symbol(name: str) -> str:
    value = re.sub(r"[^A-Za-z0-9]", "", name).upper()
    if 2 <= len(value) <= 10:
        return value
    words = re.findall(r"[A-Za-z0-9]+", name)
    initials = "".join(word[0] for word in words).upper()
    if 2 <= len(initials) <= 10:
        return initials
    if value:
        return value[:10]
    unicode_value = "".join(character for character in name if character.isalnum())
    return unicode_value[:8] or "MEME"


def _explicit_name(text: str, animal: bool) -> str:
    for value in CASHTAG_RE.findall(text):
        if value.upper() not in GENERIC_SYMBOLS:
            return value.upper()

    hashtag = re.search(r"#([A-Za-z][A-Za-z0-9_]{2,24}|[\u3400-\u9fff]{2,12})", text)
    if hashtag:
        return _title_case(hashtag.group(1).replace("_", " "))

    patterns = (
        r"\b(?:named|called|name\s+is|known\s+as)\s+([A-Za-z][A-Za-z0-9'-]*(?:\s+[A-Za-z][A-Za-z0-9'-]*){0,3})",
        r"\b([A-Za-z][A-Za-z0-9_-]{2,24})\s+is\s+(?:a\s+)?(?:meme|mascot|character)\b",
        r"[\"“《]([A-Za-z0-9][A-Za-z0-9 '\u3400-\u9fff-]{1,30})[\"”》]",
        r"(?:叫|名叫|名字是|称为|就叫)\s*[“\"《]?([\u3400-\u9fffA-Za-z0-9]{2,16})",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return _title_case(match.group(1))

    if animal:
        match = re.search(
            r"\b([A-Za-z][A-Za-z0-9_-]{2,20})\s+"
            r"(?:cat|kitten|dog|puppy|frog|bird|duck|bear|bull|ape|monkey|penguin|rabbit|fox)\b",
            text,
            re.IGNORECASE,
        )
        if match and match.group(1).lower() not in {"the", "this", "that", "new"}:
            return _title_case(match.group(0))
    return ""


def _fallback_name(text: str, category: str) -> str:
    cleaned = MENTION_RE.sub(" ", CASHTAG_RE.sub(r" \1 ", _clean_text(text)))
    words = [
        value
        for value in re.findall(r"[A-Za-z][A-Za-z0-9'-]*|[\u3400-\u9fff]{2,8}", cleaned)
        if value.lower() not in NAME_STOPWORDS
    ]
    if words:
        return _title_case(" ".join(words[:4]))[:48]
    return "Animal Meme" if category == "animal" else "Untitled Meme"


class MaterialProcessor:
    """Turn a configured X source event into a launch draft."""

    def process(self, post: SocialPost) -> MaterialDecision:
        reference_text = _clean_text(post.referenced_text)
        outer_text = _clean_text(post.text)
        primary_text = reference_text or outer_text
        context = _clean_text(f"{outer_text} {reference_text}")
        category = (
            "animal"
            if ANIMAL_RE.search(context) or CJK_ANIMAL_RE.search(context)
            else "general"
        )

        if post.source_kind != "x":
            return self._skip(category, "non_x_source")
        if not context and not post.media_urls and not post.referenced_media_urls:
            return self._skip(category, "empty_post")
        if CONTRACT_RE.search(context):
            return self._skip(category, "existing_contract_promoted")

        name = _explicit_name(context, category == "animal")
        has_media = bool(post.referenced_media_urls or post.media_urls)
        has_cue = bool(MEME_CUE_RE.search(context))
        direct = post.source_channel in DIRECT_CHANNELS
        launchable = (
            bool(name) or has_media or has_cue
            if direct
            else has_media and (bool(name) or has_cue or category == "animal")
        )
        if not launchable:
            return self._skip(category, "no_launchable_subject")

        image_candidates = tuple(
            dict.fromkeys((*post.referenced_media_urls, *post.media_urls))
        )
        selected_image = image_candidates[0] if image_candidates else ""
        name = name or _fallback_name(primary_text or context, category)
        return MaterialDecision(
            action="launch",
            category=category,
            name=name[:48],
            symbol=_symbol(name),
            description=(primary_text[:280].strip() or name),
            selected_image_url=selected_image,
            image_strategy="source_media" if selected_image else "generated_text_card",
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
