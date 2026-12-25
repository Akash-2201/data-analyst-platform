# Datalyst Performance Optimization Progress

- **INNER Project Path**: `C:\Users\j9698\OneDrive\Desktop\data-analyst-platform\data-analyst-platform`
- **Target**: Handle 100k rows x 23 columns with Apply under 120 s, and show users how long to wait.

## Steps
- [x] STEP 0: BASELINE (capture golden outputs for 7 inputs + cell-by-cell comparison script)
- [ ] STEP 1: MEASURE (profile suggestions, preview, apply at 10k rows; 10 slowest functions)
- [ ] STEP 2: FASTER PROCESSING (vectorize slow loops, unique-value mapping where safe, preserve text phones/Int64/real blanks)
- [ ] STEP 3: LESS MEMORY (remove unnecessary DataFrame copies, cap DATASETS cache by memory, reload from storage on miss)
- [ ] STEP 4: SEND LESS DATA (paginate suggestions row lists, flagged values, preview changes at 50/page; Apply all & edits survive page changes)
- [ ] STEP 5: LOADING INDICATOR (spinner, elapsed time, approximate estimate, "Taking longer than expected", button disable, readable error)
- [ ] FINAL EVIDENCE (loadtest steps 3, 4, 6 + 80k, 90k, 100k up to 600s, before/after table, golden, pytest, build, screenshots, git diff --stat, App.css 0 changes)

## Golden Inputs
1. `backend/tests/cleaning_eval/messy_project_testing_dataset_120_rows.xlsx`
2. `backend/test_messy_v2.csv`
3. `backend/test_messy_names.csv`
4. `loadtest/data/messy_1k.csv`
5. `loadtest/data/messy_1k.xlsx`
6. `loadtest/data/messy_10k.csv`
7. `loadtest/data/messy_10k.xlsx`
