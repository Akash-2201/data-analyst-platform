"""
STEP 1: Profile suggestions, preview, and apply at 10k rows (messy_10k.csv) with Gemini mocked.
Records wall-clock timings and top 10 slowest functions (by tottime and cumtime) for each phase
and overall, saving results to loadtest/step1_profile_results.json.
"""

from __future__ import annotations

import cProfile
import io
import json
import pstats
import shutil
import sys
import time
from pathlib import Path
from typing import Any

LOADTEST_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LOADTEST_DIR))

from golden_capture import (  # noqa: E402
    build_approved_steps_like_ui,
    setup_isolated_client,
)

INPUT_10K = LOADTEST_DIR / "data" / "messy_10k.csv"
OUT_JSON = LOADTEST_DIR / "step1_profile_results.json"


def extract_top_functions(profiler: cProfile.Profile, limit: int = 10, app_only: bool = False) -> dict[str, list[dict[str, Any]]]:
    ps = pstats.Stats(profiler)
    rows: list[dict[str, Any]] = []
    for (filename, lineno, funcname), (cc, nc, tt, ct, _callers) in ps.stats.items():
        norm = filename.replace("\\", "/")
        if app_only and "/backend/app/" not in norm:
            continue
        short_file = norm.split("/data-analyst-platform/")[-1] if "/data-analyst-platform/" in norm else norm
        rows.append({
            "file": short_file,
            "line": lineno,
            "func": funcname,
            "ncalls": nc,
            "ccalls": cc,
            "tottime_s": round(tt, 4),
            "cumtime_s": round(ct, 4),
        })
    by_tottime = sorted(rows, key=lambda r: r["tottime_s"], reverse=True)[:limit]
    by_cumtime = sorted(rows, key=lambda r: r["cumtime_s"], reverse=True)[:limit]
    return {"by_tottime": by_tottime, "by_cumtime": by_cumtime}


def main() -> None:
    client, main_mod, storage_mod, db_path, storage_path = setup_isolated_client()
    try:
        with open(INPUT_10K, "rb") as fh:
            t0 = time.perf_counter()
            r_up = client.post("/upload", files={"file": (INPUT_10K.name, fh, "text/csv")})
            upload_s = time.perf_counter() - t0
        assert r_up.status_code == 200, r_up.text
        dataset_id = r_up.json()["dataset_id"]

        # 1. Profile /suggestions
        prof_sug = cProfile.Profile()
        t0 = time.perf_counter()
        prof_sug.enable()
        r_sug = client.get(f"/datasets/{dataset_id}/suggestions")
        prof_sug.disable()
        sug_s = time.perf_counter() - t0
        assert r_sug.status_code == 200, r_sug.text
        sug_json = r_sug.json()

        steps = build_approved_steps_like_ui(sug_json)

        # 2. Profile /preview
        prof_prev = cProfile.Profile()
        t0 = time.perf_counter()
        prof_prev.enable()
        r_prev = client.post(f"/datasets/{dataset_id}/preview", json=steps)
        prof_prev.disable()
        prev_s = time.perf_counter() - t0
        assert r_prev.status_code == 200, r_prev.text

        # Save pipeline before /apply
        r_save = client.post(f"/datasets/{dataset_id}/pipeline", json=steps)
        assert r_save.status_code == 200, r_save.text

        # 3. Profile /apply
        prof_apply = cProfile.Profile()
        t0 = time.perf_counter()
        prof_apply.enable()
        r_apply = client.post(f"/datasets/{dataset_id}/apply")
        prof_apply.disable()
        apply_s = time.perf_counter() - t0
        assert r_apply.status_code == 200, r_apply.text

        # Combined profile across suggestions + preview + apply
        combined_stats = pstats.Stats(prof_sug)
        combined_stats.add(prof_prev)
        combined_stats.add(prof_apply)

        combined_app_rows: list[dict[str, Any]] = []
        combined_all_rows: list[dict[str, Any]] = []
        for (filename, lineno, funcname), (cc, nc, tt, ct, _callers) in combined_stats.stats.items():
            norm = filename.replace("\\", "/")
            short_file = norm.split("/data-analyst-platform/")[-1] if "/data-analyst-platform/" in norm else norm
            item = {
                "file": short_file,
                "line": lineno,
                "func": funcname,
                "ncalls": nc,
                "tottime_s": round(tt, 4),
                "cumtime_s": round(ct, 4),
            }
            combined_all_rows.append(item)
            if "/backend/app/" in norm:
                combined_app_rows.append(item)

        results = {
            "input": str(INPUT_10K.relative_to(LOADTEST_DIR.parent)),
            "timings_s": {
                "upload": round(upload_s, 4),
                "suggestions": round(sug_s, 4),
                "preview": round(prev_s, 4),
                "apply": round(apply_s, 4),
                "total_sug_prev_apply": round(sug_s + prev_s + apply_s, 4),
            },
            "suggestions_app": extract_top_functions(prof_sug, 10, app_only=True),
            "suggestions_all": extract_top_functions(prof_sug, 10, app_only=False),
            "preview_app": extract_top_functions(prof_prev, 10, app_only=True),
            "preview_all": extract_top_functions(prof_prev, 10, app_only=False),
            "apply_app": extract_top_functions(prof_apply, 10, app_only=True),
            "apply_all": extract_top_functions(prof_apply, 10, app_only=False),
            "combined_top10_app_tottime": sorted(combined_app_rows, key=lambda r: r["tottime_s"], reverse=True)[:10],
            "combined_top10_app_cumtime": sorted(combined_app_rows, key=lambda r: r["cumtime_s"], reverse=True)[:10],
            "combined_top10_all_tottime": sorted(combined_all_rows, key=lambda r: r["tottime_s"], reverse=True)[:10],
        }

        OUT_JSON.write_text(json.dumps(results, indent=2), encoding="utf-8")

        print("=== STEP 1 TIMINGS (10k rows, Gemini mocked) ===")
        for k, v in results["timings_s"].items():
            print(f"  {k}: {v:.4f}s")

        for phase in ("suggestions", "preview", "apply"):
            print(f"\n--- {phase.upper()} Top 10 app functions (by tottime / self time) ---")
            for i, r in enumerate(results[f"{phase}_app"]["by_tottime"], 1):
                print(f"  {i:2d}. {r['tottime_s']:7.4f}s self | {r['cumtime_s']:7.4f}s cum | {r['ncalls']:7d} calls | {r['file']}:{r['line']} {r['func']}")
            print(f"--- {phase.upper()} Top 10 app functions (by cumtime) ---")
            for i, r in enumerate(results[f"{phase}_app"]["by_cumtime"], 1):
                print(f"  {i:2d}. {r['cumtime_s']:7.4f}s cum  | {r['tottime_s']:7.4f}s self | {r['ncalls']:7d} calls | {r['file']}:{r['line']} {r['func']}")

        print("\n--- COMBINED Top 10 app functions (by tottime / self time) ---")
        for i, r in enumerate(results["combined_top10_app_tottime"], 1):
            print(f"  {i:2d}. {r['tottime_s']:7.4f}s self | {r['cumtime_s']:7.4f}s cum | {r['ncalls']:7d} calls | {r['file']}:{r['line']} {r['func']}")
    finally:
        main_mod.app.dependency_overrides.clear()
        shutil.rmtree(storage_path, ignore_errors=True)
        db_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
