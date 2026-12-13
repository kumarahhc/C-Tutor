#!/usr/bin/env python3
"""
ceval sandbox runner - executes INSIDE the Docker container.

Untrusted student code is compiled and executed only here (no network,
read-only inputs, resource limits). The result is printed to stdout as one
JSON document between two marker lines; the host-side evaluator parses it.

Modes
  tests  : compile (normal + sanitizer build), run every test in the spec,
           run valgrind on one input, run cppcheck.
  probe  : run extra inputs (proposed by the LLM) against the student program
           AND the reference solution, and compare.

Default paths are the container mount points; they can be overridden for
local debugging (see evaluate.py --local-sandbox).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BEGIN, END = "===CEVAL-JSON-BEGIN===", "===CEVAL-JSON-END==="
KEEP = 4000          # chars of stdout/stderr kept per run in the report
PIPE_CAP = 2_000_000  # bytes read from a child before it is considered runaway

SAN_ENV = {
    # LeakSanitizer needs ptrace, which Docker blocks; valgrind covers leaks.
    "ASAN_OPTIONS": "detect_leaks=0:halt_on_error=1:abort_on_error=0:color=never",
    "UBSAN_OPTIONS": "print_stacktrace=1:halt_on_error=0:color=never",
}


# --------------------------------------------------------------------- spec
def load_spec(path: Path) -> dict:
    spec = json.loads(path.read_text(encoding="utf-8"))
    spec.setdefault("compiler", {})
    spec["compiler"].setdefault("flags", ["-std=c11", "-Wall", "-Wextra", "-O0", "-g"])
    spec["compiler"].setdefault("link", ["-lm"])
    spec.setdefault("timeout_sec", 2)
    spec.setdefault("memory_mb", 256)
    spec.setdefault("tests", [])
    tests_dir = path.parent / spec.get("tests_dir", "tests")
    for i, t in enumerate(spec["tests"]):
        t.setdefault("name", f"test{i+1}")
        if "input_file" in t:
            t["input"] = (tests_dir / t["input_file"]).read_text(encoding="utf-8")
        if "expected_file" in t:
            t["expected"] = (tests_dir / t["expected_file"]).read_text(encoding="utf-8")
        t.setdefault("input", "")
        t.setdefault("points", 1)
        t.setdefault("compare", "trim")
    return spec


# ------------------------------------------------------------------ compile
_DIAG = re.compile(r"^(?P<file>[^:\n]+):(?P<line>\d+):(?:\d+:)?\s*(?P<kind>warning|error|fatal error):\s*(?P<msg>.*)$", re.M)


def c_sources(folder: Path) -> list[Path]:
    return sorted(p for p in folder.rglob("*.c") if not any(part.startswith(".") for part in p.parts))


def compile_c(sources: list[Path], exe: Path, spec: dict, extra: list[str] | None = None) -> dict:
    if not sources:
        return {"ok": False, "errors": ["no .c files found"], "warnings": [], "stderr": ""}
    inc = sorted({str(s.parent) for s in sources})
    cmd = ["gcc", *spec["compiler"]["flags"], *(extra or []),
           *sum([["-I", d] for d in inc], []), *map(str, sources), "-o", str(exe),
           *spec["compiler"]["link"]]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=90, errors="replace")
    except subprocess.TimeoutExpired:
        return {"ok": False, "errors": ["compilation timed out"], "warnings": [], "stderr": ""}
    warnings, errors = [], []
    for m in _DIAG.finditer(r.stderr):
        line = f"{Path(m['file']).name}:{m['line']}: {m['msg']}"
        (errors if "error" in m["kind"] else warnings).append(line)
    ok = r.returncode == 0 and exe.exists()
    if not ok and not errors:
        errors = [l for l in r.stderr.splitlines() if l.strip()][-10:] or ["unknown compile failure"]
    return {"ok": ok, "warnings": warnings, "errors": errors, "stderr": r.stderr[-KEEP:]}


# ---------------------------------------------------------------------- run
def _limits(mem_mb: int, cpu_s: int):
    def apply():
        import resource
        os.setsid()
        lims = [(resource.RLIMIT_CPU, cpu_s), (resource.RLIMIT_FSIZE, 16 * 1024 * 1024),
                (resource.RLIMIT_CORE, 0)]
        if mem_mb > 0:  # 0 = no address-space cap (sanitizers/valgrind need it)
            lims.append((resource.RLIMIT_AS, mem_mb * 1024 * 1024))
        for lim, val in lims:
            try:
                resource.setrlimit(lim, (val, val))
            except (ValueError, OSError):
                pass
    return apply


def run(cmd: list[str], stdin: str, timeout: float, mem_mb: int, env_extra: dict | None = None) -> dict:
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", **(env_extra or {})}
    workdir = tempfile.mkdtemp(prefix="run_")   # program's working directory
    iodir = tempfile.mkdtemp(prefix="io_")      # stdin/stdout files, outside cwd
    # Files instead of pipes: RLIMIT_FSIZE then caps runaway output (SIGXFSZ)
    # instead of filling this process's memory.
    inp, outp, errp = (Path(iodir) / n for n in ("in", "out", "err"))
    inp.write_bytes(stdin.encode())
    start = time.perf_counter()
    with open(inp, "rb") as fi, open(outp, "wb") as fo, open(errp, "wb") as fe:
        p = subprocess.Popen(cmd, stdin=fi, stdout=fo, stderr=fe, cwd=workdir, env=env,
                             preexec_fn=_limits(mem_mb, int(math.ceil(timeout)) + 1))
        timed_out = False
        try:
            p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                p.kill()
            p.wait()
    elapsed = round(time.perf_counter() - start, 4)
    with open(outp, "rb") as f:
        out = f.read(PIPE_CAP)
    with open(errp, "rb") as f:
        err = f.read(PIPE_CAP)
    shutil.rmtree(workdir, ignore_errors=True)
    shutil.rmtree(iodir, ignore_errors=True)
    rc = p.returncode
    sig = None
    if not timed_out and rc is not None and rc < 0:
        try:
            sig = signal.Signals(-rc).name
        except ValueError:
            sig = f"signal {-rc}"
        if sig == "SIGXFSZ":
            sig = "SIGXFSZ (output limit exceeded)"
    return {
        "stdout": out.decode(errors="replace"),
        "stderr": err.decode(errors="replace"),
        "exit_code": rc, "timed_out": timed_out, "crashed": sig is not None,
        "signal": sig, "elapsed": elapsed,
    }


# ------------------------------------------------------------------ compare
def _lines(s: str) -> list[str]:
    return [l.rstrip() for l in s.replace("\r\n", "\n").strip().split("\n")]


def _float_eq(a: str, b: str, tol: float) -> bool:
    ta, tb = a.split(), b.split()
    if len(ta) != len(tb):
        return False
    for x, y in zip(ta, tb):
        try:
            if not math.isclose(float(x), float(y), rel_tol=tol, abs_tol=tol):
                return False
        except ValueError:
            if x != y:
                return False
    return True


def compare(actual: str, expected: str | None, mode: str, tol: float = 1e-6) -> tuple[bool, str]:
    if expected is None:
        return True, "no expected output defined"
    ok = {
        "exact": lambda: actual == expected,
        "trim": lambda: _lines(actual) == _lines(expected),
        "tokens": lambda: actual.split() == expected.split(),
        "icase": lambda: actual.lower().split() == expected.lower().split(),
        "contains": lambda: expected.strip() in actual,
        "regex": lambda: re.search(expected, actual, re.S | re.M) is not None,
        "float": lambda: _float_eq(actual, expected, tol),
    }.get(mode)
    if ok is None:
        return False, f"unknown compare mode '{mode}'"
    res = ok()
    return res, "output matches" if res else f"wrong output ({mode} compare)"


def judge(test: dict, r: dict) -> tuple[bool, str]:
    if r["timed_out"]:
        return False, "timeout (possible infinite loop or waiting for input)"
    if r["crashed"]:
        return False, f"crashed ({r['signal']})"
    passed, reason = compare(r["stdout"], test.get("expected"), test["compare"],
                             float(test.get("tolerance", 1e-6)))
    want = test.get("expected_exit_code")
    if want is not None and r["exit_code"] != want:
        return False, f"exit code {r['exit_code']}, expected {want}"
    return passed, reason


def sanitizer_findings(stderr: str) -> list[str]:
    found = []
    for m in re.finditer(r"ERROR: AddressSanitizer: ([^\n]+)", stderr):
        found.append("ASan: " + m.group(1).split(" on address")[0].strip())
    for m in re.finditer(r"([\w./-]+\.c:\d+:\d+): runtime error: ([^\n]+)", stderr):
        found.append(f"UBSan: {Path(m.group(1)).name}: {m.group(2).strip()}")
    return list(dict.fromkeys(found))[:10]


def valgrind_check(exe: Path, stdin: str, timeout: float) -> dict | None:
    if not shutil.which("valgrind"):
        return None
    r = run(["valgrind", "--leak-check=full", "--error-exitcode=99", "--track-origins=no",
             str(exe)], stdin, timeout * 20 + 10, 0)
    log = r["stderr"]
    def num(pat):
        m = re.search(pat, log)
        return int(m.group(1).replace(",", "")) if m else 0
    issues = sorted(set(re.findall(r"==\d+== (Invalid (?:read|write) of size \d+|Conditional jump or move depends on uninitialised value\(s\)|Invalid free\(\) / delete / delete\[\] / realloc\(\)|Mismatched free\(\))", log)))
    return {
        "definitely_lost_bytes": num(r"definitely lost: ([\d,]+) bytes"),
        "indirectly_lost_bytes": num(r"indirectly lost: ([\d,]+) bytes"),
        "error_count": num(r"ERROR SUMMARY: ([\d,]+) errors"),
        "issues": issues, "timed_out": r["timed_out"],
    }


def cppcheck(sources: list[Path]) -> list[str] | None:
    if not shutil.which("cppcheck"):
        return None
    r = subprocess.run(["cppcheck", "--enable=warning,style,performance,portability", "--inconclusive",
                        "--quiet", "--template={file}:{line}: [{severity}] {message} ({id})",
                        *map(str, sources)], capture_output=True, text=True, timeout=120, errors="replace")
    return [re.sub(r"^.*/", "", l) for l in r.stderr.splitlines() if l.strip()][:40]


# -------------------------------------------------------------------- modes
def build_all(src: Path, ref: Path | None, spec: dict, build: Path):
    srcs = c_sources(src)
    student = compile_c(srcs, build / "student", spec)
    sanitized = None
    if student["ok"]:
        s = compile_c(srcs, build / "student_san", spec,
                      ["-fsanitize=address,undefined", "-fno-omit-frame-pointer"])
        sanitized = build / "student_san" if s["ok"] else None
    ref_exe = None
    if ref and ref.exists() and c_sources(ref):
        r = compile_c(c_sources(ref), build / "reference", spec)
        ref_exe = build / "reference" if r["ok"] else None
    return srcs, student, sanitized, ref_exe


def mode_tests(a, spec: dict) -> dict:
    build = Path(tempfile.mkdtemp(prefix="build_"))
    srcs, comp, san_exe, ref_exe = build_all(Path(a.src), Path(a.ref) if a.ref else None, spec, build)
    result = {"mode": "tests", "sources": [p.name for p in srcs], "compile": comp,
              "reference_available": ref_exe is not None, "tests": [],
              "static_analysis": cppcheck(srcs) if srcs else None, "valgrind": None}
    if not comp["ok"]:
        result["score"] = {"points": 0, "max_points": sum(float(t["points"]) for t in spec["tests"])}
        return result

    exe = build / "student"
    tmo, mem = float(spec["timeout_sec"]), int(spec["memory_mb"])
    for t in spec["tests"]:
        expected_source = "spec"
        if t.get("expected") is None and ref_exe:  # fill missing expected output from reference
            t["expected"] = run([str(ref_exe)], t["input"], tmo * 5, mem)["stdout"]
            expected_source = "reference"
        r = run([str(exe), *t.get("args", [])], t["input"], float(t.get("timeout_sec", tmo)), mem)
        passed, reason = judge(t, r)
        san = []
        if san_exe and not r["timed_out"]:
            rs = run([str(san_exe), *t.get("args", [])], t["input"], float(t.get("timeout_sec", tmo)) * 5,
                     0, SAN_ENV)
            san = sanitizer_findings(rs["stderr"])
        result["tests"].append({
            "name": t["name"], "passed": passed, "reason": reason,
            "points": float(t["points"]) if passed else 0.0, "max_points": float(t["points"]),
            "hidden": bool(t.get("hidden", False)),
            "input": t["input"][:KEEP], "expected": (t.get("expected") or "")[:KEEP],
            "expected_source": expected_source,
            "actual": r["stdout"][:KEEP], "stderr": r["stderr"][:1500],
            "exit_code": r["exit_code"], "elapsed": r["elapsed"],
            "timed_out": r["timed_out"], "crashed": r["crashed"], "signal": r["signal"],
            "sanitizer": san,
        })
    vg_input = next((t["input"] for t in spec["tests"] if t.get("valgrind", False)),
                    spec["tests"][0]["input"] if spec["tests"] else "")
    result["valgrind"] = valgrind_check(exe, vg_input, tmo)
    result["score"] = {"points": sum(t["points"] for t in result["tests"]),
                       "max_points": sum(t["max_points"] for t in result["tests"])}
    shutil.rmtree(build, ignore_errors=True)
    return result


def mode_probe(a, spec: dict) -> dict:
    probes = json.loads(Path(a.probes).read_text(encoding="utf-8"))
    build = Path(tempfile.mkdtemp(prefix="build_"))
    _, comp, san_exe, ref_exe = build_all(Path(a.src), Path(a.ref) if a.ref else None, spec, build)
    out = {"mode": "probe", "reference_available": ref_exe is not None, "probes": []}
    if not comp["ok"]:
        out["error"] = "student code does not compile"
        return out
    tmo, mem = float(spec["timeout_sec"]), int(spec["memory_mb"])
    for p in probes[:10]:
        stdin = str(p.get("stdin", ""))
        r = run([str(build / "student")], stdin, tmo, mem)
        item = {"name": p.get("name"), "why": p.get("why"), "stdin": stdin[:1500],
                "student_stdout": r["stdout"][:1500], "timed_out": r["timed_out"],
                "crashed": r["crashed"], "signal": r["signal"], "exit_code": r["exit_code"]}
        if san_exe and not r["timed_out"]:
            item["sanitizer"] = sanitizer_findings(run([str(san_exe)], stdin, tmo * 5, 0, SAN_ENV)["stderr"])
        if ref_exe:
            rr = run([str(ref_exe)], stdin, tmo * 5, mem)
            item["reference_stdout"] = rr["stdout"][:1500]
            item["matches_reference"] = (not r["timed_out"] and not r["crashed"]
                                         and compare(r["stdout"], rr["stdout"], spec.get("probe_compare", "tokens"))[0])
        out["probes"].append(item)
    shutil.rmtree(build, ignore_errors=True)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["tests", "probe"])
    ap.add_argument("--src", default="/src")
    ap.add_argument("--spec", default="/assignment/spec.json")
    ap.add_argument("--ref", default="/assignment/reference")
    ap.add_argument("--probes", default="/probes/probes.json")
    a = ap.parse_args()
    try:
        spec = load_spec(Path(a.spec))
        res = mode_tests(a, spec) if a.mode == "tests" else mode_probe(a, spec)
    except Exception as e:  # report, never crash silently
        res = {"mode": a.mode, "fatal_error": f"{type(e).__name__}: {e}"}
    sys.stdout.write(f"{BEGIN}\n{json.dumps(res)}\n{END}\n")


if __name__ == "__main__":
    main()
