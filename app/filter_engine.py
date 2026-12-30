"""
Nursery Rhyme Filter Engine for RhymeGuard Home.

Evaluates search queries and YouTube video metadata in priority order:
  1. Parent Allowlist (explicit video IDs & channels always override blocks)
  2. Blocked Channels (exact, substring, and compact spacing-insensitive matching)
  3. Blocked Keywords & Phrases (word-boundary regex for Latin scripts, Unicode
     substring matching for non-Latin scripts like Devanagari/Hangul, plus
     channel re-upload detection)
  4. Smart Nursery Rhyme Heuristics (configurable via Relaxed / Standard / Strict)

Also dynamically incorporates any parent-enabled multilingual preset packs
(Spanish, Hindi, French, Korean).
"""

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from app.presets import MULTILINGUAL_PRESETS


@dataclass
class FilterDecision:
    """Result returned when evaluating a video or search query."""

    blocked: bool
    reason: str = ""        # Human-readable explanation shown in logs & tester
    matched_rule: str = ""  # Specific rule/pattern that triggered the decision
    category: str = ""      # channel | keyword | heuristic | allowlist | disabled


def _is_latin_only(text: str) -> bool:
    """Return True if all characters in `text` are basic ASCII."""
    return all(ord(ch) < 128 for ch in text)


def normalize_text(text: str) -> str:
    """
    Normalize text for matching while preserving non-Latin scripts (Devanagari,
    Hangul, etc.). Latin accented letters (e.g. 'é', 'ñ') are folded to ASCII,
    while non-Latin scripts remain intact so multilingual presets match accurately.
    """
    if not text:
        return ""
    out_chars: List[str] = []
    for ch in text:
        cat = unicodedata.category(ch)
        # Strip Latin combining accents while keeping Devanagari vowel signs (Mc/Mn on Indic).
        if ord(ch) < 0x0300:
            decomposed = unicodedata.normalize("NFKD", ch)
            for d in decomposed:
                if not unicodedata.combining(d):
                    out_chars.append(d.lower())
        elif cat.startswith(("L", "N", "M")):
            out_chars.append(ch.lower())
        else:
            out_chars.append(" ")
    joined = "".join(out_chars)
    # Strip leftover punctuation / underscores and collapse spaces.
    cleaned = re.sub(r"[\s_]+", " ", joined)
    return cleaned.strip()


def normalize_compact(text: str) -> str:
    """Strip all whitespace so 'CoCo Melon' matches 'cocomelon'."""
    return normalize_text(text).replace(" ", "")


# Standard-mode heuristics catch newly created or unlisted nursery rhyme channels
# by inspecting common toddler-song title structures and hashtags.
STANDARD_HEURISTICS: List[Tuple[re.Pattern, str]] = [
    (
        re.compile(
            r"\b(song|songs|rhyme|rhymes|music|cartoons?|videos?)\s+(for|with)\s+"
            r"(kids|babies|baby|toddlers?|children|preschool|kindergarten)\b",
            re.IGNORECASE,
        ),
        "Smart filter: kids/toddler song or rhyme pattern",
    ),
    (
        re.compile(
            r"\b(kids|baby|toddler|children'?s|preschool|kindergarten)\s+"
            r"(nursery|rhyme|rhymes|songs?|sing[\s-]?along|lullaby|lullabies)\b",
            re.IGNORECASE,
        ),
        "Smart filter: kids song/nursery pattern",
    ),
    (
        re.compile(
            r"\b(one|two|three|four|five|six|seven|eight|nine|ten|\d+)\s+"
            r"little\s+(monkeys?|ducks?|speckled\s+frogs?|piggies?|pigs?|bunnies?|"
            r"dinosaurs?|elephants?|pandas?|babies|kittens?|puppies?|penguins?|buses?)\b",
            re.IGNORECASE,
        ),
        "Smart filter: counting nursery rhyme pattern",
    ),
    (
        re.compile(
            r"\b(learn|learning)\s+(colors?|colours?|numbers?|abc|alphabet|shapes?|animals?)"
            r".{0,25}\b(song|songs|rhyme|rhymes|kids|babies|toddlers?)\b",
            re.IGNORECASE,
        ),
        "Smart filter: toddler learning song pattern",
    ),
    (
        re.compile(
            r"#(nurseryrhymes?|kidssongs?|babysongs?|cocomelon|pinkfong|babyshark|"
            r"toddlersongs?|preschoolsongs?|childrensongs?|rhymesforkids)\b",
            re.IGNORECASE,
        ),
        "Smart filter: nursery rhyme hashtag",
    ),
    (
        re.compile(
            r"\b(3d\s+rhymes?|animated\s+rhymes?|classic\s+rhymes?|popular\s+rhymes?|"
            r"best\s+rhymes?|rhymes\s+collection|non[\s-]?stop\s+rhymes?|rhymes\s+compilation)\b",
            re.IGNORECASE,
        ),
        "Smart filter: nursery rhymes compilation",
    ),
    (
        re.compile(
            r"\b(sing[\s-]?along)\b.{0,30}\b(kids|babies|toddlers?|nursery|preschool)\b",
            re.IGNORECASE,
        ),
        "Smart filter: kids sing-along",
    ),
]

