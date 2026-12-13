"""Write per-student JSON/Markdown reports, a class CSV and a summary."""
from __future__ import annotations

import csv
import json
from pathlib import Path

CSV_FIELDS = ["student", "compiled", "tests_passed", "tests_total", "test_points", "test_max",
              "tests_pct", "logic_score", "quality_score", "verdict", "suggested_total",
              "memory_issues", "ai_signal_level", "ai_signal_score", "max_peer_similarity",
              "most_similar_peer", "status"]


def write_student(out_dir: Path, rec: dict) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{rec['student']}.json").write_text(json.dumps(rec, indent=2), encoding="utf-8")
    (out_dir / f"{rec['student']}.md").write_text(student_markdown(rec), encoding="utf-8")


def _row(rec: dict) -> dict:
    sb = rec.get("sandbox") or {}
    tests = sb.get("tests", [])
    final = (rec.get("review") or {}).get("final") or {}
    ai = rec.get("ai_detection", {}).get("combined", {})
    sc = rec.get("scores", {})
    return {
        "student": rec["student"],
        "compiled": (sb.get("compile") or {}).get("ok", False),
        "tests_passed": sum(t["passed"] for t in tests), "tests_total": len(tests),
        "test_points": sc.get("test_points"), "test_max": sc.get("test_max"),
        "tests_pct": sc.get("tests_pct"),
        "logic_score": final.get("logic_score"), "quality_score": final.get("code_quality_score"),
        "verdict": final.get("correctness_verdict"), "suggested_total": sc.get("suggested_total"),
        "memory_issues": rec.get("memory_issue_count", 0),
        "ai_signal_level": ai.get("level"), "ai_signal_score": ai.get("combined_score"),
        "max_peer_similarity": rec.get("peer_similarity", {}).get("max"),
        "most_similar_peer": rec.get("peer_similarity", {}).get("peer"),
        "status": rec.get("status", "ok"),
    }


