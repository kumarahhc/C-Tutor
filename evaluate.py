#!/usr/bin/env python3
"""
Evaluate all C submissions of one assignment.

    python evaluate.py assignments\\lab1
    python evaluate.py assignments\\lab1 --students s001,s004 --force
    python evaluate.py assignments\\lab1 --no-llm          (tests only, fast)

Folder layout of an assignment:
    spec.json            task description, tests, weights
    reference/           your model solution (*.c)  - optional but recommended
    tests/               large input/expected files referenced by spec.json
    submissions/<id>/    one folder per student with their .c/.h files
                         (loose <id>.c files are also accepted)
Results go to  <assignment>/results/ .
"""
from __future__ import annotations

import argparse
import json
import shutil
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

from ceval import ai_detect
from ceval.llm import LLMClient
from ceval.report import write_class_reports, write_student
from ceval.reviewer import ai_judgement, ai_reference_samples, review
from ceval.sandbox import SandboxError, docker_ready, run_sandbox

HERE = Path(__file__).resolve().parent


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def discover(assignment: Path, results: Path) -> dict[str, Path]:
    subs_dir = assignment / "submissions"
    if not subs_dir.is_dir():
        sys.exit(f"Folder not found: {subs_dir}")
    found: dict[str, Path] = {}
    staging = results / ".staging"
    for p in sorted(subs_dir.iterdir()):
        if p.name.startswith("."):
            continue
        if p.is_dir():
            found[p.name] = p
        elif p.suffix.lower() == ".c":  # loose file -> give it its own folder
            d = staging / p.stem
            d.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, d / p.name)
            found[p.stem] = d
    return found


def read_sources(folder: Path) -> dict[str, str]:
    files = {}
    for p in sorted(list(folder.rglob("*.c")) + list(folder.rglob("*.h"))):
        files[str(p.relative_to(folder))] = p.read_text(encoding="utf-8", errors="replace")
    return files


def scores(spec: dict, sb: dict | None, final: dict | None) -> dict:
    w = {"tests": 0.7, "logic": 0.2, "quality": 0.1, **spec.get("weights", {})}
    sc = (sb or {}).get("score") or {}
    pts, mx = float(sc.get("points", 0)), float(sc.get("max_points", 0))
    pct = round(100 * pts / mx, 1) if mx else 0.0
    out = {"test_points": pts, "test_max": mx, "tests_pct": pct, "weights": w}
    if final and isinstance(final.get("logic_score"), (int, float)) \
            and isinstance(final.get("code_quality_score"), (int, float)):
        total = (w["tests"] * pct + w["logic"] * 10 * float(final["logic_score"])
                 + w["quality"] * 10 * float(final["code_quality_score"])) / (w["tests"] + w["logic"] + w["quality"])
        out["suggested_total"] = round(total, 1)
    else:
        out["suggested_total"] = pct  # tests only
    return out


def evaluate_one(sid: str, folder: Path, assignment: Path, spec: dict, cfg: dict,
                 llm: LLMClient | None, ai_samples: list[str]) -> dict:
    t0 = time.perf_counter()
    files = read_sources(folder)
    rec: dict = {"student": sid, "files": list(files), "evaluated_at": datetime.now().isoformat(timespec="seconds"),
                 "status": "ok"}
    if not files:
        rec["status"] = "no .c files in submission"
        rec["scores"] = scores(spec, None, None)
        return rec

    # 1. compile + tests in the sandbox
    log("    sandbox: compiling and running tests ...")
    try:
        sb = run_sandbox("tests", folder, assignment, cfg)
    except SandboxError as e:
        sb = None
        rec["status"] = f"sandbox error: {e}"
    rec["sandbox"] = sb
    if sb:
        if sb["compile"]["ok"]:
            n_ok = sum(t["passed"] for t in sb.get("tests", []))
            log(f"    compiled OK - tests passed {n_ok}/{len(sb.get('tests', []))}")
        else:
            log(f"    COMPILE FAILED - {'; '.join(sb['compile']['errors'][:2])}")
        mem = sum(bool(t.get("sanitizer")) for t in sb.get("tests", []))
        vg = sb.get("valgrind") or {}
        rec["memory_issue_count"] = mem + (1 if vg.get("error_count") or vg.get("definitely_lost_bytes") else 0)

    # 2. LLM logic review
    final = None
    if llm and sb:
        rec["review"] = review(llm, spec, files, sb, folder, assignment, cfg, log=log)
        final = rec["review"].get("final")
        if rec["review"].get("error"):
            log(f"    ! {rec['review']['error']}")

    # 3. AI-generation signals
    code = "\n".join(files.values())
    stylo = ai_detect.stylometric_signals(code)
    ai = {"stylometric": stylo}
    ref_sim = None
    if ai_samples:
        ref_sim = max(ai_detect.similarity(code, s) for s in ai_samples)
        ai["max_similarity_to_ai_samples"] = round(ref_sim, 3)
    llm_score = None
    if llm and cfg.get("agent", {}).get("ai_judgement", True):
        log("    LLM: AI-generation judgement ...")
        ai["llm"] = ai_judgement(llm, spec, files, stylo)
        v = ai["llm"].get("ai_likelihood")
        llm_score = float(v) if isinstance(v, (int, float)) else None
    ai["combined"] = ai_detect.combine_ai_scores(stylo["score"], ref_sim, llm_score)
    rec["ai_detection"] = ai

    rec["scores"] = scores(spec, sb, final)
    rec["seconds"] = round(time.perf_counter() - t0, 1)
    return rec


