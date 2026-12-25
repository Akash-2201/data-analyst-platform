"""
STEP 4 tests:
  - Server-side 50/page pagination for /suggestions, /flagged-values, /validation, and /preview
  - Full total counts preserved in paginated payloads
  - "Apply all" (apply_all_suggested=True) covers unloaded rows beyond page 1
  - User explicit overrides survive & override auto-suggested values on both loaded and unloaded rows
  - Ownership check (403) on new /flagged-values route
"""

from __future__ import annotations

import io
import json
from types import SimpleNamespace

import pandas as pd
from fastapi.testclient import TestClient

import app.main as main_mod
from app.auth import AuthenticatedUser, get_current_user
from app.main import DATASETS, app


def _mock_genai(monkeypatch):
    class _Models:
        def generate_content(self, *args, **kwargs):
            text = json.dumps({"suggestions": [], "general_notes": ["mock"]})
            cand = SimpleNamespace(content=SimpleNamespace(parts=[SimpleNamespace(text=text)]))
            return SimpleNamespace(text=text, candidates=[cand])

    class _Client:
        def __init__(self, *args, **kwargs):
            self.models = _Models()

    monkeypatch.setenv("GEMINI_API_KEY", "mock-key")
    monkeypatch.setattr(main_mod.genai, "Client", _Client)


def _make_130_row_csv() -> bytes:
    lines = ["Record_ID,Customer_Name,Age,Email,Phone"]
    for i in range(130):
        # Every row has lowercase alphabetic name (130 distinct flagged names) and distinct email/phone issues
        tag = f"{chr(97 + (i // 26))}{chr(97 + (i % 26))}"
        lines.append(f"REC-{1000+i},alice {tag} johnson,{20 + (i % 40)},user{i}@gmial.com,9876543{i:03d}")
    return ("\n".join(lines)).encode("utf-8")


def test_server_pagination_50_per_page_and_full_totals(monkeypatch, tmp_path):
    import app.storage as storage_mod

    orig_storage = storage_mod._storage_instance
    storage_mod._storage_instance = storage_mod.LocalStorage(str(tmp_path))
    DATASETS.clear()
    _mock_genai(monkeypatch)
    client = TestClient(app)

    try:
        r_up = client.post("/upload", files={"file": ("p130.csv", io.BytesIO(_make_130_row_csv()), "text/csv")})
        assert r_up.status_code == 200
        ds_id = r_up.json()["dataset_id"]

        # 1. /suggestions defaults to 50 items per page, while flagged_total == 130
        s1 = client.get(f"/datasets/{ds_id}/suggestions").json()
        name_col = next(c for c in s1["column_results"] if c["name"] == "Customer_Name")
        name_issue = next(i for i in name_col["issues"] if i.get("flagged_values"))
        assert len(name_issue["flagged_values"]) == 50
        assert name_issue["flagged_total"] == 130
        assert name_issue["flagged_total_pages"] == 3
        assert name_issue["has_more_flagged"] is True
        assert "130" in name_issue["description"]

        # Page 3 returns remaining 30 items
        s3 = client.get(f"/datasets/{ds_id}/suggestions", params={"page": 3, "page_size": 50}).json()
        name_col3 = next(c for c in s3["column_results"] if c["name"] == "Customer_Name")
        name_issue3 = next(i for i in name_col3["issues"] if "flagged_values" in i)
        assert len(name_issue3["flagged_values"]) == 30
        assert name_issue3["flagged_total"] == 130
        assert name_issue3["has_more_flagged"] is False

        # 2. /flagged-values paginates 50/page with full total
        fv1 = client.get(f"/datasets/{ds_id}/flagged-values", params={"column": "Customer_Name", "page": 1, "page_size": 50}).json()
        fv2 = client.get(f"/datasets/{ds_id}/flagged-values", params={"column": "Customer_Name", "page": 2, "page_size": 50}).json()
        fv3 = client.get(f"/datasets/{ds_id}/flagged-values", params={"column": "Customer_Name", "page": 3, "page_size": 50}).json()
        assert fv1["total"] == 130
        assert len(fv1["items"]) == 50
        assert len(fv2["items"]) == 50
        assert len(fv3["items"]) == 30
        joined_indices = [x["row_index"] for x in (fv1["items"] + fv2["items"] + fv3["items"])]
        assert joined_indices == list(range(130))

        # 3. /preview paginates column_diffs at 50 per page with full totals
        steps = [
            {"action": "flag_invalid_name", "params": {"column": "Customer_Name"}, "description": "Clean names", "severity": "medium"},
        ]
        p1 = client.post(f"/datasets/{ds_id}/preview", json=steps).json()
        p2 = client.post(f"/datasets/{ds_id}/preview", json=steps, params={"page": 2, "page_size": 50}).json()
        p3 = client.post(f"/datasets/{ds_id}/preview", json=steps, params={"page": 3, "page_size": 50}).json()

        d1 = next(d for d in p1["column_diffs"] if d["column"] == "Customer_Name")
        d2 = next(d for d in p2["column_diffs"] if d["column"] == "Customer_Name")
        d3 = next(d for d in p3["column_diffs"] if d["column"] == "Customer_Name")
        assert d1["before_distinct"] == 130
        assert d1["after_distinct"] == 130
        assert d1["total_changes"] == 260
        assert d1["total_pages"] == 6
        assert len(set(d1["before"]) | set(d1["after"])) == 50
        assert len(set(d2["before"]) | set(d2["after"])) == 50
        assert len(set(d3["before"]) | set(d3["after"])) == 50
    finally:
        DATASETS.clear()
        storage_mod._storage_instance = orig_storage


