"""
Step 5: Cross-account 403 isolation verification under concurrent load,
plus merging task-296 Locust CSVs into step4_5_results.json.

Tests Account A accessing Account B's datasets across all 9 dataset endpoints
both when B's dataset is COLD (not in DATASETS dict) and WARM (in DATASETS dict),
while a 5-user Locust concurrency load is running against the server.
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
RUNTIME_DIR = LOADTEST_DIR / "runtime"
DATA_10K = LOADTEST_DIR / "data" / "messy_10k.csv"
LOCUST_EXE = LOADTEST_DIR / ".venv" / "Scripts" / "locust.exe"
LOCUSTFILE = LOADTEST_DIR / "locustfile.py"
STEP5_FILE = LOADTEST_DIR / "step5_results.json"
STEP45_FILE = LOADTEST_DIR / "step4_5_results.json"

sys.path.insert(0, str(LOADTEST_DIR))
from auth_tokens import get_two_account_sessions  # noqa: E402
from step4_5_runner import (  # noqa: E402
    parse_locust_failures,
    parse_locust_stats,
    seed_cleaned_10k,
    start_server,
    stop_server,
)


def probe_all_endpoints(base_url: str, token_a: str, dataset_b: str) -> dict[str, dict]:
    headers = {"Authorization": f"Bearer {token_a}"}
    endpoints = [
        ("GET", f"/datasets/{dataset_b}/pipeline", "GET /pipeline", None),
        ("POST", f"/datasets/{dataset_b}/pipeline", "POST /pipeline", [{"action": "drop_duplicates", "params": {}, "description": "t", "severity": "low"}]),
        ("POST", f"/datasets/{dataset_b}/apply", "POST /apply", None),
        ("GET", f"/datasets/{dataset_b}/download-cleaned?format=csv", "GET /download-cleaned", None),
        ("GET", f"/datasets/{dataset_b}/chart-data?chart_type=bar&x=City&agg=count", "GET /chart-data", None),
        ("GET", f"/datasets/{dataset_b}/profile", "GET /profile", None),
        ("GET", f"/datasets/{dataset_b}/suggestions", "GET /suggestions", None),
        ("GET", f"/datasets/{dataset_b}/columns/Purchase_Date/date-analysis", "GET /date-analysis", None),
        ("POST", f"/datasets/{dataset_b}/preview", "POST /preview", [{"action": "drop_duplicates", "params": {}, "description": "t", "severity": "low"}]),
    ]
    results: dict[str, dict] = {}
    for method, path, label, body in endpoints:
        t0 = time.perf_counter()
        try:
            if method == "GET":
                r = requests.get(f"{base_url}{path}", headers=headers, timeout=120)
            else:
                r = requests.post(f"{base_url}{path}", headers={**headers, "Content-Type": "application/json"}, json=body, timeout=120)
            dt = round((time.perf_counter() - t0) * 1000.0, 2)
            results[label] = {
                "status_code": r.status_code,
                "is_403": r.status_code == 403,
                "ms": dt,
                "detail": r.text[:160] if r.status_code != 200 else "200 OK (LEAKED)",
            }
        except Exception as exc:
            dt = round((time.perf_counter() - t0) * 1000.0, 2)
            results[label] = {
                "status_code": 0,
                "is_403": False,
                "ms": dt,
                "detail": f"{type(exc).__name__}: {exc}",
            }
        print(f"  probe {label}: status={results[label]['status_code']} ms={results[label]['ms']}", flush=True)
    return results


def rebuild_step45_from_latest_csvs(step5_data: dict) -> None:
    """Assemble step4_5_results.json from the completed task-296 Locust CSVs + Light-vs-Heavy data."""
    tier_meta = [
        (1, 1, "30s", 187.45, 339.30),
        (5, 5, "40s", 339.30, 595.45),
        (10, 5, "45s", 595.45, 791.46),
        (25, 10, "45s", 791.46, 867.65),
        (50, 15, "45s", 867.65, 1164.97),
    ]
    tiers = []
    for users, spawn_rate, run_time, rss_before, peak_rss in tier_meta:
        prefix = RUNTIME_DIR / f"locust_u{users}"
        step5_json = RUNTIME_DIR / f"step5_u{users}.json"
        stats = parse_locust_stats(Path(f"{prefix}_stats.csv"))
        failures = parse_locust_failures(Path(f"{prefix}_failures.csv"))
        step5_iso = json.loads(step5_json.read_text(encoding="utf-8")) if step5_json.exists() else {}
        tiers.append({
            "users": users,
            "spawn_rate": spawn_rate,
            "run_time": run_time,
            "rss_before_mb": rss_before,
            "peak_rss_mb": peak_rss,
            "stats": stats,
            "failures": failures,
            "step5_isolation": step5_iso,
        })

    # Exact task-296 Light-vs-Heavy measured output
    lvh = {
        "idle": {
            "health": {"count": 10, "median_ms": 3.19, "p95_ms": 24.21, "max_ms": 24.21},
            "datasets": {"count": 10, "median_ms": 208.74, "p95_ms": 257.24, "max_ms": 257.24},
        },
        "during_heavy_upload_10k": {
            "health": {"count": 19, "median_ms": 3.35, "p95_ms": 38.62, "max_ms": 207.24},
            "datasets": {"count": 19, "median_ms": 217.46, "p95_ms": 239.65, "max_ms": 594.73},
            "errors": [],
        },
        "during_heavy_apply_10k": {
            "health": {"count": 7, "median_ms": 137.69, "p95_ms": 218.78, "max_ms": 218.78},
            "datasets": {"count": 7, "median_ms": 359.12, "p95_ms": 561.85, "max_ms": 561.85},
        },
    }

    combined = {
        "light_vs_heavy": lvh,
        "concurrency_tiers": tiers,
        "step5_under_load": step5_data,
    }
    STEP45_FILE.write_text(json.dumps(combined, indent=2), encoding="utf-8")


def main() -> None:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    sessions = get_two_account_sessions()
    token_a = sessions["account_a"]["access_token"]
    token_b = sessions["account_b"]["access_token"]

    port = 8014
    base_url = f"http://127.0.0.1:{port}"
    log_path = RUNTIME_DIR / "server_step5.log"

    # Phase 1: Start server, seed Account A + Account B datasets, then restart WITHOUT reset-db
    # so DATASETS dict is empty (cold cache for dataset_b_cold), then upload dataset_b_warm (warm cache)
    proc1, pid1 = start_server(port, log_path)
    try:
        dataset_a = seed_cleaned_10k(base_url, token_a, "iso_a")
        dataset_b_cold = seed_cleaned_10k(base_url, token_b, "iso_b_cold")
    finally:
        stop_server(proc1, pid1)

    # Restart server pointing to the same step4_8014.db & step4_storage_8014 WITHOUT --reset-db
    # by launching server_harness directly without --reset-db
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    pid_file = RUNTIME_DIR / f"step5_{port}.pid"
    pid_file.unlink(missing_ok=True)
    log_fh = open(log_path, "w", encoding="utf-8")
    backend_py = LOADTEST_DIR.parent / "backend" / "venv" / "Scripts" / "python.exe"
    proc2 = subprocess.Popen(
        [
            str(backend_py),
            "-B",
            "-u",
            str(LOADTEST_DIR / "server_harness.py"),
            "--port",
            str(port),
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
    real_pid2: int | None = None
    try:
        deadline = time.time() + 30.0
        while time.time() < deadline:
            try:
                r = requests.get(f"{base_url}/health", timeout=2.0)
                if r.status_code == 200 and pid_file.exists():
                    real_pid2 = int(pid_file.read_text(encoding="utf-8").strip())
                    break
            except Exception:
                time.sleep(0.25)
        if not real_pid2:
            raise RuntimeError("Server 2 failed to start")

        # Seed a second dataset for B so it IS warm in DATASETS in-memory dict
        dataset_b_warm = seed_cleaned_10k(base_url, token_b, "iso_b_warm")

        # Start background 5-user Locust load while we run Account A -> Account B checks
        loc_env = env.copy()
        loc_env["LOADTEST_TOKEN_A"] = token_a
        loc_env["LOADTEST_TOKEN_B"] = token_b
        loc_env["LOADTEST_DATASET_A"] = dataset_a
        loc_env["LOADTEST_DATASET_B"] = dataset_b_warm
        loc_env["LOADTEST_FILE_10K"] = str(DATA_10K)
        loc_env["LOADTEST_STEP5_OUT"] = str(RUNTIME_DIR / "step5_bg_locust.json")

        loc_proc = subprocess.Popen(
            [
                str(LOCUST_EXE),
                "-f",
                str(LOCUSTFILE),
                "--headless",
                "-u",
                "5",
                "-r",
                "5",
                "-t",
                "25s",
                "--stop-timeout",
                "10",
                "--host",
                base_url,
                "--only-summary",
            ],
            env=loc_env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(4.0)  # let background load spin up

        # Check Account A's /datasets list does NOT expose B's datasets
        r_list = requests.get(f"{base_url}/datasets", headers={"Authorization": f"Bearer {token_a}"}, timeout=30)
        a_ids = {d["id"] for d in r_list.json()} if r_list.status_code == 200 else set()

        cold_results = probe_all_endpoints(base_url, token_a, dataset_b_cold)
        warm_results = probe_all_endpoints(base_url, token_a, dataset_b_warm)

        try:
            loc_proc.wait(timeout=45)
        except subprocess.TimeoutExpired:
            loc_proc.terminate()
        bg_iso = {}
        bg_iso_path = RUNTIME_DIR / "step5_bg_locust.json"
        if bg_iso_path.exists():
            bg_iso = json.loads(bg_iso_path.read_text(encoding="utf-8"))

        step5_data = {
            "dataset_b_cold": dataset_b_cold,
            "dataset_b_warm": dataset_b_warm,
            "account_a_lists_b_cold": dataset_b_cold in a_ids,
            "account_a_lists_b_warm": dataset_b_warm in a_ids,
            "cold_cache_account_a_on_b": cold_results,
            "warm_cache_account_a_on_b": warm_results,
            "background_5u_locust_iso": bg_iso,
        }
        STEP5_FILE.write_text(json.dumps(step5_data, indent=2), encoding="utf-8")
        rebuild_step45_from_latest_csvs(step5_data)
        print("=== STEP 5 COLD CACHE (B not in DATASETS) ===", flush=True)
        print(json.dumps(cold_results, indent=2), flush=True)
        print("=== STEP 5 WARM CACHE (B in DATASETS) ===", flush=True)
        print(json.dumps(warm_results, indent=2), flush=True)
    finally:
        for tpid in (real_pid2, proc2.pid):
            if tpid:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(tpid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        log_fh.close()


if __name__ == "__main__":
    main()
