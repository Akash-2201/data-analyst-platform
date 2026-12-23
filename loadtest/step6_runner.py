"""
Step 6 Runner:
  - Starts backend server_harness on port 8000 (copied DB, separate storage, mocked Gemini)
  - Starts `vite preview --host 127.0.0.1 --port 5173`
  - Runs `node loadtest/step6_browser_timing.mjs` (10k and 100k Review & Visualize timings)
  - Captures backend RSS before/during/after and tears down both processes cleanly.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import requests

LOADTEST_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = LOADTEST_DIR.parent
FRONTEND_DIR = PROJECT_ROOT / "frontend"
BACKEND_PYTHON = PROJECT_ROOT / "backend" / "venv" / "Scripts" / "python.exe"
HARNESS_SCRIPT = LOADTEST_DIR / "server_harness.py"
MJS_SCRIPT = LOADTEST_DIR / "step6_browser_timing.mjs"
RUNTIME_DIR = LOADTEST_DIR / "runtime"

sys.path.insert(0, str(LOADTEST_DIR))
from auth_tokens import get_two_account_sessions  # noqa: E402


def kill_tree(pid: int | None) -> None:
    if pid:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def main() -> None:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    get_two_account_sessions()

    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUNBUFFERED"] = "1"

    pid_file = RUNTIME_DIR / "step6_8000.pid"
    pid_file.unlink(missing_ok=True)
    be_log = open(RUNTIME_DIR / "server_step6.log", "w", encoding="utf-8")
    be_proc = subprocess.Popen(
        [
            str(BACKEND_PYTHON),
            "-B",
            "-u",
            str(HARNESS_SCRIPT),
            "--port",
            "8000",
            "--host",
            "127.0.0.1",
            "--reset-db",
            "--db-name",
            "step6_8000.db",
            "--storage-name",
            "step6_storage_8000",
            "--pid-file",
            str(pid_file),
        ],
        stdout=be_log,
        stderr=subprocess.STDOUT,
        env=env,
    )

    fe_log = open(RUNTIME_DIR / "frontend_step6.log", "w", encoding="utf-8")
    fe_proc = subprocess.Popen(
        "npx vite preview --host 127.0.0.1 --port 5173 --strictPort",
        cwd=str(FRONTEND_DIR),
        stdout=fe_log,
        stderr=subprocess.STDOUT,
        shell=True,
        env=env,
    )

    real_be_pid: int | None = None
    try:
        deadline = time.time() + 30.0
        while time.time() < deadline:
            if be_proc.poll() is not None:
                raise RuntimeError(f"Backend exited early ({be_proc.returncode})")
            try:
                r = requests.get("http://127.0.0.1:8000/health", timeout=2.0)
                if r.status_code == 200 and pid_file.exists():
                    real_be_pid = int(pid_file.read_text(encoding="utf-8").strip())
                    break
            except Exception:
                time.sleep(0.25)
        if not real_be_pid:
            raise RuntimeError("Backend did not become healthy on :8000")

        fe_ok = False
        deadline_fe = time.time() + 30.0
        while time.time() < deadline_fe:
            try:
                r = requests.get("http://127.0.0.1:5173", timeout=2.0)
                if r.status_code == 200:
                    fe_ok = True
                    break
            except Exception:
                time.sleep(0.25)
        if not fe_ok:
            raise RuntimeError("Vite preview did not become healthy on :5173")

        print(f"[step6] Backend PID={real_be_pid} (:8000) & Vite preview (:5173) ready.", flush=True)
        node_res = subprocess.run(
            ["node", str(MJS_SCRIPT)],
            cwd=str(PROJECT_ROOT),
            capture_output=False,
            text=True,
            timeout=600,
        )
        if node_res.returncode != 0:
            raise RuntimeError(f"step6_browser_timing.mjs exited with code {node_res.returncode}")
    finally:
        kill_tree(real_be_pid)
        kill_tree(be_proc.pid)
        kill_tree(fe_proc.pid)
        be_log.close()
        fe_log.close()


if __name__ == "__main__":
    main()
