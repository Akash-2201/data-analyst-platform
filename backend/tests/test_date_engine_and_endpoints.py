"""
Permanent regression tests for Part B: Shared vectorized date engine,
/columns/{col}/date-analysis summary & pagination endpoint, /preview & /apply integration,
100,000-row performance, idempotency, and real-dataset checks.
"""

from __future__ import annotations

import io
import json
import os
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

from app.date_engine import (
    DATE_LIMITS,
    DATE_OUTPUT_FORMATS,
    analyze_date_series_summary,
    parse_single_date,
    transform_date_series,
)
from app.main import DATASETS, app
from app.validation_rules import validate_dob_age_consistency, validate_start_end_date


class TestDateEngine(unittest.TestCase):
    def test_all_recognized_patterns_and_month_spellings(self) -> None:
        raw = [
            "2026-03-22",
            "2026/04/10",
            "2026.05.11",
            "15-03-2026",
            "22/03/2026",
            "25.06.2026",
            "5 Jan 2025",
            "01-Nov-2026",
            "11-NOV.-2026",
            "7 Sept 2026",
            "Sep. 8, 2026",
            "November 12, 2026",
            "14 november 2026",
            "2026-07-19T14:35:20Z",
            pd.Timestamp("2026-08-01 09:30:00"),
            "  2026-09-02  ",
        ]
        s = pd.Series(raw, name="Purchase_Date", dtype=object)
        res = transform_date_series(s, "Purchase_Date", output_format="YYYY-MM-DD")
        self.assertEqual(res["counts"]["blanked_flagged"], 0)
        self.assertEqual(res["counts"]["kept"], 0)
        expected = [
            "2026-03-22", "2026-04-10", "2026-05-11", "2026-03-15",
            "2026-03-22", "2026-06-25", "2025-01-05", "2026-11-01",
            "2026-11-11", "2026-09-07", "2026-09-08", "2026-11-12",
            "2026-11-14", "2026-07-19", "2026-08-01", "2026-09-02",
        ]
        self.assertEqual(res["series"].tolist(), expected)

        # Month-first group separately tested with >12 on second position
        s_mdy = pd.Series(["03/22/2026", "05/06/2026", "03-25-2026", "04-07-2026"], name="Purchase_Date")
        res_mdy = transform_date_series(s_mdy, "Purchase_Date", output_format="YYYY-MM-DD")
        self.assertEqual(res_mdy["series"].tolist(), ["2026-03-22", "2026-05-06", "2026-03-25", "2026-04-07"])

    def test_month_name_conversions_across_all_output_formats(self) -> None:
        s = pd.Series(["Nov 5, 2026", "07-Sept-2026", "22 NOV. 2026"], name="Purchase_Date")
        for fmt, expected0 in [
            ("YYYY-MM-DD", "2026-11-05"),
            ("DD-MM-YYYY", "05-11-2026"),
            ("DD/MM/YYYY", "05/11/2026"),
            ("MM/DD/YYYY", "11/05/2026"),
            ("YYYY/MM/DD", "2026/11/05"),
            ("DD Mon YYYY", "05 Nov 2026"),
            ("D Month YYYY", "5 November 2026"),
        ]:
            res = transform_date_series(s, "Purchase_Date", output_format=fmt)
            self.assertEqual(res["series"].iloc[0], expected0, f"Format {fmt} mismatch")
            self.assertEqual(res["series"].iloc[1], {
                "YYYY-MM-DD": "2026-09-07",
                "DD-MM-YYYY": "07-09-2026",
                "DD/MM/YYYY": "07/09/2026",
                "MM/DD/YYYY": "09/07/2026",
                "YYYY/MM/DD": "2026/09/07",
                "DD Mon YYYY": "07 Sep 2026",
                "D Month YYYY": "7 September 2026",
            }[fmt])

    def test_per_group_ambiguity_unresolved_conflict_and_resolution(self) -> None:
        # Unresolved: all slash dates have day & month <= 12
        s_unres = pd.Series(["05/06/2026", "01/02/2026", "2026-03-15", None], name="Purchase_Date")
        summ = analyze_date_series_summary(s_unres, "Purchase_Date")
        self.assertEqual(summ["needs_attention_count"], 2)
        self.assertEqual(len(summ["ambiguity_banners"]), 1)
        self.assertEqual(summ["ambiguity_banners"][0]["pattern_key"], "xx/xx/YYYY")
        self.assertEqual(summ["ambiguity_banners"][0]["ambiguity"], "unresolved")

        # Without choice: ambiguous cells kept & Purchase_Date_flag_ambiguous True
        tx_unres = transform_date_series(s_unres, "Purchase_Date", output_format="YYYY-MM-DD")
        self.assertEqual(tx_unres["series"].iloc[0], "05/06/2026")
        self.assertTrue(bool(tx_unres["ambiguous_mask"].iloc[0]))
        self.assertFalse(bool(tx_unres["ambiguous_mask"].iloc[2]))

        # One click day_first -> resolves whole group
        summ_df = analyze_date_series_summary(
            s_unres, "Purchase_Date", ambiguity_choices={"xx/xx/YYYY": "day_first"}
        )
        self.assertEqual(summ_df["needs_attention_count"], 0)
        self.assertEqual(summ_df["ambiguity_banners"], [])
        tx_df = transform_date_series(
            s_unres, "Purchase_Date", output_format="YYYY-MM-DD", ambiguity_choices={"xx/xx/YYYY": "day_first"}
        )
        self.assertEqual(tx_df["series"].iloc[0], "2026-06-05")
        self.assertEqual(tx_df["series"].iloc[1], "2026-02-01")
        self.assertFalse(tx_df["ambiguous_mask"].any())

        # Month_first resolves the other way
        tx_mf = transform_date_series(
            s_unres, "Purchase_Date", output_format="YYYY-MM-DD", ambiguity_choices={"xx/xx/YYYY": "month_first"}
        )
        self.assertEqual(tx_mf["series"].iloc[0], "2026-05-06")
        self.assertEqual(tx_mf["series"].iloc[1], "2026-01-02")

        # Conflict: both p1>12 and p2>12 exist in the same group
        s_conf = pd.Series(["22/03/2026", "03/22/2026", "05/06/2026"], name="Purchase_Date")
        summ_conf = analyze_date_series_summary(s_conf, "Purchase_Date")
        self.assertEqual(summ_conf["needs_attention_count"], 3)
        self.assertEqual(summ_conf["ambiguity_banners"][0]["ambiguity"], "conflict")
        # Resolving conflict to day_first converts 22/03 and 05/06 and flags 03/22 as impossible
        tx_conf = transform_date_series(
            s_conf, "Purchase_Date", output_format="YYYY-MM-DD", ambiguity_choices={"xx/xx/YYYY": "day_first"}
        )
        self.assertEqual(tx_conf["series"].iloc[0], "2026-03-22")
        self.assertIsNone(tx_conf["series"].iloc[1])
        self.assertTrue(bool(tx_conf["invalid_mask"].iloc[1]))
        self.assertEqual(tx_conf["series"].iloc[2], "2026-06-05")

    def test_validation_reasons_bounds_blanks_and_future_dob(self) -> None:
        future_yr = datetime.now().year + 2
        far_yr = datetime.now().year + DATE_LIMITS["max_year_future_offset"] + 3

        s_dob = pd.Series([
            "1990-05-10",
            "2026-15-45",
            "31-02-2026",
            "00/00/0000",
            "not available",
            "N/A",
            "TBD",
            "1899-05-01",
            f"{far_yr}-01-01",
            "15/03/26",
            f"{future_yr}-06-01",
            None,
            "",
            "   ",
        ], name="DOB", dtype=object)

        summ = analyze_date_series_summary(s_dob, "DOB")
        # Missing: 3 (None, "", "   ") -> NEVER in Needs attention!
        self.assertEqual(summ["missing"], 3)
        self.assertEqual(summ["valid"], 1)
        self.assertEqual(summ["needs_attention_count"], 10)
        reasons_by_raw = {g["raw_value"]: g["reason"] for g in summ["attention"]["groups"]}
        self.assertEqual(reasons_by_raw["2026-15-45"], "impossible")
        self.assertEqual(reasons_by_raw["31-02-2026"], "impossible")
        self.assertEqual(reasons_by_raw["00/00/0000"], "impossible")
        self.assertEqual(reasons_by_raw["not available"], "not a date")
        self.assertEqual(reasons_by_raw["N/A"], "not a date")
        self.assertEqual(reasons_by_raw["TBD"], "not a date")
        self.assertEqual(reasons_by_raw["1899-05-01"], "year out of range")
        self.assertEqual(reasons_by_raw[f"{far_yr}-01-01"], "year out of range")
        self.assertEqual(reasons_by_raw["15/03/26"], "2-digit year")
        self.assertEqual(reasons_by_raw[f"{future_yr}-06-01"], "future date")

        # Same future year within max offset on Contract_End must NOT be marked future error
        s_end = pd.Series([f"{future_yr}-06-01"], name="Contract_End")
        summ_end = analyze_date_series_summary(s_end, "Contract_End")
        self.assertEqual(summ_end["valid"], 1)
        self.assertEqual(summ_end["needs_attention_count"], 0)

    def test_idempotency(self) -> None:
        s = pd.Series(
            ["2026-01-10", "22/03/2026", "05/06/2026", "March 5, 2026", "2026-15-45", "not available", None],
            name="Purchase_Date",
            dtype=object,
        )
        tx1 = transform_date_series(s, "Purchase_Date", output_format="DD-MM-YYYY")
        tx2 = transform_date_series(tx1["series"], "Purchase_Date", output_format="DD-MM-YYYY")

        # Second pass changes zero cells and flags zero rows
        self.assertEqual(tx2["series"].tolist(), tx1["series"].tolist())
        self.assertEqual(tx2["counts"]["converted"], 0)
        self.assertEqual(tx2["counts"]["blanked_flagged"], 0)
        self.assertFalse(tx2["invalid_mask"].any())
        self.assertFalse(tx2["ambiguous_mask"].any())

    def test_100k_rows_performance(self) -> None:
        base = pd.Series(
            ["2026-03-01", "15/03/2026", "March 5, 2026", "7 Sept 2026", "11-NOV.-2026", "05/06/2026", "2026-15-45", "N/A", "1899-05-01", None] * 10000,
            name="Purchase_Date",
            dtype=object,
        )
        t0 = time.perf_counter()
        summ = analyze_date_series_summary(base, "Purchase_Date")
        t_an = time.perf_counter() - t0

        t1 = time.perf_counter()
        tx = transform_date_series(base, "Purchase_Date", output_format="DD-MM-YYYY")
        t_tx = time.perf_counter() - t1

        print(f"\n[BENCHMARK 100k] analyze={t_an:.3f}s, transform={t_tx:.3f}s")
        self.assertEqual(summ["total"], 100000)
        self.assertEqual(summ["needs_attention_count"], 30000)
        self.assertEqual(len(summ["attention"]["groups"]), 3)
        self.assertLess(t_an, 5.0)
        self.assertLess(t_tx, 5.0)

    def test_cross_column_dob_and_start_end_rules_work_with_mixed_formats(self) -> None:
        df = pd.DataFrame({
            "DOB": ["15/03/1990", "10-Nov-2000"],
            "Age": [20, 26],
            "Contract_Start": ["March 20, 2026", "2026-01-01"],
            "Contract_End": ["10/03/2026", "2026-06-01"],
        })
        dob_issues = validate_dob_age_consistency(df)
        self.assertEqual(len(dob_issues), 1)
        self.assertEqual(dob_issues[0].row_index, 0)

        se_issues = validate_start_end_date(df)
        self.assertEqual(len(se_issues), 1)
        self.assertEqual(se_issues[0].row_index, 0)