def main() -> None:
    ap = argparse.ArgumentParser(description="AI-assisted evaluator for C assignments")
    ap.add_argument("assignment", type=Path, help="assignment folder (contains spec.json)")
    ap.add_argument("--config", type=Path, default=HERE / "config.json")
    ap.add_argument("--students", help="comma-separated ids to evaluate (default: all)")
    ap.add_argument("--force", action="store_true", help="re-evaluate students that already have a report")
    ap.add_argument("--no-llm", action="store_true", help="skip all LLM steps (tests and heuristics only)")
    ap.add_argument("--local-sandbox", action="store_true",
                    help="DEBUG ONLY: run student code without Docker (unsafe for untrusted code)")
    a = ap.parse_args()

    cfg = json.loads(a.config.read_text(encoding="utf-8"))
    assignment = a.assignment.resolve()
    spec = json.loads((assignment / "spec.json").read_text(encoding="utf-8"))
    results = assignment / cfg.get("results_dir", "results")
    results.mkdir(parents=True, exist_ok=True)

    if a.local_sandbox:
        cfg.setdefault("sandbox", {})["local"] = True
        log("WARNING: --local-sandbox runs student code directly on this machine.")
    else:
        ok, msg = docker_ready(cfg.get("sandbox", {}).get("image", "ceval-sandbox"))
        if not ok:
            sys.exit(f"Docker sandbox not ready: {msg}")

    llm = None
    if not a.no_llm:
        llm = LLMClient(cfg.get("llm", {}))
        log(f"Checking LLM at {llm.base_url} ...")
        ok, msg = llm.ping()
        if not ok:
            sys.exit(f"LLM not reachable: {msg}\nStart Ollama and check that config.json llm.model matches "
                     "'ollama list', or run with --no-llm.")
        log("LLM ready.")

    subs = discover(assignment, results)
    if a.students:
        wanted = {s.strip() for s in a.students.split(",")}
        subs = {k: v for k, v in subs.items() if k in wanted}
    log(f"{len(subs)} submission(s) found.")

    ai_samples: list[str] = []
    n_samples = int(cfg.get("agent", {}).get("ai_reference_samples", 2))
    if llm and n_samples > 0:
        ai_samples = ai_reference_samples(llm, spec, n_samples, results / ".cache" / "ai_samples.json", log=log)

    start = time.perf_counter()
    for i, (sid, folder) in enumerate(subs.items(), 1):
        if (results / f"{sid}.json").exists() and not a.force:
            log(f"[{i}/{len(subs)}] {sid}: already evaluated (use --force to redo)")
            continue
        log(f"[{i}/{len(subs)}] {sid}")
        rec = evaluate_one(sid, folder, assignment, spec, cfg, llm, ai_samples)
        write_student(results, rec)
        log(f"    done in {rec.get('seconds', 0)}s - suggested total {rec['scores']['suggested_total']}, "
            f"AI signal {rec['ai_detection']['combined']['level'] if 'ai_detection' in rec else '-'}")

    # class-level outputs over ALL reports in the folder (including earlier runs)
    all_subs = discover(assignment, results)
    records = []
    for sid in all_subs:
        p = results / f"{sid}.json"
        if p.exists():
            records.append(json.loads(p.read_text(encoding="utf-8")))
    sources = {sid: "\n".join(read_sources(f).values()) for sid, f in all_subs.items()}
    threshold = float(cfg.get("peer_similarity_threshold", 0.85))
    flagged = ai_detect.pairwise_similarity(sources, threshold)
    # Re-score the AI signal against the class baseline (needs >= 3 students)
    sims = [r["ai_detection"]["max_similarity_to_ai_samples"] for r in records
            if r.get("ai_detection", {}).get("max_similarity_to_ai_samples") is not None]
    baseline = statistics.median(sims) if len(sims) >= 3 else None
    for rec in records:
        ai = rec.get("ai_detection")
        if ai:
            j = (ai.get("llm") or {}).get("ai_likelihood")
            ai["class_baseline_similarity"] = round(baseline, 3) if baseline is not None else None
            ai["combined"] = ai_detect.combine_ai_scores(
                ai["stylometric"]["score"], ai.get("max_similarity_to_ai_samples"),
                float(j) if isinstance(j, (int, float)) else None, baseline)

    for rec in records:  # nearest peer for every student
        best = (None, 0.0)
        for other, src in sources.items():
            if other != rec["student"] and sources.get(rec["student"]):
                s = ai_detect.similarity(sources[rec["student"]], src)
                if s > best[1]:
                    best = (other, s)
        rec["peer_similarity"] = {"peer": best[0], "max": round(best[1], 3)}
        write_student(results, rec)
    write_class_reports(results, records, flagged, spec)

    took = time.perf_counter() - start
    log(f"Finished in {took/60:.1f} min. Reports: {results}")
    if llm:
        s = llm.stats
        log(f"LLM: {s['calls']} calls, {s['seconds']/60:.1f} min, {s['completion_tokens']} tokens generated")


if __name__ == "__main__":
    main()
