"""Signals that a submission may be AI-generated or copied.

READ THIS FIRST: no method, human or machine, can reliably prove that code was
AI-generated. These scores are *indicators to prioritise manual review* (e.g.
an oral follow-up asking the student to explain their code). They must never
be used on their own as evidence of academic misconduct.

Three independent signal sources are combined:
  1. Stylometric heuristics (this file, no LLM needed)
  2. Similarity to solutions the LLM itself writes for the same task
  3. The LLM's own qualitative judgement
Cross-submission similarity (copying between students) is reported separately.
"""
from __future__ import annotations

import re
import statistics
from difflib import SequenceMatcher
from itertools import combinations

# ----------------------------------------------------------------- tokenising
_C_KEYWORDS = set("""auto break case char const continue default do double else enum extern
float for goto if inline int long register restrict return short signed sizeof static
struct switch typedef union unsigned void volatile while bool true false NULL size_t
printf scanf fprintf malloc free calloc realloc strlen strcpy strcmp fgets puts putchar
getchar main include define stdio stdlib string math stdbool""".split())

_TOKEN = re.compile(r"""
    (?P<comment>//[^\n]*|/\*.*?\*/)
  | (?P<string>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')
  | (?P<number>\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?[uUlLfF]*\b)
  | (?P<ident>[A-Za-z_]\w*)
  | (?P<op>->|\+\+|--|<<=|>>=|<=|>=|==|!=|&&|\|\||[-+*/%=<>!&|^~?:;,.()\[\]{}#])
""", re.S | re.X)


def split_comments(src: str) -> tuple[list[str], str]:
    comments, code = [], []
    pos = 0
    for m in _TOKEN.finditer(src):
        if m.lastgroup == "comment":
            comments.append(m.group())
            code.append(src[pos:m.start()])
            pos = m.end()
    code.append(src[pos:])
    return comments, "".join(code)


def normalized_tokens(src: str) -> list[str]:
    """Token stream with comments removed and identifiers/literals abstracted,
    so renaming variables or changing comments does not hide copying."""
    out = []
    for m in _TOKEN.finditer(src):
        k = m.lastgroup
        if k == "comment":
            continue
        t = m.group()
        if k == "ident":
            out.append(t if t in _C_KEYWORDS else "ID")
        elif k in ("string", "number"):
            out.append("LIT")
        else:
            out.append(t)
    return out


def similarity(a: str, b: str) -> float:
    ta, tb = normalized_tokens(a), normalized_tokens(b)
    if not ta or not tb:
        return 0.0
    return SequenceMatcher(None, ta, tb, autojunk=False).ratio()


# ------------------------------------------------------------- stylometrics
_EXPLAIN = re.compile(
    r"\b(function to|helper function|this function|initiali[sz]e|check (if|whether)|"
    r"edge case|handle[sd]?|iterate|calculate[sd]?|compute[sd]?|print the|read the|"
    r"example usage|main function|time complexity|space complexity|O\(n|ensure|"
    r"validate|in case|otherwise|returns? the|step \d|note:)\b", re.I)
_DOXYGEN = re.compile(r"@(param|return|brief)|\\(param|return|brief)")
_LLM_ARTIFACTS = re.compile(r"```|Here'?s (the|a|an) |As an AI|I hope this|Explanation:|—|’|“")
_COMMENTED_CODE = re.compile(r"(//|/\*)\s*(printf|scanf|for\s*\(|if\s*\(|int |return\b|[a-z_]+\s*=\s*[^=])")
_DEBUG = re.compile(r'printf\s*\(\s*"\s*(debug|DEBUG|test|here|xx|aaa|check)', re.I)
_MODERN = [r"#include\s*<stdbool\.h>", r"\bsize_t\b", r"\bconst\s+\w+\s*\*",
           r"\bEXIT_(SUCCESS|FAILURE)\b", r"fprintf\s*\(\s*stderr",
           r"if\s*\(\s*scanf\s*\(.*\)\s*!=\s*\d", r"\bstatic\s+\w+\s+\w+\s*\(",
           r"\bsnprintf\b", r"\bstrtol\b", r"#define\s+[A-Z_]{3,}\s"]


