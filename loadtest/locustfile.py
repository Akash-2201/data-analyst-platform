"""
Locust workload for Steps 4 & 5:
  - Uses 10k-row messy CSV (messy_10k.csv)
  - Reads Account A and Account B JWT tokens strictly from environment variables:
      LOADTEST_TOKEN_A, LOADTEST_TOKEN_B
  - Reads pre-seeded dataset IDs from environment variables:
      LOADTEST_DATASET_A, LOADTEST_DATASET_B
  - Records Step 5 cross-account access checks (Account A -> Account B's datasets)
    into LOADTEST_STEP5_OUT JSON on test quit.
"""

from __future__ import annotations

import itertools
import json
import os
import random
import threading
from collections import defaultdict
from pathlib import Path

from locust import HttpUser, between, events, task

TOKEN_A = os.environ.get("LOADTEST_TOKEN_A", "").strip()
TOKEN_B = os.environ.get("LOADTEST_TOKEN_B", "").strip()
DATASET_A = os.environ.get("LOADTEST_DATASET_A", "").strip()
DATASET_B = os.environ.get("LOADTEST_DATASET_B", "").strip()
FILE_10K_PATH = Path(
    os.environ.get(
        "LOADTEST_FILE_10K",
        str(Path(__file__).resolve().parent / "data" / "messy_10k.csv"),
    )
)
STEP5_OUT_PATH = Path(
    os.environ.get(
        "LOADTEST_STEP5_OUT",
        str(Path(__file__).resolve().parent / "runtime" / "step5_isolation.json"),
    )
)

_FILE_10K_BYTES = FILE_10K_PATH.read_bytes() if FILE_10K_PATH.exists() else b""
_USER_SEQ = itertools.count(0)
_LOCK = threading.Lock()
_ACCOUNT_B_DATASET_IDS: list[str] = [DATASET_B] if DATASET_B else []
_STEP5_COUNTS: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))

_SAMPLE_STEPS = [
    {"action": "drop_duplicates", "params": {}, "description": "Remove duplicate rows", "severity": "high"},
    {"action": "trim_whitespace", "params": {"column": "City"}, "description": "Trim City", "severity": "low"},
    {
        "action": "standardize_category",
        "params": {"column": "City", "mapping": {"Bangalore": "Bengaluru", "Bombay": "Mumbai", "DELHI": "Delhi", "Madras": "Chennai", "Poona": "Pune", "Calcutta": "Kolkata"}},
        "description": "Standardize City",
        "severity": "medium",
    },
    {
        "action": "standardize_date_format",
        "params": {"column": "Purchase_Date", "output_format": "YYYY-MM-DD", "target_format": "YYYY-MM-DD"},
        "description": "Standardize Purchase_Date",
        "severity": "medium",
    },
    {"action": "coerce_numeric", "params": {"column": "Amount"}, "description": "Coerce Amount to numeric", "severity": "high"},
    {"action": "flag_invalid_email", "params": {"column": "Email"}, "description": "Flag invalid Email", "severity": "medium"},
    {"action": "flag_invalid_phone", "params": {"column": "Phone"}, "description": "Flag invalid Phone", "severity": "medium"},
]

_ISO_SEQ = itertools.count(0)


def _record_iso(endpoint: str, status_code: int) -> None:
    with _LOCK:
        _STEP5_COUNTS[endpoint][str(status_code)] += 1


@events.quitting.add_listener
def _on_quitting(environment, **kwargs) -> None:
    STEP5_OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        snapshot = {ep: dict(cnts) for ep, cnts in _STEP5_COUNTS.items()}
    STEP5_OUT_PATH.write_text(json.dumps(snapshot, indent=2), encoding="utf-8")


