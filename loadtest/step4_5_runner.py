"""
Steps 4 & 5 Runner:
  - Starts isolated server_harness.py (copied DB, separate storage, mocked Gemini)
  - Seeds 10k cleaned datasets for Account A and Account B
  - Measures light-request latency (GET /health, GET /datasets) idle vs while heavy upload/apply runs
  - Runs headless Locust for 1, 5, 10, 25, 50 simultaneous users against 10k CSV
  - Records median, p95, error rate, backend peak RSS, and Step 5 cross-account 403 matrix
"""

from __future__ import annotations

import csv
import ctypes
import ctypes.wintypes
import json
import os
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

import requests

LOADTEST_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = LOADTEST_DIR.parent
BACKEND_PYTHON = PROJECT_ROOT / "backend" / "venv" / "Scripts" / "python.exe"
LOCUST_EXE = LOADTEST_DIR / ".venv" / "Scripts" / "locust.exe"
HARNESS_SCRIPT = LOADTEST_DIR / "server_harness.py"
LOCUSTFILE = LOADTEST_DIR / "locustfile.py"
DATA_10K = LOADTEST_DIR / "data" / "messy_10k.csv"
RUNTIME_DIR = LOADTEST_DIR / "runtime"
RESULTS_FILE = LOADTEST_DIR / "step4_5_results.json"

sys.path.insert(0, str(LOADTEST_DIR))
from auth_tokens import get_two_account_sessions  # noqa: E402


class _PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.wintypes.DWORD),
        ("PageFaultCount", ctypes.wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


_kernel32 = ctypes.windll.kernel32
_psapi = ctypes.windll.psapi


def _query_mem_mb(pid: int) -> tuple[float, float]:
    h = _kernel32.OpenProcess(0x1000, False, pid)
    if not h:
        return (-1.0, -1.0)
    try:
        pmc = _PROCESS_MEMORY_COUNTERS_EX()
        pmc.cb = ctypes.sizeof(pmc)
        if not _psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
            return (-1.0, -1.0)
        mb = 1024 * 1024
        return round(pmc.WorkingSetSize / mb, 2), round(pmc.PeakWorkingSetSize / mb, 2)
    finally:
        _kernel32.CloseHandle(h)


class MemorySampler:
    def __init__(self, pid: int, interval: float = 0.1) -> None:
        self.pid = pid
        self.interval = interval
        self.peak_rss = 0.0
        self.hwm = 0.0
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "MemorySampler":
        self._sample()
        self._t.start()
        return self

    def _sample(self) -> None:
        rss, hwm = _query_mem_mb(self.pid)
        if rss > self.peak_rss:
            self.peak_rss = rss
        if hwm > self.hwm:
            self.hwm = hwm

    def _run(self) -> None:
        while not self._stop.is_set():
            self._sample()
            self._stop.wait(self.interval)

    def stop(self) -> tuple[float, float]:
        self._stop.set()
        self._t.join(timeout=2.0)
        self._sample()
        return round(self.peak_rss, 2), round(self.hwm, 2)


def start_server(port: int, log_file: Path) -> tuple[subprocess.Popen, int]:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    pid_file = RUNTIME_DIR / f"step4_{port}.pid"
    pid_file.unlink(missing_ok=True)
    log_fh = open(log_file, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [
            str(BACKEND_PYTHON),
            "-B",
            "-u",
            str(HARNESS_SCRIPT),
            "--port",
            str(port),
            "--reset-db",
            "--db-name",
            f"step4_{port}.db",
            "--storage-name",
            f"step4_storage_{port}",
            "--pid-file",
            str(pid_file),
        ],
        stdout=log_fh,
        stderr=subprocess.STDOUT,
        env=env,
    )
    proc._log_fh = log_fh  # type: ignore[attr-defined]
    base_url = f"http://127.0.0.1:{port}"
    deadline = time.time() + 30.0
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"Server exited early with {proc.returncode}")
        try:
            r = requests.get(f"{base_url}/health", timeout=2.0)
            if r.status_code == 200 and pid_file.exists():
                return proc, int(pid_file.read_text(encoding="utf-8").strip())
        except Exception:
            time.sleep(0.25)
    stop_server(proc, None)
    raise RuntimeError("Server health timeout")


def stop_server(proc: subprocess.Popen | None, real_pid: int | None) -> None:
    for target in [real_pid, proc.pid if proc else None]:
        if target:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    if proc and getattr(proc, "_log_fh", None):
        try:
            proc._log_fh.close()
        except Exception:
            pass


