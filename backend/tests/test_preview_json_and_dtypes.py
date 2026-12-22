"""
Regression tests for /datasets/{id}/preview and /apply:
1. Strict JSON serialization with NaN, inf, -inf, pd.NA, pd.NaT, numpy scalars, and pd.Timestamp.
2. Safe handling of manual_value_override strings on Int64 / float64 / nullable columns and
   edge inputs ("Twenty-five", "N/A", "34.0", "2026-15-45").
3. Dict-wrapped preview payload ({steps: [...]}) and end-to-end /preview -> /apply -> CSV/XLSX downloads.
4. Unexpected server exceptions return structured JSON {"detail": "..."} with HTTP 500 and CORS headers.
"""

from __future__ import annotations

import io
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

from app.main import DATASETS, app


class TestPreviewJsonAndDtypes(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app, raise_server_exceptions=False)

    def _upload_csv(self, csv_text: str, filename: str = "sample.csv") -> str:
        res = self.client.post(
            "/upload",
            files={"file": (filename, io.BytesIO(csv_text.encode("utf-8")), "text/csv")},
        )
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()["dataset_id"]

    def test_preview_serializes_nan_pd_na_inf_numpy_and_timestamp(self) -> None:
        """Preview and apply return strictly RFC-valid JSON when DataFrame holds NaN, pd.NA, inf, numpy, Timestamp."""
        dataset_id = self._upload_csv("Record_ID,Age,Amount,Quantity,Purchase_Date\nREC-1,30,100.5,2,2026-01-10\n", "base.csv")

        # Replace cached DataFrame with numpy/pandas special scalars (NaN, pd.NA, inf, -inf, np.int64, Timestamp)
        special_df = pd.DataFrame(
            {
                "Record_ID": pd.Series(["REC-1", "REC-2", "REC-3", "REC-4"], dtype=object),
                "Age": pd.Series([np.int64(25), pd.NA, np.float32(np.inf), "Twenty-five"], dtype=object),
                "Amount": pd.Series([120.5, float("inf"), float("-inf"), np.nan], dtype=object),
                "Quantity": pd.Series([np.int64(1), "34.0", "N/A", np.inf], dtype=object),
                "Purchase_Date": pd.Series(
                    [pd.Timestamp("2026-03-22"), pd.NaT, "2026-15-45", "not available"],
                    dtype=object,
                ),
            }
        )
        DATASETS[dataset_id] = special_df

        steps = [
            {"action": "flag_invalid_age", "params": {"column": "Age"}, "description": "Validate Age", "severity": "medium"},
            {"action": "flag_invalid_currency", "params": {"column": "Amount"}, "description": "Validate Amount", "severity": "medium"},
            {"action": "flag_invalid_quantity", "params": {"column": "Quantity"}, "description": "Validate Quantity", "severity": "medium"},
            {"action": "flag_invalid_date", "params": {"column": "Purchase_Date"}, "description": "Validate Date", "severity": "medium"},
            {"action": "coerce_numeric", "params": {"column": "Quantity"}, "description": "Coerce Quantity", "severity": "medium"},
            {"action": "fill_missing", "params": {"column": "Age", "strategy": "median"}, "description": "Fill Age", "severity": "medium"},
            {"action": "remove_outliers", "params": {"column": "Amount", "method": "iqr"}, "description": "Outliers", "severity": "medium"},
        ]

        res = self.client.post(
            f"/datasets/{dataset_id}/preview",
            json=steps,
            headers={"Origin": "http://localhost:5173"},
        )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.headers.get("access-control-allow-origin"), "http://localhost:5173")

        # Strict JSON check: allow_nan=False rejects NaN / Infinity tokens
        parsed = json.loads(res.text, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(f"Invalid JSON constant {c}")))
        self.assertEqual(parsed["original_row_count"], 4)
        self.assertEqual(parsed["cleaned_row_count"], 4)
        self.assertIsInstance(parsed["column_diffs"], list)
        self.assertIsInstance(parsed["step_log"], list)

        # Verify dict-wrapped step payload also works
        res_dict = self.client.post(
            f"/datasets/{dataset_id}/preview",
            json={"steps": steps},
            headers={"Origin": "http://localhost:5173"},
        )
        self.assertEqual(res_dict.status_code, 200, res_dict.text)

    def test_manual_override_on_int64_and_edge_values(self) -> None:
        """manual_value_override with UI string values works after Int64/float64 coercion without TypeError."""
        csv_text = (
            "Record_ID,Age,Amount,Quantity,Purchase_Date\n"
            "REC-1,Twenty-five,1234.5,Ten,2026-15-45\n"
            "REC-2,34.0,N/A,4,22/03/2026\n"
            "REC-3,-5,4500,0,2026-04-10\n"
            "REC-4,150,9999999,-3,not available\n"
        )
        dataset_id = self._upload_csv(csv_text, "edge_cases.csv")

        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=False):
            sug_res = self.client.get(f"/datasets/{dataset_id}/suggestions")
        self.assertEqual(sug_res.status_code, 200, sug_res.text)
        sug_json = sug_res.json()

        steps = []
        for s in sug_json.get("suggestions", []):
            if s.get("action") not in ("standardize_category", "standardize_date_format"):
                steps.append({
                    "action": s["action"],
                    "params": s.get("params") or {},
                    "description": s.get("description") or "",
                    "severity": s.get("severity") or "medium",
                })

        # Mimic UI "Apply All Fixes" string overrides on Int64 / float64 columns
        steps.append({
            "action": "manual_value_override",
            "params": {"column": "Quantity", "overrides": {"0": "10", "2": "0", "3": "3.0"}},
            "description": "Override Quantity",
            "severity": "medium",
        })
        steps.append({
            "action": "manual_value_override",
            "params": {"column": "Age", "overrides": {"0": "25", "1": "34.0", "2": "5.0", "3": "N/A"}},
            "description": "Override Age",
            "severity": "medium",
        })
        steps.append({
            "action": "manual_value_override",
            "params": {"column": "Amount", "overrides": {"1": "5000", "2": "4500.0"}},
            "description": "Override Amount",
            "severity": "medium",
        })

        preview_res = self.client.post(
            f"/datasets/{dataset_id}/preview",
            json=steps,
            headers={"Origin": "http://localhost:5173"},
        )
        self.assertEqual(preview_res.status_code, 200, preview_res.text)
        pdata = preview_res.json()
        self.assertEqual(pdata["original_row_count"], 4)
        self.assertEqual(pdata["cleaned_row_count"], 4)
        self.assertGreater(len(pdata["column_diffs"]), 0)

        # Save, apply, and verify CSV + Excel downloads
        save_res = self.client.post(f"/datasets/{dataset_id}/pipeline", json=steps)
        self.assertEqual(save_res.status_code, 200, save_res.text)

        apply_res = self.client.post(
            f"/datasets/{dataset_id}/apply",
            headers={"Origin": "http://localhost:5173"},
        )
        self.assertEqual(apply_res.status_code, 200, apply_res.text)
        self.assertEqual(apply_res.headers.get("access-control-allow-origin"), "http://localhost:5173")

        csv_dl = self.client.get(f"/datasets/{dataset_id}/download-cleaned?format=csv")
        self.assertEqual(csv_dl.status_code, 200)
        xlsx_dl = self.client.get(f"/datasets/{dataset_id}/download-cleaned?format=xlsx")
        self.assertEqual(xlsx_dl.status_code, 200)
        out_df = pd.read_excel(io.BytesIO(xlsx_dl.content))
        self.assertEqual(len(out_df), 4)
        # Verify row 1 Quantity stayed 4 (was NOT clobbered by row-index string fallback!)
        self.assertEqual(int(out_df.loc[1, "Quantity"]), 4)
        self.assertEqual(int(out_df.loc[3, "Quantity"]), 3)

    def test_raw_small_xlsx_full_flow_if_present(self) -> None:
        """Reproduce the exact 38-row raw_small.xlsx upload -> suggestions -> preview -> apply -> download flow."""
        raw_xlsx = Path("storage_data/2b58178f-53e5-4547-8bd1-afabcaafe3c6_raw_raw_small.xlsx")
        if not raw_xlsx.exists():
            self.skipTest("raw_small.xlsx fixture not present in local storage_data")

        up_res = self.client.post(
            "/upload",
            files={
                "file": (
                    "raw_small.xlsx",
                    io.BytesIO(raw_xlsx.read_bytes()),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        self.assertEqual(up_res.status_code, 200, up_res.text)
        dataset_id = up_res.json()["dataset_id"]

        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=False):
            sug_res = self.client.get(f"/datasets/{dataset_id}/suggestions")
        self.assertEqual(sug_res.status_code, 200, sug_res.text)
        sj = sug_res.json()

        steps = []
        all_structural = list(sj.get("dataset_issues", []))
        for cr in sj.get("column_results", []):
            all_structural.extend(cr.get("issues", []))
        seen = set()
        for s in all_structural:
            if s.get("action") not in ("standardize_category", "standardize_date_format"):
                sig = (s.get("action"), json.dumps(s.get("params"), sort_keys=True))
                if sig not in seen:
                    seen.add(sig)
                    steps.append({
                        "action": s["action"],
                        "params": s.get("params") or {},
                        "description": s.get("description") or "",
                        "severity": s.get("severity") or "medium",
                    })
        for cr in sj.get("column_results", []):
            col_name = cr.get("name")
            overrides = {}
            for iss in cr.get("issues", []):
                for fv in iss.get("flagged_values") or []:
                    key = str(fv["row_index"]) if fv.get("row_index") is not None else str(fv.get("raw_value"))
                    sv = fv.get("suggested_value")
                    if sv is not None and str(sv).strip() != "":
                        overrides[key] = str(sv)
            if overrides:
                steps.append({
                    "action": "manual_value_override",
                    "params": {"column": col_name, "overrides": overrides},
                    "description": f"Manual value override on '{col_name}'",
                    "severity": "medium",
                })

        prev_res = self.client.post(
            f"/datasets/{dataset_id}/preview",
            json=steps,
            headers={"Origin": "http://localhost:5173"},
        )
        self.assertEqual(prev_res.status_code, 200, prev_res.text)
        pj = prev_res.json()
        self.assertEqual(pj["original_row_count"], 38)
        self.assertEqual(pj["cleaned_row_count"], 36)
        self.assertGreater(len(pj["column_diffs"]), 0)

        save_res = self.client.post(f"/datasets/{dataset_id}/pipeline", json=steps)
        self.assertEqual(save_res.status_code, 200, save_res.text)
        app_res = self.client.post(f"/datasets/{dataset_id}/apply")
        self.assertEqual(app_res.status_code, 200, app_res.text)
        self.assertEqual(app_res.json()["cleaned_row_count"], 36)

    def test_unexpected_error_returns_json_detail_with_cors_headers(self) -> None:
        """Unexpected errors in /preview and /apply return HTTP 500 JSON {detail} with CORS headers."""
        dataset_id = self._upload_csv("name,age\nAlice,30\n", "err_test.csv")
        step = [{"action": "trim_whitespace", "params": {"column": "name"}, "description": "Trim", "severity": "low"}]

        with patch("app.main.apply_pipeline", side_effect=RuntimeError("Forced preview boom")):
            res = self.client.post(
                f"/datasets/{dataset_id}/preview",
                json=step,
                headers={"Origin": "http://localhost:5173"},
            )
        self.assertEqual(res.status_code, 500)
        self.assertEqual(res.headers.get("access-control-allow-origin"), "http://localhost:5173")
        body = res.json()
        self.assertIn("detail", body)
        self.assertIn("Forced preview boom", body["detail"])

        self.client.post(f"/datasets/{dataset_id}/pipeline", json=step)
        with patch("app.main.apply_pipeline", side_effect=RuntimeError("Forced apply boom")):
            res_app = self.client.post(
                f"/datasets/{dataset_id}/apply",
                headers={"Origin": "http://localhost:5173"},
            )
        self.assertEqual(res_app.status_code, 500)
        self.assertEqual(res_app.headers.get("access-control-allow-origin"), "http://localhost:5173")
        self.assertIn("Forced apply boom", res_app.json()["detail"])


if __name__ == "__main__":
    unittest.main()
