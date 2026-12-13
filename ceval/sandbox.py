"""Host-side bridge to the sandbox: runs sandbox_runner.py inside Docker
(default) or, for debugging only, directly on this machine."""
from __future__ import annotations

import json
import subprocess
import sys
import uuid
from pathlib import Path

BEGIN, END = "===CEVAL-JSON-BEGIN===", "===CEVAL-JSON-END==="
RUNNER = Path(__file__).resolve().parent.parent / "docker" / "sandbox_runner.py"


class SandboxError(RuntimeError):
    pass


def _bind(src: Path, dst: str) -> list[str]:
    return ["--mount", f"type=bind,source={src.resolve()},target={dst},readonly"]


def run_sandbox(mode: str, submission: Path, assignment: Path, cfg: dict,
                probes_file: Path | None = None) -> dict:
    sb = cfg.get("sandbox", {})
    timeout = int(sb.get("timeout_sec", 600))
    spec = assignment / "spec.json"
    ref = assignment / "reference"
    tests = assignment / "tests"

    if sb.get("local", False):
        cmd = [sys.executable, str(RUNNER), mode, "--src", str(submission),
               "--spec", str(spec), "--ref", str(ref)]
        if probes_file:
            cmd += ["--probes", str(probes_file)]
        name = None
    else:
        name = f"ceval_{uuid.uuid4().hex[:10]}"
        cmd = ["docker", "run", "--rm", "--name", name,
               "--network", "none",
               "--memory", sb.get("memory", "1g"), "--memory-swap", sb.get("memory", "1g"),
               "--cpus", str(sb.get("cpus", 1)),
               "--pids-limit", str(sb.get("pids_limit", 128)),
               "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
               "--read-only", "--tmpfs", "/tmp:rw,exec,nosuid,size=256m",
               *_bind(submission, "/src"),
               *_bind(spec, "/assignment/spec.json")]
        if tests.exists():
            cmd += _bind(tests, "/assignment/tests")
        if ref.exists():
            cmd += _bind(ref, "/assignment/reference")
        if probes_file:
            cmd += _bind(probes_file.parent, "/probes")
        cmd += [sb.get("image", "ceval-sandbox"), mode]

    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        if name:
            subprocess.run(["docker", "kill", name], capture_output=True)
        raise SandboxError(f"sandbox exceeded {timeout}s")
    except FileNotFoundError as e:
        raise SandboxError("docker not found - is Docker Desktop running and on PATH?") from e

    out = r.stdout
    if BEGIN not in out or END not in out:
        raise SandboxError(f"no result from sandbox (exit {r.returncode}): {r.stderr.strip()[-600:]}")
    payload = out.split(BEGIN, 1)[1].split(END, 1)[0].strip()
    data = json.loads(payload)
    if "fatal_error" in data:
        raise SandboxError(data["fatal_error"])
    return data


def docker_ready(image: str) -> tuple[bool, str]:
    try:
        r = subprocess.run(["docker", "image", "inspect", image], capture_output=True, text=True, timeout=60)
    except FileNotFoundError:
        return False, "docker command not found"
    except subprocess.TimeoutExpired:
        return False, "docker did not respond (is Docker Desktop running?)"
    if r.returncode != 0:
        return False, f"image '{image}' not found - build it with: docker build -t {image} ./docker"
    return True, "ok"
