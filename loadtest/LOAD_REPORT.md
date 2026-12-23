# Datalyst Load & Concurrency Measurement Report

- **INNER Project Path**: `C:\Users\j9698\OneDrive\Desktop\data-analyst-platform\data-analyst-platform`
- **Test Mode**: Measure-only (zero modifications to application code; all test harnesses and data in `loadtest/` plus `LOAD_PROGRESS.md`)
- **Test Isolation**:
  - Database: fresh per-run copies of `backend/local.db` in `loadtest/runtime/*.db` via `DATABASE_URL`
  - Storage: isolated `loadtest/runtime/*storage*` directories via working directory + `app.storage._storage_instance`
  - Gemini: `google.genai.Client` mocked in-process inside `loadtest/server_harness.py` (**0 Gemini quota used**)
  - Auth: real Supabase JWT tokens for 2 dedicated test accounts (`LOADTEST_TOKEN_A`, `LOADTEST_TOKEN_B` via `loadtest/auth_tokens.py`)

---

## 1. Machine Specifications

| Component | Measured Value |
|---|---|
| OS | `Windows-11-10.0.26300-SP0` (AMD64) |
| CPU | `AMD Ryzen 5 7235HS` (8 logical CPUs, ~3,194 MHz) |
| RAM | `11.69 GB` total (~`2.78–3.07 GB` available during benchmarks) |
| Disk (`C:`) | `474.7 GB` total (`186.8 GB` free) |
| Python | `3.13.3` (`FastAPI 0.115.0`, `uvicorn 0.30.6`, `pandas 2.2.3`, `openpyxl 3.1.5`, `starlette 0.38.6`) |
| Node / Browser | `Node.js v24.15.0`, `Puppeteer 25.12.0`, `Google Chrome` (headless, `1440x900`) |

---

## 2. Endpoint Blocking, Upload Size Limits & File Re-Reads (Step 1)

### 2a. `async def` Handlers & Dependencies Blocking the Event Loop
1. **`POST /upload` (`async def upload_dataset`, `backend/app/main.py:183-215`)**:
   - Reads the entire uploaded body into RAM (`raw = await file.read()`), then runs synchronously on the single asyncio event loop:
     - `_parse_dataframe(filename, raw)` (`pd.read_csv` / `pd.read_excel` via `openpyxl`)
     - `profile_dataframe(df)` (full column scan, `nunique()`, `pd.to_numeric()`, quantiles, `detect_semantic_type`)
     - `storage.save(...)` (blocking `open(..., "wb").write`)
     - `db.add(dataset); db.commit()` (blocking SQLite write lock)
2. **`Depends(get_current_user)` (`async def get_current_user`, `backend/app/auth.py:54-86`)**:
   - Applied to **13 of 15** HTTP routes (all except `GET /health` and `POST /chat`).
   - Declared `async def`, yet executes synchronous `sb.auth.get_user(token)` (`L74`) — a blocking outbound HTTPS round-trip to Supabase on every single authenticated request with no token cache.
3. **Sync `def` Routes (`main.py`)**:
   - The remaining 14 routes run in AnyIO's 40-thread worker pool, though the 12 authenticated ones still stall the event loop inside `async def get_current_user` first, and Python loops remain GIL- and SQLite-bound.

### 2b. Upload Size Limits
- **Application limits**: **None.** Neither backend (`main.py`) nor frontend (`App.jsx`, `api.js`) validates `Content-Length`, file byte size, or row count (only empty body/DataFrame returns `400`).
- **Framework defaults**:
  - `uvicorn 0.30.6`: `limit_concurrency=None`, `h11_max_incomplete_event_size=None` (headers only; no body cap).
  - `starlette 0.38.6` (`MultiPartParser`): `max_files=1000`, `max_fields=1000`, `max_file_size = 1024 * 1024` (1 MiB) — used only as `SpooledTemporaryFile(max_size=...)` memory-to-disk spool threshold, **not** an upload rejection limit.

