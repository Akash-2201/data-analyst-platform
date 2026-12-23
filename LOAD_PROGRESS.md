# Load Test & Concurrency Measurement Progress

- **INNER Project Path**: `C:\Users\j9698\OneDrive\Desktop\data-analyst-platform\data-analyst-platform`
- **Scope**: MEASURE ONLY — no edits to application code (`backend/`, `frontend/`). Test artifacts only in `/loadtest` plus `LOAD_PROGRESS.md` (and `loadtest/LOAD_REPORT.md`).

## Steps
- [x] STEP 1: Audit endpoints (`async def` blocking work, upload size limits, per-request file re-reads)
- [x] STEP 2: Generate messy CSVs (1k, 10k, 50k, 100k, 500k, 1M rows x 23 cols) and XLSX (up to 100k rows)
- [x] STEP 3: Single-request size benchmark (upload, profile, suggestions, preview, apply, export + peak memory, stop >120s or crash)
- [x] STEP 4: Locust concurrency test (10k CSV; 1, 5, 10, 25, 50 simultaneous users; 2 test accounts from env tokens; light vs heavy contention)
- [x] STEP 5: Cross-account 403 isolation check under load (Account A vs Account B datasets)
- [x] STEP 6: Browser load timings for Review and Visualize tabs at 10k and 100k rows
- [x] OUTPUT: Final `LOAD_REPORT.md` + `git diff --stat`

---

## STEP 1: Endpoint Blocking, Upload Size Limits & File Re-read Audit

### 1a. `async def` Endpoints / Dependencies Running Blocking Work on the Event Loop
1. **`POST /upload` (`async def upload_dataset`, `backend/app/main.py:183-215`)**:
   - Reads the full upload into RAM via `raw = await file.read()` (`L188`), then executes **synchronously on the asyncio event loop**:
     - `_parse_dataframe(filename, raw)` (`L193`): blocking `pd.read_csv(io.BytesIO(raw), ...)` or `pd.read_excel(io.BytesIO(raw), ...)` (`openpyxl`).
     - `profile_dataframe(df)` (`L200`): blocking pandas/numpy stats + `validation_rules.detect_semantic_type` across all columns.
     - `storage.save(f"{dataset_id}_raw_{filename}", raw)` (`L203`): synchronous `open(file_path, "wb").write(content)`.
     - `db.add(dataset); db.commit()` (`L212-213`): synchronous SQLite SQLAlchemy commit.
   - Any upload blocks the single uvicorn event loop for all concurrent connections (including `/health`).
2. **`Depends(get_current_user)` (`async def get_current_user`, `backend/app/auth.py:54-86`)**:
   - Used by **13 of 15** HTTP routes (all except `GET /health` and `POST /chat`).
   - Declared `async def`, yet calls synchronous `sb.auth.get_user(token)` (`L74`), performing a blocking outbound HTTPS request to Supabase (`SUPABASE_URL/auth/v1/user`) **directly on the event loop** on every single authenticated request (no JWT cache / local `PyJWT` decode).
3. **Sync `def` Routes (`main.py`)**:
   - The remaining 14 routes (`health`, `list_datasets`, `get_profile`, `get_suggestions`, `get_date_column_analysis`, `get_validation`, `get_cross_column_validation`, `save_pipeline`, `get_pipeline`, `apply_cleaning_pipeline`, `preview_cleaning_pipeline`, `download_cleaned_dataset`, `get_chart_data`, `chat_endpoint`) are plain `def` and run in AnyIO's worker threadpool (40 threads), though the 12 authenticated ones still block the event loop first inside `async def get_current_user`, and pandas/openpyxl/Python loops remain GIL- and SQLite-bound.