def seed_cleaned_10k(base_url: str, token: str, label: str) -> str:
    headers = {"Authorization": f"Bearer {token}"}
    with open(DATA_10K, "rb") as fh:
        r_up = requests.post(
            f"{base_url}/upload",
            headers=headers,
            files={"file": (f"seed_{label}_10k.csv", fh, "text/csv")},
            timeout=120,
        )
    r_up.raise_for_status()
    did = r_up.json()["dataset_id"]
    steps = [
        {"action": "drop_duplicates", "params": {}, "description": "Drop exact duplicates", "severity": "high"},
        {"action": "coerce_numeric", "params": {"column": "Amount"}, "description": "Coerce Amount", "severity": "high"},
        {"action": "standardize_date_format", "params": {"column": "Purchase_Date", "output_format": "YYYY-MM-DD", "target_format": "YYYY-MM-DD"}, "description": "Standardize Purchase_Date", "severity": "medium"},
    ]
    r_save = requests.post(f"{base_url}/datasets/{did}/pipeline", headers={**headers, "Content-Type": "application/json"}, json=steps, timeout=60)
    r_save.raise_for_status()
    r_app = requests.post(f"{base_url}/datasets/{did}/apply", headers=headers, timeout=120)
    r_app.raise_for_status()
    return did


def _pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return round(s[idx], 2)


def measure_light_during_heavy(base_url: str, token_a: str, dataset_a: str) -> dict:
    """Measure GET /health and GET /datasets idle vs while POST /upload (10k) and POST /apply (10k) run."""
    headers = {"Authorization": f"Bearer {token_a}"}

    def probe_series(n: int) -> dict[str, list[float]]:
        h_ms, d_ms = [], []
        for _ in range(n):
            t0 = time.perf_counter()
            r1 = requests.get(f"{base_url}/health", timeout=30)
            h_ms.append((time.perf_counter() - t0) * 1000.0)
            t1 = time.perf_counter()
            r2 = requests.get(f"{base_url}/datasets", headers=headers, timeout=30)
            d_ms.append((time.perf_counter() - t1) * 1000.0)
            time.sleep(0.05)
        return {"health_ms": h_ms, "datasets_ms": d_ms}

    idle = probe_series(10)

    # Probe during heavy POST /upload (async def blocking event loop!)
    raw_bytes = DATA_10K.read_bytes()
    heavy_done = threading.Event()
    heavy_err: list[str] = []

    def run_heavy_upload() -> None:
        try:
            requests.post(
                f"{base_url}/upload",
                headers=headers,
                files={"file": ("probe_heavy_10k.csv", raw_bytes, "text/csv")},
                timeout=120,
            )
        except Exception as exc:
            heavy_err.append(str(exc))
        finally:
            heavy_done.set()

    h_during_up, d_during_up = [], []
    t_up = threading.Thread(target=run_heavy_upload, daemon=True)
    t_up.start()
    time.sleep(0.01)
    while not heavy_done.is_set() and len(h_during_up) < 50:
        t0 = time.perf_counter()
        try:
            requests.get(f"{base_url}/health", timeout=30)
        except Exception:
            pass
        h_during_up.append((time.perf_counter() - t0) * 1000.0)
        t1 = time.perf_counter()
        try:
            requests.get(f"{base_url}/datasets", headers=headers, timeout=30)
        except Exception:
            pass
        d_during_up.append((time.perf_counter() - t1) * 1000.0)
    t_up.join(timeout=10)

    # Probe during heavy POST /apply (sync def in threadpool + CPU/GIL)
    apply_done = threading.Event()

    def run_heavy_apply() -> None:
        try:
            requests.post(f"{base_url}/datasets/{dataset_a}/apply", headers=headers, timeout=120)
        finally:
            apply_done.set()

    h_during_app, d_during_app = [], []
    t_app = threading.Thread(target=run_heavy_apply, daemon=True)
    t_app.start()
    time.sleep(0.1)
    while not apply_done.is_set() and len(h_during_app) < 40:
        t0 = time.perf_counter()
        try:
            requests.get(f"{base_url}/health", timeout=30)
        except Exception:
            pass
        h_during_app.append((time.perf_counter() - t0) * 1000.0)
        t1 = time.perf_counter()
        try:
            requests.get(f"{base_url}/datasets", headers=headers, timeout=30)
        except Exception:
            pass
        d_during_app.append((time.perf_counter() - t1) * 1000.0)
        time.sleep(0.15)
    t_app.join(timeout=10)

    def summarize(arr: list[float]) -> dict:
        if not arr:
            return {"count": 0}
        return {
            "count": len(arr),
            "median_ms": round(statistics.median(arr), 2),
            "p95_ms": _pct(arr, 95),
            "max_ms": round(max(arr), 2),
        }

    return {
        "idle": {
            "health": summarize(idle["health_ms"]),
            "datasets": summarize(idle["datasets_ms"]),
        },
        "during_heavy_upload_10k": {
            "health": summarize(h_during_up),
            "datasets": summarize(d_during_up),
            "errors": heavy_err,
        },
        "during_heavy_apply_10k": {
            "health": summarize(h_during_app),
            "datasets": summarize(d_during_app),
        },
    }


