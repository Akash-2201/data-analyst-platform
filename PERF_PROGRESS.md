# Datalyst Performance Optimization Progress

- **INNER Project Path**: `C:\Users\j9698\OneDrive\Desktop\data-analyst-platform\data-analyst-platform`
- **Target**: Handle 100k rows x 23 columns with Apply under 120 s, and show users how long to wait.

## Steps
- [x] STEP 0: BASELINE (capture golden outputs for 7 inputs + cell-by-cell comparison script)
- [x] STEP 1: MEASURE (profile suggestions, preview, apply at 10k rows; 10 slowest functions)
- [x] STEP 2: FASTER PROCESSING (vectorize slow loops, unique-value mapping where safe, preserve text phones/Int64/real blanks)
- [x] STEP 3: LESS MEMORY (remove unnecessary DataFrame copies, cap DATASETS cache by memory, reload from storage on miss)
- [x] STEP 4: SEND LESS DATA (paginate suggestions row lists, flagged values, preview changes at 50/page; Apply all & edits survive page changes)
- [x] STEP 5: LOADING INDICATOR (spinner, elapsed time, approximate estimate, "Taking longer than expected", button disable, readable error)
- [x] FINAL EVIDENCE (loadtest steps 3, 4, 6 + 80k, 90k, 100k up to 600s, before/after table, golden, pytest, build, screenshots, git diff --stat, App.css 0 changes)

## STEP 1 Findings (`messy_10k.csv`, Gemini mocked, cProfile)
- Profiled timings: `upload=0.4573s`, `suggestions=4.4984s`, `preview=42.0430s`, `apply=105.4760s`
- **Dominant overall bottleneck**: `copy.deepcopy` (`copy.py:119`) called **73,135,161 times** in `apply` (100.91s cum / 51.31s self) and **25,117,126 times** in `preview` (37.58s cum / 18.94s self), triggered because pandas deep-copies `df.attrs["cleaning_log"]` (43k+ dicts) on every DataFrame/Series slice or column access inside `profile_dataframe`/`profile_column`/`preview_cleaning_pipeline`.
- **Top 10 slowest app functions (combined across suggestions + preview + apply, by self time)**:
  1. `backend/app/cleaning.py:131 clean_numeric_value` — 0.8514s self / 3.6505s cum (652,666 calls)
  2. `backend/app/cleaning.py:1184 apply_pipeline` — 0.7623s self / 6.8367s cum (2 calls)
  3. `backend/app/main.py:68 _to_json_safe` — 0.6975s self / 1.1957s cum (454,520 calls)
  4. `backend/app/cleaning.py:122 normalize_whitespace_string` — 0.4217s self / 1.8973s cum (530,101 calls)
  5. `backend/app/validation_rules.py:180 words_to_number` — 0.3835s self / 0.6113s cum (361,179 calls)
  6. `backend/app/profiling.py:133 profile_column` — 0.1658s self / 71.0617s cum (91 calls)
  7. `backend/app/main.py:521 preview_cleaning_pipeline` — 0.1045s self / 41.9517s cum (1 call)
  8. `backend/app/profiling.py:159 profile_dataframe` — 0.0823s self / 94.7355s cum (2 calls)
  9. `backend/app/cleaning.py:243 clean_email_value` — 0.0476s self / 0.2136s cum (19,578 calls)
  10. `backend/app/cleaning.py:271 clean_phone_value` — 0.0424s self / 0.1863s cum (19,552 calls)
- Also notable in `suggestions`: `suggest_cleaning_steps` (2.9559s cum), `detect_semantic_type` (3.0966s cum in apply / 68 calls), `date_engine._vectorized_evaluate_series` (0.6082s cum), `validate_phone` / `validate_name` / `validate_email` / `validate_currency` / `validate_decimal`.

## STEP 2 Results (`messy_10k.csv`, Gemini mocked, TestClient)
- Popped `cleaning_log` and `date_preview_stats` from `cleaned_df.attrs` immediately after `apply_pipeline` in `main.py` (`apply_cleaning_pipeline` and `preview_cleaning_pipeline`), eliminating 73M+ `copy.deepcopy` calls on `df.attrs` during profiling/diffing.
- Precompiled hot regexes in `cleaning.py` and `validation_rules.py`, added `_to_clean_numeric_series`, replaced row-by-row `.at[idx, col]` loops in `apply_pipeline` with `(type(v), v)` memoized list passes + bulk column assignment (keeping `date_order` column-context and `flag_invalid_id` stateful/sequential), fixed O(N²) scan in `validate_name`, added `(type(v), v)` memoization to pure single-value validators in `validation_rules.py`, fast-pathed primitive types in `_to_json_safe`, and deduplicated `non_null.nunique()` in `profiling.py`.
- 10k CSV timings after STEP 2: `upload=0.513s`, `suggestions=1.076s`, `preview=1.155s`, `apply=1.531s` (vs baseline Step 3 loadtest `suggestions=2.076s`, `preview=9.630s`, `apply=23.448s`).
- Verified: 7/7 golden comparisons PASS (exact cells + dtypes), 74 pytest passed (2 skipped), `npm run build` passed.

