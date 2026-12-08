"""
arXiv vs. snarXiv — 科研摸鱼小游戏（猜真假论文）。

Real titles come from the live feed. Fake titles/abstracts are produced by a context-free
grammar, in the spirit of the original snarXiv grammar
(https://github.com/davidsd/snarxiv/blob/master/snarxiv.gram) — a small Python CFG with
three flavours: physics, mathematics and AI/CS.
"""
import random
import re
from typing import Any, Dict, List, Tuple

# --------------------------------------------------------------------------- grammar
GRAMMARS: Dict[str, Dict[str, List[str]]] = {
    "physics": {
        "title": [
            "<Subject> of <Object> in <Space>",
            "On the <Adj> <Mechanism> of <Space>",
            "<Object> and <Object> from <Space>",
            "A <Adj> Approach to <Subject> in <Space>",
            "<Subject> <Verb> <Object>",
            "Nonperturbative <Subject> of <Space> <Conj> <Object>",
        ],
        "Subject": [
            "Holographic Renormalization", "Supersymmetric Localization", "Instanton Counting",
            "T-duality", "Mirror Symmetry", "Conformal Bootstrap", "Anomaly Inflow",
            "Dimensional Reduction", "Noncommutative Geometry", "Quantum Entanglement Entropy",
            "Wilson Loops", "Celestial Amplitudes", "Soft Graviton Theorems",
        ],
        "Object": [
            "Chern-Simons Terms", "Higher-Spin Fields", "Fractional Branes", "D-brane Charges",
            "Moduli Spaces", "Black Hole Microstates", "Conformal Defects", "Topological Twists",
            "BPS States", "Surface Operators", "Anomalous Dimensions", "Scattering Amplitudes",
        ],
        "Space": [
            "Anti de Sitter Space", "de Sitter Space", "Taub-NUT Space", "Calabi-Yau 5-folds",
            "AdS_5 x S^5", "the near-horizon geometry of <Space>", "warped AdS_4",
            "non-compact Kähler manifolds", "fuzzy spheres", "the moduli space of <Space>",
        ],
        "Adj": [
            "Warped", "Squashed", "Non-compact", "Hyper-Kähler", "Elliptically-fibered",
            "Noncommutative", "Ricci-flat", "Symplectic", "Lorentz-invariant", "Nonlocal",
        ],
        "Mechanism": [
            "Compactification", "Dualization", "Deformation", "Flow", "Correspondence",
            "Symmetry Breaking", "Reduction", "Lifting",
        ],
        "Verb": ["Constrains", "Predicts", "Refines", "Unifies", "Destabilizes", "Bounds"],
        "Conj": ["with", "from", "beyond", "without"],
    },
    "math": {
        "title": [
            "On the <Adj> <MathObj> of <MathSpace>",
            "<MathObj> and <MathObj> in <MathSpace>",
            "A <Adj> proof of the <MathObj> conjecture",
            "<Adj> <MathObj> under <Hypothesis>",
            "The <MathObj> of <MathSpace> <Verb> <MathObj>",
            "Counterexamples to the <Adj> <MathObj> conjecture",
        ],
        "MathObj": [
            "Cohomology", "Homological Stability", "Ergodic Decomposition", "Spectral Gap",
            "Moduli Stack", "Derived Category", "Galois Representation", "Ricci Flow",
            "Harmonic Measure", "K-Theory", "Sylow Subgroup", "Hyperbolic Group",
            "Spectral Sequence", "Perfectoid Space", "Mean Curvature Flow",
        ],
        "MathSpace": [
            "Hyperbolic 3-manifolds", "Non-archimedean fields", "Kähler manifolds",
            "Higher-rank Lie groups", "Infinite-dimensional Hilbert spaces",
            "Moduli of stable curves", "Toric varieties", "Banach algebras",
        ],
        "Adj": [
            "Asymptotic", "Equivariant", "Non-abelian", "Analytic", "p-adic",
            "Infinitesimal", "Geometric", "Arithmetic", "Degenerate", "Parabolic",
        ],
        "Hypothesis": [
            "a weak curvature assumption", "finite generation", "the Hodge conjecture",
            "bounded geometry", "a spectral gap condition", "the generalized Riemann hypothesis",
        ],
        "Verb": ["determines", "obstructs", "classifies", "rigidifies", "bounds"],
    },
    "ai": {
        "title": [
            "<Adj> <Model> for <Task>",
            "Towards <Adj> <Task> with <Model>",
            "<Model>: <Adj> <Task> at Scale",
            "Rethinking <Task> via <Model>",
            "On the <Adj> Limits of <Model>",
            "<Model> Meets <Task>: A <Adj> Framework",
        ],
        "Model": [
            "Sparse Mixture-of-Experts", "Diffusion Transformer", "State Space Models",
            "Equivariant Graph Networks", "Flow Matching", "Test-Time Compute",
            "Retrieval-Augmented Generation", "World Models", "Vision-Language-Action Models",
            "Linear Attention", "Neural ODEs", "Kolmogorov-Arnold Networks",
        ],
        "Task": [
            "Long-Context Reasoning", "Embodied Manipulation", "Multi-Agent Planning",
            "3D Scene Generation", "Protein Folding", "Code Synthesis",
            "Mathematical Theorem Proving", "Continual Learning", "Reward Modeling",
        ],
        "Adj": [
            "Self-Supervised", "Zero-Shot", "Scalable", "Compute-Optimal", "Geometry-Aware",
            "Physics-Informed", "Controllable", "Interpretable", "Data-Efficient", "Unified",
        ],
    },
}

