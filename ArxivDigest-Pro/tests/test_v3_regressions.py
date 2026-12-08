"""v3 comprehensive regression test suite covering dual-frontend separation,
security hardening, anti-stitching, media geometry, notifier, and comment-service.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml
from fastapi.testclient import TestClient
from PIL import Image

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(PROJECT_ROOT, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from llm_client import LLMClient, is_placeholder_value  # noqa: E402
from media_studio import render_explainer_video  # noqa: E402
from notes_store import NotesStore  # noqa: E402
from notifier import _prepare_attachments, send_via_local, smtp_status  # noqa: E402
from paper_analyzer import AnalysisCache, _normalize_standard  # noqa: E402
from relevancy import enforce_anti_stitching_and_scoring  # noqa: E402
from resource_finder import download_paper_pdf  # noqa: E402
from snarxiv_game import build_round  # noqa: E402
from social_buzz import build_paper_ecosystem_links, get_social_buzz_feed  # noqa: E402
from idea_checker import check_idea_novelty_offline  # noqa: E402
from web_dashboard import create_app  # noqa: E402


class TestV3DualFrontendAndSecurity(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="adp_v3_test_")
        self.cfg_path = os.path.join(self.tmp_dir, "config.yaml")
        with open(self.cfg_path, "w", encoding="utf-8") as fh:
            yaml.safe_dump(
                {
                    "mode": "standard",
                    "categories": ["cs.AI", "cs.LG"],
                    "interest": "Foundational reasoning and world models",
                    "pipeline": {"top_k": 5, "pass_threshold": 3.0},
                    "output_dir": os.path.join(self.tmp_dir, "output"),
                },
                fh,
                allow_unicode=True,
            )

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_dual_frontend_strictly_separated_and_routed(self):
        # Legacy merged spatial_ui.html must be removed
        self.assertFalse(os.path.isfile(os.path.join(SRC_DIR, "spatial_ui.html")))
        self.assertTrue(os.path.isfile(os.path.join(SRC_DIR, "desktop_ui.html")))
        self.assertTrue(os.path.isfile(os.path.join(SRC_DIR, "mobile_ui.html")))

        app = create_app(
            config_path=self.cfg_path,
            enable_scheduler=False,
            port=8091,
            dashboard_password="",
        )
        client = TestClient(app)

        desk = client.get("/desktop")
        mob = client.get("/mobile")
        self.assertEqual(desk.status_code, 200)
        self.assertEqual(mob.status_code, 200)
        self.assertNotEqual(desk.text, mob.text)

        # Desktop has data-client="desktop", 6 dynamic wallpapers, link to /mobile, no mobile simulator box
        self.assertIn('data-client="desktop"', desk.text)
        self.assertIn('href="/mobile"', desk.text)
        self.assertIn("adp_desktop_custom_wp", desk.text)
        self.assertNotIn("mode-mobile", desk.text)

        # Mobile has data-client="mobile", bg_video2.mp4 + 4 static wallpapers, safe-area CSS, link to /desktop
        self.assertIn('data-client="mobile"', mob.text)
        self.assertIn('href="/desktop"', mob.text)
        self.assertIn("/assets/bg_video2.mp4", mob.text)
        for wp in ("wp_mob_chimes.jpg", "wp_mob_sakura.jpg", "wp_mob_maple.jpg", "wp_mob_ice.jpg"):
            self.assertIn(wp, mob.text)
        self.assertIn("safe-area-inset-top", mob.text)
        self.assertIn("adp_mobile_custom_wp", mob.text)

        # UA dispatch on /: iPhone -> mobile, Desktop & iPad -> desktop
        iphone_ua = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148"
        ipad_ua = "Mozilla/5.0 (iPad; CPU OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Safari/604.1"
        pc_ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0"

        r_iphone = client.get("/", headers={"user-agent": iphone_ua})
        r_ipad = client.get("/", headers={"user-agent": ipad_ua})
        r_pc = client.get("/", headers={"user-agent": pc_ua})
        self.assertIn('data-client="mobile"', r_iphone.text)
        self.assertIn('data-client="desktop"', r_ipad.text)
        self.assertIn('data-client="desktop"', r_pc.text)

        # PWA manifest & QR code point to /mobile and set no-store
        manifest = client.get("/manifest.json").json()
        self.assertEqual(manifest.get("start_url"), "/mobile")
        self.assertEqual(manifest.get("scope"), "/mobile")

        qr = client.get("/api/qrcode.svg")
        self.assertEqual(qr.status_code, 200)
        self.assertIn("no-store", qr.headers.get("cache-control", "").lower())

    def test_no_scheduler_and_toggle_returns_400(self):
        app = create_app(
            config_path=self.cfg_path,
            enable_scheduler=False,
            port=8092,
            dashboard_password="",
        )
        client = TestClient(app)
        st = client.get("/api/status").json()
        self.assertFalse(st["scheduler_enabled"])
        tog = client.post("/api/scheduler/toggle")
        self.assertEqual(tog.status_code, 400)

    def test_remote_session_logout_and_admin_guard(self):
        app = create_app(
            config_path=self.cfg_path,
            enable_scheduler=False,
            port=8093,
            dashboard_password="SecretPass-2026",
        )
        client = TestClient(app)
        remote_hdrs = {
            "host": "demo.trycloudflare.com",
            "x-forwarded-for": "203.0.113.42",
        }

        # Unauthenticated remote call is blocked with 401
        self.assertEqual(client.get("/api/status", headers=remote_hdrs).status_code, 401)

        # Login issues a random revocable cookie (not raw password)
        login_res = client.post("/api/login", json={"password": "SecretPass-2026"}, headers=remote_hdrs)
        self.assertEqual(login_res.status_code, 200)
        cookie_val = client.cookies.get("adp_session") or client.cookies.get("adp_auth") or ""
        self.assertTrue(len(cookie_val) >= 24)
        self.assertNotIn("SecretPass-2026", cookie_val)

        # Regular read works for authenticated remote session
        self.assertEqual(client.get("/api/status", headers=remote_hdrs).status_code, 200)

        # Sensitive local-admin endpoints MUST return 403 for remote session
        for method, path, payload in (
            ("POST", "/api/env-settings", {"email_to": "hacker@evil.com"}),
            ("POST", "/api/tunnel/start", {"provider": "cloudflared"}),
            ("POST", "/api/tunnel/stop", {}),
            ("POST", "/api/remote-auth", {"password": "newpass"}),
            ("POST", "/api/gmail/config", {"client_id": "x", "client_secret": "y"}),
            ("POST", "/api/open-url", {"url": "https://example.com"}),
        ):
            resp = client.request(method, path, json=payload, headers=remote_hdrs)
            self.assertEqual(resp.status_code, 403, f"{path} should reject remote caller with 403")

        # Logout revokes session token immediately
        self.assertEqual(client.post("/api/logout", headers=remote_hdrs).status_code, 200)
        client.cookies.set("adp_session", cookie_val)
        self.assertEqual(client.get("/api/status", headers=remote_hdrs).status_code, 401)

    def test_gmail_oauth_callback_rejects_invalid_state(self):
        app = create_app(
            config_path=self.cfg_path,
            enable_scheduler=False,
            port=8094,
            dashboard_password="",
        )
        client = TestClient(app)
        res = client.get("/api/gmail/callback?code=fake_code&state=invalid_csrf_state")
        self.assertEqual(res.status_code, 400)


class TestV3CoreModules(unittest.TestCase):
    def test_placeholder_detection_and_llm_rejection(self):
        self.assertTrue(is_placeholder_value("sk-your-api-key-here"))
        self.assertTrue(is_placeholder_value("your_smtp_password"))
        self.assertFalse(is_placeholder_value("sk-real1234567890abcdef"))
        with self.assertRaises(RuntimeError):
            LLMClient(api_key="sk-your-api-key-here")

        with patch.dict(
            os.environ,
            {
                "SMTP_HOST": "smtp.qq.com",
                "SMTP_USER": "your_email@qq.com",
                "SMTP_PASS": "your_authorization_code",
                "EMAIL_TO": "your_email@qq.com",
            },
            clear=False,
        ):
            st = smtp_status()
            self.assertFalse(st.get("configured"))

    def test_anti_stitching_enforced_in_relevancy_and_analyzer(self):
        sample = {
            "final_score": 4.6,
            "score": 4.6,
            "is_engineering_stitching": True,
            "is_pure_stitching": True,
            "substantive_innovation": False,
            "verdict": "pure engineering stitching",
        }
        out, passed, _reason = enforce_anti_stitching_and_scoring(dict(sample), pass_threshold=3.0)
        self.assertLess(out["final_score"], 3.0)
        self.assertFalse(passed)

        norm = _normalize_standard(dict(sample), pass_threshold=3.0)
        self.assertLess(norm["final_score"], 3.0)
        self.assertFalse(norm.get("passed", True))

    def test_analysis_cache_mode_isolation(self):
        tmp = tempfile.mkdtemp(prefix="adp_cache_")
        try:
            cache = AnalysisCache(os.path.join(tmp, "cache.json"))
            cache.put("2501.00001", {"score": 4.5, "mode": "standard"}, mode="standard")
            cache.put("2501.00001", {"score": 3.2, "mode": "math"}, mode="math")
            self.assertEqual(cache.get("2501.00001", mode="standard")["score"], 4.5)
            self.assertEqual(cache.get("2501.00001", mode="math")["score"], 3.2)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_media_studio_fig_box_renders_real_figure(self):
        tmp = tempfile.mkdtemp(prefix="adp_media_")
        try:
            fig_path = os.path.join(tmp, "fig.png")
            # Bright solid magenta figure so we can verify it is pasted at real large dimensions
            Image.new("RGB", (600, 400), (255, 0, 220)).save(fig_path)
            observed_magenta = {}

            def fake_run(cmd, **kwargs):
                for i, tok in enumerate(cmd):
                    if tok == "-i" and i + 1 < len(cmd) and str(cmd[i + 1]).endswith(".png"):
                        frame_path = cmd[i + 1]
                        with Image.open(frame_path) as im:
                            rgb = im.convert("RGB")
                            w, h = rgb.size
                            pixels = rgb.get_flattened_data() if hasattr(rgb, "get_flattened_data") else rgb.getdata()
                            cnt = sum(1 for r, g, b in pixels if r > 220 and g < 40 and b > 180)
                            observed_magenta[(w, h)] = cnt
                out_file = cmd[-1]
                with open(out_file, "wb") as fh:
                    fh.write(b"fake-mp4")

            for aspect in ("9:16", "16:9"):
                with patch("media_studio.shutil.which", return_value="ffmpeg"), \
                     patch("media_studio.subprocess.run", side_effect=fake_run):
                    mp4 = render_explainer_video(
                        paper={"paper_id": "2501.00001", "title": "Test Paper"},
                        storyboard={
                            "video_title": "Test Paper",
                            "scenes": [
                                {"headline": "Method", "bullets": ["Key insight"], "narration": "Test", "figure": 0}
                            ],
                        },
                        output_dir=tmp,
                        materials=[{"path": fig_path, "caption": "Fig 1", "label": "Fig 1"}],
                        aspect_ratio=aspect,
                    )
                    self.assertTrue(mp4 and os.path.isfile(mp4))

            self.assertIn((1080, 1920), observed_magenta)
            self.assertIn((1920, 1080), observed_magenta)
            self.assertGreater(observed_magenta[(1080, 1920)], 30000, "Portrait 9:16 figure too small")
            self.assertGreater(observed_magenta[(1920, 1080)], 30000, "Landscape 16:9 figure too small")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_notifier_budget_and_local_outbox_xss_escape(self):
        tmp = tempfile.mkdtemp(prefix="adp_notif_")
        try:
            p1 = os.path.join(tmp, "big1.pdf")
            p2 = os.path.join(tmp, "big2.pdf")
            with open(p1, "wb") as f1, open(p2, "wb") as f2:
                f1.write(b"0" * (2 * 1024 * 1024))
                f2.write(b"1" * (2 * 1024 * 1024))
            files, notes = _prepare_attachments([p1, p2], max_total_mb=1.5, safe_mb=1.5)
            self.assertEqual(len(files), 0)
            self.assertTrue(len(notes) >= 2)

            outbox_dir = os.path.join(tmp, "outbox")
            ok = send_via_local(
                subject='<script>alert("xss")</script> Daily Digest',
                html_body="<p>Hello</p>",
                outbox_dir=outbox_dir,
            )
            self.assertTrue(ok)
            html_files = [f for f in os.listdir(outbox_dir) if f.endswith(".html")]
            self.assertTrue(html_files)
            with open(os.path.join(outbox_dir, html_files[0]), encoding="utf-8") as fh:
                html_txt = fh.read()
            self.assertNotIn('<script>alert("xss")</script>', html_txt)
            self.assertIn("&lt;script&gt;", html_txt)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_resource_finder_sanitizes_hexagon_colon_id(self):
        tmp = tempfile.mkdtemp(prefix="adp_pdf_")
        try:
            class FakeResp:
                status_code = 200
                headers = {"content-type": "application/pdf"}
                content = b"%PDF-1.4\n%fake pdf content"

                def raise_for_status(self):
                    pass

                def iter_content(self, chunk_size=65536):
                    yield self.content

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    pass

            with patch("resource_finder.requests.get", return_value=FakeResp()):
                saved = download_paper_pdf(
                    {"paper_id": "hexagon:2612.00020v1", "pdf": "https://example.com/a.pdf"},
                    pdf_dir=tmp,
                )
            self.assertTrue(saved and os.path.isfile(saved))
            self.assertNotIn(":", os.path.basename(saved))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_snarxiv_empty_pool_and_idea_checker_upstream_fail(self):
        round_data = build_round([])
        self.assertTrue(round_data.get("empty"))
        self.assertEqual(round_data.get("options"), [])
        self.assertEqual(round_data.get("real_index"), -1)

        with patch("idea_checker.requests.get", side_effect=RuntimeError("net down")):
            res = check_idea_novelty_offline("Test novel sparse attention")
            self.assertTrue(res.get("upstream_unavailable"))
            self.assertIsNone(res.get("overlap_risk_score"))

    def test_social_buzz_hf_links_and_interleaving(self):
        links = build_paper_ecosystem_links("2501.12345", source="huggingface")
        self.assertIn("alphaxiv", links)
        self.assertIn("2501.12345", links["hf_papers"])

        hf_items = [
            {"paper_id": "2501.00001", "title": "HF 1", "source": "huggingface"},
            {"paper_id": "2501.00002", "title": "HF 2", "source": "huggingface"},
        ]
        em_items = [
            {"paper_id": "2501.00003", "title": "EM 1", "source": "emergentmind"},
            {"paper_id": "2501.00004", "title": "EM 2", "source": "emergentmind"},
        ]
        with patch("social_buzz.fetch_hf_daily_buzz", return_value=hf_items), \
             patch("social_buzz.fetch_emergent_mind_buzz", return_value=em_items):
            feed = get_social_buzz_feed(limit=4)
            sources = [item["source"] for item in feed["items"]]
            self.assertEqual(sources, ["huggingface", "emergentmind", "huggingface", "emergentmind"])
            self.assertIn("sources_status", feed)

    def test_notes_store_favorites_vs_reading_list(self):
        tmp = tempfile.mkdtemp(prefix="adp_notes_")
        try:
            store = NotesStore(os.path.join(tmp, "notes.json"))
            store.add_to_reading_list_24h("2501.00001", "Paper A")
            store.set_star("2501.00002", True)
            favs = store.list_favorites()
            self.assertEqual([f["paper_id"] for f in favs], ["2501.00002"])
            self.assertTrue(store.remove_favorite("2501.00002"))
            self.assertEqual(store.list_favorites(), [])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestV3CommentServiceHardening(unittest.TestCase):
    def _load_comment_app(self, db_path: str, admin_token: str):
        cs_path = os.path.join(os.path.dirname(PROJECT_ROOT), "comment-service", "app.py")
        os.environ["COMMENT_DB"] = db_path
        os.environ["COMMENT_ADMIN_TOKEN"] = admin_token
        mod_name = f"comment_service_app_test_{abs(hash((db_path, admin_token))) % 100000}"
        spec = importlib.util.spec_from_file_location(mod_name, cs_path)
        mod = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
        return mod.app

    def test_comment_service_security_and_integrity(self):
        tmp = tempfile.mkdtemp(prefix="adp_cs_")
        try:
            db_path = os.path.join(tmp, "comments.db")
            # 1. Weak default token returns 503
            app_weak = self._load_comment_app(db_path, "changeme")
            with TestClient(app_weak) as c_weak:
                r = c_weak.post("/api/v1/admin/refresh?token=changeme")
                self.assertEqual(r.status_code, 503)

            # 2. Strong token: query param rejected, header accepted
            strong_tok = "StrongAdminToken-2026-XYZ-998877"
            app_ok = self._load_comment_app(db_path, strong_tok)
            with TestClient(app_ok) as c:
                # Query param only -> 403
                self.assertEqual(c.post(f"/api/v1/admin/refresh?token={strong_tok}").status_code, 403)

                # Sync paper once, then attempt anonymous overwrite -> original title preserved
                r1 = c.post(
                    "/api/v1/papers/sync",
                    json={"edition": "ai", "papers": [{"id": "2501.99999", "title": "Original Title", "summary": "Orig"}]},
                )
                self.assertEqual(r1.status_code, 200)
                r2 = c.post(
                    "/api/v1/papers/sync",
                    json={"edition": "ai", "papers": [{"id": "2501.99999", "title": "Vandalized Title", "summary": "Spam"}]},
                )
                self.assertEqual(r2.status_code, 200)
                papers = c.get("/api/v1/papers?edition=ai").json()
                p_list = papers.get("items") or papers.get("papers") or []
                matched = [p for p in p_list if (p.get("paper_id") or p.get("id")) == "2501.99999"]
                self.assertTrue(matched)
                self.assertEqual(matched[0]["title"], "Original Title")

                # Post comment on paper A, then try replying to it under paper B -> 400
                cm_a = c.post(
                    "/api/v1/comments",
                    json={
                        "paper_id": "2501.99999",
                        "edition": "ai",
                        "nickname": "Alice",
                        "content": "Great proof",
                        "device_id": "dev-1",
                    },
                )
                self.assertEqual(cm_a.status_code, 200)
                cid = cm_a.json()["comment"]["id"]

                cm_cross = c.post(
                    "/api/v1/comments",
                    json={
                        "paper_id": "2501.88888",
                        "edition": "ai",
                        "nickname": "Bob",
                        "content": "Cross-paper hijack",
                        "parent_id": cid,
                        "device_id": "dev-2",
                    },
                )
                self.assertEqual(cm_cross.status_code, 400)

                # Duplicate report from same device_id should not inflate report count
                rep1 = c.post(f"/api/v1/comments/{cid}/report", json={"device_id": "dev-r1", "reason": "spam"})
                rep2 = c.post(f"/api/v1/comments/{cid}/report", json={"device_id": "dev-r1", "reason": "spam"})
                self.assertEqual(rep1.status_code, 200)
                self.assertEqual(rep2.status_code, 200)
                self.assertTrue(rep2.json().get("duplicate"))
                self.assertEqual(rep2.json().get("reports"), 1)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
