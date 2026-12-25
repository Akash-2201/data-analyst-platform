"""
STEP 0: Capture golden baseline outputs (with Gemini mocked) for all golden inputs.

Saves for each dataset under loadtest/golden_baseline/<name>/:
  - upload_profile.json.gz       (before counts & profile from POST /upload)
  - suggestions.json.gz          (GET /datasets/{id}/suggestions)
  - validation.json.gz           (GET /datasets/{id}/validation)
  - cross_column_validation.json.gz (GET /datasets/{id}/cross-column-validation)
  - date_analyses.json.gz        (all pages joined from GET /datasets/{id}/columns/{col}/date-analysis)
  - preview.json.gz              (POST /datasets/{id}/preview)
  - apply.json.gz                (POST /datasets/{id}/apply - includes after counts & log)
  - cleaned.csv                  (exact saved _cleaned.csv bytes)
  - cleaning_log.csv             (exact saved _cleaning_log.csv bytes)
  - cleaned_df_typed.json.gz     (exact DATASETS[id] column dtypes and cell-by-cell typed values)
"""

from __future__ import annotations

import gzip
import json
import os
import shutil
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd

LOADTEST_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = LOADTEST_DIR.parent
BACKEND_DIR = PROJECT_ROOT / "backend"
RUNTIME_DIR = LOADTEST_DIR / "runtime" / "golden_tmp"
GOLDEN_DIR = LOADTEST_DIR / "golden_baseline"

GOLDEN_INPUTS: list[tuple[str, Path]] = [
    ("messy_project_120_xlsx", PROJECT_ROOT / "backend" / "tests" / "cleaning_eval" / "messy_project_testing_dataset_120_rows.xlsx"),
    ("test_messy_v2_csv", PROJECT_ROOT / "backend" / "test_messy_v2.csv"),
    ("test_messy_names_csv", PROJECT_ROOT / "backend" / "test_messy_names.csv"),
    ("messy_1k_csv", LOADTEST_DIR / "data" / "messy_1k.csv"),
    ("messy_1k_xlsx", LOADTEST_DIR / "data" / "messy_1k.xlsx"),
    ("messy_10k_csv", LOADTEST_DIR / "data" / "messy_10k.csv"),
    ("messy_10k_xlsx", LOADTEST_DIR / "data" / "messy_10k.xlsx"),
]


class _MockGenaiModels:
    def generate_content(self, model: str = "", contents: str = "", config=None):
        prompt_str = str(contents)
        if "VALUE COUNTS FOR" in prompt_str or "Return ONLY a JSON array" in prompt_str:
            text = "[]"
        else:
            text = json.dumps({
                "suggestions": [],
                "general_notes": ["Mocked Gemini response (golden baseline, 0 quota used)."],
            })
        cand = SimpleNamespace(
            content=SimpleNamespace(parts=[SimpleNamespace(text=text, function_call=None)])
        )
        return SimpleNamespace(text=text, candidates=[cand])


class MockGenaiClient:
    def __init__(self, *args, **kwargs) -> None:
        self.models = _MockGenaiModels()


def write_json_gz(path: Path, data: Any) -> None:
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")
    with gzip.open(path, "wb", compresslevel=6) as fh:
        fh.write(raw)


def serialize_cell(val: Any) -> list[Any]:
    """Serialize a DataFrame cell preserving exact Python/pandas type and missingness."""
    try:
        if pd.isna(val):
            return ["NA", type(val).__name__]
    except Exception:
        pass
    if isinstance(val, (bool, np.bool_)):
        return ["bool", bool(val)]
    if isinstance(val, (int, np.integer)):
        return ["int", int(val)]
    if isinstance(val, (float, np.floating)):
        return ["float", float(val)]
    if isinstance(val, str):
        return ["str", val]
    return [type(val).__name__, str(val)]


def serialize_dataframe_typed(df: pd.DataFrame) -> dict[str, Any]:
    columns = [str(c) for c in df.columns]
    dtypes = {str(c): str(df[c].dtype) for c in df.columns}
    rows = []
    # Use itertuples/values per column for deterministic speed & preserving exact per-column dtypes
    col_lists = [
        [serialize_cell(v) for v in df[col].tolist()]
        for col in df.columns
    ]
    n_rows = len(df)
    for r_idx in range(n_rows):
        rows.append([col_lists[c_idx][r_idx] for c_idx in range(len(columns))])
    return {
        "shape": [int(df.shape[0]), int(df.shape[1])],
        "columns": columns,
        "dtypes": dtypes,
        "rows": rows,
    }