class TestDateEndpoints(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app, raise_server_exceptions=False)

    def _upload_csv(self, csv_text: str, filename: str = "dates.csv") -> str:
        res = self.client.post(
            "/upload",
            files={"file": (filename, io.BytesIO(csv_text.encode("utf-8")), "text/csv")},
        )
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()["dataset_id"]

    def test_date_analysis_endpoint_never_returns_valid_rows_and_paginates(self) -> None:
        rows = ["Record_ID,Purchase_Date,Phone"]
        for i in range(60):
            rows.append(f"REC-{1000+i},2026-03-{(i%28)+1:02d},9876543210")
        # Add repeated non-dates + 25 distinct impossible dates for pagination
        for j in range(5):
            rows.append(f"REC-{2000+j},not available,9876543211")
        for k in range(25):
            rows.append(f"REC-{3000+k},2026-15-{10+k:02d},9876543212")

        dataset_id = self._upload_csv("\n".join(rows) + "\n", "paginated_dates.csv")

        # Page 1 (20 groups)
        r1 = self.client.get(f"/datasets/{dataset_id}/columns/Purchase_Date/date-analysis?page=1&page_size=20")
        self.assertEqual(r1.status_code, 200, r1.text)
        d1 = r1.json()
        self.assertEqual(d1["total"], 90)
        self.assertEqual(d1["valid"], 60)
        self.assertEqual(d1["needs_attention_count"], 30)
        self.assertEqual(d1["attention"]["total_groups"], 26)
        self.assertEqual(len(d1["attention"]["groups"]), 20)
        # "not available" x5 grouped as ONE line at top (sorted count desc)
        self.assertEqual(d1["attention"]["groups"][0]["raw_value"], "not available")
        self.assertEqual(d1["attention"]["groups"][0]["count"], 5)
        self.assertEqual(len(d1["attention"]["groups"][0]["row_numbers"]), 5)

        # Page 2 (remaining 6 groups)
        r2 = self.client.get(f"/datasets/{dataset_id}/columns/Purchase_Date/date-analysis?page=2&page_size=20")
        self.assertEqual(r2.status_code, 200)
        d2 = r2.json()
        self.assertEqual(len(d2["attention"]["groups"]), 6)

        # Confirm NO valid row ever appears in attention groups or /suggestions
        all_att_raws = {g["raw_value"] for g in d1["attention"]["groups"] + d2["attention"]["groups"]}
        self.assertFalse(any(v.startswith("2026-03-") for v in all_att_raws))

        # Search + reason filter
        rf = self.client.get(f"/datasets/{dataset_id}/columns/Purchase_Date/date-analysis?q=not+avail&reason=not+a+date")
        self.assertEqual(rf.status_code, 200)
        self.assertEqual(rf.json()["attention"]["total_groups"], 1)

        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=False):
            sug = self.client.get(f"/datasets/{dataset_id}/suggestions")
        self.assertEqual(sug.status_code, 200)
        p_col = next(c for c in sug.json()["column_results"] if c["name"] == "Purchase_Date")
        self.assertNotIn("date_items", p_col["date_analysis"])

    def test_preview_and_apply_bulk_date_controls_with_nan_nat_numpy(self) -> None:
        raw_csv = (
            "Record_ID,Phone,Purchase_Date,Contract_End\n"
            "REC-1,9876543210,2026-03-01,05/06/2026\n"
            "REC-2,9876543211,22/03/2026,\"March 5, 2026\"\n"
            "REC-3,9876543212,05/06/2026,not available\n"
            "REC-4,9876543213,2026-15-45,\n"
            "REC-5,9876543214,,2026-07-01\n"
        )
        dataset_id = self._upload_csv(raw_csv, "bulk_dates.csv")
        # Also test in-memory Timestamp / pd.NaT / np.nan during /preview
        DATASETS[dataset_id] = pd.DataFrame(
            {
                "Record_ID": pd.Series(["REC-1", "REC-2", "REC-3", "REC-4", "REC-5"], dtype=object),
                "Phone": pd.Series(["9876543210", "9876543211", "9876543212", "9876543213", "9876543214"], dtype=object),
                "Purchase_Date": pd.Series([pd.Timestamp("2026-03-01"), "22/03/2026", "05/06/2026", "2026-15-45", pd.NaT], dtype=object),
                "Contract_End": pd.Series(["05/06/2026", "March 5, 2026", "not available", np.nan, "2026-07-01"], dtype=object),
            }
        )

        steps = [
            {
                "action": "standardize_date_format",
                "params": {
                    "column": "Purchase_Date",
                    "output_format": "DD-MM-YYYY",
                    "overrides": {"2026-15-45": "__blank__"},
                },
                "description": "Format Purchase_Date",
                "severity": "medium",
            },
            {
                "action": "standardize_date_format",
                "params": {
                    "column": "Contract_End",
                    "output_format": "DD-MM-YYYY",
                    "ambiguity_choices": {"xx/xx/YYYY": "month_first"},
                    "overrides": {"not available": "__keep__"},
                },
                "description": "Format Contract_End",
                "severity": "medium",
            },
        ]

        prev = self.client.post(f"/datasets/{dataset_id}/preview", json=steps)
        self.assertEqual(prev.status_code, 200, prev.text)
        json.loads(prev.text, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
        pj = prev.json()

        pd_diff = next(d for d in pj["column_diffs"] if d["column"] == "Purchase_Date")
        self.assertTrue(pd_diff["is_date_column"])
        self.assertEqual(pd_diff["before"], {})
        self.assertLessEqual(len(pd_diff["date_samples"]), 10)
        self.assertEqual(pd_diff["date_summary"]["converted"], 3)
        self.assertEqual(pd_diff["date_summary"]["blanked_flagged"], 1)
        self.assertEqual(pd_diff["date_summary"]["missing"], 1)

        ce_diff = next(d for d in pj["column_diffs"] if d["column"] == "Contract_End")
        self.assertEqual(ce_diff["date_summary"]["converted"], 3)
        self.assertEqual(ce_diff["date_summary"]["kept"], 1)

        # Apply and check CSV
        self.client.post(f"/datasets/{dataset_id}/pipeline", json=steps)
        app_res = self.client.post(f"/datasets/{dataset_id}/apply")
        self.assertEqual(app_res.status_code, 200, app_res.text)

        csv_dl = self.client.get(f"/datasets/{dataset_id}/download-cleaned?format=csv")
        out_df = pd.read_csv(io.BytesIO(csv_dl.content), dtype={"Phone": str, "Record_ID": str}, keep_default_na=False)
        self.assertEqual(out_df.loc[0, "Purchase_Date"], "01-03-2026")
        self.assertEqual(out_df.loc[1, "Purchase_Date"], "22-03-2026")
        self.assertEqual(out_df.loc[2, "Purchase_Date"], "05-06-2026")
        self.assertEqual(out_df.loc[3, "Purchase_Date"], "")
        self.assertTrue(bool(out_df.loc[3, "Purchase_Date_flag_invalid"]))
        self.assertEqual(out_df.loc[0, "Contract_End"], "06-05-2026")
        self.assertEqual(out_df.loc[2, "Contract_End"], "not available")
        self.assertEqual(out_df.loc[0, "Phone"], "9876543210")

    def test_raw_small_and_raw_messy_counts_if_present(self) -> None:
        raw_small = Path("storage_data/2b58178f-53e5-4547-8bd1-afabcaafe3c6_raw_raw_small.xlsx")
        if raw_small.exists():
            df_s = pd.read_excel(raw_small, keep_default_na=False, na_values=[""])
            rs = analyze_date_series_summary(df_s["Purchase_Date"], "Purchase_Date")
            self.assertEqual(rs["attention"]["total_groups"], 3)
            self.assertEqual(
                {g["raw_value"]: g["reason"] for g in rs["attention"]["groups"]},
                {"2026-15-45": "impossible", "not available": "not a date", "1899-05-01": "year out of range"},
            )

        raw_messy = Path("storage_data/81ebb86d-0822-4c81-906d-468efc11ba97_raw_raw_messy.xlsx")
        if raw_messy.exists():
            df_m = pd.read_excel(raw_messy, keep_default_na=False, na_values=[""])
            self.assertEqual(analyze_date_series_summary(df_m["Purchase_Date"], "Purchase_Date")["needs_attention_count"], 14)
            self.assertEqual(analyze_date_series_summary(df_m["DOB"], "DOB")["needs_attention_count"], 8)
            self.assertEqual(analyze_date_series_summary(df_m["Contract_Start"], "Contract_Start")["needs_attention_count"], 0)
            self.assertEqual(analyze_date_series_summary(df_m["Contract_End"], "Contract_End")["needs_attention_count"], 3)


if __name__ == "__main__":
    unittest.main()
