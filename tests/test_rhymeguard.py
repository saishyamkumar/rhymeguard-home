"""
Unit and end-to-end integration tests for RhymeGuard Home.

Covers:
  1. FilterEngineTests: channel normalization, keywords, smart heuristics,
     allowlist overrides, strictness modes, video ID parsing, and Quiet Hours.
  2. ServerIntegrationTests: full HTTP routing, static PWA asset delivery,
     cookie-based Parent PIN auth, live rule updates, and filtered API responses
     exercised in-memory without opening TCP ports.
  3. YouTubeParserTests: recursive Innertube JSON extraction for both classic
     `videoRenderer` items and newer `lockupViewModel` nodes.
"""

import datetime
import io
import json
import os
import tempfile
import types
import unittest

from app.database import Database
from app.filter_engine import NurseryRhymeFilter, extract_video_id, is_quiet_hours
from app.server import RhymeGuardApp, RhymeGuardHandler
from app.youtube_client import _walk_collect_videos


class MockYouTubeClient:
    """Deterministic offline stand-in for `YouTubeClient` with mixed safe/blocked items."""

    def __init__(self):
        self.catalog = {
            "SafeSci0001": {
                "id": "SafeSci0001",
                "title": "How Rockets Reach Orbit - Space Engineering Explained",
                "channel": "Real Engineering",
                "channelId": "UCRealEng01",
                "thumbnail": "https://i.ytimg.com/vi/SafeSci0001/hqdefault.jpg",
                "duration": "14:22",
                "views": "1.2M views",
                "published": "2 months ago",
                "description": "Deep dive into orbital mechanics and rocket staging.",
                "tags": ["space", "rockets", "engineering"],
            },
            "SafeAni0002": {
                "id": "SafeAni0002",
                "title": "Snow Leopards of the Himalayas 4K Wildlife Documentary",
                "channel": "BBC Earth",
                "channelId": "UCBBCEarth1",
                "thumbnail": "https://i.ytimg.com/vi/SafeAni0002/hqdefault.jpg",
                "duration": "8:45",
                "views": "3.4M views",
                "published": "1 year ago",
                "description": "Rare footage of snow leopards in winter.",
                "tags": ["wildlife", "documentary", "animals"],
            },
            "RhymeBad001": {
                "id": "RhymeBad001",
                "title": "Wheels on the Bus + More Nursery Rhymes & Kids Songs",
                "channel": "CoComelon - Nursery Rhymes",
                "channelId": "UCbCmjCuTUZos6Inko4u57UQ",
                "thumbnail": "https://i.ytimg.com/vi/RhymeBad001/hqdefault.jpg",
                "duration": "32:10",
                "views": "500M views",
                "published": "3 years ago",
                "description": "Sing along with JJ!",
                "tags": ["nursery rhymes", "cocomelon"],
            },
            "RhymeBad002": {
                "id": "RhymeBad002",
                "title": "Five Little Ducks Swimming | Fun Songs for Toddlers",
                "channel": "Random New Studio",
                "channelId": "UCRandom002",
                "thumbnail": "https://i.ytimg.com/vi/RhymeBad002/hqdefault.jpg",
                "duration": "4:00",
                "views": "200K views",
                "published": "1 week ago",
                "description": "Cute animal song for babies.",
                "tags": [],
            },
        }

    def search(self, query, limit=30, api_key=""):
        """Return a mix of safe documentaries and nursery rhymes to test server filtering."""
        return [
            self.catalog["SafeAni0002"],
            self.catalog["RhymeBad001"],
            self.catalog["SafeSci0001"],
            self.catalog["RhymeBad002"],
        ]

    def get_video_details(self, video_id, api_key=""):
        """Return video metadata alongside one blocked and one safe related video."""
        video = self.catalog.get(
            video_id,
            {
                "id": video_id,
                "title": "Generic Safe Video",
                "channel": "Helpful Maker",
                "channelId": "UCGeneric1",
                "thumbnail": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
                "duration": "5:00",
                "views": "10K views",
                "published": "1 day ago",
                "description": "Woodworking project",
                "tags": [],
            },
        )
        related = [self.catalog["RhymeBad001"], self.catalog["SafeAni0002"]]
        return video, related


