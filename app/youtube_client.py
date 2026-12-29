"""
Zero-API-key YouTube metadata & search client.

Uses YouTube's public Innertube JSON endpoints (`/youtubei/v1/search`,
`/youtubei/v1/player`, and `/youtubei/v1/next`) so the app works immediately
without requiring a Google Cloud API key. If a parent optionally provides a
YouTube Data API v3 key in Settings, the client tries Data API v3 first and
gracefully falls back to Innertube on errors or quota exhaustion.

Responses are cached briefly in memory (filtering always runs live after cache
lookup so rule changes take effect immediately).
"""

import json
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple


# Browser-like User-Agent used when calling public YouTube web endpoints.
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

# Minimal client context required by YouTube Innertube WEB endpoints.
INNERTUBE_CONTEXT = {
    "client": {
        "hl": "en",
        "gl": "US",
        "clientName": "WEB",
        "clientVersion": "2.20250201.00.00",
    }
}


def _text_from_runs(obj: Any) -> str:
    """Flatten YouTube's polymorphic text objects (`simpleText`, `content`, or `runs`)."""
    if not obj:
        return ""
    if isinstance(obj, str):
        return obj
    if isinstance(obj, dict):
        if "simpleText" in obj:
            return str(obj["simpleText"])
        if "content" in obj:
            return str(obj["content"])
        if "runs" in obj and isinstance(obj["runs"], list):
            return "".join(str(r.get("text", "")) for r in obj["runs"] if isinstance(r, dict))
    return ""


def _format_duration_seconds(seconds_raw: Any) -> str:
    """Convert raw duration seconds (e.g. '215') into '3:35' or '1:02:10'."""
    try:
        total = int(seconds_raw)
    except (TypeError, ValueError):
        return ""
    if total <= 0:
        return ""
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _format_view_count(raw: Any) -> str:
    """Format numeric view counts into compact human strings (e.g. '1.2M views')."""
    try:
        num = int(str(raw).replace(",", ""))
    except (TypeError, ValueError):
        return str(raw or "")
    if num >= 1_000_000_000:
        return f"{num / 1_000_000_000:.1f}B views"
    if num >= 1_000_000:
        return f"{num / 1_000_000:.1f}M views"
    if num >= 1_000:
        return f"{num / 1_000:.1f}K views"
    return f"{num} views"


def _pick_thumbnail(video_id: str, thumb_obj: Any = None) -> str:
    """Pick the highest-resolution thumbnail URL from YouTube metadata, with a safe fallback."""
    if isinstance(thumb_obj, dict):
        thumbs = thumb_obj.get("thumbnails")
        if isinstance(thumbs, list) and thumbs:
            for t in reversed(thumbs):
                url = t.get("url", "")
                if url.startswith("//"):
                    url = "https:" + url
                if url.startswith("http"):
                    return url
    return f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"


