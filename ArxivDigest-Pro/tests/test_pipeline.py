"""Offline unit & end-to-end mock tests for ArxivDigest-Pro (including Web Dashboard, Mobile PWA & PC Sync)."""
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

from arxiv_taxonomy import normalize_categories
from download_new_papers import parse_arxiv_new_html
from llm_client import extract_json_object
from prompt_configurator import parse_user_prompt_to_config
from relevancy import (
    enforce_anti_stitching_and_scoring,
    stage1_filter_papers,
    stage2_deep_review_papers,
)
from renderer import render_html_digest, render_markdown_digest
from resource_finder import classify_resource_urls, enrich_paper_resources, extract_urls_from_text
from web_dashboard import create_app


class MockLLMClient:
    """Deterministic mock LLM client for offline pipeline verification."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def complete_json(self, prompt, model, **kwargs):
        resp = self.responses[self.calls]
        self.calls += 1
        return resp


class TestArxivDigestPro(unittest.TestCase):
    def test_normalize_categories(self):
        cats = normalize_categories(["Artificial Intelligence", "cs.LG", "cv", "cs.ai", "stat.ML"])
        self.assertEqual(cats, ["cs.AI", "cs.LG", "cs.CV", "stat.ML"])

    def test_extract_json_object_with_fences(self):
        raw = 'Here is the review:\n```json\n{"final_score": 4.2, "is_pure_stitching": false}\n```'
        parsed = extract_json_object(raw)
        self.assertEqual(parsed["final_score"], 4.2)
        self.assertFalse(parsed["is_pure_stitching"])

    def test_parse_arxiv_new_html(self):
        sample_html = """
        <html><body><div id="content">
          <h3>New submissions</h3>
          <dl>
            <dt><a title="Abstract" href="/abs/2612.01234">arXiv:2612.01234</a></dt>
            <dd>
              <div class="list-title mathjax">Title: Geometric Flow World Models</div>
              <div class="list-authors">Authors: Alice Smith, Bob Lee</div>
              <div class="list-comments">Comments: Code at https://github.com/org/geo-world, Weights at https://huggingface.co/org/geo-world-7b</div>
              <div class="list-subjects">Subjects: Computer Vision and Pattern Recognition (cs.CV)</div>
              <p class="mathjax">We propose a new geometric operator for 3D world modeling.</p>
            </dd>
          </dl>
        </div></body></html>
        """
        papers = parse_arxiv_new_html(sample_html)
        self.assertEqual(len(papers), 1)
        self.assertEqual(papers[0]["paper_id"], "2612.01234")
        self.assertIn("github.com/org/geo-world", papers[0]["comments"])

    def test_resource_extraction_and_classification(self):
        text = (
            "Code: https://github.com/lab/my-model.git, "
            "Checkpoints: https://huggingface.co/lab/my-model-7b and "
            "https://modelscope.cn/models/lab/my-model-7b, "
            "Project page: https://lab.github.io/my-model/."
        )
        urls = extract_urls_from_text(text)
        classified = classify_resource_urls(urls)
        self.assertEqual(classified["code_urls"], ["https://github.com/lab/my-model"])
        self.assertEqual(
            classified["weight_urls"],
            [
                "https://huggingface.co/lab/my-model-7b",
                "https://modelscope.cn/models/lab/my-model-7b",
            ],
        )
        self.assertEqual(classified["project_urls"], ["https://lab.github.io/my-model"])

    def test_hard_anti_stitching_guardrail_overrides_generous_llm_score(self):
        sneaky_stitching_review = {
            "title_zh": "融合A与B的多模态框架",
            "abstract_zh": "将现有模型A和损失B拼在一起。",
            "summary": "简单组合已有模块。",
            "method_modules": [
                {
                    "module_name": "Visual Encoder",
                    "source_paper": "SigLIP (Zhai et al., 2023)",
                    "modification_level": "verbatim_reuse",
                    "analysis": "直接冻结使用",
                },
                {
                    "module_name": "Fusion Head",
                    "source_paper": "Cross-Attention (Vaswani et al., 2017)",
                    "modification_level": "minor_adaptation",
                    "analysis": "仅调整投影维度",
                },
            ],
            "is_pure_stitching": False,
            "substantive_change_verdict": "结合了两个模块",
            "score_breakdown": {
                "novelty": 3.5,
                "authenticity_rigor": 4.0,
                "relevance": 4.2,
                "impact_clarity": 3.6,
            },
            "final_score": 3.8,
        }
        norm, passed, reason = enforce_anti_stitching_and_scoring(
            sneaky_stitching_review, pass_threshold=3.0
        )
        self.assertFalse(passed)
        self.assertEqual(reason, "pure_stitching")
        self.assertTrue(norm["is_pure_stitching"])
        self.assertLess(norm["final_score"], 3.0)

    def test_substantive_innovation_passes_and_renders_with_resources(self):
        papers = [
            {
                "paper_id": "2612.00001",
                "main_page": "https://arxiv.org/abs/2612.00001",
                "pdf": "https://arxiv.org/pdf/2612.00001.pdf",
                "title": "Pullback-Metric Flow Matching for World Models",
                "authors": "A. Researcher, B. Scientist",
                "comments": "Code: https://github.com/demo/pm-flow | Weights: https://huggingface.co/demo/pm-flow-3b",
                "subjects": "cs.LG; cs.RO",
                "abstract": "We derive a pullback-metric flow matching objective on Riemannian manifolds.",
            },
            {
                "paper_id": "2612.00002",
                "main_page": "https://arxiv.org/abs/2612.00002",
                "pdf": "https://arxiv.org/pdf/2612.00002.pdf",
                "title": "LoRA + FlashAttention + GRPO for General Chat",
                "authors": "C. Stitcher",
                "comments": "",
                "subjects": "cs.CL",
                "abstract": "We combine LoRA, FlashAttention, and GRPO with standard hyperparameters.",
            },
        ]

        mock_client = MockLLMClient(
            [
                {
                    "results": [
                        {"paper_id": "2612.00001", "stage1_score": 4.5, "keep": True, "brief_reason": "Highly relevant"},
                        {"paper_id": "2612.00002", "stage1_score": 3.4, "keep": True, "brief_reason": "Potentially relevant"},
                    ]
                },
                {
                    "title_zh": "面向世界模型的拉回度量流匹配",
                    "abstract_zh": "提出在黎曼流形上的拉回度量流匹配目标函数，显著降低长程预测漂移。",
                    "summary": "针对欧氏流匹配在物理关节流形上失真的痛点，推导闭式拉回度量流匹配并验证零样本迁移。",
                    "method_modules": [
                        {
                            "module_name": "Causal DiT Backbone",
                            "source_paper": "DiT (Peebles & Xie, 2023)",
                            "modification_level": "verbatim_reuse",
                            "analysis": "沿用标准因果 DiT 主干网络",
                        },
                        {
                            "module_name": "Pullback-Metric Flow Objective",
                            "source_paper": "Original / 本文原创（突破 Lipman et al., 2023 欧氏流匹配假设）",
                            "modification_level": "substantive_innovation",
                            "analysis": "推导了关节流形上的拉回度量测地线速度场，并给出收敛性证明",
                        },
                    ],
                    "is_pure_stitching": False,
                    "substantive_change_verdict": "【有实质改动】核心流匹配目标函数在非欧流形几何上做了实质数学重构，非简单拼接。",
                    "score_breakdown": {
                        "novelty": 4.4,
                        "authenticity_rigor": 4.2,
                        "relevance": 4.6,
                        "impact_clarity": 4.0,
                    },
                    "final_score": 4.3,
                },
                {
                    "title_zh": "LoRA 与 GRPO 的常规组合微调",
                    "abstract_zh": "将已有 LoRA、FlashAttention 与 GRPO 组合用于对话微调。",
                    "summary": "工程组合已有组件，无新机制。",
                    "method_modules": [
                        {
                            "module_name": "PEFT Adapter",
                            "source_paper": "LoRA (Hu et al., 2021)",
                            "modification_level": "verbatim_reuse",
                            "analysis": "直接套用标准 LoRA",
                        },
                        {
                            "module_name": "RL Objective",
                            "source_paper": "GRPO (Shao et al., 2024)",
                            "modification_level": "verbatim_reuse",
                            "analysis": "直接复用 GRPO 目标函数",
                        },
                    ],
                    "is_pure_stitching": True,
                    "substantive_change_verdict": "【纯模块拼接/PASS】所有模块均为已有技术直接组合，无实质改动。",
                    "score_breakdown": {
                        "novelty": 1.8,
                        "authenticity_rigor": 3.0,
                        "relevance": 3.0,
                        "impact_clarity": 2.5,
                    },
                    "final_score": 2.4,
                },
            ]
        )

        candidates = stage1_filter_papers(papers, "世界模型与架构创新", mock_client)
        accepted, rejected = stage2_deep_review_papers(
            candidates=candidates,
            interest="世界模型与架构创新",
            extra_requirements="纯拼接直接 Pass",
            llm_client=mock_client,
            pass_threshold=3.0,
            top_k=10,
            enable_fulltext=False,
        )
        self.assertEqual(len(accepted), 1)
        self.assertEqual(len(rejected), 1)

        enriched = [
            enrich_paper_resources(p, enable_remote_lookup=False, download_pdf=False)
            for p in accepted
        ]
        self.assertEqual(
            enriched[0]["resources"]["code_urls"], ["https://github.com/demo/pm-flow"]
        )
        self.assertEqual(
            enriched[0]["resources"]["weight_urls"],
            ["https://huggingface.co/demo/pm-flow-3b"],
        )

        stats = {
            "fetched": 2,
            "stage1_kept": 2,
            "accepted": 1,
            "rejected_stitching": 1,
            "rejected_low_score": 0,
        }
        html_out = render_html_digest(enriched, "2026-12-07", stats, ["cs.LG", "cs.RO"])
        md_out = render_markdown_digest(enriched, "2026-12-07", stats, ["cs.LG", "cs.RO"])
        self.assertIn("https://github.com/demo/pm-flow", html_out)
        self.assertIn("https://huggingface.co/demo/pm-flow-3b", html_out)
        self.assertIn("https://arxiv.org/pdf/2612.00001.pdf", html_out)
        self.assertIn("论文代码", md_out)
        self.assertIn("模型权重", md_out)

    def test_prompt_configurator(self):
        mock_client = MockLLMClient(
            [
                {
                    "categories": ["cs.CR", "cs.AI", "cs.LG"],
                    "interest": "1. AI安全与对齐（越狱防御、表征工程）\n2. 排除纯密码学硬件实现",
                    "extra_requirements": "拆解模块并溯源，纯拼接直接 Pass",
                    "top_k": 10,
                    "pass_threshold": 3.0,
                    "change_summary": "已切换为 AI 安全与对齐方向",
                }
            ]
        )
        base_cfg = {
            "categories": ["cs.CV"],
            "interest": "旧兴趣",
            "extra_requirements": "旧要求",
            "pipeline": {"top_k": 10, "pass_threshold": 3.0},
            "llm": {"config_model": "gpt-4o-mini"},
        }
        updated, summary = parse_user_prompt_to_config(
            "帮我改成关注 AI 安全与大模型对齐，排除硬件密码学", base_cfg, mock_client
        )
        self.assertEqual(updated["categories"], ["cs.CR", "cs.AI", "cs.LG"])
        self.assertIn("AI安全", updated["interest"])
        self.assertIn("AI 安全", summary)

    def test_web_dashboard_pwa_auth_and_phone_pc_sync(self):
        tmp_dir = tempfile.mkdtemp(prefix="arxiv_web_test_")
        try:
            out_dir = os.path.join(tmp_dir, "outputs")
            os.makedirs(out_dir, exist_ok=True)
            cfg_path = os.path.join(tmp_dir, "config.yaml")
            with open(os.path.join(ROOT_DIR, "config.yaml"), "r", encoding="utf-8") as f:
                cfg = yaml.safe_load(f)
            cfg["output"]["dir"] = out_dir
            with open(cfg_path, "w", encoding="utf-8") as f:
                yaml.safe_dump(cfg, f, allow_unicode=True)

            with open(os.path.join(out_dir, "digest_2026-12-07.html"), "w", encoding="utf-8") as f:
                f.write("<html><body>Sample Digest</body></html>")
            with open(os.path.join(out_dir, "rejected_2026-12-07.json"), "w", encoding="utf-8") as f:
                json.dump([{"paper_id": "2612.99999", "is_pure_stitching": True, "final_score": 2.3}], f)

            app = create_app(
                config_path=cfg_path,
                enable_scheduler=False,
                port=8080,
                dashboard_password="my-secret-password",
                edition="desktop_app",
            )
            client = TestClient(app)

            self.assertEqual(client.get("/").status_code, 200)
            self.assertEqual(client.get("/manifest.json").json()["display"], "standalone")
            self.assertEqual(client.get("/sw.js").status_code, 200)
            self.assertEqual(client.get("/icon.svg").status_code, 200)

            self.assertEqual(client.get("/api/config").status_code, 401)
            self.assertEqual(
                client.post("/api/login", json={"password": "my-secret-password"}).status_code, 200
            )

            # Test Phone -> PC real-time view sync
            r_sync = client.post(
                "/api/pc/sync-view",
                json={"tab": "digest", "date": "2026-12-07", "source": "mobile"},
            )
            self.assertEqual(r_sync.status_code, 200)
            sync_state = client.get("/api/sync-state").json()
            self.assertEqual(sync_state["edition"], "desktop_app")
            self.assertEqual(sync_state["sync_event"]["type"], "sync_view")
            self.assertEqual(sync_state["sync_event"]["payload"]["date"], "2026-12-07")

            # Missing PDF returns clean 404
            r_pdf = client.post("/api/pc/open-pdf", json={"date": "2026-12-07", "filename": "missing.pdf"})
            self.assertEqual(r_pdf.status_code, 404)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)


    def test_notes_buzz_and_idea_checker(self):
        from idea_checker import check_idea_novelty
        from notes_store import NotesStore
        from social_buzz import build_paper_ecosystem_links

        # 1. Ecosystem deep links
        links = build_paper_ecosystem_links("2612.01234", "arxiv")
        self.assertEqual(links["alphaxiv"], "https://www.alphaxiv.org/abs/2612.01234")
        self.assertEqual(links["emergent_mind"], "https://www.emergentmind.com/papers/2612.01234")
        self.assertEqual(links["cool_papers"], "https://papers.cool/arxiv/2612.01234")
        self.assertEqual(links["connected_papers"], "https://www.connectedpapers.com/main/2612.01234")

        # 2. Notes & comments persistence
        tmp_dir = tempfile.mkdtemp(prefix="notes_test_")
        try:
            store = NotesStore(os.path.join(tmp_dir, "notes.json"))
            store.save_note("2612.01234", "关键推导在附录 B")
            store.toggle_star("2612.01234")
            c = store.add_comment("2612.01234", "我", "消融实验很扎实")
            rec = store.get_paper_record("2612.01234")
            self.assertTrue(rec["starred"])
            self.assertIn("附录 B", rec["note"])
            self.assertEqual(len(rec["comments"]), 1)
            self.assertTrue(store.delete_comment("2612.01234", c["id"]))
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

        # 3. snarXiv fake-paper round
        from snarxiv_game import build_round, generate_fake_paper

        fake = generate_fake_paper(flavour="ai", seed=7)
        self.assertTrue(fake["title"])
        self.assertTrue(fake["abstract"])
        rnd = build_round(
            [{"paper_id": "2612.01234", "title": "Riemannian Flow Matching", "abstract": "flow matching on manifolds", "authors": "A. Author", "main_page": "https://arxiv.org/abs/2612.01234"}],
            flavour="ai",
            seed=11,
        )
        self.assertEqual(len(rnd["options"]), 2)
        self.assertIn(rnd["real_index"], (0, 1))

        # 4. Idea novelty checker
        mock_idea = MockLLMClient([
            {"queries": ["pullback metric flow matching world model"]},
            {
                "overlap_risk_score": 35,
                "verdict": "中低撞车风险，尚未见结合解析连杆掩码的同类工作",
                "closest_papers": [{
                    "paper_id": "2601.11111",
                    "title": "Riemannian Flow Matching",
                    "url": "https://arxiv.org/abs/2601.11111",
                    "their_approach": "在一般流形上做流匹配",
                    "overlap_with_idea": "同用非欧流匹配",
                    "key_difference": "未结合双臂具身碰撞掩码",
                }],
                "differentiation_advice": ["突出解析连杆接触约束带来的物理一致性提升"],
            },
        ])
        res = check_idea_novelty(
            "拉回度量流匹配+解析连杆掩码世界模型",
            mock_idea,
            preloaded_candidates=[{
                "paper_id": "2601.11111",
                "title": "Riemannian Flow Matching",
                "year": "2026",
                "url": "https://arxiv.org/abs/2601.11111",
                "connected_papers_url": "https://www.connectedpapers.com/main/2601.11111",
                "abstract": "Flow matching on manifolds.",
            }],
        )
        self.assertEqual(res["overlap_risk_score"], 35)
        self.assertEqual(res["closest_papers"][0]["connected_papers_url"], "https://www.connectedpapers.com/main/2601.11111")


    def test_poster_pdf_short_video_and_24h_reading_list(self):
        from media_studio import generate_academic_poster_pdf, generate_video_storyboard
        from notes_store import NotesStore

        tmp_dir = tempfile.mkdtemp(prefix="media_test_")
        try:
            paper = {
                "paper_id": "2612.00777",
                "source": "arxiv",
                "title": "Pullback-Metric Flow Matching for World Models",
                "title_zh": "面向世界模型的拉回度量流匹配",
                "authors": "A. Researcher, B. Scientist",
                "final_score": 4.4,
                "abstract_zh": "提出在黎曼流形上的拉回度量流匹配目标函数。",
                "summary": "显著降低长程世界模型预测漂移。",
                "substantive_change_verdict": "【有实质改动】核心流匹配目标函数重构。",
                "method_modules": [
                    {"module_name": "Pullback Flow", "source_paper": "Original", "modification_level": "substantive_innovation", "analysis": "非欧流形测地线速度场"}
                ],
                "resources": {"pdf_url": "https://arxiv.org/pdf/2612.00777.pdf", "code_urls": ["https://github.com/demo/pm-flow"]},
            }
            # 1. Real .pdf + .png academic poster generation
            poster = generate_academic_poster_pdf(paper, tmp_dir)
            self.assertTrue(os.path.isfile(poster["pdf_path"]))
            self.assertTrue(os.path.isfile(poster["png_path"]))
            self.assertGreater(os.path.getsize(poster["pdf_path"]), 10000)

            # 2. 5-scene vertical short video storyboard
            mock_vid = MockLLMClient([{
                "video_title": "30秒看懂非欧世界模型",
                "scenes": [
                    {"headline": "痛点：长程漂移", "bullets": ["欧氏假设失真"], "narration": "传统世界模型为什么预测越久越飘？"},
                    {"headline": "核心：拉回度量", "bullets": ["黎曼流形测地线"], "narration": "这篇论文直接把流匹配搬到了关节流形上。"},
                ],
            }])
            sb = generate_video_storyboard(paper, mock_vid)
            self.assertEqual(len(sb["scenes"]), 2)

            # 3. 24-hour PaperSwipe reading list
            store = NotesStore(os.path.join(tmp_dir, "notes.json"))
            store.add_to_reading_list_24h("2612.00777", paper["title_zh"], "https://arxiv.org/abs/2612.00777", 4.4)
            active = store.get_active_reading_list_24h()
            self.assertEqual(len(active), 1)
            self.assertGreater(active[0]["remaining_hours"], 23.0)
            self.assertTrue(store.remove_from_reading_list_24h("2612.00777"))
            self.assertEqual(len(store.get_active_reading_list_24h()), 0)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)


class TestAntiStitchingGuardrailEdgeCases(unittest.TestCase):
    """Regression guards for malformed / ambiguous LLM output hitting the guardrail.

    The guardrail trusts whatever the reviewer model returns, so it has to stay
    correct when that output is sloppy: string booleans, near-synonym labels,
    prose in a field that should be an object, or a verdict worded differently
    from the two phrasings the prompt suggests.
    """

    HIGH = {"novelty": 4.6, "authenticity_rigor": 4.6, "relevance": 4.6, "impact_clarity": 4.6}

    def _review(self, **overrides):
        review = {"score_breakdown": dict(self.HIGH), "final_score": 4.6}
        review.update(overrides)
        return review

    def test_engineering_stitching_wording_is_caught(self):
        """Every natural way of saying "this is stitched" must trip the cap."""
        verdicts = (
            "【纯模块拼接/PASS】所有模块均为已有技术组合。",
            "【纯工程拼接/PASS】",
            "工程拼接：A 模型 + B 注意力 + C 损失。",
            "本质上是模块拼装，没有机理级改动。",
            "缝合怪，各模块直接照搬。",
        )
        for verdict in verdicts:
            with self.subTest(verdict=verdict):
                norm, passed, reason = enforce_anti_stitching_and_scoring(
                    self._review(substantive_change_verdict=verdict), 3.0
                )
                self.assertFalse(passed)
                self.assertEqual(reason, "pure_stitching")
                self.assertTrue(norm["is_pure_stitching"])
                self.assertLessEqual(norm["final_score"], 2.8)

    def test_negated_verdict_is_not_treated_as_stitching(self):
        """A verdict that *denies* stitching must not be read as evidence of it."""
        verdicts = (
            "并非纯模块拼接，提出了新的训练目标。",
            "不是工程拼接，核心机制有实质改动。",
            "非纯拼接：注意力结构被重写。",
            "【有实质改动】非简单拼接。",
        )
        for verdict in verdicts:
            with self.subTest(verdict=verdict):
                norm, passed, reason = enforce_anti_stitching_and_scoring(
                    self._review(substantive_change_verdict=verdict), 3.0
                )
                self.assertTrue(passed, f"{verdict!r} flagged as stitching ({reason})")
                self.assertFalse(norm["is_pure_stitching"])

    def test_string_booleans_are_honoured(self):
        """`bool("false")` is True -- a string flag must not invert the verdict."""
        norm, passed, reason = enforce_anti_stitching_and_scoring(
            self._review(
                is_pure_stitching="false",
                is_engineering_stitching="false",
                is_solid="false",
                substantive_change_verdict="【有实质改动】",
                method_modules=[
                    {
                        "module_name": "自定义采样器",
                        "source_paper": "Original / 本文原创",
                        "modification_level": "substantive_innovation",
                    }
                ],
            ),
            3.0,
        )
        self.assertTrue(passed, reason)
        self.assertFalse(norm["is_pure_stitching"])
        self.assertFalse(norm["is_solid"])

    def test_near_synonym_modification_level_counts_as_innovation(self):
        """`substantive` is an unambiguous synonym and must not be downgraded."""
        for level in ("substantive", "Novel", "original work", "SUBSTANTIVE-INNOVATION"):
            with self.subTest(level=level):
                norm, passed, reason = enforce_anti_stitching_and_scoring(
                    self._review(
                        substantive_change_verdict="【有实质改动】",
                        method_modules=[{"module_name": "m", "modification_level": level}],
                    ),
                    3.0,
                )
                self.assertTrue(passed, f"{level!r} was downgraded ({reason})")
                self.assertEqual(norm["method_modules"][0]["modification_level"], "substantive_innovation")

    def test_unknown_modification_level_stays_conservative(self):
        """An unrecognised label must not become evidence of innovation."""
        norm, passed, _ = enforce_anti_stitching_and_scoring(
            self._review(method_modules=[{"module_name": "m", "modification_level": "weird_label"}]),
            3.0,
        )
        self.assertFalse(passed)
        self.assertEqual(norm["method_modules"][0]["modification_level"], "minor_adaptation")

    def test_non_dict_score_breakdown_does_not_crash(self):
        """Prose in score_breakdown used to raise AttributeError and drop the paper."""
        norm, passed, _ = enforce_anti_stitching_and_scoring(
            self._review(score_breakdown="novelty 4.2, rigor 4.0", final_score=4.2), 3.0
        )
        self.assertAlmostEqual(norm["final_score"], 4.2, places=1)
        self.assertTrue(passed)
        self.assertEqual(set(norm["score_breakdown"]), {"novelty", "authenticity_rigor", "relevance", "impact_clarity"})

    def test_non_finite_scores_do_not_become_top_marks(self):
        """min(5.0, nan) is 5.0, so a NaN used to clamp to the best possible score."""
        nan = float("nan")
        norm, passed, _ = enforce_anti_stitching_and_scoring(
            {
                "score_breakdown": {"novelty": nan, "authenticity_rigor": nan, "relevance": nan, "impact_clarity": nan},
                "final_score": nan,
            },
            3.0,
        )
        self.assertLessEqual(norm["final_score"], 0.1)
        self.assertFalse(passed)

    def test_math_mode_string_flags_are_honoured(self):
        from relevancy import enforce_math_scoring

        norm, passed, reason = enforce_math_scoring(
            {
                "has_fatal_flaw": "false",
                "is_engineering_stitching": "false",
                "score_breakdown": {
                    "core_idea_depth": 4.6,
                    "proof_brilliance": 4.6,
                    "rigor_credibility": 4.6,
                    "relevance": 4.6,
                },
                "final_score": 4.6,
            },
            3.0,
        )
        self.assertTrue(passed, reason)
        self.assertFalse(norm["has_fatal_flaw"])

    def test_math_mode_tolerates_non_dict_breakdown(self):
        from relevancy import enforce_math_scoring

        norm, _passed, _reason = enforce_math_scoring(
            {"score_breakdown": ["not", "a", "dict"], "final_score": 4.0}, 3.0
        )
        self.assertEqual(set(norm["score_breakdown"]), {"core_idea_depth", "proof_brilliance", "rigor_credibility", "relevance"})


if __name__ == "__main__":
    unittest.main()