### 2c. Per-Request File Re-Reads & Re-Parses
| Endpoint | Cache Hit (`DATASETS[id]`) | Cache Miss / Always | Security / Caching Observations |
|---|---|---|---|
| `POST /upload` | N/A | Reads upload once, parses once, caches `DATASETS[id]`, writes raw to disk | Holds `raw` bytes + `df` + `report` in RAM |
| `GET /datasets/{id}/profile` | 0 disk reads (re-profiles `df`) | 1 disk read + 1 parse -> caches | Ignores `dataset.profile_json`; skips `_verify_ownership` on hit |
| `GET /datasets/{id}/suggestions` | 0 disk reads (re-profiles `df`) | **2 disk reads + 2 full parses** (`L242` calls `get_profile`, `L245-247` loads/parses again) | Skips `_verify_ownership` on hit |
| `GET /datasets/{id}/columns/{col}/date-analysis` | 0 disk reads | 1 disk read + 1 parse -> caches | Skips `_verify_ownership` on hit |
| `GET /datasets/{id}/validation` & `cross-column-validation` | 0 disk reads | 1 disk read + 1 parse -> caches | Skips `_verify_ownership` on hit |
| `POST /datasets/{id}/preview` | 0 disk reads | **1 disk read + 1 parse every miss** (never populates `DATASETS[id]`) | Skips `_verify_ownership` on hit; after `/apply`, `DATASETS[id]` holds `cleaned_df` |
| `POST /datasets/{id}/apply` | **1 disk read + 1 parse ALWAYS** | **1 disk read + 1 parse ALWAYS** | Ignores `DATASETS[id]`, writes `_cleaned.csv` + `_cleaning_log.csv`, overwrites `DATASETS[id]` |
| `GET /datasets/{id}/download-cleaned` | **1 disk read ALWAYS** | **1 disk read ALWAYS** | `format=xlsx` re-parses `_cleaned.csv` with `pd.read_csv(dtype=str)` and builds workbook via `openpyxl` |
| `GET /datasets/{id}/chart-data` | Cleaned: **1 disk read + 1 `pd.read_csv` ALWAYS** | Cleaned: **1 disk read + 1 `pd.read_csv` ALWAYS** | Every tile on Visualize re-reads & re-parses `_cleaned.csv` |
| `POST /chat` | 0 disk reads | 1 disk read + 1 parse if column mentioned | Uses `profile_json` otherwise |
| `GET /health`, `GET /datasets`, `POST/GET /pipeline` | 0 file reads | 0 file reads | DB only (`/health` has no DB/file work) |

---

## 3. Generated Messy Datasets (Step 2)

Generated via `loadtest/generate_data.py` with 23 typed messy columns (`Record_ID`, `Customer_Name`, `Age`, `DOB`, `Email`, `Phone`, `Gender`, `City`, `State`, `Country`, `Zip_Code`, `Category`, `Department`, `Status`, `Purchase_Date`, `Contract_End`, `Amount`, `Salary`, `Quantity`, `Discount_Pct`, `Rating`, `Latitude`, `Longitude`):

| Format | Label | Rows | Columns | Size (MB) | Gen Time (s) |
|---|---|---:|---:|---:|---:|
| CSV | `1k` | 1,000 | 23 | 0.18 | 0.03 |
| CSV | `10k` | 10,000 | 23 | 1.81 | 0.11 |
| CSV | `50k` | 50,000 | 23 | 9.11 | 0.48 |
| CSV | `100k` | 100,000 | 23 | 18.23 | 0.82 |
| CSV | `500k` | 500,000 | 23 | 91.55 | 3.64 |
| CSV | `1M` | 1,000,000 | 23 | 183.18 | 7.33 |
| XLSX | `1k` | 1,000 | 23 | 0.11 | 0.28 |
| XLSX | `10k` | 10,000 | 23 | 1.09 | 2.89 |
| XLSX | `50k` | 50,000 | 23 | 5.44 | 13.21 |
| XLSX | `100k` | 100,000 | 23 | 10.87 | 27.18 |