def _extract_video_renderer(vr: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Parse classic `videoRenderer` / `compactVideoRenderer` / `gridVideoRenderer` nodes."""
    vid = vr.get("videoId")
    if not vid or not isinstance(vid, str) or len(vid) != 11:
        return None
    title = _text_from_runs(vr.get("title"))
    if not title:
        return None

    # Channel name can live under ownerText, longBylineText, or shortBylineText.
    channel = (
        _text_from_runs(vr.get("ownerText"))
        or _text_from_runs(vr.get("longBylineText"))
        or _text_from_runs(vr.get("shortBylineText"))
    )
    channel_id = ""
    for key in ("ownerText", "longBylineText", "shortBylineText"):
        runs = (vr.get(key) or {}).get("runs") or []
        for r in runs:
            browse = (
                (r.get("navigationEndpoint") or {})
                .get("browseEndpoint", {})
                .get("browseId")
            )
            if browse:
                channel_id = str(browse)
                break
        if channel_id:
            break

    # Gather any search snippet text so the filter can inspect descriptions too.
    desc_snippets = []
    if vr.get("detailedMetadataSnippets"):
        for snip in vr["detailedMetadataSnippets"]:
            txt = _text_from_runs(snip.get("snippetText"))
            if txt:
                desc_snippets.append(txt)
    if vr.get("descriptionSnippet"):
        txt = _text_from_runs(vr.get("descriptionSnippet"))
        if txt:
            desc_snippets.append(txt)

    return {
        "id": vid,
        "title": title.strip(),
        "channel": channel.strip() or "YouTube Channel",
        "channelId": channel_id,
        "thumbnail": _pick_thumbnail(vid, vr.get("thumbnail")),
        "duration": _text_from_runs(vr.get("lengthText")),
        "views": _text_from_runs(vr.get("shortViewCountText"))
        or _text_from_runs(vr.get("viewCountText")),
        "published": _text_from_runs(vr.get("publishedTimeText")),
        "description": " ".join(desc_snippets).strip(),
        "tags": [],
    }


def _extract_lockup_model(lm: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Parse YouTube's newer `lockupViewModel` nodes used in `/next` related feeds."""
    vid = lm.get("contentId")
    if not vid or not isinstance(vid, str) or len(vid) != 11:
        return None
    # Skip playlists/mixes; only keep individual video items.
    if lm.get("contentType") and "VIDEO" not in str(lm.get("contentType")):
        return None

    meta = (lm.get("metadata") or {}).get("lockupMetadataViewModel") or {}
    title = _text_from_runs(meta.get("title"))
    if not title:
        return None

    channel = ""
    views = ""
    published = ""
    rows = (
        ((meta.get("metadata") or {}).get("contentMetadataViewModel") or {}).get(
            "metadataRows"
        )
        or []
    )
    if rows and isinstance(rows, list):
        first_parts = rows[0].get("metadataParts") or []
        if first_parts:
            channel = _text_from_runs(first_parts[0].get("text"))
        if len(rows) > 1:
            second_parts = rows[1].get("metadataParts") or []
            if len(second_parts) >= 1:
                views = _text_from_runs(second_parts[0].get("text"))
            if len(second_parts) >= 2:
                published = _text_from_runs(second_parts[1].get("text"))

    return {
        "id": vid,
        "title": title.strip(),
        "channel": channel.strip() or "YouTube Channel",
        "channelId": "",
        "thumbnail": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
        "duration": "",
        "views": views,
        "published": published,
        "description": "",
        "tags": [],
    }


def _walk_collect_videos(node: Any, out: List[Dict[str, Any]], seen: set, limit: int = 40) -> None:
    """
    Recursively traverse an Innertube JSON tree to collect unique video items.
    Walking recursively is more resilient to YouTube UI wrapper changes than
    hardcoding deep nested JSON paths.
    """
    if len(out) >= limit:
        return
    if isinstance(node, dict):
        for key in ("videoRenderer", "compactVideoRenderer", "gridVideoRenderer"):
            if key in node and isinstance(node[key], dict):
                item = _extract_video_renderer(node[key])
                if item and item["id"] not in seen:
                    seen.add(item["id"])
                    out.append(item)
                    if len(out) >= limit:
                        return
        if "lockupViewModel" in node and isinstance(node["lockupViewModel"], dict):
            item = _extract_lockup_model(node["lockupViewModel"])
            if item and item["id"] not in seen:
                seen.add(item["id"])
                out.append(item)
                if len(out) >= limit:
                    return
        for val in node.values():
            if isinstance(val, (dict, list)):
                _walk_collect_videos(val, out, seen, limit)
                if len(out) >= limit:
                    return
    elif isinstance(node, list):
        for item in node:
            if isinstance(item, (dict, list)):
                _walk_collect_videos(item, out, seen, limit)
                if len(out) >= limit:
                    return


class YouTubeClientError(Exception):
    """Raised when YouTube cannot be reached or returns malformed JSON."""


class YouTubeClient:
    """HTTP client for YouTube search, video details, and related recommendations."""

    def __init__(self, timeout: int = 12):
        self.timeout = timeout
        self._cache: Dict[str, Tuple[float, Any]] = {}
        self._cache_lock = threading.Lock()
        self._ssl_ctx = ssl.create_default_context()

    def _cache_get(self, key: str) -> Optional[Any]:
        """Return a cached response if present and not expired."""
        now = time.time()
        with self._cache_lock:
            entry = self._cache.get(key)
            if not entry:
                return None
            expires, val = entry
            if expires < now:
                del self._cache[key]
                return None
            return val

    def _cache_set(self, key: str, value: Any, ttl: int) -> None:
        """Store a response in the bounded in-memory TTL cache."""
        with self._cache_lock:
            if len(self._cache) > 250:
                now = time.time()
                expired = [k for k, (exp, _) in self._cache.items() if exp < now]
                for k in expired:
                    del self._cache[k]
                if len(self._cache) > 250:
                    self._cache.clear()
            self._cache[key] = (time.time() + ttl, value)

    def _http_post_json(self, url: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """POST a JSON payload to a YouTube Innertube endpoint and decode the response."""
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "Content-Type": "application/json",
                "User-Agent": USER_AGENT,
                "Accept-Language": "en-US,en;q=0.9",
                "Origin": "https://www.youtube.com",
                "Referer": "https://www.youtube.com/",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self._ssl_ctx) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise YouTubeClientError(f"Unable to reach YouTube: {exc}") from exc

    def _http_get_json(self, url: str) -> Dict[str, Any]:
        """GET a JSON response from YouTube Data API v3 or oEmbed."""
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept-Language": "en-US,en;q=0.9",
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self._ssl_ctx) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise YouTubeClientError(f"Unable to reach YouTube API: {exc}") from exc

    def search(
        self, query: str, limit: int = 30, api_key: str = ""
    ) -> List[Dict[str, Any]]:
        """Search YouTube for videos matching `query` (cached for 3 minutes)."""
        clean_q = query.strip()
        if not clean_q:
            return []

        cache_key = f"search:{clean_q.lower()}:{limit}:{bool(api_key)}"
        cached = self._cache_get(cache_key)
        if cached is not None:
            return cached

        videos: List[Dict[str, Any]] = []
        # Optional YouTube Data API v3 path when the parent configured an API key.
        if api_key:
            try:
                videos = self._search_api_v3(clean_q, limit, api_key)
            except YouTubeClientError:
                videos = []

        # Default zero-API-key path via YouTube Innertube /search.
        if not videos:
            payload = {
                "context": INNERTUBE_CONTEXT,
                "query": clean_q,
                # `EgIQAQ==` restricts YouTube search results to individual videos.
                "params": "EgIQAQ%3D%3D",
            }
            data = self._http_post_json(
                "https://www.youtube.com/youtubei/v1/search?prettyPrint=false",
                payload,
            )
            seen = set()
            _walk_collect_videos(data, videos, seen, limit=limit)

        self._cache_set(cache_key, videos, ttl=180)
        return videos

    def _search_api_v3(
        self, query: str, limit: int, api_key: str
    ) -> List[Dict[str, Any]]:
        """Fetch video search results using the official YouTube Data API v3."""
        params = urllib.parse.urlencode(
            {
                "part": "snippet",
                "type": "video",
                "maxResults": min(max(limit, 5), 50),
                "q": query,
                "safeSearch": "strict",
                "key": api_key,
            }
        )
        data = self._http_get_json(
            f"https://www.googleapis.com/youtube/v3/search?{params}"
        )
        out: List[Dict[str, Any]] = []
        for item in data.get("items", []):
            vid = (item.get("id") or {}).get("videoId")
            snip = item.get("snippet") or {}
            if not vid:
                continue
            thumbs = snip.get("thumbnails") or {}
            thumb_url = (
                (thumbs.get("high") or {}).get("url")
                or (thumbs.get("medium") or {}).get("url")
                or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
            )
            out.append(
                {
                    "id": vid,
                    "title": snip.get("title", ""),
                    "channel": snip.get("channelTitle", ""),
                    "channelId": snip.get("channelId", ""),
                    "thumbnail": thumb_url,
                    "duration": "",
                    "views": "",
                    "published": snip.get("publishedAt", "")[:10],
                    "description": snip.get("description", ""),
                    "tags": [],
                }
            )
        return out

    def get_video_details(
        self, video_id: str, api_key: str = ""
    ) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        """
        Fetch full metadata (title, channel, description, tags) and raw related
        videos for `video_id`. Returns `(video_metadata, raw_related_videos)`.
        """
        cache_key = f"video:{video_id}:{bool(api_key)}"
        cached = self._cache_get(cache_key)
        if cached is not None:
            return cached

        video: Optional[Dict[str, Any]] = None
        related: List[Dict[str, Any]] = []

        if api_key:
            try:
                video = self._video_details_api_v3(video_id, api_key)
            except YouTubeClientError:
                video = None

        # Primary zero-API-key lookup via Innertube /player (includes full tags & description).
        if video is None:
            player_data = self._http_post_json(
                "https://www.youtube.com/youtubei/v1/player?prettyPrint=false",
                {"context": INNERTUBE_CONTEXT, "videoId": video_id},
            )
            vd = player_data.get("videoDetails") or {}
            if vd.get("videoId"):
                video = {
                    "id": vd["videoId"],
                    "title": vd.get("title", ""),
                    "channel": vd.get("author", ""),
                    "channelId": vd.get("channelId", ""),
                    "thumbnail": _pick_thumbnail(video_id, vd.get("thumbnail")),
                    "duration": _format_duration_seconds(vd.get("lengthSeconds")),
                    "views": _format_view_count(vd.get("viewCount")),
                    "published": "",
                    "description": vd.get("shortDescription", ""),
                    "tags": vd.get("keywords") or [],
                }

        # Secondary fallback to public oEmbed if /player omits videoDetails.
        if video is None:
            oembed_url = (
                "https://www.youtube.com/oembed?"
                + urllib.parse.urlencode(
                    {"url": f"https://www.youtube.com/watch?v={video_id}", "format": "json"}
                )
            )
            oembed = self._http_get_json(oembed_url)
            video = {
                "id": video_id,
                "title": oembed.get("title", ""),
                "channel": oembed.get("author_name", ""),
                "channelId": "",
                "thumbnail": oembed.get(
                    "thumbnail_url", f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
                ),
                "duration": "",
                "views": "",
                "published": "",
                "description": "",
                "tags": [],
            }

        # Fetch "Up Next" related videos via Innertube /next so the server can filter them too.
        try:
            next_data = self._http_post_json(
                "https://www.youtube.com/youtubei/v1/next?prettyPrint=false",
                {"context": INNERTUBE_CONTEXT, "videoId": video_id},
            )
            seen = {video_id}
            _walk_collect_videos(next_data, related, seen, limit=25)
        except YouTubeClientError:
            related = []

        result = (video, related)
        self._cache_set(cache_key, result, ttl=600)
        return result

    def _video_details_api_v3(
        self, video_id: str, api_key: str
    ) -> Optional[Dict[str, Any]]:
        """Fetch full video metadata and tags via YouTube Data API v3."""
        params = urllib.parse.urlencode(
            {
                "part": "snippet,statistics",
                "id": video_id,
                "key": api_key,
            }
        )
        data = self._http_get_json(
            f"https://www.googleapis.com/youtube/v3/videos?{params}"
        )
        items = data.get("items") or []
        if not items:
            return None
        item = items[0]
        snip = item.get("snippet") or {}
        stats = item.get("statistics") or {}
        thumbs = snip.get("thumbnails") or {}
        thumb_url = (
            (thumbs.get("high") or {}).get("url")
            or (thumbs.get("medium") or {}).get("url")
            or f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
        )
        return {
            "id": video_id,
            "title": snip.get("title", ""),
            "channel": snip.get("channelTitle", ""),
            "channelId": snip.get("channelId", ""),
            "thumbnail": thumb_url,
            "duration": "",
            "views": _format_view_count(stats.get("viewCount", "")),
            "published": snip.get("publishedAt", "")[:10],
            "description": snip.get("description", ""),
            "tags": snip.get("tags") or [],
        }