def build_approved_steps_like_ui(sugg_json: dict[str, Any]) -> list[dict[str, Any]]:
    """Mirror frontend App.jsx _buildApprovedSteps() on initial suggestions load."""
    steps: list[dict[str, Any]] = []
    col_results = sugg_json.get("column_results") or []
    ds_issues = sugg_json.get("dataset_issues") or []
    flat_list = sugg_json.get("suggestions") or []
    date_handled_cols: set[str] = set()
    selected_structural_ids: set[str] = set()

    # 1b. Categorical mappings (matching App.jsx confidences === "high" check)
    for col in col_results:
        cname = col.get("name")
        ca = col.get("categorical_analysis")
        if ca:
            dv = ca.get("distinct_values") or {}
            ai_mapping = ca.get("mapping") or {}
            confidences = ca.get("variant_confidences") or {}
            mapping: dict[str, str] = {}
            for val in dv.keys():
                if confidences.get(val) == "high" and ai_mapping.get(val) and ai_mapping[val] != val:
                    mapping[val] = ai_mapping[val]
            if mapping:
                steps.append({
                    "action": "standardize_category",
                    "params": {"column": cname, "mapping": mapping},
                    "description": f"Standardize {len(mapping)} value(s) in '{cname}'",
                    "severity": "medium",
                })

    # 1c. Date columns
    if col_results:
        for col in col_results:
            da = col.get("date_analysis")
            if da:
                cname = col.get("name")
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
            for iss in (col.get("issues") or []):
                if iss.get("action") not in ("standardize_category", "standardize_date_format"):
                    if iss.get("severity") in ("high", "medium") and iss.get("id"):
                        selected_structural_ids.add(iss["id"])
        for iss in ds_issues:
            if iss.get("severity") in ("high", "medium") and iss.get("id"):
                selected_structural_ids.add(iss["id"])
    else:
        for s in flat_list:
            if s.get("action") == "standardize_date_format":
                col = (s.get("params") or {}).get("column")
                if col:
                    fmt = (s.get("params") or {}).get("default_target_format") or "YYYY-MM-DD"
                    date_handled_cols.add(col)
                    steps.append({
                        "action": "standardize_date_format",
                        "params": {
                            "column": col,
                            "output_format": fmt,
                            "target_format": fmt,
                            "ambiguity_choices": {},
                            "overrides": {},
                            "resolve_remaining_blank": False,
                            "apply_to_all_date_columns": False,
                        },
                        "description": f"Standardize date formats in '{col}' to {fmt}",
                        "severity": "medium",
                    })
            elif s.get("action") != "standardize_category" and s.get("severity") in ("high", "medium") and s.get("id"):
                selected_structural_ids.add(s["id"])

    # 2. Structural issues
    all_structural = list(ds_issues)
    for col in col_results:
        all_structural.extend(col.get("issues") or [])
    source_issues = all_structural if all_structural else [
        s for s in flat_list if s.get("action") not in ("standardize_category", "standardize_date_format")
    ]
    seen_step_keys: set[tuple[str, str]] = {(s["action"], json.dumps(s["params"], sort_keys=True)) for s in steps}
    for s in source_issues:
        act = s.get("action")
        params = s.get("params") or {}
        col_param = params.get("column")
        if col_param in date_handled_cols and act in ("flag_invalid_date", "flag_invalid_dob"):
            continue
        if act not in ("standardize_category", "standardize_date_format") and s.get("id") in selected_structural_ids:
            key = (act, json.dumps(params, sort_keys=True))
            if key not in seen_step_keys:
                seen_step_keys.add(key)
                steps.append({
                    "action": act,
                    "params": params,
                    "description": s.get("description", act),
                    "severity": s.get("severity", "medium"),
                })
    return steps


def _strip_issue_pagination_keys(iss: dict[str, Any]) -> None:
    for k in ("flagged_total", "flagged_page", "flagged_page_size", "flagged_total_pages", "has_more_flagged"):
        iss.pop(k, None)