def _clip(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def stylometric_signals(src: str) -> dict:
    lines = src.replace("\r\n", "\n").split("\n")
    comments, code = split_comments(src)
    code_lines = [l for l in code.split("\n") if l.strip()]
    n_code = max(1, len(code_lines))
    comment_text = "\n".join(comments)
    comment_lines = comment_text.count("\n") + len(comments)

    # identifiers
    idents = [m.group() for m in _TOKEN.finditer(code) if m.lastgroup == "ident"
              and m.group() not in _C_KEYWORDS]
    avg_ident = statistics.mean(map(len, idents)) if idents else 0
    short_ident_ratio = sum(len(i) <= 2 for i in idents) / max(1, len(idents))

    # indentation consistency
    indents = [len(l) - len(l.lstrip(" ")) for l in code_lines if l.startswith(" ")]
    mixed_tabs = any(l.startswith("\t") for l in code_lines) and bool(indents)
    unit = 4 if indents and all(i % 4 == 0 for i in indents) else (
        2 if indents and all(i % 2 == 0 for i in indents) else 0)
    trailing_ws = sum(1 for l in lines if l != l.rstrip()) / max(1, len(lines))
    brace_same = len(re.findall(r"\)\s*\{", code))
    brace_next = len(re.findall(r"\)\s*\n\s*\{", code))
    brace_consistency = abs(brace_same - brace_next) / max(1, brace_same + brace_next)

    n_funcs = len(re.findall(r"^\w[\w\s\*]*\b\w+\s*\([^;]*\)\s*\{?\s*$", code, re.M))
    explain_hits = len(_EXPLAIN.findall(comment_text))
    modern_hits = sum(bool(re.search(p, src)) for p in _MODERN)

    feats = {
        "comment_density": round(comment_lines / n_code, 3),
        "explanatory_comment_phrases": explain_hits,
        "doxygen_tags": len(_DOXYGEN.findall(comment_text)),
        "llm_text_artifacts": len(_LLM_ARTIFACTS.findall(src)),
        "commented_out_code": len(_COMMENTED_CODE.findall(comment_text)),
        "debug_prints": len(_DEBUG.findall(src)),
        "modern_idioms": modern_hits,
        "avg_identifier_length": round(avg_ident, 2),
        "short_identifier_ratio": round(short_ident_ratio, 3),
        "consistent_indent_unit": unit,
        "mixed_tabs_spaces": mixed_tabs,
        "trailing_whitespace_ratio": round(trailing_ws, 3),
        "brace_style_consistency": round(brace_consistency, 3),
        "function_count": n_funcs,
    }

    # Weighted evidence -> 0..100. Positive = more "AI-like", negative = more "human-like".
    ev = [
        ("high comment density", 0.18 * _clip((feats["comment_density"] - 0.15) / 0.35)),
        ("explanatory comment phrasing", 0.18 * _clip(explain_hits / 6)),
        ("doc-comment tags", 0.08 * _clip(feats["doxygen_tags"] / 4)),
        ("LLM text artifacts (markdown, curly quotes, em dashes)", 0.15 * _clip(feats["llm_text_artifacts"] / 2)),
        ("idioms beyond typical course level", 0.14 * _clip(modern_hits / 5)),
        ("long descriptive identifiers", 0.08 * _clip((avg_ident - 4) / 6)),
        ("perfectly consistent formatting", 0.10 * (1.0 if unit and not mixed_tabs and trailing_ws < 0.01
                                                    and brace_consistency > 0.95 else 0.0)),
        ("helper decomposition", 0.05 * _clip((n_funcs - 1) / 4)),
        ("commented-out code (human-like)", -0.10 * _clip(feats["commented_out_code"] / 2)),
        ("leftover debug prints (human-like)", -0.08 * _clip(feats["debug_prints"])),
        ("inconsistent formatting (human-like)", -0.08 * (1.0 if mixed_tabs or trailing_ws > 0.1 else 0.0)),
        ("many 1-2 char identifiers (human-like)", -0.06 * _clip((short_ident_ratio - 0.4) / 0.4)),
    ]
    raw = sum(v for _, v in ev)
    score = round(100 * _clip(raw / 0.85), 1)  # 0.85 ~ max realistic positive sum
    reasons = [f"{name} ({'+' if v > 0 else ''}{v*100:.0f})" for name, v in ev if abs(v) >= 0.02]
    return {"score": score, "features": feats, "contributing_signals": reasons}


# ------------------------------------------------------ cross-submission check
def pairwise_similarity(sources: dict[str, str], threshold: float = 0.85) -> list[dict]:
    pairs = []
    for (a, sa), (b, sb) in combinations(sources.items(), 2):
        s = similarity(sa, sb)
        if s >= threshold:
            pairs.append({"a": a, "b": b, "similarity": round(s, 3)})
    return sorted(pairs, key=lambda p: -p["similarity"])


def combine_ai_scores(stylo: float, ref_sim: float | None, llm_score: float | None,
                      class_baseline: float | None = None) -> dict:
    """class_baseline = median similarity of the whole class to the AI samples.
    On short tasks every correct solution resembles the AI's, so only the
    similarity ABOVE what is normal for this class counts as a signal."""
    parts, weights = [stylo], [0.4]
    if ref_sim is not None:
        if class_baseline is not None and class_baseline < 0.99:
            parts.append(100 * _clip((ref_sim - class_baseline) / (1 - class_baseline)))
        else:  # no class context yet: scale 0.6..0.95 -> 0..100
            parts.append(100 * _clip((ref_sim - 0.6) / 0.35))
        weights.append(0.3)
    if llm_score is not None:
        parts.append(llm_score)
        weights.append(0.3)
    combined = sum(p * w for p, w in zip(parts, weights)) / sum(weights)
    level = "low" if combined < 35 else "medium" if combined < 65 else "high"
    return {"combined_score": round(combined, 1), "level": level}
