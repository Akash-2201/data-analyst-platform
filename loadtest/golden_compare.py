"""
STEP 0 (and regression gate after every step):
Compare current backend outputs against saved golden baselines in loadtest/golden_baseline/.

Compares with Gemini mocked:
  - upload_profile (before counts)
  - suggestions (column_results, dataset_issues, flags/flagged_values, date_analysis, categorical_analysis)
  - validation & cross-column validation (flags)
  - date_analyses (joining all pages)
  - preview (column_diffs before/after counts, step_log, row counts)
  - apply (after counts / cleaned_profile, log, cleaning_log_count)
  - cleaned.csv (exact bytes) and cleaning_log.csv (exact bytes)
  - cleaned_df_typed (exact column dtypes and cell-by-cell values + Python/pandas types)
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import math
import re
import shutil
import sys
from pathlib import Path
from typing import Any

LOADTEST_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LOADTEST_DIR))

from golden_capture import (  # noqa: E402
    GOLDEN_DIR,
    GOLDEN_INPUTS,
    run_pipeline_for_file,
    setup_isolated_client,
)


def read_json_gz(path: Path) -> Any:
    with gzip.open(path, "rb") as fh:
        return json.loads(fh.read().decode("utf-8"))


def strip_random_ids(obj: Any) -> Any:
    """Recursively normalize random UUID 'id' fields in suggestion objects."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k == "id" and isinstance(v, str) and len(v) == 36 and v.count("-") == 4:
                out[k] = "<UUID>"
            else:
                out[k] = strip_random_ids(v)
        return out
    if isinstance(obj, list):
        return [strip_random_ids(x) for x in obj]
    return obj


def diff_json(expected: Any, actual: Any, path: str = "$", max_diffs: int = 10) -> list[str]:
    diffs: list[str] = []

    def _walk(e: Any, a: Any, p: str) -> None:
        if len(diffs) >= max_diffs:
            return
        if type(e) is not type(a):
            # Allow int/float exact numeric equality only? No, keep strict JSON type equality
            diffs.append(f"{p}: type {type(e).__name__} != {type(a).__name__} ({e!r} vs {a!r})")
            return
        if isinstance(e, dict):
            ek = set(e.keys())
            ak = set(a.keys())
            if ek != ak:
                missing = sorted(ek - ak)[:5]
                extra = sorted(ak - ek)[:5]
                diffs.append(f"{p}: dict keys mismatch missing={missing} extra={extra}")
                return
            for k in sorted(ek):
                _walk(e[k], a[k], f"{p}.{k}")
        elif isinstance(e, list):
            if len(e) != len(a):
                diffs.append(f"{p}: len {len(e)} != {len(a)}")
                return
            for i, (ev, av) in enumerate(zip(e, a)):
                _walk(ev, av, f"{p}[{i}]")
        elif isinstance(e, float):
            if math.isnan(e) and math.isnan(a):
                return
            if e != a:
                diffs.append(f"{p}: {e!r} != {a!r}")
        else:
            if e != a:
                diffs.append(f"{p}: {e!r} != {a!r}")

    _walk(expected, actual, path)
    return diffs


def compare_typed_df(expected: dict[str, Any], actual: dict[str, Any]) -> list[str]:
    diffs: list[str] = []
    if expected["shape"] != actual["shape"]:
        diffs.append(f"shape {expected['shape']} != {actual['shape']}")
        return diffs
    if expected["columns"] != actual["columns"]:
        diffs.append(f"columns {expected['columns']} != {actual['columns']}")
        return diffs
    if expected["dtypes"] != actual["dtypes"]:
        diffs.append(f"dtypes {expected['dtypes']} != {actual['dtypes']}")

    cols = expected["columns"]
    erows = expected["rows"]
    arows = actual["rows"]
    for r_idx, (er, ar) in enumerate(zip(erows, arows)):
        for c_idx, (ec, ac) in enumerate(zip(er, ar)):
            if ec != ac:
                diffs.append(f"cell[row={r_idx}, col={cols[c_idx]}]: {ec!r} != {ac!r}")
                if len(diffs) >= 15:
                    return diffs
    return diffs