def _fetch_all_suggestions_pages(client: Any, dataset_id: str, page_size: int = 50) -> dict[str, Any]:
    r1 = client.get(f"/datasets/{dataset_id}/suggestions", params={"page": 1, "page_size": page_size})
    assert r1.status_code == 200, f"Suggestions failed: {r1.status_code} {r1.text}"
    base = r1.json()
    pag = base.pop("pagination", {}) or {}
    max_pages = int(pag.get("max_flagged_pages", 1) or 1)

    for p in range(2, max_pages + 1):
        rp = client.get(f"/datasets/{dataset_id}/suggestions", params={"page": p, "page_size": page_size})
        assert rp.status_code == 200, f"Suggestions page {p} failed: {rp.status_code} {rp.text}"
        pj = rp.json()

        for b_iss, p_iss in zip(base.get("dataset_issues") or [], pj.get("dataset_issues") or []):
            if isinstance(b_iss.get("flagged_values"), list) and isinstance(p_iss.get("flagged_values"), list):
                b_iss["flagged_values"].extend(p_iss["flagged_values"])

        for b_cr, p_cr in zip(base.get("column_results") or [], pj.get("column_results") or []):
            for b_iss, p_iss in zip(b_cr.get("issues") or [], p_cr.get("issues") or []):
                if isinstance(b_iss.get("flagged_values"), list) and isinstance(p_iss.get("flagged_values"), list):
                    b_iss["flagged_values"].extend(p_iss["flagged_values"])

        for b_iss, p_iss in zip(base.get("suggestions") or [], pj.get("suggestions") or []):
            if isinstance(b_iss.get("flagged_values"), list) and isinstance(p_iss.get("flagged_values"), list):
                b_iss["flagged_values"].extend(p_iss["flagged_values"])

    for iss in base.get("dataset_issues") or []:
        _strip_issue_pagination_keys(iss)
    for cr in base.get("column_results") or []:
        for iss in cr.get("issues") or []:
            _strip_issue_pagination_keys(iss)
    for iss in base.get("suggestions") or []:
        _strip_issue_pagination_keys(iss)
    return base


def _fetch_all_validation_pages(client: Any, dataset_id: str, page_size: int = 50) -> dict[str, Any]:
    r1 = client.get(f"/datasets/{dataset_id}/validation", params={"page": 1, "page_size": page_size})
    assert r1.status_code == 200, f"Validation failed: {r1.status_code} {r1.text}"
    base = r1.json()
    max_pages = int(base.pop("max_total_pages", 1) or 1)
    base.pop("page", None)
    base.pop("page_size", None)

    for p in range(2, max_pages + 1):
        rp = client.get(f"/datasets/{dataset_id}/validation", params={"page": p, "page_size": page_size})
        assert rp.status_code == 200, f"Validation page {p} failed: {rp.status_code} {rp.text}"
        pj = rp.json()
        for b_cr, p_cr in zip(base.get("column_results") or [], pj.get("column_results") or []):
            b_cr["issues"].extend(p_cr.get("issues") or [])

    for cr in base.get("column_results") or []:
        for k in ("page", "page_size", "total_pages", "has_more"):
            cr.pop(k, None)
    return base


def _fetch_all_preview_pages(client: Any, dataset_id: str, steps: list[dict[str, Any]], page_size: int = 50) -> dict[str, Any]:
    r1 = client.post(f"/datasets/{dataset_id}/preview", json=steps, params={"page": 1, "page_size": page_size})
    assert r1.status_code == 200, f"Preview failed: {r1.status_code} {r1.text}"
    base = r1.json()
    max_pages = int(base.pop("max_total_pages", 1) or 1)
    base.pop("page", None)
    base.pop("page_size", None)

    for p in range(2, max_pages + 1):
        rp = client.post(f"/datasets/{dataset_id}/preview", json=steps, params={"page": p, "page_size": page_size})
        assert rp.status_code == 200, f"Preview page {p} failed: {rp.status_code} {rp.text}"
        pj = rp.json()
        for b_diff, p_diff in zip(base.get("column_diffs") or [], pj.get("column_diffs") or []):
            if b_diff.get("column") == "(row count)":
                continue
            if b_diff.get("is_date_column"):
                if p_diff.get("date_samples"):
                    b_diff.setdefault("date_samples", []).extend(p_diff["date_samples"])
                continue
            if isinstance(p_diff.get("before"), dict):
                b_diff.setdefault("before", {}).update(p_diff["before"])
            if isinstance(p_diff.get("after"), dict):
                b_diff.setdefault("after", {}).update(p_diff["after"])

    for d in base.get("column_diffs") or []:
        for k in ("total_changes", "before_distinct", "after_distinct", "page", "page_size", "total_pages", "has_more"):
            d.pop(k, None)
    return base