def test_apply_all_covers_unloaded_rows_and_preserves_user_edits(monkeypatch, tmp_path):
    import app.storage as storage_mod

    orig_storage = storage_mod._storage_instance
    storage_mod._storage_instance = storage_mod.LocalStorage(str(tmp_path))
    DATASETS.clear()
    _mock_genai(monkeypatch)
    client = TestClient(app)

    try:
        # 130 rows with emails containing domain typo @gmial.com -> suggested @gmail.com
        r_up = client.post("/upload", files={"file": ("apply_all_130.csv", io.BytesIO(_make_130_row_csv()), "text/csv")})
        assert r_up.status_code == 200
        ds_id = r_up.json()["dataset_id"]

        # Simulate user editing row 0 (page 1) and row 115 (page 3), then clicking "Apply All"
        # without loading/sending overrides for rows 1..114 and 116..129.
        steps = [
            {
                "action": "manual_value_override",
                "params": {
                    "column": "Email",
                    "overrides": {
                        "0": "custom0@example.org",
                        "115": "custom115@example.org",
                    },
                    "apply_all_suggested": True,
                },
                "description": "Manual value override on 'Email' (130 value(s))",
                "severity": "medium",
            }
        ]
        assert client.post(f"/datasets/{ds_id}/pipeline", json=steps).status_code == 200
        r_app = client.post(f"/datasets/{ds_id}/apply")
        assert r_app.status_code == 200

        dl = client.get(f"/datasets/{ds_id}/download-cleaned", params={"format": "csv"})
        assert dl.status_code == 200
        cleaned = pd.read_csv(io.BytesIO(dl.content), dtype=str)

        # User edits survived & took precedence
        assert cleaned.loc[0, "Email"] == "custom0@example.org"
        assert cleaned.loc[115, "Email"] == "custom115@example.org"
        # Unloaded rows on page 2 (row 65) and page 3 (row 129) received suggested fixes!
        assert cleaned.loc[65, "Email"] == "user65@gmail.com"
        assert cleaned.loc[129, "Email"] == "user129@gmail.com"
        assert not any("@gmial.com" in v for v in cleaned["Email"].tolist())
    finally:
        DATASETS.clear()
        storage_mod._storage_instance = orig_storage


def test_flagged_values_route_enforces_ownership(monkeypatch, tmp_path):
    import app.storage as storage_mod

    orig_storage = storage_mod._storage_instance
    orig_auth = app.dependency_overrides.get(get_current_user)
    storage_mod._storage_instance = storage_mod.LocalStorage(str(tmp_path))
    DATASETS.clear()
    _mock_genai(monkeypatch)
    client = TestClient(app)

    try:
        app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser("user-a", "a@example.com")
        r_up = client.post("/upload", files={"file": ("own.csv", io.BytesIO(_make_130_row_csv()), "text/csv")})
        assert r_up.status_code == 200
        ds_id = r_up.json()["dataset_id"]

        app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser("user-b", "b@example.com")
        r_forbidden = client.get(f"/datasets/{ds_id}/flagged-values", params={"column": "Customer_Name"})
        assert r_forbidden.status_code == 403
    finally:
        if orig_auth is not None:
            app.dependency_overrides[get_current_user] = orig_auth
        DATASETS.clear()
        storage_mod._storage_instance = orig_storage