## STEP 3 Results
- Added `copy_df: bool = True` to `apply_pipeline` so `apply_cleaning_pipeline` (which parses a fresh exclusive `df` from `raw_storage_path`) runs with `copy_df=False` and deletes `raw_bytes` and `df` immediately; replaced `drop_duplicates()`, `drop()`, `dropna()` with in-place equivalents, removed dead `before_index = cleaned_df.index.copy()`, and freed `before_col_series` after each step.
- Eliminated double storage load + parse in `get_suggestions` on cache miss via shared `_get_or_load_raw_dataframe`, and removed unnecessary `.copy()` calls in `get_chart_data` and `preview_cleaning_pipeline` (only copies when `df` is shared from cache).
- Replaced `DATASETS: dict` with `MemoryBoundedDatasetCache` (default 256 MiB via `DATASETS_MAX_BYTES`, LRU eviction by `memory_usage(deep=True)`).
- Added `backend/tests/test_dataset_cache.py` proving memory-cap eviction and identical profile/suggestions/validation/preview results on storage reload.
- Verified: 7/7 golden comparisons PASS, 75 pytest passed (2 skipped), `npm run build` passed.

## STEP 4 Results
- Added server-side 50/page pagination for `/suggestions` (`flagged_values` with `flagged_total`), `/flagged-values` (new route using `Depends(require_dataset_ownership)`), `/validation`, `/preview` (`column_diffs` `before`/`after` with `total_changes`, `before_distinct`, `after_distinct`), and defaulted `/date-analysis` to 50/page.
- Added `apply_all_suggested` support in `cleaning.py` (`manual_value_override` + `collect_column_flagged_values` + fast bulk index update) so clicking "Apply All" covers unloaded rows on pages 2..N while preserving user edits.
- Updated `frontend/src/App.jsx`, `frontend/src/api.js`, and new `frontend/src/Pagination.css` (`App.css` untouched) with 50/page pagination UI for `FixIndividualValuesSection` and `PreviewPanel`, lifting drafts/overrides so user edits survive page changes.
- Updated `loadtest/golden_capture.py` to join all pages for `/suggestions`, `/validation`, `/date-analysis`, and `/preview` before golden comparison.
- Added `backend/tests/test_pagination_and_apply_all.py` and `loadtest/test_frontend_pagination.mjs`.
- Verified: 7/7 golden comparisons PASS, 78 pytest passed (2 skipped), `npm run build` passed, frontend Puppeteer pagination/edit-persistence/Apply-All test PASSED.

## STEP 5 Results
- Added `frontend/src/LoadingIndicator.jsx` and `frontend/src/LoadingIndicator.css` (`App.css` untouched) with spinner, live elapsed time, approximate remaining-time estimate calibrated from `rows × cols` and measured 10k/50k timings, no fake percentages, and `"Taking longer than expected (approximate estimate exceeded)"` when estimate passes.
- Wired `LoadingIndicator` for upload (`Dropzone`), suggestions, preview, and apply (`PreviewPanel`), disabled action buttons while running, and added friendly network/API error messages in `frontend/src/api.js`.
- Added `loadtest/test_loading_indicator.mjs` verifying all 4 loading indicators, over-estimate state, disabled buttons, readable error banner, and capturing screenshots (`loadtest/runtime/screenshots/*.png`).
- Verified: 7/7 golden comparisons PASS, 78 pytest passed (2 skipped), `npm run build` passed, `test_loading_indicator.mjs` PASSED.

## FINAL EVIDENCE Summary
- **100k x 23 CSV**: `upload=7.941s`, `profile=1.966s`, `suggestions=7.912s` (`311.7 KB` vs `23.58 MB`), `preview=8.673s` (`26.1 KB`), **`apply=13.101s`** (target < 120s met; before 50k timed out > 125.96s), `export_csv=0.695s`, `export_xlsx=98.294s`, `peak_rss=2713.01 MB`.
- **100k x 23 XLSX**: `upload=33.386s`, `profile=2.478s`, `suggestions=9.432s`, `preview=10.670s`, **`apply=44.262s`** (target < 120s met; before 50k timed out > 125.85s), `export_csv=0.422s`, `export_xlsx=104.473s`, `peak_rss=2733.67 MB`.
- **80k / 90k**: CSV apply `10.421s` / `11.692s`; XLSX apply `34.228s` / `39.288s`.
- **500k CSV**: `apply=63.065s`, `export_csv=1.317s` (stopped at `export_xlsx` > 610s timeout).
- **Browser Step 6 (100k CSV)**: Review total `13,885.6 ms` (was `25,292.4 ms`), expand `Fix individual values` `120.22 ms` / 50 rows (was `1,808.40 ms` / 1,899 rows), JS heap `13.93 MB` (was `56.34 MB`).
- **Final Verification**: 7/7 golden comparisons PASS, 78 pytest passed (2 skipped), `npm run build` passed, `frontend/src/App.css` has 0 changes.

## Golden Inputs
1. `backend/tests/cleaning_eval/messy_project_testing_dataset_120_rows.xlsx`
2. `backend/test_messy_v2.csv`
3. `backend/test_messy_names.csv`
4. `loadtest/data/messy_1k.csv`
5. `loadtest/data/messy_1k.xlsx`
6. `loadtest/data/messy_10k.csv`
7. `loadtest/data/messy_10k.xlsx`
