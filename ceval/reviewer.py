"""LLM review agent: analyse -> probe (in sandbox) -> conclude.

The model proposes extra inputs; the sandbox runs them against the student
program and the reference solution; the model then confirms or retracts the
issues it suspected, based on that evidence.
"""
from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path

from .llm import LLMClient, LLMError
from .sandbox import SandboxError, run_sandbox

SYSTEM = (
    "You are a meticulous, fair teaching assistant grading C programming assignments. "
    "You check logical correctness against the specification, edge cases, undefined "
    "behaviour and memory safety, and code quality appropriate to the course level. "
    "Cite line numbers. Base claims on the code and on the evidence given; never invent "
    "test results. Answer with a single JSON object and nothing else."
)


def numbered(src: str, limit: int = 12000) -> str:
    if len(src) > limit:
        src = src[:limit] + "\n/* ... truncated ... */"
    return "\n".join(f"{i+1:4d}| {l}" for i, l in enumerate(src.splitlines()))


def sources_text(files: dict[str, str]) -> str:
    return "\n\n".join(f"// ===== {name} =====\n{numbered(code)}" for name, code in files.items())


def tests_text(res: dict) -> str:
    comp = res.get("compile", {})
    lines = [f"Compiled: {'yes' if comp.get('ok') else 'NO'}"]
    if comp.get("errors"):
        lines.append("Compile errors: " + "; ".join(comp["errors"][:8]))
    if comp.get("warnings"):
        lines.append("Warnings: " + "; ".join(comp["warnings"][:10]))
    for t in res.get("tests", []):
        status = "PASS" if t["passed"] else "FAIL"
        if t["hidden"]:
            lines.append(f"- {t['name']}: {status} - {t['reason']} [hidden test]")
            continue
        lines.append(f"- {t['name']}: {status} - {t['reason']}")
        if not t["passed"]:
            lines.append(f"    input: {t['input'][:200]!r}\n    expected: {t['expected'][:200]!r}\n"
                         f"    actual: {t['actual'][:200]!r}")
        if t.get("sanitizer"):
            lines.append("    sanitizer: " + "; ".join(t["sanitizer"]))
    vg = res.get("valgrind")
    if vg:
        lines.append(f"Valgrind: {vg['error_count']} errors, {vg['definitely_lost_bytes']} bytes definitely lost"
                     + (f", issues: {', '.join(vg['issues'])}" if vg["issues"] else ""))
    if res.get("static_analysis"):
        lines.append("cppcheck: " + "; ".join(res["static_analysis"][:8]))
    return "\n".join(lines)