### 1b. Upload Size Limits
- **Application limits**: **None.** Neither backend (`backend/app/main.py:183-215`, `_parse_dataframe`) nor frontend (`frontend/src/App.jsx`, `frontend/src/api.js`) checks `Content-Length`, byte size, or row count (only rejects empty bytes or empty DataFrames with HTTP 400).
- **Framework defaults**:
  - `uvicorn==0.30.6`: `h11_max_incomplete_event_size=None` (headers only), `limit_concurrency=None`, no request-body size limit.
  - `starlette==0.38.6` (`MultiPartParser`): `max_files=1000`, `max_fields=1000`, `max_file_size = 1024 * 1024` (1 MiB) — used only as `SpooledTemporaryFile(max_size=...)` memory-to-disk spooling threshold, **not** an upload rejection cap.

### 1c. File Re-reads & Re-parses per Request (`DATASETS` cache vs `storage.load`)
| Endpoint | Cache hit (`DATASETS[id]`) | Cache miss / Always | Notes |
|---|---|---|---|
| `POST /upload` | N/A | Reads multipart stream once, parses once (`_parse_dataframe`), caches in `DATASETS[id]`, writes raw to disk | Holds `raw` bytes + `df` + `report` in RAM together |
| `GET /datasets/{id}/profile` | 0 disk reads (recomputes `profile_dataframe(df)`) | 1 disk read (`storage.load`) + 1 parse (`_parse_dataframe`) -> caches | Ignores `dataset.profile_json` in SQLite; **skips DB & `_verify_ownership` on cache hit** |
| `GET /datasets/{id}/suggestions` | 0 disk reads (recomputes `profile_dataframe(df)`) | **2 disk reads + 2 full parses!** (`L242` calls `get_profile`, then `L245-247` re-loads & re-parses `raw_storage_path` again) | **Skips `_verify_ownership` on cache hit** |
| `GET /datasets/{id}/columns/{col}/date-analysis` | 0 disk reads | 1 disk read + 1 parse -> caches | **Skips `_verify_ownership` on cache hit** |
| `GET /datasets/{id}/validation` | 0 disk reads | 1 disk read + 1 parse -> caches | **Skips `_verify_ownership` on cache hit** |
| `GET /datasets/{id}/cross-column-validation` | 0 disk reads | 1 disk read + 1 parse -> caches | **Skips `_verify_ownership` on cache hit** |
| `POST /datasets/{id}/preview` | 0 disk reads | **1 disk read + 1 parse on EVERY miss** (never writes `DATASETS[id]`) | **Skips `_verify_ownership` on cache hit**; after `/apply`, `DATASETS[id]` holds `cleaned_df` instead of raw `df` |
| `POST /datasets/{id}/apply` | **1 disk read + 1 parse ALWAYS** | **1 disk read + 1 parse ALWAYS** | Ignores `DATASETS[id]`, re-reads `raw_storage_path`, writes `_cleaned.csv` + `_cleaning_log.csv`, overwrites `DATASETS[id] = cleaned_df` |
| `GET /datasets/{id}/download-cleaned` | **1 disk read ALWAYS** (`+ 1 CSV parse + openpyxl write` for `format=xlsx`) | **1 disk read ALWAYS** | Never uses `DATASETS`; `format=xlsx` re-parses `_cleaned.csv` with `pd.read_csv(dtype=str)` and builds workbook via `openpyxl` |
| `GET /datasets/{id}/chart-data` | Cleaned: **1 disk read + 1 `pd.read_csv` ALWAYS**; Raw: 0 disk reads | Cleaned: **1 disk read + 1 `pd.read_csv` ALWAYS**; Raw: 1 disk read + 1 parse -> caches | Every chart tile on Visualize re-reads & re-parses `_cleaned.csv` from disk (plus `csvFallback.js` downloads full CSV on client) |
| `POST /chat` | 0 disk reads (or 0 if no column matched) | 1 disk read + 1 parse when column mentioned -> caches | Uses `profile_json` otherwise |
| `GET /health`, `GET /datasets`, `POST/GET /pipeline` | 0 file reads | 0 file reads | DB only (`/health` does no DB/file work) |

---

## STEP 2: Messy Dataset Generation (23 Columns)

Generated via `loadtest/generate_data.py` in `loadtest/data/` (gitignored):