class FilterEngineTests(unittest.TestCase):
    """Unit tests for `NurseryRhymeFilter`, video ID extraction, and Quiet Hours."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(os.path.join(self.tmp.name, "test.db"))
        self.rules = self.db.list_rules()
        self.settings = self.db.get_settings()
        self.flt = NurseryRhymeFilter(self.rules, self.settings)

    def tearDown(self):
        self.tmp.cleanup()

    def test_blocks_known_nursery_rhyme_channels_and_variants(self):
        # Verify compact normalization catches spacing variants like "CoCo Melon".
        d1 = self.flt.check_video(
            {"title": "Bedtime Fun", "channel": "CoCo Melon Official"}
        )
        self.assertTrue(d1.blocked)
        self.assertEqual(d1.category, "channel")

        d2 = self.flt.check_video(
            {"title": "Dance Party", "channel": "Super Simple Songs - Kids Songs"}
        )
        self.assertTrue(d2.blocked)

    def test_blocks_nursery_rhyme_keywords_and_heuristics(self):
        # Exact keyword match on an unknown uploader.
        d1 = self.flt.check_video(
            {"title": "Wheels on the Bus Go Round and Round", "channel": "Unknown Uploader"}
        )
        self.assertTrue(d1.blocked)
        self.assertEqual(d1.category, "keyword")

        # Heuristic match for generic "Songs for Toddlers" titles.
        d2 = self.flt.check_video(
            {"title": "Fun Songs for Toddlers at the Park", "channel": "Brand New Channel"}
        )
        self.assertTrue(d2.blocked)
        self.assertEqual(d2.category, "heuristic")

        # Heuristic match for counting-rhyme title structures.
        d3 = self.flt.check_video(
            {"title": "7 Little Bunnies Jumping", "channel": "Indie Channel"}
        )
        self.assertTrue(d3.blocked)
        self.assertEqual(d3.category, "heuristic")

    def test_allows_safe_content(self):
        safe_samples = [
            {"title": "How Bridges Are Built", "channel": "Practical Engineering"},
            {"title": "LEGO Technic Porsche Time Lapse", "channel": "Brick Builder"},
            {"title": "Amazing Ocean Creatures 4K", "channel": "National Geographic"},
            {"title": "Acoustic Fingerstyle Guitar Lesson", "channel": "Guitar Studio"},
        ]
        for sample in safe_samples:
            decision = self.flt.check_video(sample)
            self.assertFalse(decision.blocked, f"Unexpectedly blocked: {sample} ({decision.reason})")

    def test_allowlist_overrides_block_rules(self):
        # Parent-approved video IDs must bypass keyword blocks like "Twinkle Twinkle".
        self.db.add_rule("allow_video", "https://youtu.be/AbCdEfGhIjK")
        flt = NurseryRhymeFilter(self.db.list_rules(), self.db.get_settings())
        decision = flt.check_video(
            {
                "id": "AbCdEfGhIjK",
                "title": "Twinkle Twinkle Piano Classical Performance",
                "channel": "Symphony Hall",
            }
        )
        self.assertFalse(decision.blocked)
        self.assertEqual(decision.category, "allowlist")

    def test_search_query_blocking(self):
        self.assertTrue(self.flt.check_search_query("cocomelon").blocked)
        self.assertTrue(self.flt.check_search_query("baby shark dance").blocked)
        self.assertTrue(self.flt.check_search_query("nursery rhymes for kids").blocked)
        self.assertFalse(self.flt.check_search_query("volcano science experiment").blocked)

    def test_strict_mode_extra_heuristics(self):
        # Baby sensory videos should be blocked in strict mode, allowed in relaxed mode.
        strict_settings = dict(self.settings, strictness="strict")
        strict_flt = NurseryRhymeFilter(self.rules, strict_settings)
        relaxed_settings = dict(self.settings, strictness="relaxed")
        relaxed_flt = NurseryRhymeFilter(self.rules, relaxed_settings)

        sample = {"title": "Baby Sensory High Contrast Video", "channel": "Color Studio"}
        self.assertTrue(strict_flt.check_video(sample).blocked)
        self.assertFalse(relaxed_flt.check_video(sample).blocked)

    def test_extract_video_id(self):
        self.assertEqual(extract_video_id("dQw4w9WgXcQ"), "dQw4w9WgXcQ")
        self.assertEqual(
            extract_video_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=10"),
            "dQw4w9WgXcQ",
        )
        self.assertEqual(extract_video_id("https://youtu.be/dQw4w9WgXcQ"), "dQw4w9WgXcQ")
        self.assertEqual(
            extract_video_id("https://www.youtube.com/shorts/dQw4w9WgXcQ"),
            "dQw4w9WgXcQ",
        )
        self.assertIsNone(extract_video_id("not-a-valid-id"))

    def test_quiet_hours_overnight(self):
        # Verify overnight windows (20:00 -> 07:00) span midnight properly.
        cfg = {
            "quiet_hours_enabled": True,
            "quiet_hours_start": "20:00",
            "quiet_hours_end": "07:00",
        }
        self.assertTrue(is_quiet_hours(cfg, datetime.datetime(2026, 1, 1, 21, 30)))
        self.assertTrue(is_quiet_hours(cfg, datetime.datetime(2026, 1, 1, 6, 15)))
        self.assertFalse(is_quiet_hours(cfg, datetime.datetime(2026, 1, 1, 14, 0)))

    def test_multilingual_nursery_rhyme_packs_and_unicode(self):
        # Multilingual samples should pass when packs are disabled, and block when enabled.
        samples = {
            "es": {"title": "La Vaca Lola - Canciones Infantiles", "channel": "La Granja de Zenón"},
            "hi": {"title": "बच्चों के गाने - लाला जी ने केला खाया", "channel": "Jugnu Kids"},
            "fr": {"title": "Pirouette Cacahuète Comptines", "channel": "Monde des Titounis"},
            "ko": {"title": "인기동요 아기상어 뽀로로 노래", "channel": "뽀로로"},
        }
        for code, sample in samples.items():
            # Disabled by default
            self.assertFalse(
                self.flt.check_video(sample).blocked,
                f"Expected {code} sample allowed before enabling pack",
            )
            # Enabled pack blocks both Latin and non-Latin native scripts
            cfg = dict(self.settings, multilingual_packs=[code])
            flt_lang = NurseryRhymeFilter(self.rules, cfg)
            self.assertTrue(
                flt_lang.check_video(sample).blocked,
                f"Expected {code} sample blocked after enabling pack",
            )


class _FakeSocket:
    """In-memory socket adapter that feeds raw HTTP bytes directly into `RhymeGuardHandler`."""

    def __init__(self, raw_request: bytes):
        self._rfile = io.BytesIO(raw_request)
        self._wfile = io.BytesIO()

    def makefile(self, mode, *args, **kwargs):
        return self._rfile if "r" in mode else self._wfile

    def sendall(self, data):
        self._wfile.write(data)

    def close(self):
        pass


class ServerIntegrationTests(unittest.TestCase):
    """End-to-end HTTP handler tests exercising cookies, routing, filtering, and persistence."""

    def setUp(self):
        os.environ["RG_QUIET_LOGS"] = "1"
        self.tmp = tempfile.TemporaryDirectory()
        static_dir = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "static")
        )
        self.app = RhymeGuardApp(
            db_path=os.path.join(self.tmp.name, "server.db"),
            static_dir=static_dir,
            port=8080,
            youtube_client=MockYouTubeClient(),
        )
        self.fake_server = types.SimpleNamespace(app=self.app)
        self.cookies = {}

    def tearDown(self):
        self.tmp.cleanup()

    def _req(self, path, method="GET", body=None):
        """Send an in-memory HTTP/1.1 request and preserve session cookies across calls."""
        body_bytes = json.dumps(body).encode("utf-8") if body is not None else b""
        lines = [f"{method} {path} HTTP/1.1", "Host: localhost:8080"]
        if body_bytes:
            lines.append("Content-Type: application/json")
            lines.append(f"Content-Length: {len(body_bytes)}")
        if self.cookies:
            cookie_str = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
            lines.append(f"Cookie: {cookie_str}")
        raw_req = ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8") + body_bytes

        sock = _FakeSocket(raw_req)
        RhymeGuardHandler(sock, ("192.168.1.50", 54321), self.fake_server)
        raw_resp = sock._wfile.getvalue()
        head, _, resp_body = raw_resp.partition(b"\r\n\r\n")
        head_lines = head.decode("iso-8859-1").split("\r\n")
        status = int(head_lines[0].split(" ")[1])

        ctype = ""
        for hdr in head_lines[1:]:
            if ":" not in hdr:
                continue
            k, v = hdr.split(":", 1)
            k_low = k.strip().lower()
            v_str = v.strip()
            if k_low == "content-type":
                ctype = v_str
            elif k_low == "set-cookie":
                pair = v_str.split(";", 1)[0]
                if "=" in pair:
                    ck, cv = pair.split("=", 1)
                    if cv == "" or "Max-Age=0" in v_str:
                        self.cookies.pop(ck.strip(), None)
                    else:
                        self.cookies[ck.strip()] = cv.strip()

        text = resp_body.decode("utf-8", errors="replace")
        payload = json.loads(text) if "application/json" in ctype else text
        return status, payload

    def test_static_pwa_assets_served(self):
        status, html = self._req("/")
        self.assertEqual(status, 200)
        self.assertIn("RhymeGuard", html)
        self.assertIn("apple-touch-icon.png", html)

        status, manifest = self._req("/manifest.json")
        self.assertEqual(status, 200)
        self.assertIn("standalone", manifest)
        self.assertIn("icon-192.png", manifest)

        status, sw = self._req("/sw.js")
        self.assertEqual(status, 200)
        self.assertIn("rhymeguard-shell", sw)

        # Verify iOS Retina PNG Home Screen icon and QR generator JS are served cleanly.
        status, icon_body = self._req("/icons/apple-touch-icon.png")
        self.assertEqual(status, 200)
        self.assertIn("PNG", icon_body[:8])

        status, qr_js = self._req("/js/qr.js")
        self.assertEqual(status, 200)
        self.assertIn("RhymeGuardQR", qr_js)

    def test_favorites_save_list_refilter_and_remove(self):
        # Saving a blocked nursery rhyme video is refused with 403.
        status, _ = self._req(
            "/api/favorites",
            method="POST",
            body={
                "id": "RhymeBad001",
                "title": "Wheels on the Bus",
                "channel": "CoComelon - Nursery Rhymes",
            },
        )
        self.assertEqual(status, 403)

        # Saving a safe video succeeds and sets is_favorite=True on /api/video/<id>.
        status, saved = self._req(
            "/api/favorites",
            method="POST",
            body={
                "id": "SafeSci0001",
                "title": "How Rockets Reach Orbit",
                "channel": "Real Engineering",
            },
        )
        self.assertEqual(status, 201)
        self.assertTrue(saved["ok"])

        status, vid = self._req("/api/video/SafeSci0001")
        self.assertEqual(status, 200)
        self.assertTrue(vid["is_favorite"])

        status, favs = self._req("/api/favorites")
        self.assertEqual(status, 200)
        self.assertEqual([v["id"] for v in favs["videos"]], ["SafeSci0001"])

        # Removing favorite deletes it cleanly.
        status, _ = self._req("/api/favorites/SafeSci0001", method="DELETE")
        self.assertEqual(status, 200)
        status, favs_after = self._req("/api/favorites")
        self.assertEqual(favs_after["videos"], [])

    def test_daily_screen_time_limit_bonus_and_reset(self):
        # Sign in as parent and enable a 5-minute daily screen-time limit.
        self._req("/api/parent/login", method="POST", body={"pin": "1234"})
        status, _ = self._req(
            "/api/parent/settings",
            method="PUT",
            body={"daily_limit_enabled": True, "daily_limit_minutes": 5, "daily_limit_scope": "home"},
        )
        self.assertEqual(status, 200)

        # Simulate 300 seconds (5 min) of active viewing via heartbeats.
        for _ in range(10):
            status, hb = self._req("/api/watch-heartbeat", method="POST", body={"seconds": 30})
            self.assertEqual(status, 200)
        self.assertTrue(hb["daily_limit"]["limit_reached"])

        # Playback is now blocked with HTTP 403 and daily_limit_reached=True.
        status, blocked_vid = self._req("/api/video/SafeSci0001")
        self.assertEqual(status, 403)
        self.assertTrue(blocked_vid["daily_limit_reached"])

        # Granting +15 min bonus immediately unlocks playback again.
        status, bonus = self._req(
            "/api/parent/screen-time",
            method="POST",
            body={"action": "bonus", "minutes": 15},
        )
        self.assertEqual(status, 200)
        self.assertFalse(bonus["daily_limit"]["limit_reached"])

        status, ok_vid = self._req("/api/video/SafeSci0001")
        self.assertEqual(status, 200)
        self.assertFalse(ok_vid["blocked"])

        # Resetting today's timer clears seconds_used back to 0.
        status, reset = self._req(
            "/api/parent/screen-time",
            method="POST",
            body={"action": "reset"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(reset["daily_limit"]["seconds_used"], 0)

    def test_watch_history_endpoint_and_refiltering(self):
        # Watch a safe video, then verify it appears in /api/history.
        status, _ = self._req("/api/video/SafeSci0001")
        self.assertEqual(status, 200)

        status, hist = self._req("/api/history")
        self.assertEqual(status, 200)
        self.assertEqual([v["id"] for v in hist["videos"]], ["SafeSci0001"])

        # If a parent later blocks that channel, /api/history must hide it too.
        self._req("/api/parent/login", method="POST", body={"pin": "1234"})
        self._req(
            "/api/parent/rules",
            method="POST",
            body={"rule_type": "block_channel", "value": "Real Engineering"},
        )
        status, hist_after = self._req("/api/history")
        self.assertEqual(status, 200)
        self.assertEqual(hist_after["videos"], [])
        self.assertEqual(hist_after["filtered_count"], 1)

    def test_search_and_video_filtering_end_to_end(self):
        # Nursery rhyme search query is blocked upfront.
        status, data = self._req("/api/search?q=cocomelon")
        self.assertEqual(status, 200)
        self.assertTrue(data["query_blocked"])
        self.assertEqual(data["videos"], [])

        # General search returns only safe videos and reports filtered count.
        status, data = self._req("/api/search?q=animals")
        self.assertEqual(status, 200)
        self.assertFalse(data["query_blocked"])
        self.assertEqual(data["filtered_count"], 2)
        returned_ids = [v["id"] for v in data["videos"]]
        self.assertEqual(returned_ids, ["SafeAni0002", "SafeSci0001"])

        # Direct playback of a nursery rhyme video ID returns HTTP 403.
        status, data = self._req("/api/video/RhymeBad001")
        self.assertEqual(status, 403)
        self.assertTrue(data["blocked"])

        # Playback of a safe video returns embed URL and filters "Up Next" related videos.
        status, data = self._req("/api/video/SafeSci0001")
        self.assertEqual(status, 200)
        self.assertFalse(data["blocked"])
        self.assertIn("youtube-nocookie.com/embed/SafeSci0001", data["embed_url"])
        self.assertEqual(data["related_filtered_count"], 1)
        self.assertEqual([r["id"] for r in data["related"]], ["SafeAni0002"])

    def test_parent_auth_rules_and_settings_flow(self):
        # Dashboard rejects unauthenticated requests and wrong PINs.
        status, _ = self._req("/api/parent/dashboard")
        self.assertEqual(status, 401)

        status, _ = self._req("/api/parent/login", method="POST", body={"pin": "9999"})
        self.assertEqual(status, 401)

        # Default PIN unlocks dashboard and sets HttpOnly session cookie.
        status, data = self._req("/api/parent/login", method="POST", body={"pin": "1234"})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])

        status, dash = self._req("/api/parent/dashboard")
        self.assertEqual(status, 200)
        self.assertGreater(dash["stats"]["active_rules"], 100)
        self.assertIn("primary_url", dash["network"])

        # Live Filter Tester previews block decisions without playing a video.
        status, test_res = self._req(
            "/api/parent/test-filter?title=Wheels+on+the+Bus&channel=Kids"
        )
        self.assertEqual(status, 200)
        self.assertTrue(test_res["blocked"])

        # Adding a custom block rule immediately blocks that channel on subsequent requests.
        status, added = self._req(
            "/api/parent/rules",
            method="POST",
            body={"rule_type": "block_channel", "value": "Real Engineering"},
        )
        self.assertEqual(status, 201)
        rule_id = added["rule"]["id"]

        status, vid_res = self._req("/api/video/SafeSci0001")
        self.assertEqual(status, 403)
        self.assertTrue(vid_res["blocked"])

        # Disabling the rule immediately restores access.
        status, _ = self._req(
            f"/api/parent/rules/{rule_id}", method="PATCH", body={"enabled": False}
        )
        self.assertEqual(status, 200)
        status, vid_res = self._req("/api/video/SafeSci0001")
        self.assertEqual(status, 200)
        self.assertFalse(vid_res["blocked"])

        # Changing PIN invalidates the old PIN and accepts the new PIN.
        status, _ = self._req(
            "/api/parent/change-pin",
            method="POST",
            body={"current_pin": "1234", "new_pin": "5678"},
        )
        self.assertEqual(status, 200)
        self._req("/api/parent/logout", method="POST")

        status, _ = self._req("/api/parent/login", method="POST", body={"pin": "1234"})
        self.assertEqual(status, 401)
        status, _ = self._req("/api/parent/login", method="POST", body={"pin": "5678"})
        self.assertEqual(status, 200)


class YouTubeParserTests(unittest.TestCase):
    """Tests for Innertube JSON extraction across old and new YouTube node formats."""

    def test_walk_collect_videos_handles_renderers_and_lockups(self):
        sample_payload = {
            "contents": [
                {
                    "videoRenderer": {
                        "videoId": "AbCdEf12345",
                        "title": {"runs": [{"text": "Space Station Tour"}]},
                        "ownerText": {
                            "runs": [
                                {
                                    "text": "NASA",
                                    "navigationEndpoint": {
                                        "browseEndpoint": {"browseId": "UCNASA00001"}
                                    },
                                }
                            ]
                        },
                        "lengthText": {"simpleText": "12:34"},
                        "shortViewCountText": {"simpleText": "2.1M views"},
                        "publishedTimeText": {"simpleText": "1 year ago"},
                    }
                },
                {
                    "lockupViewModel": {
                        "contentId": "ZyXwVu98765",
                        "contentType": "LOCKUP_CONTENT_TYPE_VIDEO",
                        "metadata": {
                            "lockupMetadataViewModel": {
                                "title": {"content": "Origami Dragon Tutorial"},
                                "metadata": {
                                    "contentMetadataViewModel": {
                                        "metadataRows": [
                                            {"metadataParts": [{"text": {"content": "Paper Craft Lab"}}]},
                                            {
                                                "metadataParts": [
                                                    {"text": {"content": "45K views"}},
                                                    {"text": {"content": "2 weeks ago"}},
                                                ]
                                            },
                                        ]
                                    }
                                },
                            }
                        },
                    }
                },
            ]
        }
        out = []
        _walk_collect_videos(sample_payload, out, set(), limit=10)
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["id"], "AbCdEf12345")
        self.assertEqual(out[0]["channel"], "NASA")
        self.assertEqual(out[0]["channelId"], "UCNASA00001")
        self.assertEqual(out[1]["id"], "ZyXwVu98765")
        self.assertEqual(out[1]["title"], "Origami Dragon Tutorial")
        self.assertEqual(out[1]["channel"], "Paper Craft Lab")


if __name__ == "__main__":
    unittest.main()