def review(llm: LLMClient, spec: dict, files: dict[str, str], test_res: dict,
           submission: Path, assignment: Path, cfg: dict, log=print) -> dict:
    agent = cfg.get("agent", {})
    max_probes = int(agent.get("max_probes", 5))
    ctx = (f"## Assignment ({spec.get('course_level', 'introductory C course')})\n"
           f"{spec.get('description', '')}\n\n"
           f"## Rubric\n{spec.get('rubric', 'Correctness, edge cases, memory safety, clarity.')}\n\n"
           f"## Student code\n```c\n{sources_text(files)}\n```\n\n"
           f"## Automated results\n{tests_text(test_res)}\n")

    # -- step 1: analyse and propose probes (fast, no thinking) --------------
    step1 = [{"role": "system", "content": SYSTEM},
             {"role": "user", "content": ctx + f"""
## Task (step 1 of 2)
Trace how the program works and list issues you suspect. Then propose up to {max_probes}
NEW stdin inputs (not already in the tests) that would expose those issues or untested
edge cases described in the assignment. Keep inputs small.
Return JSON:
{{"logic_summary": "...",
  "suspected_issues": [{{"line": 0, "severity": "critical|major|minor", "issue": "..."}}],
  "probe_tests": [{{"name": "...", "stdin": "...", "why": "..."}}]}}"""}]
    log("    LLM: analysing code ...")
    try:
        a1 = llm.chat_json(step1, think=bool(agent.get("think_analyse", False)))
    except LLMError as e:
        return {"error": f"analyse step failed: {e}"}

    # -- act: run probes in the sandbox -------------------------------------
    probes_out: dict = {"probes": []}
    probe_list = [p for p in (a1.get("probe_tests") or []) if isinstance(p, dict)][:max_probes]
    if probe_list and test_res.get("compile", {}).get("ok"):
        log(f"    sandbox: running {len(probe_list)} probe input(s) ...")
        with tempfile.TemporaryDirectory(prefix="ceval_probe_") as d:
            pf = Path(d) / "probes.json"
            pf.write_text(json.dumps(probe_list), encoding="utf-8")
            try:
                probes_out = run_sandbox("probe", submission, assignment, cfg, pf)
            except SandboxError as e:
                probes_out = {"probes": [], "error": str(e)}

    ref_note = ("reference_stdout comes from the instructor's reference solution and is authoritative."
                if probes_out.get("reference_available") else
                "No reference solution was available: judge the student output against the specification yourself.")

    # -- step 2: conclude (thinking on by default) ----------------------------
    step2 = step1 + [
        {"role": "assistant", "content": json.dumps(a1)},
        {"role": "user", "content": f"""
## Probe results (executed in the sandbox)
{ref_note}
{json.dumps(probes_out.get('probes', []), indent=1)[:8000]}

## Task (step 2 of 2)
Give the final assessment. Keep only issues supported by the code or the evidence.
Return JSON:
{{"correctness_verdict": "correct|mostly_correct|partially_correct|incorrect",
  "logic_score": 0-10,
  "code_quality_score": 0-10,
  "confirmed_issues": [{{"line": 0, "severity": "critical|major|minor", "issue": "...", "evidence": "..."}}],
  "retracted_issues": ["..."],
  "edge_cases_missed": ["..."],
  "strengths": ["..."],
  "feedback_to_student": "3-5 constructive sentences, no numeric grades"}}"""}]
    log("    LLM: concluding (thinking) ...")
    try:
        a2 = llm.chat_json(step2, think=bool(agent.get("think_conclude", True)))
    except LLMError as e:
        return {"analysis": a1, "probes": probes_out, "error": f"conclude step failed: {e}"}
    return {"analysis": a1, "probes": probes_out, "final": a2}


def ai_judgement(llm: LLMClient, spec: dict, files: dict[str, str], stylo: dict) -> dict:
    msgs = [{"role": "system", "content": SYSTEM},
            {"role": "user", "content": f"""
Assess whether this submission for a {spec.get('course_level', 'introductory C course')}
shows signs of being generated by an AI assistant rather than written by the student.
AI-like signs: explanatory comments on nearly every block, textbook structure, idioms beyond
the course level, input validation the task never asked for, uniform style.
Human-like signs: inconsistent style, leftover debug code, unusual-but-working approaches,
typos, commented-out attempts. Good human code exists, so give high scores only when
several strong signals agree.

Assignment: {spec.get('description', '')[:1500]}
Heuristic features: {json.dumps(stylo['features'])}

```c
{sources_text(files)}
```
Return JSON: {{"ai_likelihood": 0-100, "signals_for": ["..."], "signals_against": ["..."],
 "questions_to_ask_student": ["3 short questions about THIS code that test real understanding"]}}"""}]
    try:
        return llm.chat_json(msgs, think=False)
    except LLMError as e:
        return {"error": str(e)}


def ai_reference_samples(llm: LLMClient, spec: dict, n: int, cache: Path, log=print) -> list[str]:
    """Solutions written by the model itself; cached per assignment."""
    if cache.exists():
        data = json.loads(cache.read_text(encoding="utf-8"))
        if len(data) >= n:
            return data[:n]
    samples = []
    styles = ["as a typical AI assistant would", "concisely, as a student might ask an AI to",
              "with helper functions and input validation"]
    for i in range(n):
        log(f"  generating AI reference solution {i+1}/{n} ...")
        msgs = [{"role": "system", "content": "You are an expert C programmer."},
                {"role": "user", "content": f"Write a complete C11 program for this assignment, "
                 f"{styles[i % len(styles)]}.\n\n{spec.get('description', '')}\n\n"
                 "Reply with only the source code in one ```c code block."}]
        try:
            text = llm.chat(msgs, think=False)
            m = re.search(r"```(?:c|C)?\s*\n(.*?)```", text, re.S)
            code = m.group(1) if m else text
            if "main" in code:
                samples.append(code)
        except LLMError as e:
            log(f"  ! could not generate sample: {e}")
            break
    if samples:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(samples, indent=1), encoding="utf-8")
    return samples