| Format | Label | Rows | Columns | Size (MB) | Gen Time (s) |
|---|---|---|---|---:|---:|
| CSV | 1k | 1,000 | 23 | 0.18 | 0.03 |
| CSV | 10k | 10,000 | 23 | 1.81 | 0.11 |
| CSV | 50k | 50,000 | 23 | 9.11 | 0.48 |
| CSV | 100k | 100,000 | 23 | 18.23 | 0.82 |
| CSV | 500k | 500,000 | 23 | 91.55 | 3.64 |
| CSV | 1M | 1,000,000 | 23 | 183.18 | 7.33 |
| XLSX | 1k | 1,000 | 23 | 0.11 | 0.28 |
| XLSX | 10k | 10,000 | 23 | 1.09 | 2.89 |
| XLSX | 50k | 50,000 | 23 | 5.44 | 13.21 |
| XLSX | 100k | 100,000 | 23 | 10.87 | 27.18 |

---

## STEP 3: Single-Request Size Benchmark (`loadtest/step3_size_benchmark.py`)

Environment: isolated `server_harness.py` (copied `test_local.db`, separate `storage_data`, mocked `google.genai.Client` -> 0 Gemini quota used, real Supabase auth via Account A JWT). Timeout threshold: 120 s (HTTP timeout 125 s).

### CSV Series (port 8011, `server_pid=30916`)
| Size | File MB | Upload (s) | Profile (s) | Suggestions (s / KB) | Preview (s / KB) | Apply (s) | Export CSV (s) | Export XLSX (s) | Peak RSS (MB) | Status |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 1k | 0.18 | 1.627 | 0.177 | 0.580 (279.3 KB) | 1.373 (120.5 KB) | 2.645 | 0.175 | 1.643 | 205.00 | PASS |
| 10k | 1.81 | 0.776 | 0.397 | 2.076 (2,360.7 KB) | 9.630 (1,059.9 KB) | 23.448 | 0.326 | 10.912 | 695.42 | PASS |
| 50k | 9.11 | 4.310 | 1.273 | 10.268 (11,550.3 KB) | 50.648 (5,309.0 KB) | **>125.962** | — | — | **1,980.16** | **STOPPED (`apply` >120s)** |

### XLSX Series (port 8012, `server_pid=22696`)
| Size | File MB | Upload (s) | Profile (s) | Suggestions (s / KB) | Preview (s / KB) | Apply (s) | Export CSV (s) | Export XLSX (s) | Peak RSS (MB) | Status |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 1k | 0.11 | 2.166 | 0.371 | 0.889 (275.7 KB) | 1.613 (120.5 KB) | 3.439 | 0.598 | 1.355 | 206.09 | PASS |
| 10k | 1.09 | 3.838 | 0.452 | 2.273 (2,308.7 KB) | 9.583 (1,058.9 KB) | 26.421 | 1.387 | 10.878 | 695.82 | PASS |
| 50k | 5.44 | 17.036 | 2.014 | 9.796 (11,546.5 KB) | 48.449 (5,307.2 KB) | **>125.849** | — | — | **2,031.03** | **STOPPED (`apply` >120s)** |

---

## STEP 4: Locust Concurrency Test (`10k` CSV, 2 Accounts via `LOADTEST_TOKEN_A` / `LOADTEST_TOKEN_B`)

### 4a. Concurrency Tiers (`loadtest/step4_5_runner.py` + `loadtest/locustfile.py`)
| Users | Total Reqs | Workload Err % | Agg Median (ms) | Agg p95 (ms) | RPS | `/health` Med / p95 (ms) | `/datasets` Med / p95 (ms) | Peak RSS (MB) |
|---:|---:|---:|---:|---:|---:|---|---|---:|
| 1 | 24 | 0.0% | 570 | 3,600 | 0.77 | 2.2 / 7.0 | 600 / 610 | 339.30 |
| 5 | 17 | 0.0% | 1,700 | 38,592 | 0.42 | 780 / 1,695 | 1,475 / 1,475 | 595.45 |
| 10 | 29 | 0.0% | 6,400 | 35,000 | 0.40 | 2,100 / 15,000 | 4,200 / 16,961 | 791.46 |
| 25 | 32 | **64.52%** | 30,000 | 55,000 | 0.47 | 26,000 / 30,977 (28.6% timeout) | 30,006 / 30,006 (100% timeout) | 867.65 |
| 50 | 47 | **100.0%** | 30,005 | 60,000 | 0.74 | 30,006 / 30,006 (100% timeout) | 30,013 / 30,013 (100% timeout) | 1,164.97 |