# Extra heuristics applied only when strictness is set to "strict".
STRICT_HEURISTICS: List[Tuple[re.Pattern, str]] = [
    (
        re.compile(
            r"\b(kids\s+tv|baby\s+tv|toddler\s+tv|preschool\s+learning|baby\s+learning|"
            r"toddler\s+learning|baby\s+sensory|sensory\s+video)\b",
            re.IGNORECASE,
        ),
        "Strict filter: toddler/baby TV content",
    ),
    (
        re.compile(
            r"\b(abc|123|phonics|colors?|colours?|shapes?)\s+(for\s+)?(babies|toddlers?|kids)\b",
            re.IGNORECASE,
        ),
        "Strict filter: toddler ABC/colors video",
    ),
    (
        re.compile(
            r"\b(cartoon\s+for\s+kids|cartoons?\s+for\s+babies|kids\s+cartoon|baby\s+cartoon)\b",
            re.IGNORECASE,
        ),
        "Strict filter: baby/kids cartoon compilation",
    ),
]


def is_quiet_hours(settings: Dict[str, Any], now: Optional[datetime] = None) -> bool:
    """
    Check whether local time falls inside configured Quiet Hours.
    Handles both daytime windows (e.g. 13:00-15:00) and overnight windows
    that wrap past midnight (e.g. 20:00-07:00).
    """
    if not settings.get("quiet_hours_enabled"):
        return False
    start_str = settings.get("quiet_hours_start", "20:00")
    end_str = settings.get("quiet_hours_end", "07:00")
    try:
        sh, sm = [int(x) for x in start_str.split(":")[:2]]
        eh, em = [int(x) for x in end_str.split(":")[:2]]
    except (ValueError, AttributeError):
        return False

    dt = now or datetime.now()
    current_min = dt.hour * 60 + dt.minute
    start_min = sh * 60 + sm
    end_min = eh * 60 + em

    if start_min == end_min:
        return False
    if start_min < end_min:
        return start_min <= current_min < end_min
    return current_min >= start_min or current_min < end_min


def _compile_keyword_pattern(norm_kw: str) -> re.Pattern:
    """Use word boundaries for ASCII keywords and substring match for non-Latin scripts."""
    if _is_latin_only(norm_kw):
        return re.compile(r"\b" + re.escape(norm_kw) + r"\b")
    return re.compile(re.escape(norm_kw))


