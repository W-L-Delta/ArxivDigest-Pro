"""Unified arXiv & Hexagon Math category taxonomy helpers and validation."""
import re
from typing import Dict, List

AI_CATEGORIES: Dict[str, str] = {
    "cs.AI": "Artificial Intelligence",
    "cs.LG": "Machine Learning",
    "cs.CL": "Computation and Language (NLP)",
    "cs.CV": "Computer Vision and Pattern Recognition",
    "cs.RO": "Robotics",
    "cs.CR": "Cryptography and Security",
    "cs.NE": "Neural and Evolutionary Computing",
    "cs.IR": "Information Retrieval",
    "cs.SE": "Software Engineering",
    "cs.DC": "Distributed, Parallel, and Cluster Computing",
    "cs.GR": "Graphics",
    "cs.HC": "Human-Computer Interaction",
    "cs.MA": "Multiagent Systems",
    "cs.MM": "Multimedia",
    "cs.SD": "Sound",
    "cs.SY": "Systems and Control",
    "cs.IT": "Information Theory",
    "cs.GT": "Computer Science and Game Theory",
    "cs.CC": "Computational Complexity (计算复杂性)",
    "cs.LO": "Logic in Computer Science (计算机逻辑)",
    "stat.ML": "Statistics - Machine Learning",
    "stat.TH": "Statistics Theory",
    "stat.ME": "Statistics Methodology",
    "eess.IV": "Image and Video Processing",
    "eess.AS": "Audio and Speech Processing",
    "eess.SP": "Signal Processing",
    "eess.SY": "Systems and Control",
    "q-fin.TR": "Trading and Market Microstructure",
    "q-fin.PM": "Portfolio Management",
    "q-fin.ST": "Statistical Finance",
    "q-bio.NC": "Neurons and Cognition",
    "physics.comp-ph": "Computational Physics",
}

MATH_CATEGORIES: Dict[str, str] = {
    "math.AG": "Algebraic Geometry (代数几何)",
    "math.NT": "Number Theory (数论)",
    "math.AP": "Analysis of PDEs (偏微分方程)",
    "math.DG": "Differential Geometry (微分几何)",
    "math.CO": "Combinatorics (组合数学)",
    "math.FA": "Functional Analysis (泛函分析)",
    "math.PR": "Probability (概率论)",
    "math.OC": "Optimization and Control (优化与控制)",
    "math.GT": "Geometric Topology (几何拓扑)",
    "math.RT": "Representation Theory (表示论)",
    "math.AT": "Algebraic Topology (代数拓扑)",
    "math.CA": "Classical Analysis and ODEs (经典分析)",
    "math.DS": "Dynamical Systems (动力系统)",
    "math.GR": "Group Theory (群论)",
    "math.LO": "Logic (数理逻辑)",
    "math.MG": "Metric Geometry (度量几何)",
    "math.NA": "Numerical Analysis (数值分析)",
    "math.QA": "Quantum Algebra (量子代数)",
    "math.SG": "Symplectic Geometry (辛几何)",
    "math.SP": "Spectral Theory (谱理论)",
    "math.AC": "Commutative Algebra (交换代数)",
    "math.CT": "Category Theory (范畴论)",
    "math.CV": "Complex Variables (复分析)",
    "math.OA": "Operator Algebras (算子代数)",
    "math.RA": "Rings and Algebras (环与代数)",
    "math.ST": "Statistics Theory (数理统计)",
    "math.GM": "General Mathematics (一般数学)",
    "math-ph": "Mathematical Physics (数学物理)",
    "quant-ph": "Quantum Physics (量子物理)",
}

COMMON_CATEGORIES: Dict[str, str] = {**AI_CATEGORIES, **MATH_CATEGORIES}

_NAME_TO_CODE: Dict[str, str] = {v.lower(): k for k, v in COMMON_CATEGORIES.items()}
_NAME_TO_CODE.update(
    {
        "computation and language": "cs.CL",
        "machine learning": "cs.LG",
        "artificial intelligence": "cs.AI",
        "computer vision": "cs.CV",
        "robotics": "cs.RO",
        "nlp": "cs.CL",
        "cv": "cs.CV",
        "ai": "cs.AI",
        "ml": "cs.LG",
        "algebraic geometry": "math.AG",
        "number theory": "math.NT",
        "analysis of pdes": "math.AP",
        "differential geometry": "math.DG",
        "combinatorics": "math.CO",
        "functional analysis": "math.FA",
        "probability": "math.PR",
        "optimization and control": "math.OC",
    }
)

_ARXIV_CODE_PATTERN = re.compile(r"^[a-zA-Z\-]+(\.[a-zA-Z\-]+)?$")


def normalize_category(raw: str) -> str:
    """Normalize a category name or code into a canonical arXiv category code."""
    text = raw.strip()
    if not text:
        raise ValueError("Empty category string")
    if text in COMMON_CATEGORIES:
        return text
    lower = text.lower()
    if lower in _NAME_TO_CODE:
        return _NAME_TO_CODE[lower]
    for code, desc in COMMON_CATEGORIES.items():
        if code.lower() == lower or (len(lower) >= 3 and lower in desc.lower()):
            return code
    if _ARXIV_CODE_PATTERN.match(text):
        return text
    raise ValueError(f"Unrecognized arXiv category: {raw!r}")


def normalize_categories(raw_list: List[str]) -> List[str]:
    """Normalize and deduplicate a list of category codes/names."""
    seen = set()
    result = []
    for item in raw_list:
        code = normalize_category(item)
        if code not in seen:
            seen.add(code)
            result.append(code)
    return result


def format_categories_for_prompt() -> str:
    """Format common categories as a compact reference block for the config LLM."""
    return "\n".join(f"- {code}: {desc}" for code, desc in COMMON_CATEGORIES.items())
