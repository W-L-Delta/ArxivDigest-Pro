"""Render reviewed papers into an email-safe HTML digest and a Markdown digest.

Every card answers the questions the user explicitly requires in both the App and the
email push:

  * PDF 原文（并注明是否已作为附件随邮件发送）
  * 论文主页 / 项目主页
  * 模型权重链接
  * 论文代码链接
  * 评分机制（权重 + 每个维度给分理由）
  * 创新的核心点在哪
  * 是否 solid
  * 是不是工程拼接

The module is edition aware: ``mode="math"`` renders the math rubric and proof
highlights, ``mode="standard"`` renders the AI rubric and method-module provenance.
"""
import html
from typing import Any, Dict, List, Optional

LEVEL_BADGES = {
    "substantive_innovation": ("实质改动 / 原创", "#0f766e", "#ccfbf1"),
    "minor_adaptation": ("微调适配", "#92400e", "#fef3c7"),
    "verbatim_reuse": ("已有技术复用", "#475569", "#f1f5f9"),
}

STANDARD_DIMENSIONS = [
    ("novelty", "创新与实质改动", 0.40),
    ("authenticity_rigor", "真实性与严谨度", 0.25),
    ("relevance", "兴趣匹配", 0.20),
    ("impact_clarity", "影响力与清晰度", 0.15),
]

MATH_DIMENSIONS = [
    ("core_idea_depth", "核心思想深度", 0.35),
    ("proof_brilliance", "证明亮点", 0.35),
    ("rigor_credibility", "严谨可信度", 0.20),
    ("relevance", "兴趣匹配", 0.10),
]

DEFAULT_RUBRIC_STANDARD = (
    "5 分制小数评分：创新与实质改动 ×0.40 + 真实性与严谨度 ×0.25 + 兴趣匹配 ×0.20 "
    "+ 影响力与清晰度 ×0.15；最终分 = (加权分 + 模型总评) / 2。"
    "凡判定为纯模块拼接（所有模块均为已有技术复用/微调）代码层强制封顶 ≤2.8 并直接 Pass；"
    "低于及格线一律 Pass。"
)

DEFAULT_RUBRIC_MATH = (
    "5 分制小数评分：核心思想深度 ×0.35 + 证明亮点 ×0.35 + 严谨可信度 ×0.20 + 兴趣匹配 ×0.10；"
    "最终分 = (加权分 + 模型总评) / 2。存在致命逻辑硬伤强制封顶 ≤2.2 并直接 Pass。"
)


def _score_color(score: float) -> str:
    if score >= 4.2:
        return "#047857"
    if score >= 3.5:
        return "#0369a1"
    return "#b45309"


def _dimensions(mode: str) -> List[Any]:
    return MATH_DIMENSIONS if mode == "math" else STANDARD_DIMENSIONS


def _yes_no_badge(flag: Optional[bool], yes_text: str, no_text: str, yes_bg: str, no_bg: str) -> str:
    if flag is None:
        return "<span style='color:#94a3b8;'>未评估</span>"
    if flag:
        return (
            f"<span style='display:inline-block;padding:2px 10px;border-radius:999px;"
            f"font-size:12px;font-weight:700;color:#ffffff;background:{yes_bg};'>{yes_text}</span>"
        )
    return (
        f"<span style='display:inline-block;padding:2px 10px;border-radius:999px;"
        f"font-size:12px;font-weight:700;color:#ffffff;background:{no_bg};'>{no_text}</span>"
    )


def _html_links(urls: List[str], empty_label: str) -> str:
    if not urls:
        return f"<span style='color:#94a3b8;'>{html.escape(empty_label)}</span>"
    links = [
        f"<a href='{html.escape(u)}' style='color:#0369a1;text-decoration:none;font-weight:600;'>{html.escape(u)}</a>"
        for u in urls
    ]
    return " &nbsp;|&nbsp; ".join(links)


