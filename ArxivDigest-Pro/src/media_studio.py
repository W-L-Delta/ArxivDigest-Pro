"""
Media Studio
  1. Paper -> Academic Poster **PDF** (Paper2Poster-inspired 3-column layout, Pillow -> PDF).
  2. Paper -> Explainer Video: the connected LLM writes the storyboard AND we *collect the
     materials ourselves* (figures pulled out of the paper PDF, images from the arXiv HTML
     version, project/model-card images, related papers) and then assemble a real MP4 with
     Pillow + ffmpeg. No AI video generation is involved - it is pure video production.
"""
import io
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

import requests

from llm_client import LLMClient, is_placeholder_value

logger = logging.getLogger(__name__)


def _win_no_window() -> Dict[str, Any]:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}

DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
}

VIDEO_NARRATIVES = {
    "hook_30s": "30秒高能爆点版（3~4幕）：前3秒强悬念钩子，直给最炸裂的核心创新与结论。",
    "core_60s": "60秒核心拆解版（5幕）：钩子 → 核心痛点 → 实质改动/证明亮点 → 实验或定理结论 → 总结评分。",
    "deep_90s": "90秒深度硬核版（6幕）：增加方法对比、消融实验/关键引理细节与可复现性分析。",
    "roast_critic": "毒舌审稿人避坑版（5幕）：犀利拷问是否为模块拼接、指出实验漏洞或假设边界，最后给出公正评价。",
}

VIDEO_FOCUSES = {
    "innovation_vs_stitch": "重点拆解真正的新颖性与反拼接证据。",
    "math_proof": "重点讲清核心定理直觉、关键引理与证明亮点。",
    "experiments_sota": "重点对比 SOTA 指标、消融实验与算力代价。",
    "repro_code": "重点关注开源代码、模型权重与上手复现难度。",
}

VIDEO_TONES = {
    "energetic": "热血紧凑、短句高能，适合抖音/Reels 1.5x-2x 快节奏刷屏。",
    "calm_prof": "沉稳克制、学术干货风，逻辑层层递进。",
    "sharp_critic": "犀利幽默、直戳痛点，带一点顶会审稿人的吐槽感。",
}

VIDEO_THEMES = {
    "cyber_dark": {"bg": (15, 23, 42), "bg2": (2, 6, 23), "card": (30, 41, 59), "accent": (56, 189, 248), "sub": (2, 132, 199), "title": (255, 255, 255), "body": (226, 232, 240), "muted": (148, 163, 184)},
    "academic_minimal": {"bg": (248, 250, 252), "bg2": (226, 232, 240), "card": (255, 255, 255), "accent": (15, 23, 42), "sub": (30, 64, 175), "title": (15, 23, 42), "body": (51, 65, 85), "muted": (100, 116, 139)},
    "neon_stream": {"bg": (18, 9, 36), "bg2": (46, 16, 101), "card": (38, 20, 71), "accent": (232, 121, 249), "sub": (162, 28, 175), "title": (255, 255, 255), "body": (243, 232, 255), "muted": (192, 132, 252)},
    "math_chalkboard": {"bg": (19, 42, 33), "bg2": (6, 24, 18), "card": (29, 59, 47), "accent": (253, 224, 71), "sub": (21, 128, 61), "title": (254, 249, 195), "body": (220, 252, 231), "muted": (134, 239, 172)},
}