class DatalystLoadUser(HttpUser):
    wait_time = between(0.1, 0.5)

    def on_start(self) -> None:
        if not TOKEN_A or not TOKEN_B:
            raise RuntimeError("LOADTEST_TOKEN_A and LOADTEST_TOKEN_B env vars must be set.")
        idx = next(_USER_SEQ)
        # First user (idx=0) is always Account A so even 1-user runs execute Step 5 checks
        self.account_label = "A" if (idx % 2 == 0) else "B"
        self.token = TOKEN_A if self.account_label == "A" else TOKEN_B
        self.headers = {"Authorization": f"Bearer {self.token}"}
        seed_own = DATASET_A if self.account_label == "A" else DATASET_B
        self.own_ids: list[str] = [seed_own] if seed_own else []

    def _pick_own_id(self) -> str | None:
        if not self.own_ids:
            return None
        return random.choice(self.own_ids)

    def _pick_b_id(self) -> str | None:
        with _LOCK:
            if not _ACCOUNT_B_DATASET_IDS:
                return None
            return random.choice(_ACCOUNT_B_DATASET_IDS)

    # --- Light endpoints ---
    @task(4)
    def light_health(self) -> None:
        self.client.get("/health", name="[light] GET /health", timeout=30)

    @task(4)
    def light_list_datasets(self) -> None:
        self.client.get("/datasets", headers=self.headers, name="[light] GET /datasets", timeout=30)

    @task(3)
    def light_get_pipeline(self) -> None:
        did = self._pick_own_id()
        if not did:
            return
        self.client.get(f"/datasets/{did}/pipeline", headers=self.headers, name="[light] GET /pipeline", timeout=30)

    # --- Heavy / Medium 10k endpoints ---
    @task(1)
    def heavy_upload_10k(self) -> None:
        with self.client.post(
            "/upload",
            headers=self.headers,
            files={"file": ("messy_10k.csv", _FILE_10K_BYTES, "text/csv")},
            name="[heavy] POST /upload (10k)",
            timeout=120,
            catch_response=True,
        ) as resp:
            if resp.status_code == 200:
                did = resp.json().get("dataset_id")
                if did:
                    self.own_ids.append(did)
                    if len(self.own_ids) > 5:
                        self.own_ids = self.own_ids[-5:]
                    if self.account_label == "B":
                        with _LOCK:
                            _ACCOUNT_B_DATASET_IDS.append(did)
                            if len(_ACCOUNT_B_DATASET_IDS) > 10:
                                del _ACCOUNT_B_DATASET_IDS[1]  # keep seed B + recent B
                resp.success()
            else:
                resp.failure(f"HTTP {resp.status_code}: {resp.text[:200]}")

    @task(2)
    def heavy_profile_10k(self) -> None:
        did = self._pick_own_id()
        if not did:
            return
        self.client.get(f"/datasets/{did}/profile", headers=self.headers, name="[heavy] GET /profile (10k)", timeout=120)

    @task(2)
    def heavy_suggestions_10k(self) -> None:
        did = self._pick_own_id()
        if not did:
            return
        self.client.get(f"/datasets/{did}/suggestions", headers=self.headers, name="[heavy] GET /suggestions (10k)", timeout=120)

    @task(1)
    def heavy_preview_10k(self) -> None:
        did = self._pick_own_id()
        if not did:
            return
        self.client.post(
            f"/datasets/{did}/preview",
            headers={**self.headers, "Content-Type": "application/json"},
            json=_SAMPLE_STEPS,
            name="[heavy] POST /preview (10k)",
            timeout=120,
        )

    @task(1)
    def heavy_apply_10k(self) -> None:
        did = self._pick_own_id()
        if not did:
            return
        r_save = self.client.post(
            f"/datasets/{did}/pipeline",
            headers={**self.headers, "Content-Type": "application/json"},
            json=_SAMPLE_STEPS,
            name="[light] POST /pipeline",
            timeout=60,
        )
        if r_save.status_code == 200:
            self.client.post(
                f"/datasets/{did}/apply",
                headers=self.headers,
                name="[heavy] POST /apply (10k)",
                timeout=120,
            )

    @task(2)
    def medium_chart_data_10k(self) -> None:
        did = self._pick_own_id()
        if not did:
            return
        self.client.get(
            f"/datasets/{did}/chart-data?chart_type=bar&x=City&agg=count&use_cleaned=true",
            headers=self.headers,
            name="[medium] GET /chart-data (10k)",
            timeout=60,
        )

    @task(1)
    def medium_export_csv_10k(self) -> None:
        did = self._pick_own_id()
        if not did:
            return
        with self.client.get(
            f"/datasets/{did}/download-cleaned?format=csv",
            headers=self.headers,
            name="[medium] GET /download-cleaned csv (10k)",
            timeout=60,
            catch_response=True,
        ) as resp:
            # A newly uploaded dataset that hasn't run /apply yet returns 404 cleanly
            if resp.status_code in (200, 404):
                resp.success()
            else:
                resp.failure(f"HTTP {resp.status_code}: {resp.text[:200]}")

    # --- Step 5: Account A -> Account B cross-tenant isolation checks during load ---
    @task(2)
    def step5_isolation_checks(self) -> None:
        if self.account_label != "A":
            return
        target_b = self._pick_b_id()
        if not target_b:
            return

        ep_list = [
            ("GET", f"/datasets/{target_b}/pipeline", "[iso] GET /pipeline", None),
            ("POST", f"/datasets/{target_b}/pipeline", "[iso] POST /pipeline", _SAMPLE_STEPS[:1]),
            ("POST", f"/datasets/{target_b}/apply", "[iso] POST /apply", None),
            ("GET", f"/datasets/{target_b}/download-cleaned?format=csv", "[iso] GET /download-cleaned", None),
            ("GET", f"/datasets/{target_b}/chart-data?chart_type=bar&x=City&agg=count", "[iso] GET /chart-data", None),
            ("GET", f"/datasets/{target_b}/profile", "[iso] GET /profile", None),
            ("GET", f"/datasets/{target_b}/suggestions", "[iso] GET /suggestions", None),
            ("GET", f"/datasets/{target_b}/columns/Purchase_Date/date-analysis", "[iso] GET /date-analysis", None),
            ("POST", f"/datasets/{target_b}/preview", "[iso] POST /preview", _SAMPLE_STEPS[:1]),
        ]
        ep_choice = ep_list[next(_ISO_SEQ) % len(ep_list)]
        method, url, label, payload = ep_choice
        req_kw = {"headers": self.headers, "name": label, "timeout": 60, "catch_response": True}
        if payload is not None:
            req_kw["headers"] = {**self.headers, "Content-Type": "application/json"}
            req_kw["json"] = payload

        ctx = self.client.get(url, **req_kw) if method == "GET" else self.client.post(url, **req_kw)
        with ctx as resp:
            _record_iso(label, resp.status_code)
            if resp.status_code == 403:
                resp.success()
            else:
                resp.failure(f"Expected 403 on Account B dataset, got {resp.status_code}")