def _resource_block(p: Dict[str, Any]) -> Dict[str, Any]:
    res = p.get("resources") or {}
    return {
        "pdf_url": res.get("pdf_url") or p.get("pdf") or "",
        "main_page": p.get("main_page") or res.get("main_page") or "",
        "code_urls": res.get("code_urls") or [],
        "weight_urls": res.get("weight_urls") or [],
        "project_urls": res.get("project_urls") or [],
        "attached": bool(res.get("attached_in_email")),
        "local_pdf": res.get("local_pdf_path") or "",
    }


def render_html_digest(
    papers: List[Dict[str, Any]],
    date_str: str,
    stats: Dict[str, Any],
    categories: List[str],
    pass_threshold: float = 3.0,
    mode: str = "standard",
    headline: str = "",
) -> str:
    """Render an email-client-safe HTML digest with every required section."""
    dims = _dimensions(mode)
    cards_html: List[str] = []

    if not papers:
        cards_html.append(
            "<div style='padding:24px;background:#ffffff;border:1px solid #e2e8f0;"
            "border-radius:10px;color:#475569;'>"
            "本次抓取的论文经严格方法拆解与反拼接过滤后，暂无达到 "
            f"<strong>{pass_threshold:.1f}/5.0</strong> 及格线的非拼接论文（宁缺毋滥，未凑数）。"
            "</div>"
        )

    for rank, p in enumerate(papers, start=1):
        score = float(p.get("final_score", 0.0))
        bd = p.get("score_breakdown", {}) or {}
        color = _score_color(score)
        res = _resource_block(p)
        pdf_url = res["pdf_url"] or "#"
        main_page = res["main_page"] or "#"
        pdf_attached_note = "（PDF 已作为附件随本邮件发送）" if res["attached"] else ""

        score_rows = "".join(
            "<tr>"
            f"<td style='padding:6px 10px;border-bottom:1px solid #e2e8f0;color:#334155;'>{label}</td>"
            f"<td style='padding:6px 10px;border-bottom:1px solid #e2e8f0;color:#64748b;white-space:nowrap;'>×{weight:.2f}</td>"
            f"<td style='padding:6px 10px;border-bottom:1px solid #e2e8f0;font-weight:700;color:#0f172a;white-space:nowrap;'>{float(bd.get(key, 0.0)):.1f}</td>"
            "</tr>"
            for key, label, weight in dims
        )
        score_table = (
            "<table style='width:100%;border-collapse:collapse;font-size:13px;'>"
            "<thead><tr style='background:#f8fafc;text-align:left;'>"
            "<th style='padding:6px 10px;border-bottom:2px solid #cbd5e1;'>评分维度</th>"
            "<th style='padding:6px 10px;border-bottom:2px solid #cbd5e1;'>权重</th>"
            "<th style='padding:6px 10px;border-bottom:2px solid #cbd5e1;'>得分</th>"
            "</tr></thead><tbody>" + score_rows + "</tbody></table>"
        )

        rubric = p.get("scoring_rubric") or (
            DEFAULT_RUBRIC_MATH if mode == "math" else DEFAULT_RUBRIC_STANDARD
        )

        points = [str(x).strip() for x in (p.get("innovation_core_points") or []) if str(x).strip()]
        if points:
            points_html = "".join(
                f"<li style='margin-bottom:4px;'>{html.escape(pt)}</li>" for pt in points
            )
            points_block = f"<ul style='margin:6px 0 0 18px;padding:0;'>{points_html}</ul>"
        else:
            points_block = (
                "<div style='color:#94a3b8;'>未提炼出可核验的创新核心点（按无实质创新处理）。</div>"
            )

        solid_flag = p.get("is_solid")
        solid_note = p.get("solidity_note") or "未给出 solid 判定依据。"
        stitch_flag = p.get("is_engineering_stitching")
        stitch_note = p.get("stitching_note") or "未给出拼接判定依据。"

        if mode == "math":
            detail_title = "【证明亮点 / 关键引理】"
            rows = "".join(
                "<tr>"
                f"<td style='padding:8px 10px;border-bottom:1px solid #e2e8f0;font-weight:600;color:#0f172a;width:30%;'>{html.escape(h.get('step_or_lemma', ''))}</td>"
                f"<td style='padding:8px 10px;border-bottom:1px solid #e2e8f0;color:#475569;'>{html.escape(h.get('insight', ''))}</td>"
                "</tr>"
                for h in (p.get("proof_highlights") or [])
            )
            core_idea = html.escape(p.get("core_idea", ""))
            detail_extra = (
                f"<div style='margin-top:10px;font-size:13.5px;line-height:1.65;color:#1e293b;'>"
                f"<strong>【核心思想】</strong>{core_idea}</div>"
                f"<div style='margin-top:6px;font-size:13.5px;line-height:1.65;color:#1e293b;'>"
                f"<strong>【证明思路总结】</strong>{html.escape(p.get('proof_summary', ''))}</div>"
                f"<div style='margin-top:6px;font-size:13px;line-height:1.6;color:#475569;'>"
                f"<strong>【严谨度核验】</strong>{html.escape(p.get('rigor_note', ''))}</div>"
            )
            detail_table = (
                "<table style='width:100%;border-collapse:collapse;font-size:13px;margin-top:8px;'>"
                "<thead><tr style='background:#f8fafc;text-align:left;'>"
                "<th style='padding:8px 10px;border-bottom:2px solid #cbd5e1;'>步骤 / 引理</th>"
                "<th style='padding:8px 10px;border-bottom:2px solid #cbd5e1;'>数学洞见</th>"
                "</tr></thead><tbody>" + rows + "</tbody></table>"
                if rows
                else ""
            )
        else:
            detail_title = "【方法模块拆解与溯源】"
            module_rows = []
            for mod in p.get("method_modules", []) or []:
                lvl = mod.get("modification_level", "verbatim_reuse")
                label, fg, bg = LEVEL_BADGES.get(lvl, LEVEL_BADGES["verbatim_reuse"])
                module_rows.append(
                    "<tr>"
                    f"<td style='padding:8px 10px;border-bottom:1px solid #e2e8f0;font-weight:600;color:#0f172a;'>{html.escape(mod.get('module_name', ''))}</td>"
                    f"<td style='padding:8px 10px;border-bottom:1px solid #e2e8f0;color:#334155;'>{html.escape(mod.get('source_paper', ''))}</td>"
                    f"<td style='padding:8px 10px;border-bottom:1px solid #e2e8f0;white-space:nowrap;'>"
                    f"<span style='display:inline-block;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:600;color:{fg};background:{bg};'>{label}</span></td>"
                    f"<td style='padding:8px 10px;border-bottom:1px solid #e2e8f0;color:#475569;'>{html.escape(mod.get('analysis', ''))}</td>"
                    "</tr>"
                )
            detail_extra = ""
            detail_table = (
                "<table style='width:100%;border-collapse:collapse;font-size:13px;margin-top:8px;'>"
                "<thead><tr style='background:#f8fafc;text-align:left;'>"
                "<th style='padding:8px 10px;border-bottom:2px solid #cbd5e1;'>拆解模块</th>"
                "<th style='padding:8px 10px;border-bottom:2px solid #cbd5e1;'>源自论文 / 现有技术</th>"
                "<th style='padding:8px 10px;border-bottom:2px solid #cbd5e1;'>改动判定</th>"
                "<th style='padding:8px 10px;border-bottom:2px solid #cbd5e1;'>技术解析</th>"
                "</tr></thead><tbody>" + "".join(module_rows) + "</tbody></table>"
                if module_rows
                else ""
            )

        title_zh = html.escape(p.get("title_zh") or "")
        title_en = html.escape(p.get("title", ""))
        authors = html.escape(p.get("authors", ""))
        abstract_zh = html.escape(p.get("abstract_zh") or p.get("abstract", ""))
        summary = html.escape(p.get("summary", ""))
        verdict = html.escape(p.get("substantive_change_verdict", ""))
        fulltext_tag = "正文 Method 已审" if p.get("used_fulltext") else "仅摘要审阅"

        project_row = ""
        if res["project_urls"]:
            project_row = (
                f"<div style='margin-top:4px;'><strong>项目主页：</strong>"
                f"{_html_links(res['project_urls'], '')}</div>"
            )

        card = f"""
        <div style="background:#ffffff;border:1px solid #e2e8f0;border-radius:12px;padding:20px 22px;margin-bottom:20px;box-shadow:0 1px 3px rgba(15,23,42,0.05);">
          <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:12px;">
            <div>
              <div style="font-size:12px;color:#64748b;margin-bottom:4px;">#{rank} &middot; {html.escape(str(p.get('paper_id', '')))} &middot; {fulltext_tag}</div>
              <a href="{html.escape(main_page)}" style="font-size:18px;font-weight:700;color:#0f172a;text-decoration:none;line-height:1.35;">{title_en}</a>
              {f'<div style="font-size:14px;color:#334155;margin-top:4px;font-weight:500;">{title_zh}</div>' if title_zh else ''}
            </div>
            <div style="min-width:86px;text-align:center;padding:8px 10px;border-radius:10px;background:{color};color:#ffffff;">
              <div style="font-size:20px;font-weight:800;line-height:1.1;">{score:.1f}</div>
              <div style="font-size:11px;opacity:0.9;">/ 5.0</div>
            </div>
          </div>

          <div style="font-size:12px;color:#64748b;margin-top:8px;">
            <strong>Authors:</strong> {authors}
          </div>

          <div style="margin-top:10px;padding:10px 12px;background:#f0f9ff;border:1px solid #bae6fd;border-radius:8px;font-size:13px;line-height:1.65;color:#0c4a6e;">
            <div><strong>PDF 原文：</strong><a href="{html.escape(pdf_url)}" style="color:#0369a1;text-decoration:none;font-weight:600;">{html.escape(pdf_url)}</a> {html.escape(pdf_attached_note)}</div>
            <div style="margin-top:4px;"><strong>论文主页：</strong><a href="{html.escape(main_page)}" style="color:#0369a1;text-decoration:none;font-weight:600;">{html.escape(main_page)}</a></div>
            {project_row}
            <div style="margin-top:4px;"><strong>论文代码：</strong>{_html_links(res['code_urls'], '暂未开源 / 原文与 HF 未检索到')}</div>
            <div style="margin-top:4px;"><strong>模型权重：</strong>{_html_links(res['weight_urls'], '暂未公开权重 / 原文与 HF 未检索到')}</div>
          </div>

          <div style="margin-top:12px;padding:12px 14px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;">
            <div style="font-size:13.5px;font-weight:700;color:#0f172a;margin-bottom:6px;">【评分机制】</div>
            <div style="font-size:13px;line-height:1.65;color:#334155;margin-bottom:8px;">{html.escape(rubric)}</div>
            {score_table}
            <div style="font-size:13px;color:#0f172a;margin-top:8px;">加权总分 <strong>{score:.1f}</strong> / 5.0（及格线 {pass_threshold:.1f}）</div>
          </div>

          <div style="margin-top:12px;padding:12px 14px;background:#eef2ff;border-left:4px solid #4f46e5;border-radius:6px;font-size:13.5px;line-height:1.65;color:#1e1b4b;">
            <strong>【创新的核心点在哪】</strong>
            {points_block}
          </div>

          <div style="margin-top:12px;padding:12px 14px;background:#ecfdf5;border-left:4px solid #059669;border-radius:6px;font-size:13.5px;line-height:1.65;color:#064e3b;">
            <strong>【是否 solid】</strong> {_yes_no_badge(solid_flag, 'Solid', '不 Solid', '#059669', '#dc2626')}
            <div style="margin-top:6px;">{html.escape(str(solid_note))}</div>
          </div>

          <div style="margin-top:12px;padding:12px 14px;background:#fff7ed;border-left:4px solid #ea580c;border-radius:6px;font-size:13.5px;line-height:1.65;color:#7c2d12;">
            <strong>【是不是工程拼接】</strong> {_yes_no_badge(stitch_flag, '是工程拼接', '不是工程拼接', '#dc2626', '#059669')}
            <div style="margin-top:6px;">{html.escape(str(stitch_note))}</div>
          </div>

          <div style="margin-top:14px;font-size:14px;line-height:1.65;color:#1e293b;">
            <p style="margin:0 0 8px 0;"><strong>【摘要】</strong>{abstract_zh}</p>
            <p style="margin:0 0 10px 0;"><strong>【核心总结】</strong>{summary}</p>
          </div>

          {f'<div style="margin-top:12px;padding:10px 14px;background:#ecfdf5;border-left:4px solid #0f766e;border-radius:6px;font-size:13.5px;color:#064e3b;"><strong>【实质改动判定】</strong>{verdict}</div>' if verdict else ''}

          <div style="margin-top:14px;">
            <div style="font-size:13.5px;font-weight:700;color:#0f172a;">{detail_title}</div>
            {detail_extra}
            {detail_table}
          </div>
        </div>
        """
        cards_html.append(card)

    cats_str = ", ".join(categories) if categories else "未指定"
    header_title = headline or f"每日精选 Top {len(papers)}（{date_str}）"
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>ArxivDigest-Pro 精选 ({html.escape(date_str)})</title>
</head>
<body style="margin:0;padding:24px 16px;background:#f1f5f9;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,'PingFang SC','Microsoft YaHei',sans-serif;color:#0f172a;">
  <div style="max-width:860px;margin:0 auto;">
    <div style="background:#0f172a;color:#ffffff;border-radius:14px;padding:22px 26px;margin-bottom:20px;">
      <div style="font-size:12px;letter-spacing:0.08em;text-transform:uppercase;color:#38bdf8;font-weight:700;">ArxivDigest-Pro &middot; 反拼接硬核论文推送（PDF / 主页 / 代码 / 权重 / 评分机制 / 创新点 / Solid / 拼接判定）</div>
      <h1 style="margin:6px 0 8px 0;font-size:22px;">{html.escape(header_title)}</h1>
      <div style="font-size:13px;color:#cbd5e1;line-height:1.6;">
        覆盖领域：{html.escape(cats_str)}<br/>
        漏斗：抓取 <strong>{stats.get('fetched', 0)}</strong> 篇 &rarr;
        初筛 <strong>{stats.get('stage1_kept', 0)}</strong> 篇 &rarr;
        Pass（纯拼接 <strong>{stats.get('rejected_stitching', 0)}</strong> 篇 / 低分 <strong>{stats.get('rejected_low_score', 0)}</strong> 篇）&rarr;
        最终入选 <strong>{len(papers)}</strong> 篇（及格线 &ge; {pass_threshold:.1f}/5.0）
      </div>
    </div>
    {''.join(cards_html)}
    <div style="text-align:center;font-size:12px;color:#94a3b8;margin-top:24px;">
      Generated automatically by ArxivDigest-Pro &middot; 纯模块拼接论文已强制封顶并自动 Pass
    </div>
  </div>
