"""
Nursery Rhyme Filter Engine for RhymeGuard Home.
Evaluates search queries and YouTube video metadata against:
1. Parent Allowlist (video IDs & channels)
2. Blocked Channels (normalized matching)
3. Blocked Keywords & Phrases (word-boundary aware)
4. Smart Nursery Rhyme Heuristics (strictness-configurable)
"""

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple


@dataclass
class FilterDecision:
    blocked: bool
    reason: str = ""
    matched_rule: str = ""
    category: str = ""  # channel | keyword | heuristic | allowlist | disabled


def normalize_text(text: str) -> str:
    """Lowercase, strip accents, collapse non-alphanumeric separators to spaces."""
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", text)
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    lowered = ascii_only.lower()
    # Replace punctuation/separators with spaces while preserving apostrophes inside words optionally
    cleaned = re.sub(r"[^a-z0-9]+", " ", lowered)
    return re.sub(r"\s+", " ", cleaned).strip()


def normalize_compact(text: str) -> str:
    """Lowercase alphanumeric-only form for catching 'CoCo Melon' vs 'Cocomelon'."""
    return normalize_text(text).replace(" ", "")


# Regex heuristics targeting nursery rhyme title/tag patterns that might use new channel names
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

# Extra strict heuristics (only enabled in 'strict' mode)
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
    """Check whether current local time falls inside configured quiet hours."""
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
    # Overnight window (e.g. 20:00 -> 07:00)
    return current_min >= start_min or current_min < end_min


class NurseryRhymeFilter:
    def __init__(self, rules: List[Dict[str, Any]], settings: Dict[str, Any]):
        self.enabled = bool(settings.get("filter_enabled", True))
        self.strictness = settings.get("strictness", "standard")
        self.block_search_queries = bool(settings.get("block_search_queries", True))

        self.allow_videos = set()
        self.allow_channels: List[Tuple[str, str, str]] = []
        self.block_channels: List[Tuple[str, str, str]] = []
        self.block_keywords: List[Tuple[str, str, re.Pattern]] = []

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
                self.block_channels.append(
                    (raw_val, normalize_text(raw_val), normalize_compact(raw_val))
                )
            elif rtype == "block_keyword":
                norm = normalize_text(raw_val)
                if norm:
                    pattern = re.compile(r"\b" + re.escape(norm) + r"\b")
                    self.block_keywords.append((raw_val, norm, pattern))

    def _channel_matches(
        self,
        channel_name: str,
        channel_id: str,
        channel_list: List[Tuple[str, str, str]],
    ) -> Optional[str]:
        norm_name = normalize_text(channel_name)
        compact_name = normalize_compact(channel_name)
        cid_lower = (channel_id or "").strip().lower()

        for raw_val, norm_rule, compact_rule in channel_list:
            if cid_lower and raw_val.lower() == cid_lower:
                return raw_val
            if norm_rule and norm_name:
                if norm_rule == norm_name or norm_rule in norm_name:
                    return raw_val
            if len(compact_rule) >= 5 and compact_name and compact_rule in compact_name:
                return raw_val
        return None

    def check_search_query(self, query: str) -> FilterDecision:
        if not self.enabled or not self.block_search_queries:
            return FilterDecision(blocked=False, category="disabled")

        norm_q = normalize_text(query)
        compact_q = normalize_compact(query)
        if not norm_q:
            return FilterDecision(blocked=False)

        # Check blocked channel names in search query
        for raw_val, norm_rule, compact_rule in self.block_channels:
            if norm_rule and re.search(r"\b" + re.escape(norm_rule) + r"\b", norm_q):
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

        # Check blocked keywords in search query
        for raw_val, _norm, pattern in self.block_keywords:
            if pattern.search(norm_q):
                return FilterDecision(
                    blocked=True,
                    reason=f"Blocked nursery rhyme keyword: {raw_val}",
                    matched_rule=raw_val,
                    category="keyword",
                )

        # Check heuristics on query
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
        if not self.enabled:
            return FilterDecision(blocked=False, category="disabled")

        video_id = str(video.get("id") or video.get("videoId") or "").strip()
        title = str(video.get("title") or "")
        channel = str(video.get("channel") or video.get("author") or "")
        channel_id = str(video.get("channelId") or "")
        description = str(video.get("description") or "")
        tags = video.get("tags") or []
        if isinstance(tags, list):
            tags_text = " ".join(str(t) for t in tags)
        else:
            tags_text = str(tags)

        # 1. Explicit allowlist always wins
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

        # 2. Blocked channel check
        blocked_ch = self._channel_matches(channel, channel_id, self.block_channels)
        if blocked_ch:
            return FilterDecision(
                blocked=True,
                reason=f"Blocked channel: {blocked_ch}",
                matched_rule=blocked_ch,
                category="channel",
            )

        # 3. Blocked keyword check on title, channel, tags, and (in standard/strict) description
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

        # Also check if a blocked channel name appears prominently in the title (re-uploads!)
        for raw_val, norm_rule, compact_rule in self.block_channels:
            if norm_rule and len(norm_rule) >= 5:
                if re.search(r"\b" + re.escape(norm_rule) + r"\b", normalize_text(title)):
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

        # Check description keywords in standard/strict modes (first 500 chars to avoid noise)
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

        # 4. Smart heuristics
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
    """Extract an 11-character YouTube video ID from a URL or raw ID."""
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