def compare_bytes_lines(label: str, expected: bytes, actual: bytes) -> list[str]:
    if expected == actual:
        return []
    el = expected.decode("utf-8", errors="replace").splitlines()
    al = actual.decode("utf-8", errors="replace").splitlines()
    diffs = [f"{label}: byte length {len(expected)} != {len(actual)}, lines {len(el)} != {len(al)}"]
    for i, (x, y) in enumerate(zip(el, al)):
        if x != y:
            diffs.append(f"  line {i + 1}: {x[:120]!r} != {y[:120]!r}")
            if len(diffs) >= 8:
                break
    return diffs


_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def compare_cleaning_log_csv(expected: bytes, actual: bytes) -> list[str]:
    if expected == actual:
        return []
    exp_rows = list(csv.reader(io.StringIO(expected.decode("utf-8", errors="replace"))))
    act_rows = list(csv.reader(io.StringIO(actual.decode("utf-8", errors="replace"))))
    if len(exp_rows) != len(act_rows):
        return [f"cleaning_log.csv: row count {len(exp_rows)} != {len(act_rows)}"]
    if not exp_rows:
        return []
    header = exp_rows[0]
    if header != act_rows[0]:
        return [f"cleaning_log.csv: header {header!r} != {act_rows[0]!r}"]
    ts_idx = header.index("timestamp") if "timestamp" in header else -1
    diffs: list[str] = []
    for i, (er, ar) in enumerate(zip(exp_rows[1:], act_rows[1:]), start=2):
        if len(er) != len(ar):
            diffs.append(f"cleaning_log.csv line {i}: col count {len(er)} != {len(ar)}")
        else:
            for c_idx, (ev, av) in enumerate(zip(er, ar)):
                if c_idx == ts_idx:
                    if not _TS_RE.match(av):
                        diffs.append(f"cleaning_log.csv line {i}: invalid timestamp {av!r}")
                elif ev != av:
                    diffs.append(f"cleaning_log.csv line {i} col {header[c_idx]}: {ev!r} != {av!r}")
        if len(diffs) >= 8:
            break
    return diffs


def main() -> int:
    if not GOLDEN_DIR.exists():
        print(f"ERROR: Golden baseline directory missing: {GOLDEN_DIR}", file=sys.stderr)
        return 2

    client, main_mod, storage_mod, db_path, storage_path = setup_isolated_client()
    all_ok = True
    try:
        for label, path in GOLDEN_INPUTS:
            base_dir = GOLDEN_DIR / label
            if not base_dir.exists():
                print(f"FAIL [{label}]: baseline dir missing: {base_dir}")
                all_ok = False
                continue

            cur = run_pipeline_for_file(client, main_mod, storage_mod, path)
            failures: list[str] = []

            for key in ("upload_profile", "suggestions", "validation", "cross_column_validation", "date_analyses", "preview", "apply"):
                exp_obj = strip_random_ids(read_json_gz(base_dir / f"{key}.json.gz"))
                cur_obj = strip_random_ids(cur[key])
                d = diff_json(exp_obj, cur_obj, path=key)
                if d:
                    failures.extend(d)

            exp_df = read_json_gz(base_dir / "cleaned_df_typed.json.gz")
            df_diffs = compare_typed_df(exp_df, cur["cleaned_df_typed"])
            if df_diffs:
                failures.extend(df_diffs)

            exp_csv = (base_dir / "cleaned.csv").read_bytes()
            failures.extend(compare_bytes_lines("cleaned.csv", exp_csv, cur["cleaned_csv_bytes"]))

            exp_log = (base_dir / "cleaning_log.csv").read_bytes()
            failures.extend(compare_cleaning_log_csv(exp_log, cur["cleaning_log_bytes"]))

            if failures:
                all_ok = False
                print(f"FAIL [{label}]: {len(failures)} difference(s):", flush=True)
                for f in failures[:15]:
                    print(f"  - {f}", flush=True)
            else:
                shape = cur["cleaned_df_typed"]["shape"]
                print(
                    f"PASS [{label}]: exact match across profile, suggestions, flags, "
                    f"preview, apply, csv, log, and {shape[0]}x{shape[1]} cells+dtypes",
                    flush=True,
                )
            main_mod.DATASETS.clear()
    finally:
        main_mod.app.dependency_overrides.clear()
        shutil.rmtree(storage_path, ignore_errors=True)
        db_path.unlink(missing_ok=True)

    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