---

## 4. Single-Request Size Scaling Benchmark (Step 3)

Run via `loadtest/step3_size_benchmark.py` (timeout threshold: **120 s**, HTTP read timeout: `125 s`; stopped series at first crash or step `> 120 s`):

### CSV Series (`server_pid=30916`, port `8011`)
| Size | File MB | Upload (s) | Profile (s) | Suggestions (s / Payload) | Preview (s / Payload) | Apply (s) | Export CSV (s) | Export XLSX (s) | Peak RSS (MB) | Outcome |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 1k | 0.18 | 1.627 | 0.177 | 0.580 (279.3 KB) | 1.373 (120.5 KB) | 2.645 | 0.175 | 1.643 | 205.00 | PASS |
| 10k | 1.81 | 0.776 | 0.397 | 2.076 (2,360.7 KB) | 9.630 (1,059.9 KB) | 23.448 | 0.326 | 10.912 | 695.42 | PASS |
| 50k | 9.11 | 4.310 | 1.273 | 10.268 (11,550.3 KB) | 50.648 (5,309.0 KB) | **>125.962** | — | — | **1,980.16** | **STOPPED (`apply` TIMEOUT >120s)** |

### XLSX Series (`server_pid=22696`, port `8012`)
| Size | File MB | Upload (s) | Profile (s) | Suggestions (s / Payload) | Preview (s / Payload) | Apply (s) | Export CSV (s) | Export XLSX (s) | Peak RSS (MB) | Outcome |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 1k | 0.11 | 2.166 | 0.371 | 0.889 (275.7 KB) | 1.613 (120.5 KB) | 3.439 | 0.598 | 1.355 | 206.09 | PASS |
| 10k | 1.09 | 3.838 | 0.452 | 2.273 (2,308.7 KB) | 9.583 (1,058.9 KB) | 26.421 | 1.387 | 10.878 | 695.82 | PASS |
| 50k | 5.44 | 17.036 | 2.014 | 9.796 (11,546.5 KB) | 48.449 (5,307.2 KB) | **>125.849** | — | — | **2,031.03** | **STOPPED (`apply` TIMEOUT >120s)** |

> **Scaling observation**: From `10k` -> `50k` (5× rows), `preview` grew `5.26×` (`9.63s -> 50.65s`), `/suggestions` payload grew `4.89×` (`2.36 MB -> 11.55 MB`), `apply` grew `>5.37×` (`23.45s -> >125.96s` timeout), and backend RSS surged to **`1.98–2.03 GB`**. `100k`–`1M` CSV and `100k` XLSX were not progressed through `apply` per the stop-at->120s rule (though `100k` CSV upload, Review, and Visualize were subsequently measured in Step 6).

---

## 5. Concurrency & Light-vs-Heavy Contention (Step 4)

Run via `loadtest/step4_5_runner.py` + `loadtest/locustfile.py` on `messy_10k.csv` with `LOADTEST_TOKEN_A` and `LOADTEST_TOKEN_B`:

