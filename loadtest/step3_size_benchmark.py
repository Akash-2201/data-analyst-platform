"""
Step 3: Single-request scaling benchmark across dataset sizes.

Tests CSV (1k, 10k, 50k, 100k, 500k, 1M) and XLSX (1k, 10k, 50k, 100k).
For each size, times:
  upload -> profile -> suggestions -> preview -> apply -> export_csv -> export_xlsx
Records peak backend RSS memory and actual error tracebacks.
Stops each series at the first crash or any step > 120s.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import requests

LOADTEST_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = LOADTEST_DIR.parent
VENV_PYTHON = PROJECT_ROOT / "backend" / "venv" / "Scripts" / "python.exe"
DATA_DIR = LOADTEST_DIR / "data"
RUNTIME_DIR = LOADTEST_DIR / "runtime"
HARNESS_SCRIPT = LOADTEST_DIR / "server_harness.py"
RESULTS_FILE = LOADTEST_DIR / "step3_results.json"

TIMEOUT_LIMIT_SEC = 600.0
HTTP_TIMEOUT_SEC = 610.0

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


_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_kernel32 = ctypes.windll.kernel32
_psapi = ctypes.windll.psapi


def _query_process_memory(pid: int) -> tuple[float, float, float]:
    """Return (rss_mb, peak_rss_mb, private_mb) for Windows PID."""
    h = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return (-1.0, -1.0, -1.0)
    try:
        pmc = _PROCESS_MEMORY_COUNTERS_EX()
        pmc.cb = ctypes.sizeof(pmc)
        ok = _psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb)
        if not ok:
            return (-1.0, -1.0, -1.0)
        mb = 1024 * 1024
        return (
            round(pmc.WorkingSetSize / mb, 2),
            round(pmc.PeakWorkingSetSize / mb, 2),
            round(pmc.PrivateUsage / mb, 2),
        )
    finally:
        _kernel32.CloseHandle(h)


class MemorySampler:
    def __init__(self, pid: int, interval: float = 0.05) -> None:
        self.pid = pid
        self.interval = interval
        self.peak_rss_mb = 0.0
        self.os_peak_rss_mb = 0.0
        self.peak_private_mb = 0.0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "MemorySampler":
        self._sample()
        self._thread.start()
        return self

    def _sample(self) -> None:
        rss, os_peak, priv = _query_process_memory(self.pid)
        if rss > self.peak_rss_mb:
            self.peak_rss_mb = rss
        if os_peak > self.os_peak_rss_mb:
            self.os_peak_rss_mb = os_peak
        if priv > self.peak_private_mb:
            self.peak_private_mb = priv

    def _run(self) -> None:
        while not self._stop.is_set():
            self._sample()
            self._stop.wait(self.interval)

    def stop(self) -> tuple[float, float]:
        self._stop.set()
        self._thread.join(timeout=2.0)
        self._sample()
        return round(self.peak_rss_mb, 2), round(self.os_peak_rss_mb, 2)


def current_rss_mb(pid: int) -> float:
    rss, _, _ = _query_process_memory(pid)
    return rss


def build_steps_from_suggestions(sugg_json: dict) -> list[dict]:
    """Mirror frontend App.jsx _buildApprovedSteps() from /suggestions output."""
    steps: list[dict] = []
    col_results = sugg_json.get("column_results") or []
    ds_issues = sugg_json.get("dataset_issues") or []
    date_handled_cols: set[str] = set()

    for col in col_results:
        cname = col.get("name")
        ca = col.get("categorical_analysis")
        if ca and ca.get("mapping"):
            steps.append({
                "action": "standardize_category",
                "params": {"column": cname, "mapping": ca["mapping"]},
                "description": f"Standardize {len(ca['mapping'])} value(s) in '{cname}'",
                "severity": "medium",
            })
        da = col.get("date_analysis")
        if da:
            fmt = da.get("default_target_format") or da.get("default_style") or "YYYY-MM-DD"
            date_handled_cols.add(cname)
            steps.append({
                "action": "standardize_date_format",
                "params": {
                    "column": cname,
                    "output_format": fmt,
                    "target_format": fmt,
                    "ambiguity_choices": {},
                    "overrides": {},
                    "resolve_remaining_blank": False,
                    "apply_to_all_date_columns": False,
                },
                "description": f"Standardize date formats in '{cname}' to {fmt}",
                "severity": "medium",
            })

    structural = list(ds_issues)
    for col in col_results:
        structural.extend(col.get("issues") or [])

    for issue in structural:
        act = issue.get("action")
        params = issue.get("params") or {}
        col_param = params.get("column")
        if col_param in date_handled_cols and act in ("flag_invalid_date", "flag_invalid_dob"):
            continue
        if act in ("standardize_category", "standardize_date_format"):
            continue
        if issue.get("severity") in ("high", "medium"):
            steps.append({
                "action": act,
                "params": params,
                "description": issue.get("description", act),
                "severity": issue.get("severity", "medium"),
            })
    return steps


def start_server(port: int, log_file: Path) -> tuple[subprocess.Popen, int]:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    pid_file = RUNTIME_DIR / f"step3_{port}.pid"
    if pid_file.exists():
        try:
            old_pid = int(pid_file.read_text(encoding="utf-8").strip())
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(old_pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        except Exception:
            pass
    pid_file.unlink(missing_ok=True)
    log_fh = open(log_file, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [
            str(VENV_PYTHON),
            "-B",
            "-u",
            str(HARNESS_SCRIPT),
            "--port",
            str(port),
            "--reset-db",
            "--db-name",
            f"step3_{port}.db",
            "--storage-name",
            f"step3_storage_{port}",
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
            raise RuntimeError(f"Server exited prematurely with code {proc.returncode}")
        try:
            r = requests.get(f"{base_url}/health", timeout=2.0)
            if r.status_code == 200 and pid_file.exists():
                real_pid = int(pid_file.read_text(encoding="utf-8").strip())
                return proc, real_pid
        except Exception:
            time.sleep(0.25)
    stop_server(proc, None)
    raise RuntimeError("Server did not become healthy in 30s")


def stop_server(proc: subprocess.Popen | None, real_pid: int | None = None) -> None:
    if proc is None and real_pid is None:
        return
    try:
        for target_pid in [real_pid, proc.pid if proc is not None else None]:
            if target_pid:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(target_pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
        if proc is not None and proc.poll() is None:
            proc.wait(timeout=5)
    except Exception:
        pass
    finally:
        if proc is not None:
            fh = getattr(proc, "_log_fh", None)
            if fh:
                try:
                    fh.close()
                except Exception:
                    pass


def run_step(name: str, fn, pid: int) -> dict:
    sampler = MemorySampler(pid).start()
    t0 = time.perf_counter()
    err = None
    status = None
    extra = {}
    try:
        status, extra = fn()
        if status >= 400:
            err = f"HTTP {status}: {extra.get('error_text', '')[:600]}"
    except requests.Timeout:
        err = f"TIMEOUT (> {HTTP_TIMEOUT_SEC:.0f}s)"
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
    elapsed = round(time.perf_counter() - t0, 3)
    step_peak_mb, proc_hwm_mb = sampler.stop()
    if elapsed > TIMEOUT_LIMIT_SEC and err is None:
        err = f"EXCEEDED_120S ({elapsed:.2f}s)"
    return {
        "step": name,
        "duration_s": elapsed,
        "status": status,
        "peak_rss_mb": step_peak_mb,
        "process_hwm_mb": proc_hwm_mb,
        "error": err,
        **{k: v for k, v in extra.items() if k != "error_text"},
    }


def _save_partial(payload: dict) -> None:
    RESULTS_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def run_series(series_name: str, files: list[tuple[str, int, Path]], port: int, token: str, payload: dict) -> list[dict]:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    log_path = RUNTIME_DIR / f"server_{series_name}.log"
    base_url = f"http://127.0.0.1:{port}"
    headers = {"Authorization": f"Bearer {token}"}
    proc, real_pid = start_server(port, log_path)
    results: list[dict] = payload[series_name]

    try:
        for label, rows, fpath in files:
            print(f"\n=== [{series_name.upper()}] size={label} ({rows:,} rows) file={fpath.name} (server_pid={real_pid}) ===", flush=True)
            rss_before = current_rss_mb(real_pid)
            overall_peak = rss_before
            row_entry: dict = {
                "series": series_name,
                "label": label,
                "rows": rows,
                "file": fpath.name,
                "file_mb": round(fpath.stat().st_size / (1024 * 1024), 2),
                "rss_before_mb": rss_before,
                "steps": {},
                "stopped_reason": None,
                "server_traceback": None,
            }

            dataset_id = None
            steps_payload: list[dict] = []
            stopped = False

            def _do_upload():
                nonlocal dataset_id
                mime = "text/csv" if fpath.suffix == ".csv" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                with open(fpath, "rb") as fh:
                    r = requests.post(
                        f"{base_url}/upload",
                        headers=headers,
                        files={"file": (fpath.name, fh, mime)},
                        timeout=HTTP_TIMEOUT_SEC,
                    )
                if r.status_code == 200:
                    dataset_id = r.json().get("dataset_id")
                    return r.status_code, {"dataset_id": dataset_id}
                return r.status_code, {"error_text": r.text}

            def _do_profile():
                r = requests.get(f"{base_url}/datasets/{dataset_id}/profile", headers=headers, timeout=HTTP_TIMEOUT_SEC)
                return r.status_code, ({"error_text": r.text} if r.status_code >= 400 else {})

            def _do_suggestions():
                nonlocal steps_payload
                r = requests.get(f"{base_url}/datasets/{dataset_id}/suggestions", headers=headers, timeout=HTTP_TIMEOUT_SEC)
                if r.status_code == 200:
                    body = r.json()
                    steps_payload = build_steps_from_suggestions(body)
                    return r.status_code, {
                        "payload_kb": round(len(r.content) / 1024, 1),
                        "steps_count": len(steps_payload),
                        "source": body.get("source"),
                    }
                return r.status_code, {"error_text": r.text}

            def _do_preview():
                r = requests.post(
                    f"{base_url}/datasets/{dataset_id}/preview",
                    headers={**headers, "Content-Type": "application/json"},
                    json=steps_payload,
                    timeout=HTTP_TIMEOUT_SEC,
                )
                return r.status_code, ({"error_text": r.text} if r.status_code >= 400 else {"payload_kb": round(len(r.content) / 1024, 1)})

            def _do_apply():
                t_s0 = time.perf_counter()
                r_save = requests.post(
                    f"{base_url}/datasets/{dataset_id}/pipeline",
                    headers={**headers, "Content-Type": "application/json"},
                    json=steps_payload,
                    timeout=HTTP_TIMEOUT_SEC,
                )
                save_s = round(time.perf_counter() - t_s0, 3)
                if r_save.status_code >= 400:
                    return r_save.status_code, {"error_text": f"save_pipeline: {r_save.text}", "save_s": save_s}
                t_a0 = time.perf_counter()
                r_app = requests.post(
                    f"{base_url}/datasets/{dataset_id}/apply",
                    headers=headers,
                    timeout=HTTP_TIMEOUT_SEC,
                )
                apply_s = round(time.perf_counter() - t_a0, 3)
                if r_app.status_code == 200:
                    j = r_app.json()
                    return r_app.status_code, {"cleaned_rows": j.get("cleaned_row_count"), "save_s": save_s, "apply_s": apply_s}
                return r_app.status_code, {"error_text": r_app.text, "save_s": save_s, "apply_s": apply_s}

            def _do_export_csv():
                r = requests.get(
                    f"{base_url}/datasets/{dataset_id}/download-cleaned?format=csv",
                    headers=headers,
                    timeout=HTTP_TIMEOUT_SEC,
                )
                return r.status_code, ({"error_text": r.text} if r.status_code >= 400 else {"export_mb": round(len(r.content) / (1024 * 1024), 2)})

            def _do_export_xlsx():
                r = requests.get(
                    f"{base_url}/datasets/{dataset_id}/download-cleaned?format=xlsx",
                    headers=headers,
                    timeout=HTTP_TIMEOUT_SEC,
                )
                return r.status_code, ({"error_text": r.text} if r.status_code >= 400 else {"export_mb": round(len(r.content) / (1024 * 1024), 2)})

            step_plan = [
                ("upload", _do_upload),
                ("profile", _do_profile),
                ("suggestions", _do_suggestions),
                ("preview", _do_preview),
                ("apply", _do_apply),
                ("export_csv", _do_export_csv),
                ("export_xlsx", _do_export_xlsx),
            ]

            for sname, sfn in step_plan:
                if proc.poll() is not None:
                    row_entry["stopped_reason"] = f"Server crashed (exit code {proc.returncode}) before {sname}"
                    stopped = True
                    break
                res = run_step(sname, sfn, real_pid)
                row_entry["steps"][sname] = res
                overall_peak = max(overall_peak, res["peak_rss_mb"], res["process_hwm_mb"])
                print(
                    f"  {sname:>12}: {res['duration_s']:>7.3f}s | status={res['status']} | step_rss={res['peak_rss_mb']:>7.2f} MB | hwm={res['process_hwm_mb']:>7.2f} MB"
                    + (f" | ERROR={res['error']}" if res["error"] else ""),
                    flush=True,
                )
                if res["error"]:
                    row_entry["stopped_reason"] = f"{sname}: {res['error']}"
                    stopped = True
                    break

            row_entry["peak_rss_mb"] = overall_peak
            row_entry["rss_after_mb"] = current_rss_mb(real_pid)
            if stopped and log_path.exists():
                tail = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-80:]
                row_entry["server_traceback"] = "\n".join(tail)
            results.append(row_entry)
            _save_partial(payload)
            if stopped:
                print(f"  [STOP {series_name.upper()}] {row_entry['stopped_reason']}", flush=True)
                break
    finally:
        stop_server(proc, real_pid)

    return results


def main() -> None:
    sessions = get_two_account_sessions()
    token_a = sessions["account_a"]["access_token"]

    csv_files = [
        ("1k", 1_000, DATA_DIR / "messy_1k.csv"),
        ("10k", 10_000, DATA_DIR / "messy_10k.csv"),
        ("50k", 50_000, DATA_DIR / "messy_50k.csv"),
        ("80k", 80_000, DATA_DIR / "messy_80k.csv"),
        ("90k", 90_000, DATA_DIR / "messy_90k.csv"),
        ("100k", 100_000, DATA_DIR / "messy_100k.csv"),
        ("500k", 500_000, DATA_DIR / "messy_500k.csv"),
        ("1m", 1_000_000, DATA_DIR / "messy_1m.csv"),
    ]
    xlsx_files = [
        ("1k", 1_000, DATA_DIR / "messy_1k.xlsx"),
        ("10k", 10_000, DATA_DIR / "messy_10k.xlsx"),
        ("50k", 50_000, DATA_DIR / "messy_50k.xlsx"),
        ("80k", 80_000, DATA_DIR / "messy_80k.xlsx"),
        ("90k", 90_000, DATA_DIR / "messy_90k.xlsx"),
        ("100k", 100_000, DATA_DIR / "messy_100k.xlsx"),
    ]

    payload: dict = {"csv": [], "xlsx": []}
    run_series("csv", csv_files, port=8011, token=token_a, payload=payload)
    run_series("xlsx", xlsx_files, port=8012, token=token_a, payload=payload)

    _save_partial(payload)
    print(f"\nSaved Step 3 benchmark results to {RESULTS_FILE}", flush=True)


if __name__ == "__main__":
    main()