def parse_locust_stats(stats_csv: Path) -> dict:
    endpoints = []
    aggregated = {}
    workload_reqs = 0
    workload_fails = 0
    with open(stats_csv, "r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            name = row.get("Name", "")
            req_cnt = int(row.get("Request Count", 0) or 0)
            fail_cnt = int(row.get("Failure Count", 0) or 0)
            entry = {
                "type": row.get("Type", ""),
                "name": name,
                "requests": req_cnt,
                "failures": fail_cnt,
                "error_rate_pct": round((fail_cnt / req_cnt * 100.0), 2) if req_cnt > 0 else 0.0,
                "median_ms": float(row.get("Median Response Time", 0) or 0),
                "p95_ms": float(row.get("95%", 0) or 0),
                "avg_ms": round(float(row.get("Average Response Time", 0) or 0), 2),
                "max_ms": float(row.get("Max Response Time", 0) or 0),
                "rps": round(float(row.get("Requests/s", 0) or 0), 2),
            }
            if name == "Aggregated":
                aggregated = entry
            else:
                endpoints.append(entry)
                if not name.startswith("[iso]"):
                    workload_reqs += req_cnt
                    workload_fails += fail_cnt
    return {
        "aggregated": aggregated,
        "workload_only": {
            "requests": workload_reqs,
            "failures": workload_fails,
            "error_rate_pct": round((workload_fails / workload_reqs * 100.0), 2) if workload_reqs > 0 else 0.0,
        },
        "endpoints": endpoints,
    }


def parse_locust_failures(fail_csv: Path) -> list[dict]:
    if not fail_csv.exists():
        return []
    out = []
    with open(fail_csv, "r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            out.append({
                "method": row.get("Method", ""),
                "name": row.get("Name", ""),
                "error": row.get("Error", ""),
                "occurrences": int(row.get("Occurrences", 0) or 0),
            })
    return out


def check_all_endpoints_isolation_under_load(base_url: str, token_a: str, dataset_b: str) -> dict[str, int]:
    """Deterministically verify all 9 dataset endpoints for Account A -> Account B's dataset."""
    headers = {"Authorization": f"Bearer {token_a}"}
    endpoints = [
        ("GET", f"/datasets/{dataset_b}/pipeline", "[iso] GET /pipeline", None),
        ("POST", f"/datasets/{dataset_b}/pipeline", "[iso] POST /pipeline", [{"action": "drop_duplicates", "params": {}, "description": "t", "severity": "low"}]),
        ("POST", f"/datasets/{dataset_b}/apply", "[iso] POST /apply", None),
        ("GET", f"/datasets/{dataset_b}/download-cleaned?format=csv", "[iso] GET /download-cleaned", None),
        ("GET", f"/datasets/{dataset_b}/chart-data?chart_type=bar&x=City&agg=count", "[iso] GET /chart-data", None),
        ("GET", f"/datasets/{dataset_b}/profile", "[iso] GET /profile", None),
        ("GET", f"/datasets/{dataset_b}/suggestions", "[iso] GET /suggestions", None),
        ("GET", f"/datasets/{dataset_b}/columns/Purchase_Date/date-analysis", "[iso] GET /date-analysis", None),
        ("POST", f"/datasets/{dataset_b}/preview", "[iso] POST /preview", [{"action": "drop_duplicates", "params": {}, "description": "t", "severity": "low"}]),
    ]
    out: dict[str, int] = {}
    for method, path, label, body in endpoints:
        try:
            if method == "GET":
                r = requests.get(f"{base_url}{path}", headers=headers, timeout=60)
            else:
                r = requests.post(f"{base_url}{path}", headers={**headers, "Content-Type": "application/json"}, json=body, timeout=60)
            out[label] = r.status_code
        except Exception:
            out[label] = 0
    return out