### 5a. Locust Concurrency Tiers (`10k` CSV)
| Users | Spawn / Time | Reqs | Workload Err % | Agg Median (ms) | Agg p95 (ms) | RPS | `[light] GET /health` Med / p95 (ms) | `[light] GET /datasets` Med / p95 (ms) | Peak RSS (MB) |
|---:|---|---:|---:|---:|---:|---:|---|---|---:|
| 1 | 1/s · 30s | 24 | **0.0%** | 570 | 3,600 | 0.77 | 2.2 / 7.0 (0% err) | 600 / 610 (0% err) | 339.30 |
| 5 | 5/s · 40s | 17 | **0.0%** | 1,700 | 38,592 | 0.42 | 780 / 1,695 (0% err) | 1,475 / 1,475 (0% err) | 595.45 |
| 10 | 5/s · 45s | 29 | **0.0%** | 6,400 | 35,000 | 0.40 | 2,100 / 15,000 (0% err) | 4,200 / 16,961 (0% err) | 791.46 |
| 25 | 10/s · 45s | 32 | **64.52%** | 30,000 | 55,000 | 0.47 | 26,000 / 30,977 (28.6% timeout) | 30,006 / 30,006 (100% timeout) | 867.65 |
| 50 | 15/s · 45s | 47 | **100.0%** | 30,005 | 60,000 | 0.74 | 30,006 / 30,006 (100% timeout) | 30,013 / 30,013 (100% timeout) | 1,164.97 |

### 5b. Light Request Probe While Heavy Request Runs (`10k` CSV)
| Condition | `GET /health` Med / p95 / Max (ms) | `GET /datasets` Med / p95 / Max (ms) |
|---|---:|---:|
| **Idle** (`n=10`) | 3.19 / 24.21 / 24.21 | 208.74 / 257.24 / 257.24 |
| **During heavy `POST /upload` (10k)** (`n=19`) | 3.35 / 38.62 / **207.24** | 217.46 / 239.65 / **594.73** |
| **During heavy `POST /apply` (10k)** (`n=7`) | **137.69** / 218.78 / 218.78 | **359.12** / 561.85 / 561.85 |

**Does a light request stay fast while a heavy one runs?** **No.** Even `GET /health` (zero auth/DB/file work) jumps from **3.19 ms** idle to **207.24 ms** max during a single 10k upload, **137.69 ms** median (**43×**) during a single 10k apply, **2,100 ms** median at 10 users, and **100% 30 s `ReadTimeout`** at 50 users.

---

## 6. Cross-Account 403 Isolation Under Load (Step 5)