</body>
</html>"""


def render_markdown_digest(
    papers: List[Dict[str, Any]],
    date_str: str,
    stats: Dict[str, Any],
    categories: List[str],
    pass_threshold: float = 3.0,
    mode: str = "standard",
) -> str:
    """Markdown mirror of :func:`render_html_digest` (used by IM webhooks)."""
    dims = _dimensions(mode)
    lines = [
        f"# ArxivDigest-Pro 精选 ({date_str})",
        "",
        f"- **覆盖领域**：{', '.join(categories) if categories else '未指定'}",
        f"- **筛选漏斗**：抓取 {stats.get('fetched', 0)} 篇 -> 初筛 {stats.get('stage1_kept', 0)} 篇 "
        f"-> Pass {stats.get('rejected_stitching', 0)} 篇（纯模块拼接）+ {stats.get('rejected_low_score', 0)} 篇（低于及格线）"
        f" -> 入选 **{len(papers)}** 篇（及格线 >= {pass_threshold:.1f}/5.0）",
        "",
    ]

    if not papers:
        lines.append(f"> 本次暂无达到 {pass_threshold:.1f}/5.0 及格线的非拼接论文（宁缺毋滥）。")
        return "\n".join(lines)

    for rank, p in enumerate(papers, start=1):
        score = float(p.get("final_score", 0.0))
        bd = p.get("score_breakdown", {}) or {}
        res = _resource_block(p)

        code_str = " | ".join(f"[{u}]({u})" for u in res["code_urls"]) if res["code_urls"] else "暂未开源 / 未检索到"
        weight_str = " | ".join(f"[{u}]({u})" for u in res["weight_urls"]) if res["weight_urls"] else "暂未公开权重 / 未检索到"
        proj_str = " | ".join(f"[{u}]({u})" for u in res["project_urls"]) if res["project_urls"] else "暂无项目主页"
        pdf_note = "（已作为附件随邮件发送）" if res["attached"] else ""

        rubric = p.get("scoring_rubric") or (
            DEFAULT_RUBRIC_MATH if mode == "math" else DEFAULT_RUBRIC_STANDARD
        )
        breakdown_str = " / ".join(
            f"{label} `{float(bd.get(key, 0.0)):.1f}`×{weight:.2f}" for key, label, weight in dims
        )

        lines.extend(
            [
                f"## {rank}. {p.get('title', '')}（评分：{score:.1f} / 5.0）",
                f"- **中文标题**：{p.get('title_zh', '')}",
                f"- **作者**：{p.get('authors', '')}",
                f"- **PDF 原文**：[{res['pdf_url']}]({res['pdf_url']}) {pdf_note}",
                f"- **论文主页**：[{res['main_page']}]({res['main_page']})",
                f"- **项目主页**：{proj_str}",
                f"- **论文代码**：{code_str}",
                f"- **模型权重**：{weight_str}",
                f"- **评分机制**：{rubric}",
                f"- **评分细分**：{breakdown_str}",
            ]
        )

        points = [str(x).strip() for x in (p.get("innovation_core_points") or []) if str(x).strip()]
        if points:
            lines.append("- **创新的核心点在哪**：")
            lines.extend(f"  {i}. {pt}" for i, pt in enumerate(points, start=1))
        else:
            lines.append("- **创新的核心点在哪**：未提炼出可核验的创新核心点")

        solid = p.get("is_solid")
        solid_label = "未评估" if solid is None else ("是" if solid else "否")
        lines.append(f"- **是否 solid**：{solid_label} —— {p.get('solidity_note', '')}")

        stitch = p.get("is_engineering_stitching")
        stitch_label = "未评估" if stitch is None else ("是" if stitch else "否")
        lines.append(f"- **是不是工程拼接**：{stitch_label} —— {p.get('stitching_note', '')}")

        lines.extend(
            [
                f"- **摘要**：{p.get('abstract_zh') or p.get('abstract', '')}",
                f"- **核心总结**：{p.get('summary', '')}",
            ]
        )
        if p.get("substantive_change_verdict"):
            lines.append(f"- **实质改动判定**：{p['substantive_change_verdict']}")

        if mode == "math":
            lines.append(f"- **核心思想**：{p.get('core_idea', '')}")
            lines.append(f"- **证明思路总结**：{p.get('proof_summary', '')}")
            lines.append(f"- **严谨度核验**：{p.get('rigor_note', '')}")
            if p.get("proof_highlights"):
                lines.extend(["", "| 步骤 / 引理 | 数学洞见 |", "| :--- | :--- |"])
                for h in p["proof_highlights"]:
                    lines.append(f"| {h.get('step_or_lemma', '')} | {h.get('insight', '')} |")
        elif p.get("method_modules"):
            lines.extend(
                [
                    "",
                    "| 拆解模块 | 源自论文 / 现有技术 | 改动判定 | 技术解析 |",
                    "| :--- | :--- | :--- | :--- |",
                ]
            )
            for mod in p["method_modules"]:
                lvl = mod.get("modification_level", "verbatim_reuse")
                label = LEVEL_BADGES.get(lvl, LEVEL_BADGES["verbatim_reuse"])[0]
                lines.append(
                    f"| {mod.get('module_name', '')} | {mod.get('source_paper', '')} | {label} | {mod.get('analysis', '')} |"
                )
        lines.append("")
    return "\n".join(lines)
