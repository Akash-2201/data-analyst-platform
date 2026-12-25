"""
Tests for STEP 3: Memory-capped DATASETS cache and identical reload from storage on cache miss.
"""

from __future__ import annotations

import io
import json
from types import SimpleNamespace

import pandas as pd
import pytest
from fastapi.testclient import TestClient

import app.main as main_mod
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


def test_datasets_cache_evicts_by_memory_and_reloads_identically(monkeypatch, tmp_path):
    import app.storage as storage_mod

    orig_storage = storage_mod._storage_instance
    orig_max = DATASETS.max_bytes
    storage_mod._storage_instance = storage_mod.LocalStorage(str(tmp_path))
    DATASETS.clear()

    _mock_genai(monkeypatch)
    client = TestClient(app)

    try:
        # Build a realistic ~200 KB CSV in memory
        rows = ["Record_ID,Customer_Name,Age,Email,Phone,Amount,Purchase_Date"]
        for i in range(400):
            rows.append(f'REC-{1000+i},alice johnson,{20 + (i % 50)},alice{i}@gmial.com,9876543210,"₹1,200",2024-03-15')
        csv_bytes_1 = ("\n".join(rows)).encode("utf-8")

        rows2 = ["Record_ID,Customer_Name,Age,Email,Phone,Amount,Purchase_Date"]
        for i in range(400):
            rows2.append(f'REC-{2000+i},bob smith,{25 + (i % 40)},bob{i}@yahooo.com,9123456789,"₹2,500",2024-04-20')
        csv_bytes_2 = ("\n".join(rows2)).encode("utf-8")

        # Start with generous cap to measure ds1 footprint, then cap at 1.3x ds1 so ds2 evicts ds1
        DATASETS.set_max_bytes(10 * 1024 * 1024)

        r1 = client.post("/upload", files={"file": ("ds1.csv", io.BytesIO(csv_bytes_1), "text/csv")})
        assert r1.status_code == 200
        ds1_id = r1.json()["dataset_id"]
        assert ds1_id in DATASETS
        ds1_bytes = DATASETS.current_bytes
        assert ds1_bytes > 0
        DATASETS.set_max_bytes(int(ds1_bytes * 1.3))
        assert DATASETS.current_bytes <= DATASETS.max_bytes

        # Capture warm-cache profile, suggestions, validation, and preview for ds1
        prof_warm = client.get(f"/datasets/{ds1_id}/profile").json()
        sug_warm = client.get(f"/datasets/{ds1_id}/suggestions").json()
        val_warm = client.get(f"/datasets/{ds1_id}/validation").json()

        steps = [
            {"action": "flag_invalid_name", "params": {"column": "Customer_Name"}, "description": "Name", "severity": "medium"},
            {"action": "flag_invalid_email", "params": {"column": "Email"}, "description": "Email", "severity": "medium"},
        ]
        prev_warm = client.post(f"/datasets/{ds1_id}/preview", json=steps).json()

        # Upload ds2 -> forces ds1 eviction due to memory cap
        r2 = client.post("/upload", files={"file": ("ds2.csv", io.BytesIO(csv_bytes_2), "text/csv")})
        assert r2.status_code == 200
        ds2_id = r2.json()["dataset_id"]
        assert ds2_id in DATASETS
        assert ds1_id not in DATASETS
        assert DATASETS.current_bytes <= DATASETS.max_bytes

        # Reload ds1 on cache miss -> must produce identical profile, suggestions, validation, preview
        prof_miss = client.get(f"/datasets/{ds1_id}/profile").json()
        assert ds1_id in DATASETS
        assert prof_miss == prof_warm

        # Evict explicitly and test suggestions, validation, preview reload on miss
        DATASETS.clear()
        assert ds1_id not in DATASETS
        sug_miss = client.get(f"/datasets/{ds1_id}/suggestions").json()
        assert ds1_id in DATASETS

        DATASETS.clear()
        val_miss = client.get(f"/datasets/{ds1_id}/validation").json()
        assert val_miss == val_warm

        DATASETS.clear()
        prev_miss = client.post(f"/datasets/{ds1_id}/preview", json=steps).json()
        assert prev_miss == prev_warm

        # Strip random UUIDs from suggestions before comparing
        def _strip_ids(obj):
            if isinstance(obj, dict):
                return {k: ("<ID>" if k == "id" else _strip_ids(v)) for k, v in obj.items()}
            if isinstance(obj, list):
                return [_strip_ids(x) for x in obj]
            return obj

        assert _strip_ids(sug_miss) == _strip_ids(sug_warm)

        # Also verify oversized DataFrame (> max_bytes) does not breach cap
        DATASETS.set_max_bytes(1024)
        big_df = pd.DataFrame({"a": list(range(1000))})
        DATASETS["oversized"] = big_df
        assert "oversized" not in DATASETS
        assert DATASETS.current_bytes <= 1024
    finally:
        DATASETS.clear()
        DATASETS.set_max_bytes(orig_max)
        storage_mod._storage_instance = orig_storage