def run_pipeline_for_file(
    client: Any,
    main_mod: Any,
    storage_mod: Any,
    input_path: Path,
) -> dict[str, Any]:
    """Execute upload -> suggestions -> validation -> cross-col -> date-analysis -> preview -> apply."""
    mime = (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        if input_path.suffix.lower() in (".xlsx", ".xls")
        else "text/csv"
    )
    with open(input_path, "rb") as fh:
        r_up = client.post("/upload", files={"file": (input_path.name, fh, mime)})
    assert r_up.status_code == 200, f"Upload failed for {input_path}: {r_up.status_code} {r_up.text}"
    upload_json = r_up.json()
    dataset_id = upload_json.pop("dataset_id")

    sug_json = _fetch_all_suggestions_pages(client, dataset_id, page_size=50)
    val_json = _fetch_all_validation_pages(client, dataset_id, page_size=50)

    r_ccv = client.get(f"/datasets/{dataset_id}/cross-column-validation")
    assert r_ccv.status_code == 200, f"Cross-col validation failed: {r_ccv.status_code} {r_ccv.text}"
    ccv_json = r_ccv.json()

    # Fetch full date-analysis (joining all pages) for every date column
    date_analyses: dict[str, Any] = {}
    for col in (sug_json.get("column_results") or []):
        da = col.get("date_analysis")
        if da:
            cname = col["name"]
            all_items: list[Any] = []
            page = 1
            first_resp: dict[str, Any] | None = None
            while True:
                r_da = client.get(
                    f"/datasets/{dataset_id}/columns/{cname}/date-analysis",
                    params={"page": page, "page_size": 100},
                )
                assert r_da.status_code == 200, f"date-analysis failed for {cname}: {r_da.text}"
                da_page = r_da.json()
                if first_resp is None:
                    first_resp = dict(da_page)
                items = da_page.get("needs_attention_items") or []
                all_items.extend(items)
                total = da_page.get("needs_attention_total")
                if total is None:
                    total = da_page.get("needs_attention_count", len(items))
                if not items or len(all_items) >= int(total):
                    break
                page += 1
            if first_resp is not None:
                first_resp["needs_attention_items"] = all_items
                first_resp.pop("page", None)
                first_resp.pop("page_size", None)
                date_analyses[cname] = first_resp

    steps = build_approved_steps_like_ui(sug_json)

    preview_json = _fetch_all_preview_pages(client, dataset_id, steps, page_size=50)

    r_save = client.post(f"/datasets/{dataset_id}/pipeline", json=steps)
    assert r_save.status_code == 200, f"Save pipeline failed: {r_save.status_code} {r_save.text}"

    r_apply = client.post(f"/datasets/{dataset_id}/apply")
    assert r_apply.status_code == 200, f"Apply failed: {r_apply.status_code} {r_apply.text}"
    apply_json = r_apply.json()

    storage = storage_mod.get_storage()
    cleaned_csv_bytes = storage.load(str(storage.base_dir / f"{dataset_id}_cleaned.csv"))
    try:
        cleaning_log_bytes = storage.load(str(storage.base_dir / f"{dataset_id}_cleaning_log.csv"))
    except FileNotFoundError:
        cleaning_log_bytes = b""

    cleaned_df = main_mod.DATASETS[dataset_id]
    cleaned_df_typed = serialize_dataframe_typed(cleaned_df)

    return {
        "upload_profile": upload_json,
        "suggestions": sug_json,
        "validation": val_json,
        "cross_column_validation": ccv_json,
        "date_analyses": date_analyses,
        "preview": preview_json,
        "apply": apply_json,
        "cleaned_csv_bytes": cleaned_csv_bytes,
        "cleaning_log_bytes": cleaning_log_bytes,
        "cleaned_df_typed": cleaned_df_typed,
    }