def main() -> None:
    if not LOCUST_EXE.exists():
        raise RuntimeError(f"Locust executable not found at {LOCUST_EXE}")

    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    sessions = get_two_account_sessions()
    token_a = sessions["account_a"]["access_token"]
    token_b = sessions["account_b"]["access_token"]

    port = 8013
    base_url = f"http://127.0.0.1:{port}"
    log_path = RUNTIME_DIR / "server_step4_5.log"
    proc, real_pid = start_server(port, log_path)

    all_results: dict = {
        "server_pid": real_pid,
        "light_vs_heavy": None,
        "concurrency_tiers": [],
    }

    try:
        print("Seeding 10k datasets for Account A and Account B...", flush=True)
        dataset_a = seed_cleaned_10k(base_url, token_a, "acct_a")
        dataset_b = seed_cleaned_10k(base_url, token_b, "acct_b")
        print(f"Seeded DATASET_A={dataset_a}, DATASET_B={dataset_b}", flush=True)

        print("\nRunning light-vs-heavy contention probe...", flush=True)
        lvh = measure_light_during_heavy(base_url, token_a, dataset_a)
        all_results["light_vs_heavy"] = lvh
        print("Light-vs-Heavy:", json.dumps(lvh, indent=2), flush=True)

        tiers = [
            (1, 1, "30s"),
            (5, 5, "40s"),
            (10, 5, "45s"),
            (25, 10, "45s"),
            (50, 15, "45s"),
        ]

        for users, spawn_rate, run_time in tiers:
            print(f"\n=== LOCUST TIER: users={users} spawn_rate={spawn_rate} run_time={run_time} ===", flush=True)
            prefix = RUNTIME_DIR / f"locust_u{users}"
            step5_json = RUNTIME_DIR / f"step5_u{users}.json"
            for ext in ("_stats.csv", "_stats_history.csv", "_failures.csv", "_exceptions.csv"):
                Path(f"{prefix}{ext}").unlink(missing_ok=True)
            step5_json.unlink(missing_ok=True)

            env = os.environ.copy()
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            env["PYTHONUNBUFFERED"] = "1"
            env["LOADTEST_TOKEN_A"] = token_a
            env["LOADTEST_TOKEN_B"] = token_b
            env["LOADTEST_DATASET_A"] = dataset_a
            env["LOADTEST_DATASET_B"] = dataset_b
            env["LOADTEST_FILE_10K"] = str(DATA_10K)
            env["LOADTEST_STEP5_OUT"] = str(step5_json)

            rss_before, hwm_before = _query_mem_mb(real_pid)
            sampler = MemorySampler(real_pid).start()

            cmd = [
                str(LOCUST_EXE),
                "-f",
                str(LOCUSTFILE),
                "--headless",
                "-u",
                str(users),
                "-r",
                str(spawn_rate),
                "-t",
                run_time,
                "--stop-timeout",
                "30",
                "--host",
                base_url,
                "--csv",
                str(prefix),
                "--only-summary",
            ]
            locust_proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=180)
            peak_rss, hwm_after = sampler.stop()
            rss_after, _ = _query_mem_mb(real_pid)

            stats = parse_locust_stats(Path(f"{prefix}_stats.csv"))
            failures = parse_locust_failures(Path(f"{prefix}_failures.csv"))
            step5_iso = json.loads(step5_json.read_text(encoding="utf-8")) if step5_json.exists() else {}

            tier_res = {
                "users": users,
                "spawn_rate": spawn_rate,
                "run_time": run_time,
                "locust_returncode": locust_proc.returncode,
                "rss_before_mb": rss_before,
                "peak_rss_mb": peak_rss,
                "hwm_mb": hwm_after,
                "rss_after_mb": rss_after,
                "stats": stats,
                "failures": failures,
                "step5_isolation": step5_iso,
            }
            all_results["concurrency_tiers"].append(tier_res)

            agg = stats["aggregated"]
            wk = stats["workload_only"]
            print(
                f"  [u={users}] agg: reqs={agg.get('requests')} fails={agg.get('failures')} "
                f"med={agg.get('median_ms')}ms p95={agg.get('p95_ms')}ms rps={agg.get('rps')} | "
                f"workload_err={wk['error_rate_pct']}% | peak_rss={peak_rss}MB",
                flush=True,
            )
            print(f"  [u={users}] step5_iso={json.dumps(step5_iso)}", flush=True)
            RESULTS_FILE.write_text(json.dumps(all_results, indent=2), encoding="utf-8")

            if users == 10:
                print("\nRunning deterministic 9-endpoint Step 5 check (under post-u10 warm cache)...", flush=True)
                det_iso = check_all_endpoints_isolation_under_load(base_url, token_a, dataset_b)
                all_results["step5_deterministic_warm_cache"] = det_iso
                print("Step 5 deterministic (warm DATASETS cache):", json.dumps(det_iso, indent=2), flush=True)
                RESULTS_FILE.write_text(json.dumps(all_results, indent=2), encoding="utf-8")

        if log_path.exists():
            all_results["server_log_tail"] = "\n".join(
                log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-80:]
            )
    finally:
        stop_server(proc, real_pid)

    RESULTS_FILE.write_text(json.dumps(all_results, indent=2), encoding="utf-8")
    print(f"\nSaved Steps 4 & 5 results to {RESULTS_FILE}", flush=True)


if __name__ == "__main__":
    main()