FONT_CANDIDATES = [
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/Supplemental/Songti.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
    "C:\\Windows\\Fonts\\msyh.ttc",
    "C:\\Windows\\Fonts\\msyhbd.ttc",
    "C:\\Windows\\Fonts\\simhei.ttf",
    "C:\\Windows\\Fonts\\simsun.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/arphic/uming.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


# --------------------------------------------------------------------------- fonts
def _load_font(size: int, bold: bool = False):
    from PIL import ImageFont

    candidates = list(FONT_CANDIDATES)
    if bold:
        candidates = [
            p for p in candidates if "Bold" in p or "bd" in p or "hei" in p.lower() or "PingFang" in p
        ] + candidates

    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _wrap_text(text: str, max_chars: int = 18) -> List[str]:
    """Wrap CJK/latin mixed text by visual width (CJK counts 1, latin counts 0.55)."""
    lines: List[str] = []
    buf = ""
    width = 0.0
    for ch in str(text):
        if ch == "\n":
            lines.append(buf.strip())
            buf, width = "", 0.0
            continue
        w = 1.0 if ord(ch) > 0x2E80 else 0.55
        if width + w > max_chars and buf:
            lines.append(buf.strip())
            buf, width = "", 0.0
        buf += ch
        width += w
    if buf.strip():
        lines.append(buf.strip())
    return lines


def _wrap_to_width(draw, text: str, font, max_px: int) -> List[str]:
    """Pixel-accurate wrapping (used by the poster)."""
    lines: List[str] = []
    for paragraph in str(text).split("\n"):
        buf = ""
        for ch in paragraph:
            trial = buf + ch
            if draw.textlength(trial, font=font) > max_px and buf:
                lines.append(buf)
                buf = ch
            else:
                buf = trial
        lines.append(buf)
    return lines


# --------------------------------------------------------------------------- poster (PDF)
def generate_academic_poster_pdf(paper: Dict[str, Any], output_dir: str) -> Dict[str, str]:
    """
    Render a 3-column academic poster and export it as a **PDF** (plus a PNG preview).

    Returns {"pdf_path": ..., "png_path": ..., "filename": ..., "png_filename": ...}
    """
    from PIL import Image, ImageDraw

    media_dir = os.path.join(output_dir, "media")
    os.makedirs(media_dir, exist_ok=True)
    safe_id = re.sub(r"[^a-zA-Z0-9._\-]", "_", str(paper.get("paper_id", "paper")))
    png_path = os.path.join(media_dir, f"poster_{safe_id}.png")
    pdf_path = os.path.join(media_dir, f"poster_{safe_id}.pdf")

    W, H = 2480, 1754           # A3 landscape @ ~200 dpi
    img = Image.new("RGB", (W, H), (241, 245, 249))
    draw = ImageDraw.Draw(img)

    is_math = bool(paper.get("core_idea") or paper.get("proof_highlights"))
    header_rgb = (30, 27, 75) if is_math else (15, 23, 42)
    accent_rgb = (79, 70, 229) if is_math else (2, 132, 199)

    # Header
    draw.rectangle([0, 0, W, 250], fill=header_rgb)
    f_title = _load_font(58, bold=True)
    f_sub = _load_font(30)
    f_badge = _load_font(56, bold=True)
    f_badge_s = _load_font(24)

    title_lines = _wrap_to_width(draw, str(paper.get("title", "Untitled Paper")), f_title, W - 760)[:3]
    y = 34
    for ln in title_lines:
        draw.text((60, y), ln, fill=(255, 255, 255), font=f_title)
        y += 70
    zh = str(paper.get("title_zh") or "")
    authors = str(paper.get("authors", ""))[:120]
    draw.text((60, 200), f"{zh}   |   {authors}".strip(" |")[:120], fill=(203, 213, 225), font=f_sub)

    # Score badge
    reviewed = paper.get("final_score") is not None
    draw.rounded_rectangle(
        [W - 400, 40, W - 60, 210], radius=26, fill=(5, 150, 105) if reviewed else (100, 116, 139)
    )
    score_txt = f"{float(paper.get('final_score', 0.0) or 0.0):.1f}" if reviewed else "未评审"
    f_score = f_badge if reviewed else _load_font(40, bold=True)
    tw = draw.textlength(score_txt, font=f_score)
    draw.text((W - 230 - tw / 2, 58 if reviewed else 74), score_txt, fill=(255, 255, 255), font=f_score)
    if reviewed:
        draw.text((W - 300, 138), "/ 5.0", fill=(209, 250, 229), font=f_badge_s)
    src_txt = f"{str(paper.get('source', 'arxiv')).upper()} · {paper.get('paper_id', '')}"
    draw.text((W - 380, 176), src_txt[:34], fill=(209, 250, 229), font=f_badge_s)

    col_top = 290
    col_h = H - col_top - 60
    col_w = (W - 120 - 2 * 40) / 3
    col_x = [60, 60 + col_w + 40, 60 + 2 * (col_w + 40)]

    def draw_column(x: float, heading: str, blocks: List[Tuple[str, str]]) -> None:
        draw.rounded_rectangle([x, col_top, x + col_w, col_top + col_h], radius=26, fill=(255, 255, 255), outline=(203, 213, 225), width=2)
        draw.rounded_rectangle([x, col_top, x + col_w, col_top + 78], radius=26, fill=accent_rgb)
        draw.rectangle([x, col_top + 40, x + col_w, col_top + 78], fill=accent_rgb)
        draw.text((x + 28, col_top + 20), heading, fill=(255, 255, 255), font=_load_font(34, bold=True))

        f_h = _load_font(28, bold=True)
        f_b = _load_font(25)
        cy = col_top + 100
        max_w = int(col_w - 56)
        for label, body in blocks:
            if cy > col_top + col_h - 40:
                break
            if not str(body).strip():
                continue  # never print a heading with nothing under it
            if label:
                draw.text((x + 28, cy), label, fill=accent_rgb, font=f_h)
                cy += 40
            for ln in _wrap_to_width(draw, body, f_b, max_w):
                if cy > col_top + col_h - 40:
                    break
                draw.text((x + 28, cy), ln, fill=(30, 41, 59), font=f_b)
                cy += 34
            cy += 16

    res = paper.get("resources") or {}

    # Column 1 — background + core idea
    col1: List[Tuple[str, str]] = [
        ("【摘要】", str(paper.get("abstract_zh") or paper.get("abstract") or "")),
    ]
    if is_math:
        col1.append(("【核心思想】", str(paper.get("core_idea", ""))))
    else:
        col1.append(("【核心总结】", str(paper.get("summary", ""))))
    if paper.get("innovation_core_points"):
        col1.append(("【创新的核心点】", "\n".join(f"• {p}" for p in paper["innovation_core_points"])))
    draw_column(col_x[0], "1. 研究背景与核心思想", col1)

    # Column 2 — method decomposition / proof highlights
    col2: List[Tuple[str, str]] = []
    if is_math:
        for h in (paper.get("proof_highlights") or [])[:5]:
            col2.append((f"• {h.get('step_or_lemma', '亮点')}", str(h.get("insight", ""))))
        if not col2:
            col2.append(("", "详见原文证明章节。"))
    else:
        for m in (paper.get("method_modules") or [])[:5]:
            col2.append(
                (
                    f"• {m.get('module_name', '')}（源自 {m.get('source_paper', '')}）",
                    str(m.get("analysis", "")),
                )
            )
        if not col2:
            col2.append(("", "详见原文方法章节。"))
    draw_column(col_x[1], "2. 证明思路亮点" if is_math else "2. 方法模块拆解与溯源", col2)

    # Column 3 — verdict, solidity, stitching, scoring, resources
    col3: List[Tuple[str, str]] = []
    if is_math:
        col3.append(("【证明总结】", str(paper.get("proof_summary", ""))))
        if paper.get("rigor_note"):
            col3.append(("【严谨度】", str(paper["rigor_note"])))
    else:
        col3.append(("【实质改动判定】", str(paper.get("substantive_change_verdict", ""))))

    if paper.get("solidity_note"):
        col3.append(("【是否 solid】", ("是 — " if paper.get("is_solid") else "否 — ") + str(paper["solidity_note"])))
    if paper.get("stitching_note"):
        col3.append(
            ("【是否工程拼接】", ("是 — " if paper.get("is_engineering_stitching") else "否 — ") + str(paper["stitching_note"]))
        )
    if paper.get("scoring_rubric"):
        col3.append(("【评分机制】", str(paper["scoring_rubric"])))

    bd = paper.get("score_breakdown") or {}
    if bd:
        col3.append(("【评分细分】", "  ".join(f"{k}={v}" for k, v in bd.items())))

    col3.append(("【配套资源】", "\n".join(
        [f"PDF: {res.get('pdf_url') or paper.get('pdf', '')}"]
        + [f"主页: {paper.get('main_page', '')}"]
        + [f"代码: {u}" for u in (res.get("code_urls") or [])[:2]]
        + [f"权重: {u}" for u in (res.get("weight_urls") or [])[:2]]
        + [f"项目: {u}" for u in (res.get("project_urls") or [])[:2]]
    )))
    if not reviewed:
        col3.append(
            ("【评审状态】", "本篇尚未经过 AI 深度评审，因此没有评分机制 / 创新核心点 / 是否 solid / "
                             "是否工程拼接 结论。配置 API Key 后在 App 内点击「深度评审」再生成海报即可补全。")
        )
    draw_column(col_x[2], "3. 结论判定与配套资源", col3)

    png_tmp = f"{png_path}.{uuid.uuid4().hex[:6]}.tmp.png"
    pdf_tmp = f"{pdf_path}.{uuid.uuid4().hex[:6]}.tmp.pdf"
    img.save(png_tmp, "PNG")
    img.convert("RGB").save(pdf_tmp, "PDF", resolution=200.0)
    os.replace(png_tmp, png_path)
    os.replace(pdf_tmp, pdf_path)
    return {
        "pdf_path": pdf_path,
        "png_path": png_path,
        "filename": os.path.basename(pdf_path),
        "png_filename": os.path.basename(png_path),
    }


# --------------------------------------------------------------------------- material collection
def _past_deadline(deadline: float) -> bool:
    return deadline > 0 and time.monotonic() >= deadline


def _socket_timeout(timeout: int, deadline: float) -> float:
    """Clamp a per-socket timeout so a single request can never outlive the overall budget."""
    if deadline <= 0:
        return float(timeout)
    return max(1.0, min(float(timeout), deadline - time.monotonic()))


def _download_binary(url: str, dest: str, timeout: int = 20, deadline: float = 0.0) -> bool:
    """
    Download `url` to `dest`. `timeout` bounds each socket read, while `deadline` is a hard
    wall-clock cap: a server that trickles bytes forever must not stall the video pipeline.
    """
    if _past_deadline(deadline):
        return False
    try:
        resp = requests.get(
            url, headers=DEFAULT_HEADERS, timeout=_socket_timeout(timeout, deadline), stream=True
        )
        resp.raise_for_status()
        with open(dest, "wb") as f:
            for chunk in resp.iter_content(chunk_size=16384):
                if _past_deadline(deadline):
                    raise TimeoutError("material download budget exhausted")
                if chunk:
                    f.write(chunk)
        return os.path.getsize(dest) > 1024
    except Exception as err:
        logger.debug("download failed %s: %s", url, err)
        if os.path.exists(dest):
            try:
                os.remove(dest)
            except OSError:
                pass
        return False


def _extract_pdf_figures(
    pdf_path: str, out_dir: str, max_figures: int = 8, deadline: float = 0.0
) -> List[Dict[str, str]]:
    """Pull embedded images out of the paper PDF (the highest-value material for a video)."""
    figures: List[Dict[str, str]] = []
    try:
        from pypdf import PdfReader
    except ImportError:
        return figures

    try:
        reader = PdfReader(pdf_path)
    except Exception as err:
        logger.debug("PDF open failed: %s", err)
        return figures

    for page_idx, page in enumerate(reader.pages[:14]):
        if _past_deadline(deadline):
            break
        try:
            images = list(page.images)
        except Exception:
            continue
        for img_obj in images:
            if len(figures) >= max_figures or _past_deadline(deadline):
                return figures
            try:
                data = img_obj.data
                if not data or len(data) < 8000:      # skip tiny icons
                    continue
                ext = (img_obj.name or "fig.png").rsplit(".", 1)[-1].lower()
                if ext not in ("png", "jpg", "jpeg"):
                    ext = "png"
                dest = os.path.join(out_dir, f"pdffig_{len(figures):02d}.{ext}")
                with open(dest, "wb") as f:
                    f.write(data)
                # Validate with Pillow and skip degenerate images
                try:
                    from PIL import Image

                    with Image.open(dest) as im:
                        im.verify()
                    with Image.open(dest) as im2:
                        if im2.width < 120 or im2.height < 120:
                            os.remove(dest)
                            continue
                except Exception:
                    if os.path.exists(dest):
                        os.remove(dest)
                    continue
                cap = f"论文图（PDF 第 {page_idx + 1} 页）"
                figures.append({"path": dest, "kind": "paper_figure", "caption": cap, "label": cap, "source": "paper_pdf"})
            except Exception as err:
                logger.debug("figure extract failed: %s", err)
    return figures


def _extract_html_images(
    page_url: str, out_dir: str, prefix: str, max_images: int = 6, deadline: float = 0.0
) -> List[Dict[str, str]]:
    figures: List[Dict[str, str]] = []
    if _past_deadline(deadline):
        return figures
    try:
        from bs4 import BeautifulSoup

        resp = requests.get(page_url, headers=DEFAULT_HEADERS, timeout=_socket_timeout(20, deadline))
        if resp.status_code != 200:
            return figures
        soup = BeautifulSoup(resp.text, "html.parser")
    except Exception as err:
        logger.debug("html image scan failed %s: %s", page_url, err)
        return figures

    base = re.match(r"^(https?://[^/]+)", page_url)
    base_url = base.group(1) if base else ""

    candidates: List[Tuple[str, str]] = []
    for img in soup.find_all("img"):
        src = str(img.get("src") or img.get("data-src") or "").strip()
        if not src or src.startswith("data:"):
            continue
        if src.startswith("//"):
            src = "https:" + src
        elif src.startswith("/"):
            src = base_url + src
        elif not src.startswith("http"):
            continue
        alt = re.sub(r"\s+", " ", str(img.get("alt") or ""))[:120]
        candidates.append((src, alt))
        if len(candidates) >= max_images * 3:
            break

    for src, alt in candidates:
        if len(figures) >= max_images or _past_deadline(deadline):
            break
        ext = "png"
        m = re.search(r"\.(png|jpe?g|webp)(?:\?|$)", src, re.I)
        if m:
            ext = m.group(1).lower().replace("jpeg", "jpg")
        dest = os.path.join(out_dir, f"{prefix}_{len(figures):02d}.{ext}")
        if not _download_binary(src, dest, timeout=10, deadline=deadline):
            continue
        try:
            from PIL import Image

            with Image.open(dest) as im:
                im.verify()
            with Image.open(dest) as im2:
                if im2.width < 160 or im2.height < 120:
                    os.remove(dest)
                    continue
        except Exception:
            if os.path.exists(dest):
                os.remove(dest)
            continue
        cap = alt or "论文/项目配图"
        figures.append({"path": dest, "kind": "web_image", "caption": cap, "label": cap, "source": page_url})
    return figures


def collect_video_materials(
    paper: Dict[str, Any],
    output_dir: str,
    max_materials: int = 10,
    budget_seconds: float = 45.0,
) -> List[Dict[str, str]]:
    """
    Gather the raw materials for the explainer video:
      1. figures embedded in the paper PDF,
      2. images from the arXiv HTML version,
      3. images from the project page / code repo / model card.

    `budget_seconds` caps the whole collection so the UI never hangs on a slow network;
    whatever has been gathered by the deadline is used.
    """
    deadline = time.monotonic() + max(5.0, float(budget_seconds))

    def out_of_time() -> bool:
        return time.monotonic() >= deadline

    media_dir = os.path.join(output_dir, "media")
    assets_dir = os.path.join(
        media_dir,
        f"assets_{re.sub(r'[^a-zA-Z0-9._-]', '_', str(paper.get('paper_id', 'paper')))}_{uuid.uuid4().hex[:6]}",
    )
    os.makedirs(assets_dir, exist_ok=True)

    materials: List[Dict[str, str]] = []
    res = paper.get("resources") or {}

    # 1) paper PDF figures
    pdf_url = res.get("pdf_url") or paper.get("pdf")
    if pdf_url and not out_of_time():
        tmp_pdf = os.path.join(assets_dir, "paper.pdf")
        if _download_binary(pdf_url, tmp_pdf, timeout=25, deadline=deadline):
            materials.extend(
                _extract_pdf_figures(tmp_pdf, assets_dir, max_figures=max_materials, deadline=deadline)
            )

    # 2) arXiv HTML figures
    html_url = paper.get("html_url") or (f"https://arxiv.org/html/{paper['paper_id']}" if paper.get("paper_id") else "")
    if html_url and len(materials) < max_materials and not out_of_time():
        materials.extend(
            _extract_html_images(html_url, assets_dir, "htmlfig", max_images=4, deadline=deadline)
        )

    # 3) project / code / weights pages
    extra_pages = list(res.get("project_urls") or []) + list(res.get("code_urls") or [])[:1] + list(res.get("weight_urls") or [])[:1]
    for page_url in extra_pages:
        if len(materials) >= max_materials or out_of_time():
            break
        materials.extend(
            _extract_html_images(page_url, assets_dir, "webfig", max_images=3, deadline=deadline)
        )

    return materials[:max_materials]


# --------------------------------------------------------------------------- storyboard
VIDEO_SCRIPT_PROMPT = """你是一位 B 站 / 抖音百万粉硬核科技与数学科普导演。
请根据【AI 个性化视频定制要求】，把下面这篇论文改写成【解说短视频】分镜脚本，并且**必须充分使用我们为你搜集到的素材图片**。

【AI 个性化导演要求】
- 叙事节奏与幕数：{narrative_desc}
- 内容侧重点：{focus_desc}
- 解说口吻：{tone_desc}
- 字幕风格：{subtitle_desc}
- 用户额外自定义导演提示词：{custom_prompt}

【严格要求】
1. 严禁编造论文未给出的数字、定理或结论。
2. 每一幕如果适合配图，必须从下方【可用素材】里选一个 index 填到 "figure" 字段；没有合适素材时填 -1。
3. 严格输出合法 JSON：
{
  "video_title": "吸睛的短视频标题（20字以内）",
  "scenes": [
    {
      "headline": "屏幕大标题（12字以内）",
      "bullets": ["卡片要点1（20字内）", "卡片要点2（20字内）"],
      "narration": "口语化配音旁白与底部字幕（35-70字）",
      "figure": 0
    }
  ]
}

【可用素材】
{materials_block}

【论文素材】
{paper_material}
"""


def _collect_paper_material(paper: Dict[str, Any]) -> str:
    lines = [
        f"Title: {paper.get('title', '')} ({paper.get('title_zh', '')})",
        f"Score: {paper.get('final_score', '')}/5.0",
        f"Abstract: {paper.get('abstract_zh') or paper.get('abstract', '')}",
    ]
    for key, label in (
        ("summary", "Summary"),
        ("core_idea", "Core Idea"),
        ("proof_summary", "Proof Summary"),
        ("substantive_change_verdict", "Substantive Change"),
        ("solidity_note", "Is it solid?"),
        ("stitching_note", "Is it engineering stitching?"),
        ("scoring_rubric", "Scoring rubric"),
    ):
        if paper.get(key):
            lines.append(f"{label}: {paper[key]}")
    if paper.get("innovation_core_points"):
        lines.append("Innovation core points: " + "; ".join(paper["innovation_core_points"]))
    if paper.get("method_modules"):
        mods = "; ".join(
            f"{m.get('module_name')} (from {m.get('source_paper')}, {m.get('modification_level')})"
            for m in paper["method_modules"]
        )
        lines.append(f"Method Modules: {mods}")
    if paper.get("proof_highlights"):
        hl = "; ".join(f"{h.get('step_or_lemma')}: {h.get('insight')}" for h in paper["proof_highlights"])
        lines.append(f"Proof Highlights: {hl}")
    return "\n".join(lines)


def generate_video_storyboard(
    paper: Dict[str, Any],
    llm_client: LLMClient,
    model: str = "gpt-4o-mini",
    narrative: str = "core_60s",
    focus: str = "innovation_vs_stitch",
    voice_tone: str = "energetic",
    subtitle_style: str = "highlight_bar",
    custom_prompt: str = "",
    materials: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """Generate a personalized short-video storyboard via the connected LLM."""
    sub_map = {
        "highlight_bar": "高亮色块字幕条，重点词醒目",
        "minimal_clean": "极简干净学术字幕",
        "bilingual": "中英双语关键术语对照字幕",
    }
    materials = materials or []
    if materials:
        materials_block = "\n".join(
            f"- index {i}: {m.get('caption', '')}（来源：{m.get('source', '')}）" for i, m in enumerate(materials)
        )
    else:
        materials_block = "（本次没有搜集到可用图片素材，所有幕 figure 一律填 -1）"

    prompt = (
        VIDEO_SCRIPT_PROMPT.replace("{narrative_desc}", VIDEO_NARRATIVES.get(narrative, VIDEO_NARRATIVES["core_60s"]))
        .replace("{focus_desc}", VIDEO_FOCUSES.get(focus, VIDEO_FOCUSES["innovation_vs_stitch"]))
        .replace("{tone_desc}", VIDEO_TONES.get(voice_tone, VIDEO_TONES["energetic"]))
        .replace("{subtitle_desc}", sub_map.get(subtitle_style, sub_map["highlight_bar"]))
        .replace("{custom_prompt}", custom_prompt.strip() or "无额外要求，保持节奏紧凑、画面信息清晰。")
        .replace("{materials_block}", materials_block)
        .replace("{paper_material}", _collect_paper_material(paper))
    )
    data = llm_client.complete_json(
        prompt=prompt,
        model=model,
        system_prompt="You are a science short-video director. Always output strictly valid JSON.",
        temperature=0.5,
        max_tokens=2200,
    )
    scenes = []
    for s in data.get("scenes") or []:
        if not isinstance(s, dict):
            continue
        try:
            fig = int(s.get("figure", -1))
        except (TypeError, ValueError):
            fig = -1
        if fig < 0 or fig >= len(materials):
            fig = -1
        scenes.append(
            {
                "headline": str(s.get("headline", "")).strip() or "核心亮点",
                "bullets": [str(b).strip() for b in (s.get("bullets") or []) if str(b).strip()][:3],
                "narration": str(s.get("narration", "")).strip(),
                "figure": fig,
            }
        )
    return {
        "video_title": str(data.get("video_title") or paper.get("title_zh") or paper.get("title", "论文速览")),
        "scenes": scenes[:6],
    }


def build_fallback_storyboard(
    paper: Dict[str, Any], materials: Optional[List[Dict[str, str]]] = None
) -> Dict[str, Any]:
    """
    Deterministic storyboard used when the LLM is unavailable. The video is pure editing of
    self-collected materials, so the paper's own fields are enough to cut a watchable clip.
    """
    materials = materials or []
    title = str(paper.get("title_zh") or paper.get("title") or "论文速览").strip()
    abstract = str(paper.get("abstract_zh") or paper.get("abstract") or "").strip()
    sentences = [s.strip() for s in re.split(r"(?<=[.!?。！？])\s+", abstract) if s.strip()]

    def chunk(text: str, limit: int = 120) -> List[str]:
        text = text.strip()
        return [text[i : i + limit] for i in range(0, len(text), limit)] if text else []

    scenes: List[Dict[str, Any]] = [
        {
            "headline": title[:60] or "今日论文",
            "bullets": [str(paper.get("source", "arxiv")).upper() + " · " + str(paper.get("paper_id", ""))],
            "narration": title,
            "figure": -1,
        }
    ]

    points = [str(x).strip() for x in (paper.get("innovation_core_points") or []) if str(x).strip()]
    if points:
        scenes.append(
            {
                "headline": "创新的核心点",
                "bullets": points[:3],
                "narration": "；".join(points[:3]),
                "figure": 0 if materials else -1,
            }
        )

    body = " ".join(sentences[:3]) or abstract
    for i, part in enumerate(chunk(body, 140)[:2]):
        scenes.append(
            {
                "headline": "核心内容" if i == 0 else "继续解读",
                "bullets": [],
                "narration": part,
                "figure": (i + 1) if i + 1 < len(materials) else -1,
            }
        )

    solid = str(paper.get("solidity_note") or "").strip()
    stitching = str(paper.get("stitching_note") or "").strip()
    if solid or stitching:
        scenes.append(
            {
                "headline": "是否 solid / 是否工程拼接",
                "bullets": [b for b in (solid[:60], stitching[:60]) if b],
                "narration": " ".join(b for b in (solid, stitching) if b)[:300],
                "figure": (len(materials) - 1) if materials else -1,
            }
        )

    res = paper.get("resources") or {}
    links = (res.get("project_urls") or []) + (res.get("code_urls") or []) + (res.get("weight_urls") or [])
    scenes.append(
        {
            "headline": "论文与代码链接",
            "bullets": [str(u) for u in links[:3]] or [str(paper.get("main_page") or paper.get("pdf") or "")],
            "narration": "论文主页、代码与模型权重链接已附在描述中。",
            "figure": -1,
        }
    )

    return {"video_title": title[:60] or "论文速览", "scenes": scenes[:6]}


# --------------------------------------------------------------------------- TTS (optional)
def _synthesize_narration(lines: List[str], out_dir: str, voice: str = "alloy") -> List[Optional[str]]:
    """Best-effort narration via the connected OpenAI-compatible endpoint. Never raises."""
    if is_placeholder_value(os.getenv("OPENAI_API_KEY", "")):
        return [None] * len(lines)
    paths: List[Optional[str]] = []
    try:
        from openai import OpenAI
    except ImportError:
        return [None] * len(lines)

    try:
        client = OpenAI(timeout=20)
    except Exception:
        return [None] * len(lines)

    for i, text in enumerate(lines):
        dest = os.path.join(out_dir, f"vo_{i:02d}.mp3")
        try:
            resp = client.audio.speech.create(model="tts-1", voice=voice, input=text[:1200])
            with open(dest, "wb") as f:
                f.write(resp.read())
            paths.append(dest if os.path.getsize(dest) > 512 else None)
        except Exception as err:
            logger.debug("TTS unavailable for scene %s: %s", i, err)
            err_s = str(err).lower()
            if any(k in err_s for k in ("401", "403", "404", "not found", "unsupported", "invalid_api_key")):
                paths.extend([None] * (len(lines) - len(paths)))
                break
            paths.append(None)
    return paths


def _probe_duration(path: str) -> float:
    try:
        out = subprocess.check_output(
            [
                "ffprobe", "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", path,
            ],
            text=True,
            timeout=15,
            **_win_no_window(),
        ).strip()
        return float(out)
    except Exception:
        return 0.0


# --------------------------------------------------------------------------- render
def render_explainer_video(
    paper: Dict[str, Any],
    storyboard: Dict[str, Any],
    output_dir: str,
    materials: Optional[List[Dict[str, str]]] = None,
    speed: float = 1.5,
    style: str = "cyber_dark",
    aspect_ratio: str = "9:16",
    voice_over: bool = False,
    voice: str = "alloy",
) -> str:
    """
    Assemble the final MP4 from the storyboard + collected materials (Pillow frames + ffmpeg).
    Returns the MP4 path, or "" when ffmpeg/Pillow are unavailable.
    """
    if shutil.which("ffmpeg") is None:
        logger.warning("ffmpeg not found; cannot render video.")
        return ""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        logger.warning("Pillow not installed; cannot render video.")
        return ""

    scenes = storyboard.get("scenes") or []
    if not scenes:
        return ""
    materials = materials or []

    media_dir = os.path.join(output_dir, "media")
    os.makedirs(media_dir, exist_ok=True)
    safe_id = re.sub(r"[^a-zA-Z0-9._\-]", "_", str(paper.get("paper_id", "paper")))
    out_mp4 = os.path.join(media_dir, f"short_{safe_id}.mp4")

    tmp_dir = tempfile.mkdtemp(prefix="adp_vid_")
    try:
        theme = VIDEO_THEMES.get(style, VIDEO_THEMES["cyber_dark"])
        is_land = aspect_ratio == "16:9"
        W, H = (1920, 1080) if is_land else (1080, 1920)

        f_head = _load_font(64 if is_land else 58, bold=True)
        f_body = _load_font(38 if is_land else 36)
        f_sub = _load_font(34 if is_land else 36, bold=True)
        f_small = _load_font(26 if is_land else 26)
        f_tag = _load_font(24)

        base_dur = max(2.6, round(6.0 / max(0.8, min(speed, 2.5)), 2))

        narration_paths = (
            _synthesize_narration([s.get("narration", "") for s in scenes], tmp_dir, voice=voice)
            if voice_over
            else [None] * len(scenes)
        )
        has_any_audio = any(p and os.path.isfile(p) for p in narration_paths)
        score_raw = paper.get("final_score")
        score_label = f"{float(score_raw):.1f}/5.0" if score_raw is not None and score_raw != "" else "未评审"

        segment_paths: List[str] = []
        for idx, sc in enumerate(scenes, start=1):
            img = Image.new("RGB", (W, H), theme["bg"])
            draw = ImageDraw.Draw(img)

            # soft vertical gradient
            for yy in range(0, H, 8):
                t = yy / max(1, H - 1)
                col = tuple(int(theme["bg"][k] * (1 - t) + theme["bg2"][k] * t) for k in range(3))
                draw.rectangle([0, yy, W, yy + 8], fill=col)

            # top tag
            tag_h = 78 if is_land else 96
            draw.rounded_rectangle([60, 60 if is_land else 90, W - 60, 60 + tag_h if is_land else 90 + tag_h], radius=26, fill=theme["card"])
            draw.text(
                (96, 78 if is_land else 112),
                f"ArxivDigest-Pro · 第 {idx}/{len(scenes)} 幕 · {score_label}",
                fill=theme["accent"],
                font=f_tag,
            )

            # headline
            y = 190 if is_land else 260
            for ln in _wrap_text(sc.get("headline", ""), 26 if is_land else 15):
                draw.text((80, y), ln, fill=theme["title"], font=f_head)
                y += 78

            # figure + bullets card
            card_top = y + 26
            card_bottom = (H - 250) if is_land else (H - 470)
            draw.rounded_rectangle([60, card_top, W - 60, card_bottom], radius=32, fill=theme["card"])

            fig_idx = sc.get("figure", -1)
            fig_img = None
            if isinstance(fig_idx, int) and 0 <= fig_idx < len(materials):
                try:
                    with Image.open(materials[fig_idx]["path"]) as raw:
                        fig_img = raw.convert("RGB")
                except Exception:
                    fig_img = None

            inner_x, inner_y = 100, card_top + 44
            inner_w, inner_h = W - 200, card_bottom - card_top - 88

            if fig_img is not None and inner_h > 120:
                # Coordinates are strictly (x1, y1, x2, y2)
                if is_land:
                    fig_w_box = int(inner_w * 0.52)
                    fig_h_box = max(40, inner_h - 36)
                    fig_box = (inner_x, inner_y, inner_x + fig_w_box, inner_y + fig_h_box)
                    txt_x = inner_x + int(inner_w * 0.56)
                    txt_w = int(inner_w * 0.44)
                else:
                    fig_w_box = inner_w
                    fig_h_box = max(40, int(inner_h * 0.52))
                    fig_box = (inner_x, inner_y, inner_x + fig_w_box, inner_y + fig_h_box)
                    txt_x = inner_x
                    txt_w = inner_w
                fw = fig_box[2] - fig_box[0]
                fh = fig_box[3] - fig_box[1]
                if fw > 20 and fh > 20:
                    scale = min(fw / fig_img.width, fh / fig_img.height)
                    nw, nh = max(1, int(fig_img.width * scale)), max(1, int(fig_img.height * scale))
                    fig_resized = fig_img.resize((nw, nh), Image.LANCZOS)
                    img.paste(fig_resized, (fig_box[0] + (fw - nw) // 2, fig_box[1] + (fh - nh) // 2))
                    draw = ImageDraw.Draw(img)
                    cap = str(materials[fig_idx].get("caption", ""))[:38]
                    if cap:
                        draw.text((fig_box[0], fig_box[3] + 6), cap, fill=theme["muted"], font=f_small)
                by = (fig_box[3] + 44) if not is_land else inner_y
            else:
                txt_x = inner_x
                txt_w = inner_w
                by = inner_y

            for b in sc.get("bullets") or []:
                for ln in _wrap_text(f"• {b}", 36 if is_land else 19):
                    if by > card_bottom - 50:
                        break
                    draw.text((txt_x, by), ln, fill=theme["body"], font=f_body)
                    by += 52
                by += 12

            # subtitle bar
            sub_top = card_bottom + 24
            sub_bot = H - 70
            draw.rounded_rectangle([50, sub_top, W - 50, sub_bot], radius=26, fill=theme["sub"])
            sy = sub_top + 30
            max_lines = 4 if is_land else 5
            for ln in _wrap_text(sc.get("narration", ""), 44 if is_land else 21)[:max_lines]:
                draw.text((86, sy), ln, fill=(255, 255, 255), font=f_sub)
                sy += 50

            # progress bar
            draw.rounded_rectangle([50, H - 46, W - 50, H - 34], radius=6, fill=theme["card"])
            prog_w = int((W - 100) * (idx / len(scenes)))
            draw.rounded_rectangle([50, H - 46, 50 + max(12, prog_w), H - 34], radius=6, fill=theme["accent"])

            frame_png = os.path.join(tmp_dir, f"frame_{idx}.png")
            img.save(frame_png)

            audio_path = narration_paths[idx - 1] if idx - 1 < len(narration_paths) else None
            seg_mp4 = os.path.join(tmp_dir, f"seg_{idx}.mp4")
            if audio_path and os.path.isfile(audio_path):
                dur = max(base_dur, _probe_duration(audio_path) + 0.4)
                cmd = [
                    "ffmpeg", "-y", "-loop", "1", "-i", frame_png, "-i", audio_path,
                    "-t", str(round(dur, 2)),
                    "-vf", "fps=24,format=yuv420p",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "160k", "-shortest",
                    seg_mp4,
                ]
            elif has_any_audio:
                # Keep uniform video+audio streams across segments so concat -c copy never fails
                cmd = [
                    "ffmpeg", "-y", "-loop", "1", "-i", frame_png,
                    "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
                    "-t", str(base_dur),
                    "-vf", "fps=24,format=yuv420p",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "160k", "-shortest",
                    seg_mp4,
                ]
            else:
                cmd = [
                    "ffmpeg", "-y", "-loop", "1", "-i", frame_png,
                    "-t", str(base_dur),
                    "-vf", "fps=24,format=yuv420p",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    seg_mp4,
                ]
            subprocess.run(
                cmd,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=90,
                **_win_no_window(),
            )
            segment_paths.append(seg_mp4)

        concat_txt = os.path.join(tmp_dir, "concat.txt")
        with open(concat_txt, "w", encoding="utf-8") as f:
            for p in segment_paths:
                safe_p = p.replace("\\", "/").replace("'", "'\\''")
                f.write(f"file '{safe_p}'\n")

        tmp_out = f"{out_mp4}.{uuid.uuid4().hex[:6]}.tmp.mp4"
        subprocess.run(
            ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", concat_txt, "-c", "copy", tmp_out],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=90,
            **_win_no_window(),
        )
        os.replace(tmp_out, out_mp4)
        return out_mp4
    except Exception as err:
        logger.warning("Explainer video render failed: %s", err)
        return ""
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
