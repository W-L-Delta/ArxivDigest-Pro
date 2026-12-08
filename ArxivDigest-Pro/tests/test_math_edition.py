"""Unit tests for MathDigest-Pro (arXiv + Hexagon + Core Idea / Proof Highlights + Cross-WiFi Dashboard)."""
import json
import os
import shutil
import sys
import tempfile
import unittest

import yaml
from fastapi.testclient import TestClient

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT_DIR, "src"))

from download_hexagon_papers import parse_hexagon_html
from relevancy import enforce_math_scoring, stage1_filter_papers, stage2_deep_review_papers
from renderer import render_html_digest, render_markdown_digest
from web_dashboard import create_app


class MockLLMClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def complete_json(self, prompt, model, **kwargs):
        resp = self.responses[self.calls]
        self.calls += 1
        return resp


class TestMathEdition(unittest.TestCase):
    def test_parse_hexagon_html(self):
        sample_html = """
        <html><body>
          <article class="work-card">
            <span>hexagon:2612.00665v1</span>
            <span>math.DS — Dynamical Systems</span>
            <h3>Bergweiler and Rempe's Borel Complexity Problem Has a Negative Answer</h3>
            <div>Contributed by Dave Goel</div>
            <p>We answer Bergweiler and Rempe's Question 7.1 in the negative using an explicit hyperbolic-metric dip lemma.</p>
            <div>Author comments: GitHub: https://github.com/demo/escaping-set-borel</div>
            <div>A mix of human-written and AI-generated text</div>
            <a href="/works/2612.00665v1/pdf">PDF</a>
            <a href="/works/2612.00665v1">View work</a>
          </article>
        </body></html>
        """
        papers = parse_hexagon_html(sample_html)
        self.assertEqual(len(papers), 1)
        self.assertEqual(papers[0]["paper_id"], "hexagon:2612.00665")
        self.assertEqual(papers[0]["source"], "hexagon")
        self.assertEqual(papers[0]["subjects"], "math.DS")
        self.assertIn("github.com/demo/escaping-set-borel", papers[0]["comments"])
        self.assertIn("mix of human-written", papers[0]["provenance"])

    def test_fatal_flaw_guardrail_rejects_crank_paper(self):
        crank_review = {
            "title_zh": "欧氏空间是可数的",
            "abstract_zh": "声称任何欧氏空间都是可数集。",
            "core_idea": "试图证明不可数集可数。",
            "proof_highlights": [],
            "proof_summary": "逻辑错误。",
            "has_fatal_flaw": True,
            "rigor_note": "直接违背康托尔对角线定理。",
            "score_breakdown": {
                "core_idea_depth": 1.0,
                "proof_brilliance": 1.0,
                "rigor_credibility": 0.5,
                "relevance": 3.0,
            },
            "final_score": 3.1,
        }
        norm, passed, reason = enforce_math_scoring(crank_review, pass_threshold=3.0)
        self.assertFalse(passed)
        self.assertEqual(reason, "fatal_flaw")
        self.assertLess(norm["final_score"], 3.0)

    def test_math_pipeline_and_rendering(self):
        papers = [
            {
                "paper_id": "hexagon:2612.00666",
                "source": "hexagon",
                "main_page": "https://hexagonmath.org/works/2612.00666v1",
                "pdf": "https://hexagonmath.org/works/2612.00666v1/pdf",
                "title": "Lopez Sharp Threshold Problem for CMC Graphs Has a Negative Answer",
                "authors": "Dave Goel",
                "subjects": "math.AP",
                "comments": "Lean 4 formalization available",
                "provenance": "A mix of human-written and AI-generated text",
                "abstract": "We resolve Problem 4.1 completely in the negative via shifted-origin radial-graph projection.",
            }
        ]
        mock_client = MockLLMClient(
            [
                {"results": [{"paper_id": "hexagon:2612.00666", "stage1_score": 4.6, "keep": True, "brief_reason": "Major PDE problem"}]},
                {
                    "title_zh": "常平均曲率图锐利阈值问题的否定解",
                    "abstract_zh": "完全否定回答了 Lopez 的常平均曲率图狄利克雷问题阈值猜想。",
                    "core_idea": "构造满足全部三个圆盘界但无经典解的严格凸域，并建立单位圆盘附近的一阶可解性二分法。",
                    "proof_highlights": [
                        {"step_or_lemma": "偏移原点径向图投影", "insight": "仅用经典椭圆正则性即可证明不存在性，完全绕开几何测度论"},
                        {"step_or_lemma": "黄金比例余面积高度界", "insight": "将凸域面积保证阈值大幅提升 45.4%"},
                    ],
                    "proof_summary": "先通过正核恒等式刻画圆盘一阶形变的失解机制，再用余面积不等式与切片屏障给出正向存在界。",
                    "has_fatal_flaw": False,
                    "rigor_note": "核心分析与几何定理已在 Lean 4 形式化验证。",
                    "score_breakdown": {
                        "core_idea_depth": 4.5,
                        "proof_brilliance": 4.6,
                        "rigor_credibility": 4.3,
                        "relevance": 4.4,
                    },
                    "final_score": 4.5,
                },
            ]
        )
        cands = stage1_filter_papers(papers, "PDE与几何", mock_client)
        accepted, rejected = stage2_deep_review_papers(
            cands, "PDE与几何", "1.核心思想 2.证明亮点", mock_client, enable_fulltext=False, mode="math"
        )
        self.assertEqual(len(accepted), 1)
        self.assertEqual(len(rejected), 0)
        stats = {"fetched": 1, "fetched_arxiv": 0, "fetched_hexagon": 1, "stage1_kept": 1, "accepted": 1, "rejected_total": 0}
        html_out = render_html_digest(accepted, "2026-12-07", stats, ["math.AP"], mode="math")
        md_out = render_markdown_digest(accepted, "2026-12-07", stats, ["math.AP"], mode="math")
        self.assertIn("hexagon:2612.00666", html_out)
        self.assertIn("【核心思想】", html_out)
        self.assertIn("【证明亮点 / 关键引理】", html_out)
        self.assertIn("偏移原点径向图投影", md_out)

    def test_math_dashboard_cross_wifi_endpoints(self):
        tmp_dir = tempfile.mkdtemp(prefix="math_web_test_")
        try:
            cfg_path = os.path.join(tmp_dir, "config.yaml")
            shutil.copy2(os.path.join(ROOT_DIR, "config.math.yaml"), cfg_path)
            app = create_app(
                config_path=cfg_path,
                enable_scheduler=False,
                port=8080,
                dashboard_password="",
                edition="desktop_app",
            )
            client = TestClient(app)
            self.assertEqual(client.get("/").status_code, 200)
            self.assertEqual(client.get("/manifest.json").json()["short_name"], "MathDigest")
            info = client.get("/api/connect-info").json()
            self.assertEqual(info["mode"], "math")
            self.assertIn("tunnel", info)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
