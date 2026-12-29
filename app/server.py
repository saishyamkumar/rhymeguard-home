"""
HTTP server and REST API for RhymeGuard Home.
Uses Python's built-in ThreadingHTTPServer (zero third-party dependencies).
"""

import json
import mimetypes
import os
import re
import urllib.parse
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple

from app.database import Database
from app.filter_engine import NurseryRhymeFilter, extract_video_id, is_quiet_hours
from app.network_info import get_network_urls
from app.youtube_client import YouTubeClient, YouTubeClientError

SESSION_COOKIE = "rg_parent_session"


class RhymeGuardApp:
    """Shared application state attached to the HTTP server."""

    def __init__(
        self,
        db_path: str,
        static_dir: str,
        port: int = 8080,
        youtube_client: Optional[YouTubeClient] = None,
    ):
        self.db = Database(db_path)
        self.static_dir = os.path.abspath(static_dir)
        self.port = port
        self.yt = youtube_client or YouTubeClient()

    def build_filter(self) -> Tuple[NurseryRhymeFilter, Dict[str, Any]]:
        settings = self.db.get_settings(include_secrets=True)
        rules = self.db.list_rules()
        return NurseryRhymeFilter(rules, settings), settings


class RhymeGuardHandler(BaseHTTPRequestHandler):
    server_version = "RhymeGuard/1.0"

    @property
    def app(self) -> RhymeGuardApp:
        return self.server.app  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: Any) -> None:
        # Clean concise request log
        if os.environ.get("RG_QUIET_LOGS") == "1":
            return
        super().log_message(format, *args)

    def _client_ip(self) -> str:
        forwarded = self.headers.get("X-Forwarded-For")
        if forwarded:
            return forwarded.split(",")[0].strip()
        return self.client_address[0] if self.client_address else ""

    def _get_session_token(self) -> Optional[str]:
        raw_cookie = self.headers.get("Cookie", "")
        if not raw_cookie:
            return None
        jar = cookies.SimpleCookie()
        try:
            jar.load(raw_cookie)
        except cookies.CookieError:
            return None
        morsel = jar.get(SESSION_COOKIE)
        return morsel.value if morsel else None

    def _is_parent_authed(self) -> bool:
        return self.app.db.validate_session(self._get_session_token())

    def _read_json_body(self) -> Dict[str, Any]:
        length_raw = self.headers.get("Content-Length", "0")
        try:
            length = int(length_raw)
        except ValueError:
            return {}
        if length <= 0 or length > 1_000_000:
            return {}
        raw = self.rfile.read(length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
            return parsed if isinstance(parsed, dict) else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            return {}

    def _send_json(
        self,
        data: Any,
        status: int = 200,
        extra_headers: Optional[List[Tuple[str, str]]] = None,
    ) -> None:
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, rel_path: str) -> None:
        # Prevent path traversal
        norm_rel = os.path.normpath("/" + rel_path).lstrip("/")
        full_path = os.path.abspath(os.path.join(self.app.static_dir, norm_rel))
        if not full_path.startswith(self.app.static_dir) or not os.path.isfile(full_path):
            self._send_json({"error": "Not found"}, status=404)
            return

        ctype, _ = mimetypes.guess_type(full_path)
        if full_path.endswith(".svg"):
            ctype = "image/svg+xml"
        elif full_path.endswith(".webmanifest") or full_path.endswith("manifest.json"):
            ctype = "application/manifest+json"
        elif not ctype:
            ctype = "application/octet-stream"

        with open(full_path, "rb") as f:
            content = f.read()

        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(content)))
        if norm_rel in ("sw.js", "index.html"):
            self.send_header("Cache-Control", "no-cache")
        else:
            self.send_header("Cache-Control", "public, max-age=3600")
        self.end_headers()
        self.wfile.write(content)

    # ---- Routing ----

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/status":
            self._handle_status()
        elif path == "/api/feed":
            self._handle_feed(qs)
        elif path == "/api/search":
            self._handle_search(qs)
        elif path.startswith("/api/video/"):
            vid = path[len("/api/video/") :].strip("/")
            self._handle_video(vid)
        elif path == "/api/parent/dashboard":
            self._handle_parent_dashboard()
        elif path == "/api/parent/rules":
            self._handle_parent_list_rules(qs)
        elif path == "/api/parent/settings":
            self._handle_parent_get_settings()
        elif path == "/api/parent/logs":
            self._handle_parent_logs(qs)
        elif path == "/api/parent/test-filter":
            self._handle_parent_test_filter(qs)
        elif path.startswith("/api/"):
            self._send_json({"error": "Endpoint not found"}, status=404)
        else:
            # Static files & SPA fallback
            if path in ("/", "/parent", "/watch"):
                self._send_file("index.html")
            else:
                self._send_file(path.lstrip("/"))

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/api/parent/login":
            self._handle_parent_login()
        elif path == "/api/parent/logout":
            self._handle_parent_logout()
        elif path == "/api/parent/change-pin":
            self._handle_parent_change_pin()
        elif path == "/api/parent/rules":
            self._handle_parent_add_rule()
        elif path == "/api/parent/rules/reset-defaults":
            self._handle_parent_reset_rules()
        elif path == "/api/parent/quick-block":
            self._handle_parent_quick_block()
        else:
            self._send_json({"error": "Endpoint not found"}, status=404)

    def do_PUT(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/parent/settings":
            self._handle_parent_update_settings()
        else:
            self._send_json({"error": "Endpoint not found"}, status=404)

    def do_PATCH(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        m = re.fullmatch(r"/api/parent/rules/(\d+)", parsed.path)
        if m:
            self._handle_parent_toggle_rule(int(m.group(1)))
        else:
            self._send_json({"error": "Endpoint not found"}, status=404)

    def do_DELETE(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        m = re.fullmatch(r"/api/parent/rules/(\d+)", parsed.path)
        if m:
            self._handle_parent_delete_rule(int(m.group(1)))
        elif parsed.path == "/api/parent/logs":
            self._handle_parent_clear_logs()
        else:
            self._send_json({"error": "Endpoint not found"}, status=404)

    # ---- Public Kid-Facing Endpoints ----

    def _handle_status(self) -> None:
        settings = self.app.db.get_settings(include_secrets=False)
        quiet = is_quiet_hours(settings)
        self._send_json(
            {
                "app_name": settings["app_name"],
                "filter_enabled": settings["filter_enabled"],
                "strictness": settings["strictness"],
                "quiet_hours_active": quiet,
                "quiet_hours_start": settings["quiet_hours_start"],
                "quiet_hours_end": settings["quiet_hours_end"],
                "home_categories": settings["home_categories"],
                "pin_is_default": settings["pin_is_default"],
                "parent_authenticated": self._is_parent_authed(),
            }
        )

    def _handle_feed(self, qs: Dict[str, List[str]]) -> None:
        flt, settings = self.app.build_filter()
        if is_quiet_hours(settings):
            self._send_json(
                {
                    "quiet_hours_active": True,
                    "message": f"Quiet hours are active ({settings['quiet_hours_start']} - {settings['quiet_hours_end']}).",
                    "videos": [],
                    "filtered_count": 0,
                }
            )
            return

        categories = settings.get("home_categories") or []
        cat_id = (qs.get("category") or [""])[0].strip()
        selected = None
        for c in categories:
            if c.get("id") == cat_id:
                selected = c
                break
        if selected is None and categories:
            selected = categories[0]

        query = selected["query"] if selected else "science experiments nature documentary"
        try:
            raw_videos = self.app.yt.search(
                query, limit=30, api_key=settings.get("youtube_api_key", "")
            )
        except YouTubeClientError as exc:
            self._send_json({"error": str(exc), "videos": [], "filtered_count": 0}, status=502)
            return

        allowed: List[Dict[str, Any]] = []
        filtered_count = 0
        for v in raw_videos:
            decision = flt.check_video(v)
            if decision.blocked:
                filtered_count += 1
            else:
                allowed.append(v)

        self._send_json(
            {
                "category": selected,
                "videos": allowed,
                "filtered_count": filtered_count,
                "quiet_hours_active": False,
            }
        )

    def _handle_search(self, qs: Dict[str, List[str]]) -> None:
        query = (qs.get("q") or [""])[0].strip()
        if not query:
            self._send_json({"query": "", "videos": [], "filtered_count": 0, "query_blocked": False})
            return

        flt, settings = self.app.build_filter()
        if is_quiet_hours(settings):
            self._send_json(
                {
                    "query": query,
                    "quiet_hours_active": True,
                    "message": f"Quiet hours are active ({settings['quiet_hours_start']} - {settings['quiet_hours_end']}).",
                    "videos": [],
                    "filtered_count": 0,
                }
            )
            return

        # 1. Check search query directly
        q_decision = flt.check_search_query(query)
        if q_decision.blocked:
            self.app.db.log_activity(
                action="blocked_search",
                query=query,
                reason=q_decision.reason,
                client_ip=self._client_ip(),
            )
            self._send_json(
                {
                    "query": query,
                    "query_blocked": True,
                    "reason": q_decision.reason,
                    "videos": [],
                    "filtered_count": 0,
                }
            )
            return

        # 2. Fetch YouTube results and filter every single video
        try:
            raw_videos = self.app.yt.search(
                query, limit=32, api_key=settings.get("youtube_api_key", "")
            )
        except YouTubeClientError as exc:
            self._send_json({"error": str(exc), "videos": [], "filtered_count": 0}, status=502)
            return

        allowed: List[Dict[str, Any]] = []
        filtered_count = 0
        logged_sample = 0
        for v in raw_videos:
            decision = flt.check_video(v)
            if decision.blocked:
                filtered_count += 1
                if logged_sample < 3:
                    self.app.db.log_activity(
                        action="blocked_result",
                        video_id=v.get("id", ""),
                        title=v.get("title", ""),
                        channel=v.get("channel", ""),
                        query=query,
                        reason=decision.reason,
                        client_ip=self._client_ip(),
                    )
                    logged_sample += 1
            else:
                allowed.append(v)

        self._send_json(
            {
                "query": query,
                "query_blocked": False,
                "videos": allowed,
                "filtered_count": filtered_count,
            }
        )

    def _handle_video(self, raw_id: str) -> None:
        video_id = extract_video_id(raw_id)
        if not video_id:
            self._send_json({"error": "Invalid YouTube video ID"}, status=400)
            return

        flt, settings = self.app.build_filter()
        if is_quiet_hours(settings):
            self._send_json(
                {
                    "blocked": True,
                    "quiet_hours_active": True,
                    "reason": f"Quiet hours are active ({settings['quiet_hours_start']} - {settings['quiet_hours_end']}).",
                },
                status=403,
            )
            return

        try:
            video, raw_related = self.app.yt.get_video_details(
                video_id, api_key=settings.get("youtube_api_key", "")
            )
        except YouTubeClientError as exc:
            self._send_json({"error": str(exc)}, status=502)
            return

        decision = flt.check_video(video)
        if decision.blocked:
            self.app.db.log_activity(
                action="blocked_video",
                video_id=video_id,
                title=video.get("title", ""),
                channel=video.get("channel", ""),
                reason=decision.reason,
                client_ip=self._client_ip(),
            )
            self._send_json(
                {
                    "blocked": True,
                    "reason": decision.reason,
                    "video": {
                        "id": video_id,
                        "title": video.get("title", ""),
                        "channel": video.get("channel", ""),
                    },
                },
                status=403,
            )
            return

        # Filter related videos too so nursery rhymes never appear in Up Next!
        safe_related = []
        related_filtered = 0
        for rel in raw_related:
            if flt.check_video(rel).blocked:
                related_filtered += 1
            else:
                safe_related.append(rel)

        self.app.db.log_activity(
            action="watched",
            video_id=video_id,
            title=video.get("title", ""),
            channel=video.get("channel", ""),
            client_ip=self._client_ip(),
        )

        embed_url = (
            f"https://www.youtube-nocookie.com/embed/{video_id}"
            "?autoplay=1&rel=0&modestbranding=1&playsinline=1&iv_load_policy=3"
        )
        self._send_json(
            {
                "blocked": False,
                "video": video,
                "embed_url": embed_url,
                "related": safe_related[:15],
                "related_filtered_count": related_filtered,
            }
        )

    # ---- Parent Auth & Dashboard Endpoints ----

    def _require_parent(self) -> bool:
        if not self._is_parent_authed():
            self._send_json({"error": "Parent PIN required"}, status=401)
            return False
        return True

    def _handle_parent_login(self) -> None:
        body = self._read_json_body()
        pin = str(body.get("pin", "")).strip()
        if not self.app.db.verify_pin(pin):
            self._send_json({"error": "Incorrect PIN"}, status=401)
            return
        token = self.app.db.create_session()
        cookie_val = f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=86400"
        self._send_json(
            {"ok": True, "pin_is_default": self.app.db.get_settings()["pin_is_default"]},
            extra_headers=[("Set-Cookie", cookie_val)],
        )

    def _handle_parent_logout(self) -> None:
        self.app.db.delete_session(self._get_session_token())
        cookie_val = f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
        self._send_json({"ok": True}, extra_headers=[("Set-Cookie", cookie_val)])

    def _handle_parent_change_pin(self) -> None:
        if not self._require_parent():
            return
        body = self._read_json_body()
        current_pin = str(body.get("current_pin", "")).strip()
        new_pin = str(body.get("new_pin", "")).strip()
        if not self.app.db.verify_pin(current_pin):
            self._send_json({"error": "Current PIN is incorrect"}, status=400)
            return
        if not re.fullmatch(r"\d{4,8}", new_pin):
            self._send_json({"error": "New PIN must be 4 to 8 digits"}, status=400)
            return
        self.app.db.change_pin(new_pin)
        self._send_json({"ok": True})

    def _handle_parent_dashboard(self) -> None:
        if not self._require_parent():
            return
        stats = self.app.db.get_stats()
        settings = self.app.db.get_settings(include_secrets=False)
        network = get_network_urls(self.app.port)
        self._send_json(
            {
                "stats": stats,
                "settings": settings,
                "network": network,
                "quiet_hours_active": is_quiet_hours(settings),
            }
        )

    def _handle_parent_list_rules(self, qs: Dict[str, List[str]]) -> None:
        if not self._require_parent():
            return
        rtype = (qs.get("type") or [None])[0]
        rules = self.app.db.list_rules(rtype)
        self._send_json({"rules": rules})

    def _handle_parent_add_rule(self) -> None:
        if not self._require_parent():
            return
        body = self._read_json_body()
        rtype = str(body.get("rule_type", "")).strip()
        val = str(body.get("value", "")).strip()
        try:
            rule = self.app.db.add_rule(rtype, val)
        except ValueError as exc:
            self._send_json({"error": str(exc)}, status=400)
            return
        self._send_json({"rule": rule}, status=201)

    def _handle_parent_toggle_rule(self, rule_id: int) -> None:
        if not self._require_parent():
            return
        body = self._read_json_body()
        enabled = bool(body.get("enabled", True))
        ok = self.app.db.toggle_rule(rule_id, enabled)
        if not ok:
            self._send_json({"error": "Rule not found"}, status=404)
            return
        self._send_json({"ok": True, "id": rule_id, "enabled": enabled})

    def _handle_parent_delete_rule(self, rule_id: int) -> None:
        if not self._require_parent():
            return
        ok = self.app.db.delete_rule(rule_id)
        if not ok:
            self._send_json({"error": "Rule not found"}, status=404)
            return
        self._send_json({"ok": True})

    def _handle_parent_reset_rules(self) -> None:
        if not self._require_parent():
            return
        self.app.db.reset_builtin_rules()
        self._send_json({"ok": True})

    def _handle_parent_get_settings(self) -> None:
        if not self._require_parent():
            return
        self._send_json({"settings": self.app.db.get_settings(include_secrets=False)})

    def _handle_parent_update_settings(self) -> None:
        if not self._require_parent():
            return
        body = self._read_json_body()
        updated = self.app.db.update_settings(body)
        self._send_json({"settings": updated})

    def _handle_parent_logs(self, qs: Dict[str, List[str]]) -> None:
        if not self._require_parent():
            return
        try:
            limit = int((qs.get("limit") or ["100"])[0])
        except ValueError:
            limit = 100
        action_filter = (qs.get("action") or [None])[0]
        logs = self.app.db.get_logs(limit=limit, action_filter=action_filter)
        self._send_json({"logs": logs})

    def _handle_parent_clear_logs(self) -> None:
        if not self._require_parent():
            return
        self.app.db.clear_logs()
        self._send_json({"ok": True})

    def _handle_parent_quick_block(self) -> None:
        if not self._require_parent():
            return
        body = self._read_json_body()
        rule_type = str(body.get("rule_type", "block_channel")).strip()
        value = str(body.get("value", "")).strip()
        try:
            rule = self.app.db.add_rule(rule_type, value)
        except ValueError as exc:
            self._send_json({"error": str(exc)}, status=400)
            return
        self._send_json({"ok": True, "rule": rule}, status=201)

    def _handle_parent_test_filter(self, qs: Dict[str, List[str]]) -> None:
        if not self._require_parent():
            return
        title = (qs.get("title") or [""])[0].strip()
        channel = (qs.get("channel") or [""])[0].strip()
        url_or_id = (qs.get("url") or [""])[0].strip()

        flt, settings = self.app.build_filter()
        if url_or_id:
            vid = extract_video_id(url_or_id)
            if not vid:
                self._send_json({"error": "Could not extract a YouTube video ID from that URL"}, status=400)
                return
            try:
                video, _ = self.app.yt.get_video_details(
                    vid, api_key=settings.get("youtube_api_key", "")
                )
            except YouTubeClientError as exc:
                self._send_json({"error": str(exc)}, status=502)
                return
            decision = flt.check_video(video)
            self._send_json(
                {
                    "tested_video": {
                        "id": video.get("id"),
                        "title": video.get("title"),
                        "channel": video.get("channel"),
                    },
                    "blocked": decision.blocked,
                    "reason": decision.reason or "Allowed — no nursery rhyme rules matched",
                    "category": decision.category,
                }
            )
            return

        if not title and not channel:
            self._send_json({"error": "Provide a YouTube URL/ID, title, or channel name to test"}, status=400)
            return

        video_decision = flt.check_video({"title": title, "channel": channel})
        query_decision = flt.check_search_query(title or channel)
        self._send_json(
            {
                "tested_video": {"title": title, "channel": channel},
                "blocked": video_decision.blocked,
                "reason": video_decision.reason or "Allowed — no nursery rhyme rules matched",
                "category": video_decision.category,
                "search_query_blocked": query_decision.blocked,
                "search_query_reason": query_decision.reason,
            }
        )


def create_server(
    host: str = "0.0.0.0",
    port: int = 8080,
    db_path: str = "data/rhymeguard.db",
    static_dir: str = "static",
    youtube_client: Optional[YouTubeClient] = None,
) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), RhymeGuardHandler)
    server.daemon_threads = True
    actual_port = server.server_address[1]
    server.app = RhymeGuardApp(  # type: ignore[attr-defined]
        db_path=db_path,
        static_dir=static_dir,
        port=actual_port,
        youtube_client=youtube_client,
    )
    return server