Run via `loadtest/step5_isolation_under_load.py` (Account A requesting Account B's `10k` datasets during active 5-user Locust load):

- **`GET /datasets` isolation**: Account A sees neither `dataset_b_cold` nor `dataset_b_warm` (`false`).

| Endpoint (`Account A -> Account B`) | Cold `DATASETS` Cache (Status / ms) | Warm `DATASETS` Cache (Status / ms) | Verdict |
|---|---:|---:|---|
| `GET /datasets/{id}/pipeline` | **403** (1,070.8 ms) | **403** (1,173.6 ms) | PASS |
| `POST /datasets/{id}/pipeline` | **403** (849.4 ms) | **403** (1,876.6 ms) | PASS |
| `POST /datasets/{id}/apply` | **403** (973.5 ms) | **403** (806.2 ms) | PASS |
| `GET /datasets/{id}/download-cleaned` | **403** (645.1 ms) | **403** (893.2 ms) | PASS |
| `GET /datasets/{id}/chart-data` | **403** (1,238.5 ms) | **403** (1,147.0 ms) | PASS |
| `GET /datasets/{id}/profile` | **403** (1,077.8 ms) | **200 OK** (15,417.8 ms) | **FAIL (Cache-hit bypass)** |
| `GET /datasets/{id}/suggestions` | **403** (1,470.2 ms) | **0 / Timeout (120 s)** (also **200 OK** in Locust `u=5`) | **FAIL (Cache-hit bypass)** |
| `GET /datasets/{id}/columns/{col}/date-analysis` | **403** (1,130.2 ms) | **200 OK** (9,003.7 ms) | **FAIL (Cache-hit bypass)** |
| `POST /datasets/{id}/preview` | **403** (766.4 ms) | **200 OK** (10,813.2 ms; also 3× **200 OK** in Locust `u=10`) | **FAIL (Cache-hit bypass)** |

**Root Cause**: In `backend/app/main.py` (`get_profile`, `get_suggestions`, `get_date_column_analysis`, `get_validation`, `get_cross_column_validation`, `preview_cleaning_pipeline`), `_verify_ownership(dataset, user)` is placed inside `if df is None:` — when `DATASETS[dataset_id]` hits in RAM, ownership verification is completely skipped.

---

## 7. Browser Review & Visualize Tab Load Timings (Step 6)

Run via `loadtest/step6_runner.py` + `loadtest/step6_browser_timing.mjs` (Headless Chrome `1440x900`, Vite preview `:5173`, isolated backend `:8000`, real Supabase sign-in):

| Metric | 10k CSV | 100k CSV |
|---|---:|---:|
| Upload + Column Ledger render | 3,074.92 ms (`POST /upload`: 2,948 ms) | 6,429.28 ms (`POST /upload`: 6,341 ms) |
| Suggestions + Review cards render | 3,117.47 ms (`GET /suggestions`: 3,112 ms, **2.42 MB**) | 18,863.15 ms (`GET /suggestions`: 18,701 ms, **23.58 MB**) |
| **Total Review Tab Load** | **6,192.39 ms (6.19 s)** | **25,292.43 ms (25.29 s)** |
| Review DOM nodes / JS Heap | 2,165 nodes / 22.69 MB | 2,165 nodes / 56.34 MB |
| Expand 1st `Fix individual values` table | 260.70 ms (189 rows) | 1,808.40 ms (1,899 rows; max col has **36,372** unpaginated rows) |
| Visualize Tab Switch (`DashboardShell`) | 190.49 ms | 212.55 ms |
| Generate Dashboard (7 tiles: 3 KPIs + 4 charts) | 5,824.01 ms | 5,784.65 ms |
| **Total Visualize Tab Load** | **6,014.50 ms (6.01 s)** | **5,997.20 ms (6.00 s)** |
| Visualize DOM nodes / JS Heap / SVGs | 2,527 nodes / 21.09 MB / 10 SVGs | 2,527 nodes / 57.76 MB / 10 SVGs |
| Browser Console Errors | 4 (`1× 404` `/download-cleaned`, `3× 400` `/chart-data`) | 4 (`1× 404` `/download-cleaned`, `3× 400` `/chart-data`) |

---

## 8. Actual Error Tracebacks & Failure Logs Observed

### 8a. ReadTimeout Under 5-User Concurrent Load (`loadtest/step5_isolation_under_load.py`, task `task-318`)
```text
Traceback (most recent call last):
  File "C:\Users\j9698\OneDrive\Desktop\data-analyst-platform\data-analyst-platform\backend\venv\Lib\site-packages\urllib3\connectionpool.py", line 534, in _make_request
    response = conn.getresponse()
  File "C:\Users\j9698\OneDrive\Desktop\data-analyst-platform\data-analyst-platform\backend\venv\Lib\site-packages\urllib3\connection.py", line 571, in getresponse
    httplib_response = super().getresponse()
  File "C:\Users\j9698\AppData\Local\Programs\Python\Python313\Lib\http\client.py", line 1430, in getresponse
    response.begin()
  File "C:\Users\j9698\AppData\Local\Programs\Python\Python313\Lib\http\client.py", line 331, in begin
    version, status, reason = self._read_status()
  File "C:\Users\j9698\AppData\Local\Programs\Python\Python313\Lib\http\client.py", line 292, in _read_status
    line = str(self.fp.readline(_MAXLINE + 1), "iso-8859-1")
  File "C:\Users\j9698\AppData\Local\Programs\Python\Python313\Lib\socket.py", line 719, in readinto
    return self._sock.recv_into(b)
TimeoutError: timed out
...
urllib3.exceptions.ReadTimeoutError: HTTPConnectionPool(host='127.0.0.1', port=8014): Read timed out. (read timeout=60)
...
requests.exceptions.ReadTimeout: HTTPConnectionPool(host='127.0.0.1', port=8014): Read timed out. (read timeout=60)
```

### 8b. Server Event-Loop Connection Reset Stack Traces (`loadtest/runtime/server_step4_5.log` during `u=25` / `u=50`)
```text
2026-12-23 20:51:49,930 ERROR asyncio: Exception in callback _ProactorBasePipeTransport._call_connection_lost()
handle: <Handle _ProactorBasePipeTransport._call_connection_lost()>
Traceback (most recent call last):
  File "C:\Users\j9698\AppData\Local\Programs\Python\Python313\Lib\asyncio\events.py", line 89, in _run
    self._context.run(self._callback, *self._args)
    ~~~~~~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "C:\Users\j9698\AppData\Local\Programs\Python\Python313\Lib\asyncio\proactor_events.py", line 165, in _call_connection_lost
    self._sock.shutdown(socket.SHUT_RDWR)
    ~~~~~~~~~~~~~~~~~~~^^^^^^^^^^^^^^^^^^
ConnectionResetError: [WinError 10054] An existing connection was forcibly closed by the remote host
```

### 8c. Locust `u=25` / `u=50` & Step 5 Failures (`loadtest/step4_5_results.json`)
```text
u=25  GET  [light] GET /datasets       x12 : ReadTimeout(ReadTimeoutError("HTTPConnectionPool(host='127.0.0.1', port=8013): Read timed out. (read timeout=30)"))
u=25  GET  [light] GET /pipeline       x5  : ReadTimeout(ReadTimeoutError("HTTPConnectionPool(host='127.0.0.1', port=8013): Read timed out. (read timeout=30)"))
u=25  GET  [light] GET /health         x2  : ReadTimeout(ReadTimeoutError("HTTPConnectionPool(host='127.0.0.1', port=8013): Read timed out. (read timeout=30)"))
u=25  GET  [medium] GET /chart-data    x1  : ReadTimeout(ReadTimeoutError("HTTPConnectionPool(host='127.0.0.1', port=8013): Read timed out. (read timeout=60)"))
u=50  GET  [light] GET /health         x14 : ReadTimeout(ReadTimeoutError("HTTPConnectionPool(host='127.0.0.1', port=8013): Read timed out. (read timeout=30)"))
u=50  GET  [light] GET /datasets       x11 : ReadTimeout(ReadTimeoutError("HTTPConnectionPool(host='127.0.0.1', port=8013): Read timed out. (read timeout=30)"))
u=50  GET  [light] GET /pipeline       x12 : ReadTimeout(ReadTimeoutError("HTTPConnectionPool(host='127.0.0.1', port=8013): Read timed out. (read timeout=30)"))
u=50  GET  [medium] GET /chart-data    x5  : ReadTimeout(ReadTimeoutError("HTTPConnectionPool(host='127.0.0.1', port=8013): Read timed out. (read timeout=60)"))
u=50  POST [iso] POST /pipeline        x1  : CatchResponseError('Expected 403 on Account B dataset, got 0')
u=5  (task-280) GET [iso] GET /suggestions : CatchResponseError('Expected 403 on Account B dataset, got 200')
u=10 (task-280) POST [iso] POST /preview   : CatchResponseError('Expected 403 on Account B dataset, got 200')
```

### 8d. Step 3 `50k` CSV & XLSX `/apply` >120 s Timeouts & Step 6 Browser Console Errors
- Step 3 CSV `50k` `POST /apply`: `TIMEOUT (> 125s)` (`125.962s`, peak RSS `1,980.16 MB`)
- Step 3 XLSX `50k` `POST /apply`: `TIMEOUT (> 125s)` (`125.849s`, peak RSS `2,031.03 MB`)
- Step 6 Browser `10k` & `100k`: `Failed to load resource: the server responded with a status of 404 (Not Found)` (`/download-cleaned`), `3× Failed to load resource: the server responded with a status of 400 (Bad Request)` (`/chart-data` on raw uncoerced string `Amount`).

---

## 9. Safe Maximum Rows & Concurrent Users

- **Safe Max Rows (Full Upload -> Review -> Preview -> Apply -> Export under 120 s)**:
  - **~10,000 rows (comfortable) / ~25,000–35,000 rows (hard 120 s ceiling)** for 23-column messy datasets.
  - At `10k`, full pipeline finished in `47.57 s` (CSV) / `54.83 s` (XLSX) at `~695 MB` peak RSS. At `50k`, `preview` took `50.65 s` (`1.49 GB` RSS) and `apply` exceeded `120 s` (`~2.0 GB` RSS).
  - Read-only **Upload + Review + Visualize** (without `apply`) completed up to **100,000 rows** (`25.29 s` Review + `6.00 s` Visualize), though `/suggestions` shipped a `23.58 MB` JSON payload.
- **Safe Max Concurrent Users (10k-row dataset, single Uvicorn process)**:
  - **5 concurrent users** for acceptable latency (`0.0%` error rate, `1.70 s` median, `595 MB` RSS).
  - **10 concurrent users** is the absolute stability ceiling (`0.0%` error rate, but median degrades to `6.40 s`, `/health` median `2.10 s` / p95 `15.0 s`, `791 MB` RSS).
  - At **25 users**, workload errors jump to **`64.52%`** (`30 s+` timeouts even on `/health` and `/datasets`); at **50 users**, **`100.0%`** fail.

---

## 10. Top 3 Bottlenecks

1. **Row-by-row Python loops in `cleaning.py` (`apply_pipeline`) & `validation_rules.py` + High-Cardinality `/preview` & `/suggestions` Payload Bloat**
   - `apply_pipeline` iterates cell-by-cell with `.items()` and `.at[idx, col]` across `flag_invalid_*` rules, builds per-cell `cleaning_log` dicts, and re-profiles `cleaned_df` — pushing `50k` `apply` past `120 s` and `~2.0 GB` RSS (`23.4 s` already at `10k`).
   - `preview` computes full `.value_counts().to_dict()` on high-cardinality string columns (`Record_ID`, `Email`, `Phone`, `Customer_Name`) and ships `5.31 MB` JSON at `50k` (`50.6 s`).
   - `/suggestions` embeds every `flagged_values` entry (`23.58 MB` JSON at `100k`, up to `36,372` rows in a single column's unpaginated `FixIndividualValuesSection`).
2. **Asyncio Event-Loop Blocking (`async def get_current_user` & `async def upload_dataset`)**
   - `auth.py:get_current_user` is `async def` and makes a synchronous HTTPS request (`sb.auth.get_user(token)`) on the event loop on **every** authenticated request (~`200–400 ms` per request, zero JWT caching).
   - `main.py:upload_dataset` is `async def` and runs blocking pandas/openpyxl parsing, profiling, disk writes, and SQLite commits directly on the event loop.
   - Combined, they stall even unauthenticated `GET /health` to `138–207 ms` under 1 heavy request, `2,100 ms` at 10 users, and `100%` 30 s timeouts at 50 users.
3. **Repeated Disk Re-Reads/Re-Parses + Unbounded `DATASETS` Cache (Which Also Causes Cache-Hit Ownership Bypass)**
   - `apply` always re-reads/parses raw files; `download-cleaned?format=xlsx` re-reads and re-parses CSV into `openpyxl`; `chart-data` re-reads and re-parses `_cleaned.csv` on every tile; `suggestions` double-reads/parses on cache miss.
   - Meanwhile, `DATASETS` grows unbounded in RAM (`124 MB -> 2.03 GB` across 3 datasets) with no eviction or thread locking, and 6 endpoints put `_verify_ownership` inside `if df is None:` — causing `GET /profile`, `GET /suggestions`, `GET /date-analysis`, and `POST /preview` to leak `200 OK` across users whenever `DATASETS[id]` is warm.