ABSTRACT_TEMPLATES = [
    "We study {a} in the regime of {b}. Using {c}, we show that {d}. Our results suggest that {e}.",
    "Recent work has shown that {a} admits a {b} description. We extend this by deriving {c}, and prove that {d}. We conjecture that {e}.",
    "Motivated by {a}, we introduce {b}. We demonstrate that {c} implies {d}, and provide numerical evidence that {e}.",
    "We present {a}, a framework that unifies {b} and {c}. Experiments on {d} show consistent gains, and we argue that {e}.",
]

ABSTRACT_SLOTS = {
    "physics": {
        "a": ["a stack of fractional D-branes", "the near-horizon limit of extremal black holes", "a nontrivial flux background"],
        "b": ["weak coupling", "large N", "strong 't Hooft coupling"],
        "c": ["localization on the sphere", "a worldsheet duality", "the conformal bootstrap"],
        "d": ["the entropy is reproduced exactly", "the spectrum is protected by supersymmetry", "the anomaly cancels"],
        "e": ["this settles a long-standing puzzle", "the correspondence is non-local", "the dual is a matrix model"],
    },
    "math": {
        "a": ["a conjecture of Deligne", "the geometry of moduli spaces", "a question of Gromov"],
        "b": ["derived", "categorical", "p-adic"],
        "c": ["a spectral sequence", "an adiabatic argument", "a careful blow-up analysis"],
        "d": ["the map is an isomorphism", "the invariant is finite", "the flow converges"],
        "e": ["the result is optimal", "the hypothesis cannot be removed", "the conjecture follows"],
    },
    "ai": {
        "a": ["a 7B-parameter backbone", "a synthetic curriculum", "a unified tokenization"],
        "b": ["scaling laws", "a new optimizer", "an inference-time search"],
        "c": ["an auxiliary objective", "a geometric inductive bias", "a mixture-of-depths router"],
        "d": ["four benchmarks", "long-horizon tasks", "held-out domains"],
        "e": ["the gains transfer to unseen tasks", "the method is compute-optimal", "the approach is complementary"],
    },
}

FAKE_AUTHORS = [
    "C. V. Horava", "U. Douglass", "B. 't Hooft", "V. D. Cabibo", "D. Seiberg",
    "R. M. S. Nambudri", "A. L. V. Kac", "T. N. Yang-Mills", "S. K. Zwiebach",
]


# --------------------------------------------------------------------------- generator
_TOKEN_RE = re.compile(r"<(\w+)>")


def _expand(rule: str, grammar: Dict[str, List[str]], rng: random.Random, depth: int = 0) -> str:
    if depth > 6:
        return rule
    def _sub(match: "re.Match[str]") -> str:
        key = match.group(1)
        options = grammar.get(key)
        if not options:
            return key
        return _expand(rng.choice(options), grammar, rng, depth + 1)

    return _TOKEN_RE.sub(_sub, rule)


def generate_fake_paper(flavour: str = "ai", seed: int = None) -> Dict[str, Any]:
    """Generate one plausibly-sounding but entirely fake paper (title + abstract + authors)."""
    rng = random.Random(seed)
    flavour = flavour if flavour in GRAMMARS else "ai"
    grammar = GRAMMARS[flavour]

    title = _expand(rng.choice(grammar["title"]), grammar, rng)
    title = re.sub(r"\s+", " ", title).strip()

    slots = ABSTRACT_SLOTS[flavour]
    abstract = rng.choice(ABSTRACT_TEMPLATES).format(
        **{k: rng.choice(v) for k, v in slots.items()}
    )

    return {
        "title": title,
        "abstract": abstract,
        "authors": ", ".join(rng.sample(FAKE_AUTHORS, k=rng.randint(1, 3))),
        "flavour": flavour,
        "is_real": False,
    }


def build_round(real_papers: List[Dict[str, Any]], flavour: str = "ai", seed: int = None) -> Dict[str, Any]:
    """
    Build one game round: two options, exactly one of which is a real arXiv paper.

    `real_papers` should be the live feed items (title/abstract/authors/paper_id).
    """
    rng = random.Random(seed)
    fake = generate_fake_paper(flavour=flavour, seed=rng.random())

    real = None
    candidates = [p for p in real_papers if str(p.get("title", "")).strip()]
    if candidates:
        real = rng.choice(candidates)

    if real is None:
        return {
            "options": [],
            "real_index": -1,
            "empty": True,
            "note": "当前没有可用的真实论文样本，请先点击「刷新论文流」后再出题。",
        }

    real_option = {
        "title": str(real.get("title", "")).strip(),
        "abstract": str(real.get("abstract", "")).strip()[:600],
        "authors": str(real.get("authors", "")),
        "paper_id": real.get("paper_id", ""),
        "url": real.get("main_page", ""),
        "is_real": True,
    }
    fake_option = {
        "title": fake["title"],
        "abstract": fake["abstract"],
        "authors": fake["authors"],
        "paper_id": "",
        "url": "",
        "is_real": False,
    }

    options = [real_option, fake_option]
    rng.shuffle(options)
    return {
        "options": options,
        "real_index": next(i for i, o in enumerate(options) if o["is_real"]),
        "note": "",
    }