class NurseryRhymeFilter:
    """Pre-compiles active database rules & enabled multilingual packs into fast matchers."""

    def __init__(self, rules: List[Dict[str, Any]], settings: Dict[str, Any]):
        self.enabled = bool(settings.get("filter_enabled", True))
        self.strictness = settings.get("strictness", "standard")
        self.block_search_queries = bool(settings.get("block_search_queries", True))
        self.multilingual_packs = settings.get("multilingual_packs") or []

        self.allow_videos = set()
        self.allow_channels: List[Tuple[str, str, str]] = []
        self.block_channels: List[Tuple[str, str, str]] = []
        self.block_keywords: List[Tuple[str, str, re.Pattern]] = []

        seen_block_channels = set()
        seen_block_keywords = set()

        # 1. Load enabled database rules (built-in English presets + parent custom rules).
        for r in rules:
            if not r.get("enabled", True):
                continue
            rtype = r["rule_type"]
            raw_val = r["value"].strip()
            if not raw_val:
                continue

            if rtype == "allow_video":
                self.allow_videos.add(extract_video_id(raw_val) or raw_val)
            elif rtype == "allow_channel":
                self.allow_channels.append(
                    (raw_val, normalize_text(raw_val), normalize_compact(raw_val))
                )
            elif rtype == "block_channel":
                norm = normalize_text(raw_val)
                if norm and norm not in seen_block_channels:
                    seen_block_channels.add(norm)
                    self.block_channels.append((raw_val, norm, normalize_compact(raw_val)))
            elif rtype == "block_keyword":
                norm = normalize_text(raw_val)
                if norm and norm not in seen_block_keywords:
                    seen_block_keywords.add(norm)
                    self.block_keywords.append((raw_val, norm, _compile_keyword_pattern(norm)))

        # 2. Merge any enabled multilingual nursery rhyme packs (es, hi, fr, ko).
        for code in self.multilingual_packs:
            pack = MULTILINGUAL_PRESETS.get(code)
            if not pack:
                continue
            for ch in pack.get("channels", []):
                norm = normalize_text(ch)
                if norm and norm not in seen_block_channels:
                    seen_block_channels.add(norm)
                    self.block_channels.append((ch, norm, normalize_compact(ch)))
            for kw in pack.get("keywords", []):
                norm = normalize_text(kw)
                if norm and norm not in seen_block_keywords:
                    seen_block_keywords.add(norm)
                    self.block_keywords.append((kw, norm, _compile_keyword_pattern(norm)))

    def _channel_matches(
        self,
        channel_name: str,
        channel_id: str,
        channel_list: List[Tuple[str, str, str]],
    ) -> Optional[str]:
        """Match a video's channel against a list of (raw, normalized, compact) rules."""
        norm_name = normalize_text(channel_name)
        compact_name = normalize_compact(channel_name)
        cid_lower = (channel_id or "").strip().lower()

        for raw_val, norm_rule, compact_rule in channel_list:
            if cid_lower and raw_val.lower() == cid_lower:
                return raw_val
            if norm_rule and norm_name:
                if norm_rule == norm_name or norm_rule in norm_name:
                    return raw_val
            # Spacing-insensitive check (length >= 5 for ASCII, >= 2 for non-Latin scripts like 뽀로로).
            min_len = 5 if _is_latin_only(compact_rule) else 2
            if len(compact_rule) >= min_len and compact_name and compact_rule in compact_name:
                return raw_val
        return None

    def check_search_query(self, query: str) -> FilterDecision:
        """Evaluate a raw search query before hitting YouTube."""
        if not self.enabled or not self.block_search_queries:
            return FilterDecision(blocked=False, category="disabled")

        norm_q = normalize_text(query)
        compact_q = normalize_compact(query)
        if not norm_q:
            return FilterDecision(blocked=False)

        # Block searches explicitly naming a blocked nursery rhyme channel.
        for raw_val, norm_rule, compact_rule in self.block_channels:
            if norm_rule:
                pat = _compile_keyword_pattern(norm_rule)
                if pat.search(norm_q):
                    return FilterDecision(
                        blocked=True,
                        reason=f"Blocked nursery rhyme channel in search: {raw_val}",
                        matched_rule=raw_val,
                        category="channel",
                    )
            if len(compact_rule) >= 6 and compact_rule == compact_q:
                return FilterDecision(
                    blocked=True,
                    reason=f"Blocked nursery rhyme channel in search: {raw_val}",
                    matched_rule=raw_val,
                    category="channel",
                )

        # Block searches containing any blocked nursery rhyme keyword/phrase.
        for raw_val, _norm, pattern in self.block_keywords:
            if pattern.search(norm_q):
                return FilterDecision(
                    blocked=True,
                    reason=f"Blocked nursery rhyme keyword: {raw_val}",
                    matched_rule=raw_val,
                    category="keyword",
                )

        # Apply smart heuristics to search queries in standard/strict modes.
        if self.strictness in ("standard", "strict"):
            for regex, label in STANDARD_HEURISTICS:
                if regex.search(query):
                    return FilterDecision(
                        blocked=True,
                        reason=label,
                        matched_rule=label,
                        category="heuristic",
                    )

        return FilterDecision(blocked=False)

    def check_video(self, video: Dict[str, Any]) -> FilterDecision:
        """Evaluate a YouTube video's metadata dictionary and return a FilterDecision."""
        if not self.enabled:
            return FilterDecision(blocked=False, category="disabled")

        video_id = str(video.get("id") or video.get("videoId") or "").strip()
        title = str(video.get("title") or "")
        channel = str(video.get("channel") or video.get("author") or "")
        channel_id = str(video.get("channelId") or "")
        description = str(video.get("description") or "")
        tags = video.get("tags") or []
        tags_text = " ".join(str(t) for t in tags) if isinstance(tags, list) else str(tags)

        # Stage 1: Explicit parent allowlist overrides all block rules.
        if video_id and video_id in self.allow_videos:
            return FilterDecision(
                blocked=False,
                reason="Allowed by parent video allowlist",
                matched_rule=video_id,
                category="allowlist",
            )
        allowed_ch = self._channel_matches(channel, channel_id, self.allow_channels)
        if allowed_ch:
            return FilterDecision(
                blocked=False,
                reason=f"Allowed channel: {allowed_ch}",
                matched_rule=allowed_ch,
                category="allowlist",
            )

        # Stage 2: Blocked channel check (by channel ID or normalized name).
        blocked_ch = self._channel_matches(channel, channel_id, self.block_channels)
        if blocked_ch:
            return FilterDecision(
                blocked=True,
                reason=f"Blocked channel: {blocked_ch}",
                matched_rule=blocked_ch,
                category="channel",
            )

        # Stage 3: Blocked keywords across title, channel name, and YouTube tags.
        primary_text = f"{title} {channel} {tags_text}"
        norm_primary = normalize_text(primary_text)
        compact_title_ch = normalize_compact(f"{title} {channel}")

        for raw_val, _norm, pattern in self.block_keywords:
            if pattern.search(norm_primary):
                return FilterDecision(
                    blocked=True,
                    reason=f"Blocked keyword: {raw_val}",
                    matched_rule=raw_val,
                    category="keyword",
                )

        # Catch re-uploads that put a blocked channel's brand in the video title.
        norm_title = normalize_text(title)
        for raw_val, norm_rule, compact_rule in self.block_channels:
            min_rule_len = 5 if _is_latin_only(norm_rule) else 2
            if norm_rule and len(norm_rule) >= min_rule_len:
                if _compile_keyword_pattern(norm_rule).search(norm_title):
                    return FilterDecision(
                        blocked=True,
                        reason=f"Blocked channel re-upload in title: {raw_val}",
                        matched_rule=raw_val,
                        category="channel",
                    )
            if len(compact_rule) >= 7 and compact_rule in compact_title_ch:
                return FilterDecision(
                    blocked=True,
                    reason=f"Blocked channel mention: {raw_val}",
                    matched_rule=raw_val,
                    category="channel",
                )

        # Inspect the opening 500 chars of the description in standard/strict modes.
        if self.strictness in ("standard", "strict") and description:
            norm_desc = normalize_text(description[:500])
            for raw_val, _norm, pattern in self.block_keywords:
                if pattern.search(norm_desc):
                    return FilterDecision(
                        blocked=True,
                        reason=f"Blocked keyword in description: {raw_val}",
                        matched_rule=raw_val,
                        category="keyword",
                    )

        # Stage 4: Smart regex heuristics for unlisted nursery rhyme videos.
        combined_raw = f"{title} | {channel} | {tags_text} | {description[:350]}"
        if self.strictness in ("standard", "strict"):
            for regex, label in STANDARD_HEURISTICS:
                if regex.search(combined_raw):
                    return FilterDecision(
                        blocked=True,
                        reason=label,
                        matched_rule=label,
                        category="heuristic",
                    )

        if self.strictness == "strict":
            for regex, label in STRICT_HEURISTICS:
                if regex.search(combined_raw):
                    return FilterDecision(
                        blocked=True,
                        reason=label,
                        matched_rule=label,
                        category="heuristic",
                    )

        return FilterDecision(blocked=False)


def extract_video_id(url_or_id: str) -> Optional[str]:
    """
    Extract an 11-character YouTube video ID from a raw ID or any common
    YouTube URL format (`watch?v=`, `youtu.be/`, `/embed/`, `/shorts/`).
    """
    val = (url_or_id or "").strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", val):
        return val
    patterns = [
        r"(?:v=|/v/|/embed/|/shorts/|youtu\.be/)([A-Za-z0-9_-]{11})",
    ]
    for pat in patterns:
        m = re.search(pat, val)
        if m:
            return m.group(1)
    return None