def setup_isolated_client():
    """Create isolated FastAPI TestClient with mocked Gemini, temp SQLite DB, and temp storage."""
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    run_id = uuid.uuid4().hex[:8]
    db_path = RUNTIME_DIR / f"golden_{run_id}.db"
    storage_path = RUNTIME_DIR / f"golden_storage_{run_id}"
    storage_path.mkdir(parents=True, exist_ok=True)

    os.environ["DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"
    os.environ["GEMINI_API_KEY"] = "mock-golden-gemini-key"

    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))

    import google.genai as genai_mod
    genai_mod.Client = MockGenaiClient

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    import app.models  # noqa: F401
    from app.auth import AuthenticatedUser, get_current_user
    from app.database import Base, get_db
    import app.storage as storage_mod
    import app.main as main_mod

    storage_mod._storage_instance = storage_mod.LocalStorage(str(storage_path))
    main_mod.genai.Client = MockGenaiClient
    main_mod.DATASETS.clear()

    test_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)
    Base.metadata.create_all(bind=test_engine)

    mock_user = AuthenticatedUser("golden-user-id", "golden@example.com")
    main_mod.app.dependency_overrides[get_current_user] = lambda: mock_user

    def _get_test_db():
        db = TestSessionLocal()
        try:
            yield db
        finally:
            db.close()

    main_mod.app.dependency_overrides[get_db] = _get_test_db

    from fastapi.testclient import TestClient
    client = TestClient(main_mod.app)
    return client, main_mod, storage_mod, db_path, storage_path


def main() -> None:
    if GOLDEN_DIR.exists():
        shutil.rmtree(GOLDEN_DIR)
    GOLDEN_DIR.mkdir(parents=True, exist_ok=True)

    client, main_mod, storage_mod, db_path, storage_path = setup_isolated_client()
    try:
        manifest: list[dict[str, Any]] = []
        for label, path in GOLDEN_INPUTS:
            if not path.exists():
                raise FileNotFoundError(f"Golden input missing: {path}")
            print(f"[capture] Running {label} ({path.name})...", flush=True)
            res = run_pipeline_for_file(client, main_mod, storage_mod, path)
            out_dir = GOLDEN_DIR / label
            out_dir.mkdir(parents=True, exist_ok=True)

            write_json_gz(out_dir / "upload_profile.json.gz", res["upload_profile"])
            write_json_gz(out_dir / "suggestions.json.gz", res["suggestions"])
            write_json_gz(out_dir / "validation.json.gz", res["validation"])
            write_json_gz(out_dir / "cross_column_validation.json.gz", res["cross_column_validation"])
            write_json_gz(out_dir / "date_analyses.json.gz", res["date_analyses"])
            write_json_gz(out_dir / "preview.json.gz", res["preview"])
            write_json_gz(out_dir / "apply.json.gz", res["apply"])
            (out_dir / "cleaned.csv").write_bytes(res["cleaned_csv_bytes"])
            (out_dir / "cleaning_log.csv").write_bytes(res["cleaning_log_bytes"])
            write_json_gz(out_dir / "cleaned_df_typed.json.gz", res["cleaned_df_typed"])

            shape = res["cleaned_df_typed"]["shape"]
            manifest.append({
                "label": label,
                "source_path": str(path.relative_to(PROJECT_ROOT)),
                "original_rows": res["apply"]["original_row_count"],
                "cleaned_rows": res["apply"]["cleaned_row_count"],
                "cleaned_shape": shape,
                "cleaning_log_count": res["apply"]["cleaning_log_count"],
            })
            print(
                f"  saved {label}: orig_rows={res['apply']['original_row_count']} "
                f"cleaned_shape={shape} log_count={res['apply']['cleaning_log_count']}",
                flush=True,
            )
            main_mod.DATASETS.clear()

        (GOLDEN_DIR / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        print(f"[capture] Done. Saved {len(manifest)} golden baselines to {GOLDEN_DIR}", flush=True)
    finally:
        main_mod.app.dependency_overrides.clear()
        shutil.rmtree(storage_path, ignore_errors=True)
        db_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
