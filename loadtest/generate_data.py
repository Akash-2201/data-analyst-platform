"""
Generate realistic 23-column messy datasets for load and scale testing.

Outputs in loadtest/data/:
  - CSV:  1k, 10k, 50k, 100k, 500k, 1M rows (23 columns)
  - XLSX: 1k, 10k, 50k, 100k rows (23 columns)
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

import numpy as np
import openpyxl
import pandas as pd

DATA_DIR = Path(__file__).resolve().parent / "data"

COLUMNS: list[str] = [
    "Record_ID",
    "Customer_Name",
    "Age",
    "DOB",
    "Email",
    "Phone",
    "Gender",
    "City",
    "State",
    "Country",
    "Zip_Code",
    "Category",
    "Department",
    "Status",
    "Purchase_Date",
    "Contract_End",
    "Amount",
    "Salary",
    "Quantity",
    "Discount_Pct",
    "Rating",
    "Latitude",
    "Longitude",
]

CSV_SIZES: list[tuple[str, int]] = [
    ("1k", 1_000),
    ("10k", 10_000),
    ("50k", 50_000),
    ("80k", 80_000),
    ("90k", 90_000),
    ("100k", 100_000),
    ("500k", 500_000),
    ("1m", 1_000_000),
]

XLSX_SIZES: list[tuple[str, int]] = [
    ("1k", 1_000),
    ("10k", 10_000),
    ("50k", 50_000),
    ("80k", 80_000),
    ("90k", 90_000),
    ("100k", 100_000),
]

# --- Clean & Messy pools (~94-95% clean, ~5-6% realistic messiness) ---

_NAMES_CLEAN = np.array([
    "Aarav Patel", "Diya Sharma", "McDonald", "O'Brien", "De Silva",
    "Mary-Jane", "Priya Nair", "Vikram Singh", "Ananya Rao", "Rohan Gupta",
    "Jean-Luc", "Sneha Joshi", "Kavya Reddy", "Arjun Mehta", "Neha Kapoor",
], dtype=object)
_NAMES_MESSY = np.array([
    "meera iyer", "RAVI KUMAR", "  Pooja Verma ", "Aditya  Menon", "John123", "???", "",
], dtype=object)

_AGES_CLEAN = np.array([str(a) for a in range(19, 68)], dtype=object)
_AGES_MESSY = np.array(["Twenty", "-5", "150", "", "unknown"], dtype=object)

_DOBS_CLEAN = np.array([
    "1994-05-12", "1988-11-23", "1979-03-08", "1998-07-19", "1985-01-30",
    "1990-03-15", "1992-11-10", "1986-03-05", "1991-09-14", "2000-02-29",
    "1996-06-18", "1983-12-01", "1975-08-25", "1999-04-04", "1987-10-11",
], dtype=object)
_DOBS_MESSY = np.array([
    "15/03/1990", "10-Nov-1992", "March 5, 1986", "31-02-1995",
    "1890-01-01", "2029-05-01", "15/03/92", "",
], dtype=object)

_GENDERS = np.array([
    "Male", "Female", "Male", "Female", "Male", "Female", "Other",
    "male", "FEMALE", "M", "F",
], dtype=object)

_CITIES_CLEAN = np.array([
    "Bengaluru", "Mumbai", "Delhi", "Chennai", "Hyderabad", "Pune", "Kolkata", "Gurugram",
], dtype=object)
_CITIES_MESSY = np.array([
    "Bangalore", " Bangalore ", "Bombay", "DELHI", "Madras", "Poona", "Calcutta", "Gurgaon", "",
], dtype=object)

_STATES_CLEAN = np.array([
    "Karnataka", "Maharashtra", "Delhi", "Tamil Nadu", "Telangana", "West Bengal", "Haryana",
], dtype=object)
_STATES_MESSY = np.array([
    "karnataka", " MAHARASHTRA ", "N/A", "",
], dtype=object)

_COUNTRIES = np.array([
    "India", "India", "India", "India", "India", "India", "India", "india", "INDIA", "IN",
], dtype=object)

_ZIPS_CLEAN = np.array([
    "560001", "400001", "110001", "600001", "500001",
    "411001", "700001", "122001", "560038", "400051",
], dtype=object)
_ZIPS_MESSY = np.array(["5600", "ABCDE", "560001 ", ""], dtype=object)

_CATEGORIES_CLEAN = np.array([
    "Electronics", "Clothing", "Groceries", "Furniture", "Books",
], dtype=object)
_CATEGORIES_MESSY = np.array([
    "Eletronics", "Grocery", " furniture ", "CLOTHING", "electronics", "",
], dtype=object)

_DEPARTMENTS_CLEAN = np.array([
    "Engineering", "Sales", "Marketing", "Finance", "HR", "Support", "Operations",
], dtype=object)
_DEPARTMENTS_MESSY = np.array([
    "Marekting", "engineering", " SALES ", "Finanace", "unknown", "",
], dtype=object)

_STATUSES = np.array([
    "Active", "Active", "Active", "Inactive", "Pending", "Closed",
    "Active", "Inactive", "active", "Actve",
], dtype=object)

_PURCHASE_DATES_CLEAN = np.array([
    "2026-01-15", "2026-02-20", "2026-03-22", "2026-04-10", "2026-05-18",
    "2026-06-09", "2026-07-14", "2026-08-19", "2026-09-02", "2026-10-12",
], dtype=object)
_PURCHASE_DATES_MESSY = np.array([
    "15/03/2026", "22-04-2026", "March 5, 2026", "7 Sept 2026", "01-Nov-2026",
    "05/06/2026", "2026-15-45", "not available", "1899-05-01", "",
], dtype=object)

_CONTRACT_ENDS_CLEAN = np.array([
    "2027-01-15", "2027-02-20", "2027-03-22", "2027-04-10", "2027-05-18",
    "2027-06-09", "2027-07-14", "2027-11-11", "2027-12-01", "2028-01-05",
], dtype=object)
_CONTRACT_ENDS_MESSY = np.array([
    "20/08/2027", "15-Sep-2027", "October 10, 2027", "03/04/2027", "2025-01-01", "TBD", "",
], dtype=object)

_AMOUNTS_CLEAN = np.array([
    "1250.50", "4500.00", "890.25", "12320.10", "3499.00",
    "780.75", "5600.00", "2199.99", "9450.50", "1500.00",
], dtype=object)
_AMOUNTS_MESSY = np.array([
    "₹1,250.50", "$450.00", "-250.00", "999999", "250000.00", "N/A", "",
], dtype=object)

_SALARIES_CLEAN = np.array([
    "55000", "72000", "95000", "110000", "48000",
    "64000", "83000", "125000", "60000", "88000",
], dtype=object)
_SALARIES_MESSY = np.array([
    "-5000", "9999999", "₹85,000", "N/A", "",
], dtype=object)

_QUANTITIES_CLEAN = np.array(["1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "12"], dtype=object)
_QUANTITIES_MESSY = np.array(["Ten", "0", "-3", "2.5", ""], dtype=object)

_DISCOUNTS_CLEAN = np.array(["5", "10", "12.5", "15", "20", "0", "7.5", "18", "25", "30"], dtype=object)
_DISCOUNTS_MESSY = np.array(["10%", "15.5%", "120", "-5", "abc", ""], dtype=object)

_RATINGS_CLEAN = np.array(["4.5", "4.2", "3.8", "4.9", "3.5", "4.0", "4.7", "2.9", "5.0", "3.1"], dtype=object)
_RATINGS_MESSY = np.array(["6.5", "0", "-1", "five", ""], dtype=object)

_LATITUDES_CLEAN = np.array([
    "12.9716", "19.0760", "28.6139", "13.0827", "17.3850",
    "18.5204", "22.5726", "28.4595", "12.2958", "-33.8688",
], dtype=object)
_LATITUDES_MESSY = np.array(["123.456", "-200.0", "unknown", ""], dtype=object)

_LONGITUDES_CLEAN = np.array([
    "77.5946", "72.8777", "77.2090", "80.2707", "78.4867",
    "73.8567", "88.3639", "77.0266", "76.6394", "-74.0060",
], dtype=object)
_LONGITUDES_MESSY = np.array(["250.123", "-500.0", "unknown", ""], dtype=object)


def _mix(clean_pool: np.ndarray, messy_pool: np.ndarray, count: int, messy_rate: float, rng: np.random.Generator) -> np.ndarray:
    arr = clean_pool[rng.integers(0, len(clean_pool), size=count)].copy()
    mask = rng.random(count) < messy_rate
    n_messy = int(mask.sum())
    if n_messy > 0:
        arr[mask] = messy_pool[rng.integers(0, len(messy_pool), size=n_messy)]
    return arr


def generate_chunk_df(start_idx: int, count: int, rng: np.random.Generator) -> pd.DataFrame:
    """Generate a deterministic messy DataFrame chunk of `count` rows x 23 columns."""
    idx = np.arange(start_idx, start_idx + count, dtype=np.int64)

    # Record_ID: ~0.5% collisions + ~0.5% blanks
    rec_ids = np.array([f"REC-{1_000_000 + i}" for i in idx], dtype=object)
    collision_mask = (idx > 0) & (idx % 200 == 13)
    blank_id_mask = (idx > 0) & (idx % 250 == 7)
    rec_ids[collision_mask] = "REC-1000000"
    rec_ids[blank_id_mask] = ""

    # Email: ~95% clean + ~5% domain typo / whitespace / missing @ / double @@ / dup / blank
    clean_domains = np.array(["gmail.com", "yahoo.com", "outlook.com", "company.co.in", "shop.net"], dtype=object)
    dom_pick = clean_domains[rng.integers(0, len(clean_domains), size=count)]
    emails = np.array([f"user{i}@{d}" for i, d in zip(idx, dom_pick)], dtype=object)
    m_typo = (idx % 97 == 1)
    m_space = (idx % 101 == 2)
    m_noat = (idx % 103 == 3)
    m_dbl = (idx % 107 == 4)
    m_dup = (idx % 199 == 5) & (idx > 5)
    m_blank_em = (idx % 89 == 6)
    if m_typo.any():
        emails[m_typo] = np.array([f"user{i}@gmial.com" for i in idx[m_typo]], dtype=object)
    if m_space.any():
        emails[m_space] = np.array([f"user{i} @gmail.com" for i in idx[m_space]], dtype=object)
    if m_noat.any():
        emails[m_noat] = np.array([f"user{i}.gmail.com" for i in idx[m_noat]], dtype=object)
    if m_dbl.any():
        emails[m_dbl] = np.array([f"user{i}@@gmail.com" for i in idx[m_dbl]], dtype=object)
    if m_dup.any():
        emails[m_dup] = "shared.dup@gmail.com"
    if m_blank_em.any():
        emails[m_blank_em] = ""

    # Phone: ~94% clean 10-digit Indian mobile + ~6% +91/0/short/alpha/blank
    base_phones = 9_000_000_000 + (idx % 999_999_999)
    phones = np.array([str(p) for p in base_phones], dtype=object)
    p_91 = (idx % 61 == 1)
    p_zero = (idx % 67 == 2)
    p_short = (idx % 83 == 3)
    p_alpha = (idx % 113 == 4)
    p_blank = (idx % 79 == 5)
    if p_91.any():
        phones[p_91] = np.array([f"+91-{p}" for p in base_phones[p_91]], dtype=object)
    if p_zero.any():
        phones[p_zero] = np.array([f"0{p}" for p in base_phones[p_zero]], dtype=object)
    if p_short.any():
        phones[p_short] = "98765"
    if p_alpha.any():
        phones[p_alpha] = "not-a-phone"
    if p_blank.any():
        phones[p_blank] = ""

    df = pd.DataFrame({
        "Record_ID": rec_ids,
        "Customer_Name": _mix(_NAMES_CLEAN, _NAMES_MESSY, count, 0.05, rng),
        "Age": _mix(_AGES_CLEAN, _AGES_MESSY, count, 0.05, rng),
        "DOB": _mix(_DOBS_CLEAN, _DOBS_MESSY, count, 0.08, rng),
        "Email": emails,
        "Phone": phones,
        "Gender": _GENDERS[rng.integers(0, len(_GENDERS), size=count)],
        "City": _mix(_CITIES_CLEAN, _CITIES_MESSY, count, 0.08, rng),
        "State": _mix(_STATES_CLEAN, _STATES_MESSY, count, 0.06, rng),
        "Country": _COUNTRIES[rng.integers(0, len(_COUNTRIES), size=count)],
        "Zip_Code": _mix(_ZIPS_CLEAN, _ZIPS_MESSY, count, 0.05, rng),
        "Category": _mix(_CATEGORIES_CLEAN, _CATEGORIES_MESSY, count, 0.08, rng),
        "Department": _mix(_DEPARTMENTS_CLEAN, _DEPARTMENTS_MESSY, count, 0.08, rng),
        "Status": _STATUSES[rng.integers(0, len(_STATUSES), size=count)],
        "Purchase_Date": _mix(_PURCHASE_DATES_CLEAN, _PURCHASE_DATES_MESSY, count, 0.12, rng),
        "Contract_End": _mix(_CONTRACT_ENDS_CLEAN, _CONTRACT_ENDS_MESSY, count, 0.08, rng),
        "Amount": _mix(_AMOUNTS_CLEAN, _AMOUNTS_MESSY, count, 0.06, rng),
        "Salary": _mix(_SALARIES_CLEAN, _SALARIES_MESSY, count, 0.05, rng),
        "Quantity": _mix(_QUANTITIES_CLEAN, _QUANTITIES_MESSY, count, 0.05, rng),
        "Discount_Pct": _mix(_DISCOUNTS_CLEAN, _DISCOUNTS_MESSY, count, 0.05, rng),
        "Rating": _mix(_RATINGS_CLEAN, _RATINGS_MESSY, count, 0.04, rng),
        "Latitude": _mix(_LATITUDES_CLEAN, _LATITUDES_MESSY, count, 0.04, rng),
        "Longitude": _mix(_LONGITUDES_CLEAN, _LONGITUDES_MESSY, count, 0.04, rng),
    })

    # Inject ~1% exact duplicate rows
    if count >= 200:
        dup_slots = np.arange(100, count, 100)
        df.iloc[dup_slots] = df.iloc[dup_slots - 1].values

    return df


def write_messy_csv(label: str, n_rows: int) -> dict[str, object]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    out_path = DATA_DIR / f"messy_{label}.csv"
    t0 = time.perf_counter()
    rng = np.random.default_rng(42 + n_rows)
    chunk_size = 100_000
    written = 0
    first = True
    while written < n_rows:
        take = min(chunk_size, n_rows - written)
        df = generate_chunk_df(written, take, rng)
        df.to_csv(out_path, mode="w" if first else "a", header=first, index=False)
        first = False
        written += take
    elapsed = time.perf_counter() - t0
    size_mb = out_path.stat().st_size / (1024 * 1024)
    return {
        "format": "csv",
        "label": label,
        "rows": n_rows,
        "cols": len(COLUMNS),
        "path": str(out_path),
        "size_mb": round(size_mb, 2),
        "gen_sec": round(elapsed, 2),
    }


def write_messy_xlsx(label: str, n_rows: int) -> dict[str, object]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    out_path = DATA_DIR / f"messy_{label}.xlsx"
    t0 = time.perf_counter()
    rng = np.random.default_rng(1042 + n_rows)
    wb = openpyxl.Workbook(write_only=True)
    ws = wb.create_sheet(title="Data")
    ws.append(COLUMNS)
    chunk_size = 25_000
    written = 0
    while written < n_rows:
        take = min(chunk_size, n_rows - written)
        df = generate_chunk_df(written, take, rng)
        for row in df.itertuples(index=False, name=None):
            ws.append(list(row))
        written += take
    wb.save(out_path)
    elapsed = time.perf_counter() - t0
    size_mb = out_path.stat().st_size / (1024 * 1024)
    return {
        "format": "xlsx",
        "label": label,
        "rows": n_rows,
        "cols": len(COLUMNS),
        "path": str(out_path),
        "size_mb": round(size_mb, 2),
        "gen_sec": round(elapsed, 2),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate messy CSV & XLSX datasets (23 columns)")
    parser.add_argument("--only", choices=["all", "csv", "xlsx"], default="all")
    args = parser.parse_args()

    results: list[dict[str, object]] = []
    if args.only in ("all", "csv"):
        for label, n in CSV_SIZES:
            info = write_messy_csv(label, n)
            results.append(info)
            print(f"[CSV  {label:>4}] rows={info['rows']:>9,} cols={info['cols']} size={info['size_mb']:>7.2f} MB time={info['gen_sec']:>6.2f}s -> {info['path']}")

    if args.only in ("all", "xlsx"):
        for label, n in XLSX_SIZES:
            info = write_messy_xlsx(label, n)
            results.append(info)
            print(f"[XLSX {label:>4}] rows={info['rows']:>9,} cols={info['cols']} size={info['size_mb']:>7.2f} MB time={info['gen_sec']:>6.2f}s -> {info['path']}")


if __name__ == "__main__":
    main()
