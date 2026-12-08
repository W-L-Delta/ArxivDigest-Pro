"""Regression tests for security fixes, offline KaTeX rendering, unified dual-mode, and galaxy performance."""
import os
import shutil
import sys
import tempfile
import time
import unittest

from fastapi.testclient import TestClient

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from galaxy import build_galaxy
from web_dashboard import create_app


class TestSecurityAndKatex(unittest.TestCase):
    def setUp(self):
        self._env_backup = dict(os.environ)
        for k in ("EMAIL_TO", "TO_EMAIL", "SMTP_USER", "SMTP_USERNAME", "SMTP_PASS", "SMTP_PASSWORD", "OPENAI_BASE_URL", "OPENAI_API_KEY"):
            os.environ.pop(k, None)
        self.tmp_dir = tempfile.mkdtemp(prefix="adp_sec_test_")
        self.cfg_path = os.path.join(self.tmp_dir, "config.yaml")
        shutil.copy2(os.path.join(ROOT_DIR, "config.yaml"), self.cfg_path)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env_backup)
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_tunnel_proxy_headers_cannot_bypass_auth(self):
        app = create_app(
            config_path=self.cfg_path,
            enable_scheduler=False,
            port=8080,
            dashboard_password="s3cr3t-password",
        )
        # Simulate traffic coming from a local cloudflared reverse proxy (client=("127.0.0.1", ...))
        proxy_client = TestClient(app, client=("127.0.0.1", 50000))
        tunnel_headers = {
            "Host": "random-slug.trycloudflare.com",
            "CF-Connecting-IP": "203.0.113.42",
            "X-Forwarded-For": "203.0.113.42",
        }

        # 1. Must require authentication even though TCP peer is 127.0.0.1
        au = proxy_client.get("/api/auth-status", headers=tunnel_headers)
        self.assertEqual(au.status_code, 200)
        self.assertTrue(au.json()["auth_required"])
        self.assertFalse(au.json()["authenticated"])
        self.assertFalse(au.json()["is_local_pc"])

        # 2. Protected APIs must return 401 before login
        self.assertEqual(proxy_client.get("/api/config", headers=tunnel_headers).status_code, 401)
        self.assertEqual(proxy_client.get("/api/remote-auth", headers=tunnel_headers).status_code, 401)
        self.assertEqual(
            proxy_client.post("/api/open-url", json={"url": "https://example.com"}, headers=tunnel_headers).status_code,
            401,
        )

        # 3. Direct local request (127.0.0.1, localhost Host, no proxy headers) is allowed
        local_headers = {"Host": "127.0.0.1:8080"}
        self.assertEqual(proxy_client.get("/api/config", headers=local_headers).status_code, 200)
        self.assertEqual(proxy_client.get("/api/remote-auth", headers=local_headers).status_code, 200)

        # 4. After valid remote login, regular APIs succeed, but PC-only endpoints stay 403
        login_res = proxy_client.post(
            "/api/login", json={"password": "s3cr3t-password", "email": ""}, headers=tunnel_headers
        )
        self.assertEqual(login_res.status_code, 200)
        self.assertEqual(proxy_client.get("/api/config", headers=tunnel_headers).status_code, 200)
        self.assertEqual(proxy_client.get("/api/remote-auth", headers=tunnel_headers).status_code, 403)
        self.assertEqual(
            proxy_client.post("/api/open-url", json={"url": "https://example.com"}, headers=tunnel_headers).status_code,
            403,
        )

    def test_login_rate_limiting(self):
        app = create_app(
            config_path=self.cfg_path,
            enable_scheduler=False,
            port=8080,
            dashboard_password="right-password",
        )
        client = TestClient(app)
        hdrs = {"X-Forwarded-For": "198.51.100.77"}
        for _ in range(10):
            r = client.post("/api/login", json={"password": "wrong"}, headers=hdrs)
            self.assertEqual(r.status_code, 401)
        r_blocked = client.post("/api/login", json={"password": "right-password"}, headers=hdrs)
        self.assertEqual(r_blocked.status_code, 429)

    def test_non_ascii_password_can_log_in(self):
        """A Chinese passcode must log in, not blow up with a 500.

        hmac.compare_digest() raises ``TypeError`` when either *str* holds
        non-ASCII characters, so the login route used to explode for every
        Chinese passcode. Regression guard for that.
        """
        passcode = "我的论文助手2026"
        app = create_app(
            config_path=self.cfg_path,
            enable_scheduler=False,
            port=8080,
            dashboard_password=passcode,
        )
        client = TestClient(app)
        # Remote branch: a direct-local request skips auth entirely, so pretend
        # to come through the tunnel and make sure compare_digest runs.
        remote_headers = {"Host": "random-slug.trycloudflare.com", "CF-Connecting-IP": "203.0.113.9"}

        ok = client.post("/api/login", json={"password": passcode, "email": ""}, headers=remote_headers)
        self.assertEqual(ok.status_code, 200)

        bad = client.post("/api/login", json={"password": "另一个错误口令", "email": ""}, headers=remote_headers)
        self.assertEqual(bad.status_code, 401)

        # A passcode that merely shares bytes with the real one must not pass.
        near = client.post("/api/login", json={"password": passcode + "x", "email": ""}, headers=remote_headers)
        self.assertEqual(near.status_code, 401)

    def test_gmail_callback_escapes_xss(self):
        app = create_app(
            config_path=self.cfg_path,
            enable_scheduler=False,
            port=8080,
            dashboard_password="",
        )
        client = TestClient(app)
        res = client.get("/api/gmail/callback", params={"error": "<script>alert(1)</script>"})
        self.assertEqual(res.status_code, 200)
        self.assertNotIn("<script>", res.text)
        self.assertIn("&lt;script&gt;", res.text)

    def test_env_settings_blocks_newline_injection(self):
        app = create_app(
            config_path=self.cfg_path,
            enable_scheduler=False,
            port=8080,
            dashboard_password="",
        )
        client = TestClient(app)
        r = client.post(
            "/api/env-settings",
            json={
                "openai_base_url": "https://api.example.com/v1\nINJECTED_KEY=pwned",
                "email_to": "user@example.com\r\nEVIL=1",
            },
        )
        self.assertEqual(r.status_code, 200)
        with open(os.path.join(self.tmp_dir, ".env"), encoding="utf-8") as fh:
            env_text = fh.read()
        for line in env_text.splitlines():
            self.assertFalse(line.startswith("INJECTED_KEY="))
            self.assertFalse(line.startswith("EVIL="))

    def test_katex_assets_and_slim_html(self):
        app = create_app(
            config_path=self.cfg_path,
            enable_scheduler=False,
            port=8080,
            dashboard_password="",
        )
        client = TestClient(app)

        # 1. Main UI references local KaTeX and is slim (wallpapers extracted from inline base64)
        home = client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertIn("/assets/katex/katex.min.css", home.text)
        self.assertIn("/assets/katex/katex.min.js", home.text)
        self.assertIn("katex.renderToString", home.text)
        self.assertLess(len(home.content), 260_000)

        # 2. Local KaTeX assets & extracted wallpapers are served properly
        self.assertEqual(client.get("/assets/katex/katex.min.js").status_code, 200)
        self.assertEqual(client.get("/assets/katex/katex.min.css").status_code, 200)
        self.assertEqual(client.get("/assets/katex/fonts/KaTeX_Main-Regular.woff2").status_code, 200)
        self.assertEqual(client.get("/assets/wp_pc_forest.jpg").status_code, 200)

        # 3. Path traversal is rejected
        self.assertIn(client.get("/assets/../config.yaml").status_code, (400, 404))

    def test_dual_mode_switch_via_config_api(self):
        app = create_app(
            config_path=self.cfg_path,
            enable_scheduler=False,
            port=8080,
            dashboard_password="",
        )
        client = TestClient(app)
        self.assertEqual(client.get("/api/config").json()["mode"], "standard")
        res = client.post(
            "/api/config",
            json={
                "mode": "math",
                "sources": ["arxiv", "hexagon"],
                "categories": ["math.AG", "math.AP"],
                "interest": "Algebraic geometry & PDEs",
            },
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(client.get("/api/config").json()["mode"], "math")
        self.assertEqual(client.get("/manifest.json").json()["short_name"], "MathDigest")

    def test_galaxy_spatial_grid_performance(self):
        papers = [
            {
                "paper_id": f"2612.{i:05d}",
                "title": f"Paper {i}",
                "abstract": "Test abstract",
                "subjects": f"cs.{['AI', 'LG', 'CV', 'CL', 'RO'][i % 5]}",
            }
            for i in range(500)
        ]
        t0 = time.monotonic()
        g = build_galaxy(papers, relax_iterations=30)
        elapsed = time.monotonic() - t0
        self.assertEqual(len(g["nodes"]), 500)
        self.assertLess(elapsed, 3.0)


if __name__ == "__main__":
    unittest.main()