### 4b. Light Request While Heavy Request Runs (10k CSV)
- **Idle**: `GET /health` median **3.19 ms** (max 24.21 ms); `GET /datasets` median **208.74 ms** (max 257.24 ms).
- **During heavy `POST /upload` (10k)**: `GET /health` median 3.35 ms, max spiked to **207.24 ms** (event loop blocked); `GET /datasets` max **594.73 ms**.
- **During heavy `POST /apply` (10k)**: `GET /health` median jumped **43x** to **137.69 ms** (max 218.78 ms); `GET /datasets` median **359.12 ms** (max 561.85 ms).
- **Verdict**: Light requests do **not** stay fast during heavy requests or multi-user load (`25+` users cause 30s timeouts even on `/health` and `/datasets`).

---

## STEP 5: Cross-Account 403 Isolation Under Load (`loadtest/step5_isolation_under_load.py`)

Account A accessing Account B's 10k datasets while 5-user Locust load is active:
- **`GET /datasets`**: Account A never sees Account B's datasets (`account_a_lists_b = false`).
- **Cold `DATASETS` cache (Account B's dataset not in `DATASETS`)**: **9/9 endpoints returned `403`** (`GET/POST /pipeline`, `POST /apply`, `GET /download-cleaned`, `GET /chart-data`, `GET /profile`, `GET /suggestions`, `GET /date-analysis`, `POST /preview`).
- **Warm `DATASETS` cache (normal live state after Account B uploads/loads)**:
  - **5 endpoints enforced `403`**: `GET /pipeline` (403), `POST /pipeline` (403), `POST /apply` (403), `GET /download-cleaned` (403), `GET /chart-data` (403).
  - **4 endpoints BYPASSED `_verify_ownership` (security isolation gap)**:
    - `GET /profile` → **200 OK (LEAKED)** (15,418 ms)
    - `GET /date-analysis` → **200 OK (LEAKED)** (9,004 ms)
    - `POST /preview` → **200 OK (LEAKED)** (10,813 ms; also 3/3 `200` in Locust `u=10`)
    - `GET /suggestions` → bypassed 403 & executed (`ReadTimeout 120s` under 5u load; `200 OK (LEAKED)` in Locust `u=5`)

---

## STEP 6: Browser Load Timings (`loadtest/step6_runner.py` + `loadtest/step6_browser_timing.mjs`)

Headless Chrome (`1440x900`) against Vite preview (`:5173`) and isolated backend (`:8000`, copied DB, separate storage, mocked Gemini, real Supabase Account A sign-in):

| Size | Upload + Ledger (ms) | Suggestions + Review Render (ms) | `/suggestions` Payload | Total Review Tab (ms) | Expand 1st `Fix individual` (ms / rows) | Max `Fix individual` Count | Viz Tab Mount (ms) | Generate Dashboard 7 Tiles (ms) | Total Visualize Tab (ms) | Console Errors |
|---|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|
| 10k CSV | 3,074.92 | 3,117.47 | 2.42 MB | **6,192.39** | 260.70 ms / 189 rows | 3,648 | 190.49 | 5,824.01 | **6,014.50** | 4 (`404`+3×`400`) |
| 100k CSV | 6,429.28 | 18,863.15 | **23.58 MB** | **25,292.43** | 1,808.40 ms / 1,899 rows | **36,372** | 212.55 | 5,784.65 | **5,997.20** | 4 (`404`+3×`400`) |