def write_class_reports(out_dir: Path, records: list[dict], flagged_pairs: list[dict], spec: dict) -> None:
    with open(out_dir / "results.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        w.writeheader()
        for r in sorted(records, key=lambda r: r["student"]):
            w.writerow(_row(r))

    lines = [f"# {spec.get('assignment', 'Assignment')} - class summary", "",
             f"Submissions evaluated: **{len(records)}**", "",
             "| Student | Compiled | Tests | Logic | Quality | Suggested | AI signal | Peer sim. |",
             "|---|---|---|---|---|---|---|---|"]
    for r in sorted(records, key=lambda r: r["student"]):
        x = _row(r)
        lines.append(f"| [{x['student']}]({x['student']}.md) | {'yes' if x['compiled'] else '**no**'} | "
                     f"{str(x['tests_passed']) + '/' + str(x['tests_total']) if x['compiled'] else 'not run'} | {x['logic_score'] if x['logic_score'] is not None else '-'} | "
                     f"{x['quality_score'] if x['quality_score'] is not None else '-'} | "
                     f"{x['suggested_total'] if x['suggested_total'] is not None else '-'} | "
                     f"{x['ai_signal_level'] or '-'} ({x['ai_signal_score'] if x['ai_signal_score'] is not None else '-'}) | "
                     f"{x['max_peer_similarity'] if x['max_peer_similarity'] is not None else '-'} |")
    lines += ["", "## Possible copying between students", ""]
    if flagged_pairs:
        lines += ["Structural similarity after removing comments and renaming identifiers. "
                  "Short assignments naturally produce similar code; compare the files manually.", ""]
        lines += [f"- **{p['a']}** <-> **{p['b']}**: {p['similarity']:.2f}" for p in flagged_pairs]
    else:
        lines.append("No pairs above the similarity threshold.")
    lines += ["", "## How to read the AI signal", "",
              "The AI signal combines style heuristics, similarity to solutions the local model wrote "
              "for this task, and the model's own judgement. It is an **indicator for follow-up, not "
              "proof**. Use the suggested questions in each student report for a short oral check."]
    (out_dir / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def student_markdown(rec: dict) -> str:
    sb = rec.get("sandbox") or {}
    comp = sb.get("compile") or {}
    rv = rec.get("review") or {}
    final = rv.get("final") or {}
    ai = rec.get("ai_detection", {})
    sc = rec.get("scores", {})
    L = [f"# {rec['student']}", "",
         f"Files: {', '.join(rec.get('files', [])) or '-'}  ", f"Evaluated: {rec.get('evaluated_at', '')}", ""]
    if rec.get("status") != "ok":
        L += [f"> **Status:** {rec.get('status')}", ""]

    L += ["## Scores", "",
          f"- Tests: **{sc.get('test_points', 0)}/{sc.get('test_max', 0)}** ({sc.get('tests_pct', 0)}%)",
          f"- Logic (LLM): {final.get('logic_score', '-')}/10 - verdict: {final.get('correctness_verdict', '-')}",
          f"- Code quality (LLM): {final.get('code_quality_score', '-')}/10",
          f"- Suggested total: **{sc.get('suggested_total', '-')}** / 100 (weights: {sc.get('weights')})", ""]

    L += ["## Compilation", "", f"Compiled: {'yes' if comp.get('ok') else '**NO**'}"]
    for e in comp.get("errors", []):
        L.append(f"- error: `{e}`")
    for w in comp.get("warnings", []):
        L.append(f"- warning: `{w}`")
    L.append("")

    if sb.get("tests"):
        L += ["## Tests", "", "| Test | Result | Points | Detail |", "|---|---|---|---|"]
        for t in sb["tests"]:
            det = t["reason"] + (f"; sanitizer: {'; '.join(t['sanitizer'])}" if t.get("sanitizer") else "")
            L.append(f"| {t['name']}{' (hidden)' if t['hidden'] else ''} | {'PASS' if t['passed'] else 'FAIL'} | "
                     f"{t['points']:g}/{t['max_points']:g} | {det.replace('|', '/')} |")
        fails = [t for t in sb["tests"] if not t["passed"]]
        for t in fails[:5]:
            L += ["", f"<details><summary>{t['name']}: input / expected / actual</summary>", "",
                  "```text", t["input"][:800], "```", "Expected:", "```text", t["expected"][:800], "```",
                  "Actual:", "```text", t["actual"][:800], "```", "</details>"]
        L.append("")

    vg = sb.get("valgrind")
    if vg or sb.get("static_analysis"):
        L += ["## Memory & static analysis", ""]
        if vg:
            L.append(f"- Valgrind: {vg['error_count']} error(s), {vg['definitely_lost_bytes']} bytes definitely lost"
                     + (f" - {', '.join(vg['issues'])}" if vg["issues"] else ""))
        for s in (sb.get("static_analysis") or [])[:15]:
            L.append(f"- cppcheck: `{s}`")
        L.append("")

    if final:
        L += ["## Logic review (LLM)", ""]
        if rv.get("analysis", {}).get("logic_summary"):
            L += [f"_How it works:_ {rv['analysis']['logic_summary']}", ""]
        if final.get("confirmed_issues"):
            L.append("**Issues**")
            for i in final["confirmed_issues"]:
                if isinstance(i, dict):
                    L.append(f"- [{i.get('severity', '?')}] line {i.get('line', '?')}: {i.get('issue', '')}"
                             + (f" _(evidence: {i['evidence']})_" if i.get("evidence") else ""))
                else:
                    L.append(f"- {i}")
        for title, key in (("Edge cases missed", "edge_cases_missed"), ("Strengths", "strengths"),
                           ("Retracted after probing", "retracted_issues")):
            if final.get(key):
                L += ["", f"**{title}**"] + [f"- {x}" for x in final[key]]
        probes = (rv.get("probes") or {}).get("probes", [])
        if probes:
            L += ["", "**Probe inputs run by the agent**", "", "| Probe | Matches reference | Note |", "|---|---|---|"]
            for p in probes:
                m = p.get("matches_reference")
                note = "timeout" if p.get("timed_out") else (p.get("signal") or "")
                if p.get("sanitizer"):
                    note += " " + "; ".join(p["sanitizer"])
                L.append(f"| {p.get('name')} | {'-' if m is None else ('yes' if m else '**no**')} | {note.strip()} |")
        if final.get("feedback_to_student"):
            L += ["", "**Feedback for the student**", "", f"> {final['feedback_to_student']}"]
        L.append("")
    elif rv.get("error"):
        L += ["## Logic review (LLM)", "", f"Not completed: {rv['error']}", ""]

    if ai:
        c = ai.get("combined", {})
        L += ["## AI-generation signals (indicator only)", "",
              f"- Combined: **{c.get('level', '-')}** ({c.get('combined_score', '-')}/100)",
              f"- Style heuristics: {ai.get('stylometric', {}).get('score', '-')}/100 - "
              + ", ".join(ai.get("stylometric", {}).get("contributing_signals", [])[:6])]
        if ai.get("max_similarity_to_ai_samples") is not None:
            base = ai.get("class_baseline_similarity")
            L.append(f"- Similarity to model-written solutions: {ai['max_similarity_to_ai_samples']:.2f}"
                     + (f" (class median {base:.2f})" if base is not None else ""))
        j = ai.get("llm") or {}
        if "ai_likelihood" in j:
            L.append(f"- Model judgement: {j['ai_likelihood']}/100")
            for s in j.get("signals_for", [])[:5]:
                L.append(f"  - for: {s}")
            for s in j.get("signals_against", [])[:5]:
                L.append(f"  - against: {s}")
            if j.get("questions_to_ask_student"):
                L += ["", "**Questions for a short oral check**"] + [f"1. {q}" for q in j["questions_to_ask_student"]]
        ps = rec.get("peer_similarity", {})
        if ps.get("peer"):
            L += ["", f"Most similar other submission: **{ps['peer']}** ({ps['max']:.2f})"]
        L.append("")
    return "\n".join(L)
