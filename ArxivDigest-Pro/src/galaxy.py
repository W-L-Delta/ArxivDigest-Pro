"""
Paperscape-style "arXiv 宇宙星河" layout.

Paperscape (https://paperscape.org/) draws every arXiv paper as a star, sized by citations
and coloured by field, and lets you zoom forever. We reproduce the *look and the feel*
locally: papers are clustered into nebulae by primary category, laid out with a
golden-angle spiral, then relaxed with a small gravity/repulsion simulation so clusters
push each other apart like the real map.

The layout is deterministic (seeded by paper id) so the galaxy does not jump around
between refreshes.
"""
import hashlib
import math
import re
from typing import Any, Dict, List, Tuple

GOLDEN_ANGLE = math.pi * (3.0 - math.sqrt(5.0))

CATEGORY_COLORS = [
    "#38bdf8", "#34d399", "#f472b6", "#fbbf24", "#a78bfa", "#fb7185",
    "#2dd4bf", "#f97316", "#60a5fa", "#c084fc", "#4ade80", "#facc15",
    "#f87171", "#22d3ee", "#e879f9", "#a3e635",
]


def _stable_rand(key: str, salt: int = 0) -> float:
    digest = hashlib.md5(f"{key}|{salt}".encode("utf-8")).hexdigest()
    return int(digest[:8], 16) / 0xFFFFFFFF


def primary_category(paper: Dict[str, Any]) -> str:
    subjects = str(paper.get("subjects", "") or "")
    first = subjects.split(";")[0].strip()
    if not first:
        first = "unknown"
    # Normalise things like "Machine Learning (cs.LG)" -> cs.LG
    m = re.search(r"\(([a-z\-]+\.[A-Z]{2}|[a-z\-]+\-[a-z]+)\)", first)
    if m:
        return m.group(1)
    m2 = re.match(r"^([a-z\-]+\.[A-Z]{2})$", first)
    if m2:
        return m2.group(1)
    return first[:28]


def build_galaxy(papers: List[Dict[str, Any]], relax_iterations: int = 60) -> Dict[str, Any]:
    """
    Return {"nodes": [...], "clusters": [...], "bounds": {...}} ready for the canvas renderer.
    """
    if not papers:
        return {"nodes": [], "clusters": [], "bounds": {"minX": -1, "maxX": 1, "minY": -1, "maxY": 1}}

    groups: Dict[str, List[Dict[str, Any]]] = {}
    for p in papers:
        groups.setdefault(primary_category(p), []).append(p)

    cats = sorted(groups.keys(), key=lambda c: (-len(groups[c]), c))
    color_of = {c: CATEGORY_COLORS[i % len(CATEGORY_COLORS)] for i, c in enumerate(cats)}

    # 1) cluster centroids on a golden-angle spiral
    centroids: Dict[str, Tuple[float, float]] = {}
    for i, cat in enumerate(cats):
        r = 240.0 * math.sqrt(i + 0.6)
        theta = i * GOLDEN_ANGLE
        centroids[cat] = (r * math.cos(theta), r * math.sin(theta))

    # 2) papers around their centroid (phyllotaxis + deterministic jitter)
    nodes: List[Dict[str, Any]] = []
    for cat in cats:
        cx, cy = centroids[cat]
        members = groups[cat]
        n = len(members)
        for j, p in enumerate(members):
            rad = 26.0 * math.sqrt(j + 0.5)
            ang = j * GOLDEN_ANGLE
            jitter_x = (_stable_rand(str(p.get("paper_id", j)), 1) - 0.5) * 18.0
            jitter_y = (_stable_rand(str(p.get("paper_id", j)), 2) - 0.5) * 18.0
            res = p.get("resources") or {}
            nodes.append(
                {
                    "id": str(p.get("paper_id", j)),
                    "title": str(p.get("title", "")),
                    "abstract": str(p.get("abstract", ""))[:400],
                    "source": str(p.get("source", "arxiv")).upper(),
                    "url": str(p.get("main_page") or p.get("pdf") or ""),
                    "pdf": str(res.get("pdf_url") or p.get("pdf") or ""),
                    "code_urls": list(res.get("code_urls") or p.get("code_urls") or []),
                    "project_urls": list(res.get("project_urls") or p.get("project_urls") or []),
                    "weight_urls": list(res.get("weight_urls") or p.get("weight_urls") or []),
                    "cat": cat,
                    "color": color_of[cat],
                    "score": float(p.get("final_score") or 0.0),
                    "upvotes": int(p.get("upvotes") or 0),
                    "reviewed": bool(p.get("reviewed")),
                    "x": cx + rad * math.cos(ang) + jitter_x,
                    "y": cy + rad * math.sin(ang) + jitter_y,
                    "cx": cx,
                    "cy": cy,
                }
            )

    # 3) relax: pull to centroid, push away from nearby neighbours using spatial grid hashing
    #    (interaction radius = 80px -> d2 <= 6400; grid cell size = 80px reduces O(N^2) to ~O(N))
    if relax_iterations > 0 and len(nodes) <= 2000:
        step = 0.35
        cell_size = 80.0
        for _ in range(relax_iterations):
            grid: Dict[Tuple[int, int], List[int]] = {}
            for idx, n in enumerate(nodes):
                gx = int(math.floor(n["x"] / cell_size))
                gy = int(math.floor(n["y"] / cell_size))
                grid.setdefault((gx, gy), []).append(idx)
            for i, a in enumerate(nodes):
                fx = fy = 0.0
                ax, ay = a["x"], a["y"]
                gx = int(math.floor(ax / cell_size))
                gy = int(math.floor(ay / cell_size))
                for ox in (-1, 0, 1):
                    for oy in (-1, 0, 1):
                        for j in grid.get((gx + ox, gy + oy), ()):
                            if i == j:
                                continue
                            b = nodes[j]
                            dx = ax - b["x"]
                            dy = ay - b["y"]
                            d2 = dx * dx + dy * dy
                            if d2 < 1e-6 or d2 > 6400.0:
                                continue
                            d = math.sqrt(d2)
                            force = 90.0 / d2
                            fx += (dx / d) * force
                            fy += (dy / d) * force
                fx += (a["cx"] - ax) * 0.045
                fy += (a["cy"] - ay) * 0.045
                a["x"] += fx * step
                a["y"] += fy * step

    # 4) star radius: citations/upvotes proxy + review score
    max_up = max([n["upvotes"] for n in nodes] + [1])
    for n in nodes:
        base = 2.2 + 3.0 * math.sqrt(n["upvotes"] / max_up) if max_up else 2.6
        if n["reviewed"]:
            base += 1.2 + n["score"] * 0.7
        n["r"] = round(base, 2)

    xs = [n["x"] for n in nodes]
    ys = [n["y"] for n in nodes]
    clusters = [
        {
            "cat": cat,
            "color": color_of[cat],
            "count": len(groups[cat]),
            "x": round(sum(n["x"] for n in nodes if n["cat"] == cat) / max(1, len(groups[cat])), 2),
            "y": round(sum(n["y"] for n in nodes if n["cat"] == cat) / max(1, len(groups[cat])), 2),
        }
        for cat in cats
    ]

    return {
        "nodes": [
            {k: v for k, v in n.items() if k not in ("cx", "cy")}
            for n in nodes
        ],
        "clusters": clusters,
        "bounds": {
            "minX": min(xs) - 60,
            "maxX": max(xs) + 60,
            "minY": min(ys) - 60,
            "maxY": max(ys) + 60,
        },
    }
