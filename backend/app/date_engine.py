"""
Shared vectorized date analysis & transformation engine.

Used across:
  - /datasets/{id}/suggestions (lightweight summary only — never ships full columns)
  - /datasets/{id}/columns/{col}/date-analysis (grouped & paginated Needs attention)
  - /datasets/{id}/preview and /datasets/{id}/apply (standardize_date_format / flag_invalid_date)
  - validation_rules.validate_date / validate_dob / cross-column date parsers
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime
from typing import Any

import numpy as np
import pandas as pd

# Supported output formats (default stays YYYY-MM-DD)
DATE_OUTPUT_FORMATS: list[str] = [
    "YYYY-MM-DD",
    "DD-MM-YYYY",
    "DD/MM/YYYY",
    "MM/DD/YYYY",
    "YYYY/MM/DD",
    "DD Mon YYYY",
    "D Month YYYY",
]

DEFAULT_DATE_OUTPUT_FORMAT: str = "YYYY-MM-DD"

# Single editable bounds constant
DATE_LIMITS: dict[str, int] = {
    "min_year": 1900,
    "max_year_future_offset": 5,
}

# Explicit English month name mapping (no OS locale dependence)
MONTH_NAME_MAP: dict[str, int] = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

MONTH_ABBR_NAMES: tuple[str, ...] = (
    "", "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)

MONTH_FULL_NAMES: tuple[str, ...] = (
    "", "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)

# Explicit non-date placeholder tokens -> flagged as "not a date" (distinct from truly empty cells)
EXPLICIT_NON_DATE_TOKENS: set[str] = {
    "not available", "n/a", "na", "n.a.", "tbd", "tba", "unknown",
    "none", "null", "nan", "-", "?", "n/d", "nil", "invalid", "missing",
}

_LEAP_MONTH_DAYS = np.array([0, 31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31], dtype=np.int64)

_RE_YMD_DASH = r"^(\d{4})-(\d{1,2})-(\d{1,2})$"
_RE_YMD_SLASH = r"^(\d{4})/(\d{1,2})/(\d{1,2})$"
_RE_YMD_DOT = r"^(\d{4})\.(\d{1,2})\.(\d{1,2})$"
_RE_ISO_DT = r"^(\d{4})-(\d{1,2})-(\d{1,2})[T ](\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?$"
_RE_X_DASH_X_Y = r"^(\d{1,2})-(\d{1,2})-(\d{4})$"
_RE_X_SLASH_X_Y = r"^(\d{1,2})/(\d{1,2})/(\d{4})$"
_RE_X_DOT_X_Y = r"^(\d{1,2})\.(\d{1,2})\.(\d{4})$"
_RE_D_MON_Y = r"^(\d{1,2})\s+([A-Za-z]{3,9}\.?)\s+(\d{4})$"
_RE_DD_MON_Y_DASH = r"^(\d{1,2})-([A-Za-z]{3,9}\.?)-(\d{4})$"
_RE_MON_D_Y = r"^([A-Za-z]{3,9}\.?)\s+(\d{1,2})(?:,\s*|\s+)(\d{4})$"
_RE_TWO_DIGIT_YR = re.compile(
    r"^(?:\d{1,2}[/.-]\d{1,2}[/.-]\d{2}|\d{1,2}[- ][A-Za-z]{3,9}\.?[- ]\d{2}|[A-Za-z]{3,9}\.?\s+\d{1,2}(?:,\s*|\s+)\d{2})$"
)

_AMBIG_GROUP_LABELS: dict[str, tuple[str, str]] = {
    "xx/xx/YYYY": ("DD/MM/YYYY", "MM/DD/YYYY"),
    "xx-xx-YYYY": ("DD-MM-YYYY", "MM-DD-YYYY"),
    "xx.xx.YYYY": ("DD.MM.YYYY", "MM.DD.YYYY"),
}

_AMBIG_CHOICE_ALIASES: dict[str, dict[str, str]] = {
    "xx/xx/YYYY": {"DD/MM/YYYY": "day_first", "MM/DD/YYYY": "month_first"},
    "xx-xx-YYYY": {"DD-MM-YYYY": "day_first", "MM-DD-YYYY": "month_first"},
    "xx.xx.YYYY": {"DD.MM.YYYY": "day_first", "MM.DD.YYYY": "month_first"},
}


def format_ymd(y: int, m: int, d: int, output_format: str = DEFAULT_DATE_OUTPUT_FORMAT) -> str:
    """Format valid integer (year, month, day) into one of the supported output formats."""
    if output_format == "YYYY-MM-DD":
        return f"{y:04d}-{m:02d}-{d:02d}"
    if output_format == "DD-MM-YYYY":
        return f"{d:02d}-{m:02d}-{y:04d}"
    if output_format == "DD/MM/YYYY":
        return f"{d:02d}/{m:02d}/{y:04d}"
    if output_format == "MM/DD/YYYY":
        return f"{m:02d}/{d:02d}/{y:04d}"
    if output_format == "YYYY/MM/DD":
        return f"{y:04d}/{m:02d}/{d:02d}"
    if output_format == "DD Mon YYYY":
        return f"{d:02d} {MONTH_ABBR_NAMES[m]} {y:04d}"
    if output_format == "D Month YYYY":
        return f"{d} {MONTH_FULL_NAMES[m]} {y:04d}"
    return f"{y:04d}-{m:02d}-{d:02d}"


def _format_ymd_arrays(
    y: np.ndarray,
    m: np.ndarray,
    d: np.ndarray,
    valid_mask: np.ndarray,
    output_format: str,
) -> pd.Series:
    """Vectorized formatting of integer (y, m, d) arrays where valid_mask is True."""
    out = pd.Series([""] * len(y), dtype=object)
    idx = np.flatnonzero(valid_mask)
    if len(idx) == 0:
        return out

    yv = y[idx]
    mv = m[idx]
    dv = d[idx]

    if output_format in ("DD Mon YYYY", "D Month YYYY"):
        y_str = pd.Series(yv).astype(str).str.zfill(4).to_numpy()
        if output_format == "DD Mon YYYY":
            d_str = pd.Series(dv).astype(str).str.zfill(2).to_numpy()
            mon_arr = np.array(MONTH_ABBR_NAMES, dtype=object)[mv]
        else:
            d_str = pd.Series(dv).astype(str).to_numpy()
            mon_arr = np.array(MONTH_FULL_NAMES, dtype=object)[mv]
        formatted = pd.Series(d_str, dtype=object) + " " + pd.Series(mon_arr, dtype=object) + " " + pd.Series(y_str, dtype=object)
        out.iloc[idx] = formatted.to_numpy()
        return out

    y_str = pd.Series(yv).astype(str).str.zfill(4)
    m_str = pd.Series(mv).astype(str).str.zfill(2)
    d_str = pd.Series(dv).astype(str).str.zfill(2)

    if output_format == "YYYY-MM-DD":
        formatted = y_str + "-" + m_str + "-" + d_str
    elif output_format == "DD-MM-YYYY":
        formatted = d_str + "-" + m_str + "-" + y_str
    elif output_format == "DD/MM/YYYY":
        formatted = d_str + "/" + m_str + "/" + y_str
    elif output_format == "MM/DD/YYYY":
        formatted = m_str + "/" + d_str + "/" + y_str
    elif output_format == "YYYY/MM/DD":
        formatted = y_str + "/" + m_str + "/" + d_str
    else:
        formatted = y_str + "-" + m_str + "-" + d_str

    out.iloc[idx] = formatted.to_numpy()
    return out


def _vectorized_valid_calendar(y: np.ndarray, m: np.ndarray, d: np.ndarray) -> np.ndarray:
    """Return boolean mask of valid Gregorian calendar dates for integer arrays."""
    valid_md = (y >= 1) & (m >= 1) & (m <= 12) & (d >= 1)
    safe_m = np.clip(m, 0, 12)
    limit = _LEAP_MONTH_DAYS[safe_m]
    is_leap = (y % 4 == 0) & ((y % 100 != 0) | (y % 400 == 0))
    limit = np.where((m == 2) & is_leap, 29, limit)
    return valid_md & (d <= limit)


def _normalize_ambiguity_choices(raw_choices: dict[str, str] | None) -> dict[str, str]:
    """Normalize user ambiguity choices keyed by pattern key or display format name."""
    norm: dict[str, str] = {}
    if not raw_choices:
        return norm
    for k, v in raw_choices.items():
        if v not in ("day_first", "month_first"):
            continue
        ks = str(k).strip()
        if ks in _AMBIG_GROUP_LABELS:
            norm[ks] = v
            continue
        for gkey, alias_map in _AMBIG_CHOICE_ALIASES.items():
            if ks in alias_map or ks.lower() in {a.lower() for a in alias_map}:
                norm[gkey] = v
                break
    return norm


def _is_dob_column(col_name: str) -> bool:
    cl = str(col_name or "").lower()
    return cl in ("dob", "date_of_birth", "birth_date", "birthdate") or "dob" in cl or "birth" in cl


def parse_single_date(val: Any, date_order: str = "day_first") -> tuple[date | None, str | None]:
    """Parse one cell using the explicit date patterns. Returns (date_obj | None, pattern_key | None)."""
    if val is None or val is pd.NA or val is pd.NaT:
        return None, None
    if isinstance(val, (float, np.floating)) and math.isnan(float(val)):
        return None, None
    if isinstance(val, pd.Timestamp):
        return val.date(), "YYYY-MM-DD"
    if isinstance(val, datetime):
        return val.date(), "YYYY-MM-DD"
    if isinstance(val, date):
        return val, "YYYY-MM-DD"

    s = re.sub(r"[\u00a0\u200b\ufeff]+", "", str(val)).strip()
    if not s or s.lower() in EXPLICIT_NON_DATE_TOKENS:
        return None, None

    for rx, pkey in (
        (_RE_YMD_DASH, "YYYY-MM-DD"),
        (_RE_YMD_SLASH, "YYYY/MM/DD"),
        (_RE_YMD_DOT, "YYYY.MM.DD"),
    ):
        m = re.match(rx, s)
        if m:
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            try:
                return date(y, mo, d), pkey
            except ValueError:
                return None, pkey

    m_iso = re.match(_RE_ISO_DT, s)
    if m_iso:
        y, mo, d = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        hr, mn, sc = int(m_iso.group(4)), int(m_iso.group(5)), int(m_iso.group(6))
        if not (0 <= hr <= 23 and 0 <= mn <= 59 and 0 <= sc <= 59):
            return None, "ISO datetime"
        try:
            return date(y, mo, d), "ISO datetime"
        except ValueError:
            return None, "ISO datetime"

    for rx, pkey in (
        (_RE_X_DASH_X_Y, "xx-xx-YYYY"),
        (_RE_X_SLASH_X_Y, "xx/xx/YYYY"),
        (_RE_X_DOT_X_Y, "xx.xx.YYYY"),
    ):
        m = re.match(rx, s)
        if m:
            p1, p2, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if date_order == "month_first":
                mo, d = p1, p2
            else:
                d, mo = p1, p2
            try:
                return date(y, mo, d), pkey
            except ValueError:
                return None, pkey

    m_dm = re.match(_RE_D_MON_Y, s)
    if m_dm:
        d = int(m_dm.group(1))
        mtok = m_dm.group(2).rstrip(".").lower()
        mo = MONTH_NAME_MAP.get(mtok)
        y = int(m_dm.group(3))
        pkey = "D Month YYYY" if len(m_dm.group(2).rstrip(".")) > 4 else "D Mon YYYY"
        if mo:
            try:
                return date(y, mo, d), pkey
            except ValueError:
                return None, pkey

    m_ddm = re.match(_RE_DD_MON_Y_DASH, s)
    if m_ddm:
        d = int(m_ddm.group(1))
        mtok = m_ddm.group(2).rstrip(".").lower()
        mo = MONTH_NAME_MAP.get(mtok)
        y = int(m_ddm.group(3))
        if mo:
            try:
                return date(y, mo, d), "DD-Mon-YYYY"
            except ValueError:
                return None, "DD-Mon-YYYY"

    m_md = re.match(_RE_MON_D_Y, s)
    if m_md:
        mtok = m_md.group(1).rstrip(".").lower()
        mo = MONTH_NAME_MAP.get(mtok)
        d = int(m_md.group(2))
        y = int(m_md.group(3))
        pkey = "Month D, YYYY" if len(m_md.group(1).rstrip(".")) > 4 else "Mon D, YYYY"
        if mo:
            try:
                return date(y, mo, d), pkey
            except ValueError:
                return None, pkey

    return None, None


def _evaluate_bounds(
    yv: np.ndarray,
    mv: np.ndarray,
    dv: np.ndarray,
    cal_ok: np.ndarray,
    min_year: int,
    max_year: int,
    is_dob: bool,
    today: date,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Compute (ok, out_of_range, future_dob) boolean masks for integer y/m/d arrays."""
    out_range = cal_ok & ((yv < min_year) | (yv > max_year))
    is_future = is_dob & cal_ok & (~out_range) & (
        (yv > today.year)
        | ((yv == today.year) & (mv > today.month))
        | ((yv == today.year) & (mv == today.month) & (dv > today.day))
    )
    ok = cal_ok & (~out_range) & (~is_future)
    return ok, out_range, is_future


def _vectorized_evaluate_series(
    series: pd.Series,
    col_name: str,
    ambiguity_choices: dict[str, str] | None = None,
) -> dict[str, Any]:
    """
    Core vectorized evaluation over an entire Series.
    Statuses per element:
      0 = missing (truly null / empty / whitespace only)
      1 = valid_parsed (parsed unambiguously & passes range/DOB checks)
      2 = needs_attention (impossible, not a date, 2-digit year, year out of range, future date, ambiguous, conflict)
    """
    n = len(series)
    today = date.today()
    min_year = DATE_LIMITS["min_year"]
    max_year = today.year + DATE_LIMITS["max_year_future_offset"]
    is_dob = _is_dob_column(col_name)
    norm_choices = _normalize_ambiguity_choices(ambiguity_choices)

    status = np.full(n, 2, dtype=np.int8)
    reason = np.full(n, "not a date", dtype=object)
    pattern_key = np.full(n, "", dtype=object)
    pattern_display = np.full(n, "", dtype=object)
    y_arr = np.zeros(n, dtype=np.int64)
    m_arr = np.zeros(n, dtype=np.int64)
    d_arr = np.zeros(n, dtype=np.int64)
    raw_str_arr = np.full(n, "", dtype=object)

    if pd.api.types.is_datetime64_any_dtype(series.dtype):
        isna = series.isna().to_numpy()
        status[isna] = 0
        reason[isna] = "missing"
        valid_idx = np.flatnonzero(~isna)
        if len(valid_idx) > 0:
            non_na = series.iloc[valid_idx]
            yv = non_na.dt.year.to_numpy(dtype=np.int64)
            mv = non_na.dt.month.to_numpy(dtype=np.int64)
            dv = non_na.dt.day.to_numpy(dtype=np.int64)
            fmt_raw = non_na.dt.strftime("%Y-%m-%d").to_numpy(dtype=object)
            raw_str_arr[valid_idx] = fmt_raw
            pattern_key[valid_idx] = "YYYY-MM-DD"
            pattern_display[valid_idx] = "YYYY-MM-DD (Excel date)"
            y_arr[valid_idx] = yv
            m_arr[valid_idx] = mv
            d_arr[valid_idx] = dv

            cal_ok = np.ones(len(valid_idx), dtype=bool)
            ok, out_range, is_future = _evaluate_bounds(yv, mv, dv, cal_ok, min_year, max_year, is_dob, today)
            status[valid_idx[ok]] = 1
            reason[valid_idx[ok]] = "valid"
            status[valid_idx[out_range]] = 2
            reason[valid_idx[out_range]] = "year out of range"
            status[valid_idx[is_future]] = 2
            reason[valid_idx[is_future]] = "future date"

        return {
            "n": n, "status": status, "reason": reason,
            "pattern_key": pattern_key, "pattern_display": pattern_display,
            "y": y_arr, "m": m_arr, "d": d_arr, "raw_str": raw_str_arr,
            "group_ambiguity": {}, "ambiguity_banners": [],
        }

    isna = series.isna().to_numpy()
    non_na_idx = np.flatnonzero(~isna)
    status[isna] = 0
    reason[isna] = "missing"
    if len(non_na_idx) == 0:
        return {
            "n": n, "status": status, "reason": reason,
            "pattern_key": pattern_key, "pattern_display": pattern_display,
            "y": y_arr, "m": m_arr, "d": d_arr, "raw_str": raw_str_arr,
            "group_ambiguity": {}, "ambiguity_banners": [],
        }

    non_na_series = series.iloc[non_na_idx]
    str_series = non_na_series.astype(str)
    trimmed_series = str_series.str.replace(r"[\u00a0\u200b\ufeff\u200e\u200f]+", "", regex=True).str.strip()

    empty_local = (trimmed_series == "").to_numpy()
    if empty_local.any():
        emp_idx = non_na_idx[empty_local]
        status[emp_idx] = 0
        reason[emp_idx] = "missing"

    active_local = ~empty_local
    active_idx = non_na_idx[active_local]
    if len(active_idx) == 0:
        return {
            "n": n, "status": status, "reason": reason,
            "pattern_key": pattern_key, "pattern_display": pattern_display,
            "y": y_arr, "m": m_arr, "d": d_arr, "raw_str": raw_str_arr,
            "group_ambiguity": {}, "ambiguity_banners": [],
        }

    s_active_raw = str_series.iloc[np.flatnonzero(active_local)]
    s_active = trimmed_series.iloc[np.flatnonzero(active_local)]

    raw_clean_vals = s_active_raw.to_numpy(dtype=object).copy()
    has_midnight = s_active.str.endswith(" 00:00:00").to_numpy()
    if has_midnight.any():
        mid_positions = np.flatnonzero(has_midnight)
        src_vals = series.iloc[active_idx[mid_positions]].tolist()
        for pos, orig in zip(mid_positions, src_vals):
            if isinstance(orig, (pd.Timestamp, datetime)):
                raw_clean_vals[pos] = str(s_active.iloc[pos])[:10]
    raw_str_arr[active_idx] = raw_clean_vals

    matched = np.zeros(len(active_idx), dtype=bool)
    cand_kind = np.full(len(active_idx), "", dtype=object)
    cand_gkey = np.full(len(active_idx), "", dtype=object)
    cand_gdisp = np.full(len(active_idx), "", dtype=object)
    cand_p1 = np.zeros(len(active_idx), dtype=np.int64)
    cand_p2 = np.zeros(len(active_idx), dtype=np.int64)
    cand_p3 = np.zeros(len(active_idx), dtype=np.int64)
    cand_valid_direct = np.zeros(len(active_idx), dtype=bool)

    def _run_extract_year_first(regex: str, pkey: str, pdisp: str) -> None:
        rem = ~matched
        if not rem.any():
            return
        sub = s_active.iloc[np.flatnonzero(rem)]
        ext = sub.str.extract(regex)
        hit = ext[0].notna().to_numpy()
        if not hit.any():
            return
        hit_pos = np.flatnonzero(rem)[hit]
        ext_hit = ext.iloc[np.flatnonzero(hit)]
        yv = ext_hit[0].astype(np.int64).to_numpy()
        mv = ext_hit[1].astype(np.int64).to_numpy()
        dv = ext_hit[2].astype(np.int64).to_numpy()
        matched[hit_pos] = True
        cand_kind[hit_pos] = "direct"
        cand_gkey[hit_pos] = pkey
        cand_gdisp[hit_pos] = pdisp
        cand_p1[hit_pos] = yv
        cand_p2[hit_pos] = mv
        cand_p3[hit_pos] = dv
        cand_valid_direct[hit_pos] = _vectorized_valid_calendar(yv, mv, dv)

    _run_extract_year_first(_RE_YMD_DASH, "YYYY-MM-DD", "YYYY-MM-DD")
    _run_extract_year_first(_RE_YMD_SLASH, "YYYY/MM/DD", "YYYY/MM/DD")
    _run_extract_year_first(_RE_YMD_DOT, "YYYY.MM.DD", "YYYY.MM.DD")

    rem = ~matched
    if rem.any():
        sub = s_active.iloc[np.flatnonzero(rem)]
        ext = sub.str.extract(_RE_ISO_DT)
        hit = ext[0].notna().to_numpy()
        if hit.any():
            hit_pos = np.flatnonzero(rem)[hit]
            ext_hit = ext.iloc[np.flatnonzero(hit)]
            yv = ext_hit[0].astype(np.int64).to_numpy()
            mv = ext_hit[1].astype(np.int64).to_numpy()
            dv = ext_hit[2].astype(np.int64).to_numpy()
            hr = ext_hit[3].astype(np.int64).to_numpy()
            mn = ext_hit[4].astype(np.int64).to_numpy()
            sc = ext_hit[5].astype(np.int64).to_numpy()
            cal_ok = _vectorized_valid_calendar(yv, mv, dv) & (hr <= 23) & (mn <= 59) & (sc <= 59)
            matched[hit_pos] = True
            cand_kind[hit_pos] = "direct"
            is_midnight_ts = (hr == 0) & (mn == 0) & (sc == 0) & np.array(
                [isinstance(v, (pd.Timestamp, datetime)) for v in series.iloc[active_idx[hit_pos]].tolist()],
                dtype=bool,
            )
            cand_gkey[hit_pos] = np.where(is_midnight_ts, "YYYY-MM-DD", "ISO datetime")
            cand_gdisp[hit_pos] = np.where(is_midnight_ts, "YYYY-MM-DD (Excel date)", "ISO datetime")
            cand_p1[hit_pos] = yv
            cand_p2[hit_pos] = mv
            cand_p3[hit_pos] = dv
            cand_valid_direct[hit_pos] = cal_ok

    for regex, gkey in (
        (_RE_X_SLASH_X_Y, "xx/xx/YYYY"),
        (_RE_X_DASH_X_Y, "xx-xx-YYYY"),
        (_RE_X_DOT_X_Y, "xx.xx.YYYY"),
    ):
        rem = ~matched
        if not rem.any():
            break
        sub = s_active.iloc[np.flatnonzero(rem)]
        ext = sub.str.extract(regex)
        hit = ext[0].notna().to_numpy()
        if not hit.any():
            continue
        hit_pos = np.flatnonzero(rem)[hit]
        ext_hit = ext.iloc[np.flatnonzero(hit)]
        matched[hit_pos] = True
        cand_kind[hit_pos] = "ambig_xx"
        cand_gkey[hit_pos] = gkey
        cand_p1[hit_pos] = ext_hit[0].astype(np.int64).to_numpy()
        cand_p2[hit_pos] = ext_hit[1].astype(np.int64).to_numpy()
        cand_p3[hit_pos] = ext_hit[2].astype(np.int64).to_numpy()

    def _run_extract_named(regex: str, day_idx: int, mon_idx: int, yr_idx: int, mode: str) -> None:
        rem = ~matched
        if not rem.any():
            return
        sub = s_active.iloc[np.flatnonzero(rem)]
        ext = sub.str.extract(regex)
        hit = ext[0].notna().to_numpy()
        if not hit.any():
            return
        hit_pos = np.flatnonzero(rem)[hit]
        ext_hit = ext.iloc[np.flatnonzero(hit)]
        mtok_clean = ext_hit[mon_idx].astype(str).str.rstrip(".").str.lower()
        mv_series = mtok_clean.map(MONTH_NAME_MAP)
        valid_mon = mv_series.notna().to_numpy()
        if not valid_mon.any():
            return
        vm_pos = np.flatnonzero(valid_mon)
        v_pos = hit_pos[valid_mon]
        mv = mv_series.iloc[vm_pos].to_numpy(dtype=np.int64)
        yv = ext_hit[yr_idx].iloc[vm_pos].astype(np.int64).to_numpy()
        dv_ok = ext_hit[day_idx].iloc[vm_pos].astype(np.int64).to_numpy()
        is_full_word = (mtok_clean.iloc[vm_pos].str.len() > 4).to_numpy()

        if mode == "D Mon YYYY":
            gkeys = np.where(is_full_word, "D Month YYYY", "D Mon YYYY")
        elif mode == "DD-Mon-YYYY":
            gkeys = np.full(len(v_pos), "DD-Mon-YYYY", dtype=object)
        else:
            gkeys = np.where(is_full_word, "Month D, YYYY", "Mon D, YYYY")

        matched[v_pos] = True
        cand_kind[v_pos] = "direct"
        cand_gkey[v_pos] = gkeys
        cand_gdisp[v_pos] = gkeys
        cand_p1[v_pos] = yv
        cand_p2[v_pos] = mv
        cand_p3[v_pos] = dv_ok
        cand_valid_direct[v_pos] = _vectorized_valid_calendar(yv, mv, dv_ok)

    _run_extract_named(_RE_D_MON_Y, 0, 1, 2, "D Mon YYYY")
    _run_extract_named(_RE_DD_MON_Y_DASH, 0, 1, 2, "DD-Mon-YYYY")
    _run_extract_named(_RE_MON_D_Y, 1, 0, 2, "Mon D, YYYY")

    rem = ~matched
    if rem.any():
        rem_pos = np.flatnonzero(rem)
        two_yr = s_active.iloc[rem_pos].str.match(_RE_TWO_DIGIT_YR).to_numpy()
        if two_yr.any():
            ty_pos = rem_pos[two_yr]
            matched[ty_pos] = True
            cand_kind[ty_pos] = "two_digit"
            g_ty_idx = active_idx[ty_pos]
            status[g_ty_idx] = 2
            reason[g_ty_idx] = "2-digit year"
            pattern_key[g_ty_idx] = "2-digit year"
            pattern_display[g_ty_idx] = "2-digit year"

    direct_pos = np.flatnonzero(cand_kind == "direct")
    if len(direct_pos) > 0:
        g_idx = active_idx[direct_pos]
        yv = cand_p1[direct_pos]
        mv = cand_p2[direct_pos]
        dv = cand_p3[direct_pos]
        cal_ok = cand_valid_direct[direct_pos]
        pattern_key[g_idx] = cand_gkey[direct_pos]
        pattern_display[g_idx] = cand_gdisp[direct_pos]
        y_arr[g_idx] = yv
        m_arr[g_idx] = mv
        d_arr[g_idx] = dv

        ok, out_range, is_future = _evaluate_bounds(yv, mv, dv, cal_ok, min_year, max_year, is_dob, today)
        status[g_idx[ok]] = 1
        reason[g_idx[ok]] = "valid"
        status[g_idx[~cal_ok]] = 2
        reason[g_idx[~cal_ok]] = "impossible"
        status[g_idx[out_range]] = 2
        reason[g_idx[out_range]] = "year out of range"
        status[g_idx[is_future]] = 2
        reason[g_idx[is_future]] = "future date"

    group_ambiguity: dict[str, str] = {}
    ambiguity_banners: list[dict[str, Any]] = []

    for gkey, (dmy_label, mdy_label) in _AMBIG_GROUP_LABELS.items():
        grp_pos = np.flatnonzero((cand_kind == "ambig_xx") & (cand_gkey == gkey))
        if len(grp_pos) == 0:
            continue

        g_idx = active_idx[grp_pos]
        p1 = cand_p1[grp_pos]
        p2 = cand_p2[grp_pos]
        yr = cand_p3[grp_pos]

        valid_dmy = _vectorized_valid_calendar(yr, p2, p1)
        valid_mdy = _vectorized_valid_calendar(yr, p1, p2)
        dmy_only = valid_dmy & (~valid_mdy)
        mdy_only = valid_mdy & (~valid_dmy)
        both_valid = valid_dmy & valid_mdy
        impossible_both = (~valid_dmy) & (~valid_mdy)

        pattern_key[g_idx] = gkey
        choice = norm_choices.get(gkey)
        resolved_order: str | None = None

        if choice == "day_first":
            amb_state, resolved_order, disp = "resolved_day_first", "day_first", dmy_label
        elif choice == "month_first":
            amb_state, resolved_order, disp = "resolved_month_first", "month_first", mdy_label
        else:
            has_dmy = bool(dmy_only.any())
            has_mdy = bool(mdy_only.any())
            if has_dmy and not has_mdy:
                amb_state, resolved_order, disp = "resolved_day_first", "day_first", dmy_label
            elif has_mdy and not has_dmy:
                amb_state, resolved_order, disp = "resolved_month_first", "month_first", mdy_label
            elif has_dmy and has_mdy:
                amb_state, disp = "conflict", gkey
            else:
                amb_state, disp = "unresolved", gkey

        group_ambiguity[gkey] = amb_state
        pattern_display[g_idx] = disp

        if resolved_order in ("day_first", "month_first"):
            use_m = p2 if resolved_order == "day_first" else p1
            use_d = p1 if resolved_order == "day_first" else p2
            cal_ok = valid_dmy if resolved_order == "day_first" else valid_mdy
            y_arr[g_idx] = yr
            m_arr[g_idx] = use_m
            d_arr[g_idx] = use_d
            ok, out_range, is_future = _evaluate_bounds(yr, use_m, use_d, cal_ok, min_year, max_year, is_dob, today)
            status[g_idx[ok]] = 1
            reason[g_idx[ok]] = "valid"
            status[g_idx[~cal_ok]] = 2
            reason[g_idx[~cal_ok]] = "impossible"
            status[g_idx[out_range]] = 2
            reason[g_idx[out_range]] = "year out of range"
            status[g_idx[is_future]] = 2
            reason[g_idx[is_future]] = "future date"
        else:
            if impossible_both.any():
                status[g_idx[impossible_both]] = 2
                reason[g_idx[impossible_both]] = "impossible"
            diag = both_valid & (p1 == p2)
            if diag.any():
                use_m = p2[diag]
                use_d = p1[diag]
                use_y = yr[diag]
                d_idx = g_idx[diag]
                y_arr[d_idx] = use_y
                m_arr[d_idx] = use_m
                d_arr[d_idx] = use_d
                ok, out_range, is_future = _evaluate_bounds(
                    use_y, use_m, use_d, np.ones(len(d_idx), dtype=bool), min_year, max_year, is_dob, today
                )
                status[d_idx[ok]] = 1
                reason[d_idx[ok]] = "valid"
                status[d_idx[out_range]] = 2
                reason[d_idx[out_range]] = "year out of range"
                status[d_idx[is_future]] = 2
                reason[d_idx[is_future]] = "future date"
            offending = (~impossible_both) & (~diag)
            if offending.any():
                status[g_idx[offending]] = 2
                reason[g_idx[offending]] = "conflict" if amb_state == "conflict" else "ambiguous"

        if amb_state in ("unresolved", "conflict"):
            need_idx = np.flatnonzero((~impossible_both) & (p1 != p2))
            if len(need_idx) == 0:
                need_idx = np.flatnonzero(~impossible_both)
            seen_ex: list[str] = []
            dmy_ex: list[str] = []
            mdy_ex: list[str] = []
            for pos in need_idx:
                rv = str(raw_str_arr[g_idx[pos]])
                if rv not in seen_ex:
                    seen_ex.append(rv)
                    ex_yr, ex_p1, ex_p2 = int(yr[pos]), int(p1[pos]), int(p2[pos])
                    dmy_ex.append(
                        f"{rv} → {format_ymd(ex_yr, ex_p2, ex_p1, 'DD Mon YYYY')}" if valid_dmy[pos] else f"{rv} → invalid"
                    )
                    mdy_ex.append(
                        f"{rv} → {format_ymd(ex_yr, ex_p1, ex_p2, 'DD Mon YYYY')}" if valid_mdy[pos] else f"{rv} → invalid"
                    )
                if len(seen_ex) >= 3:
                    break
            if seen_ex:
                ambiguity_banners.append({
                    "pattern_key": gkey,
                    "ambiguity": amb_state,
                    "count": int(len(need_idx)),
                    "examples": seen_ex,
                    "dayfirst_label": dmy_label,
                    "monthfirst_label": mdy_label,
                    "dayfirst_examples": dmy_ex,
                    "monthfirst_examples": mdy_ex,
                })

    return {
        "n": n, "status": status, "reason": reason,
        "pattern_key": pattern_key, "pattern_display": pattern_display,
        "y": y_arr, "m": m_arr, "d": d_arr, "raw_str": raw_str_arr,
        "group_ambiguity": group_ambiguity, "ambiguity_banners": ambiguity_banners,
    }


def analyze_date_series_summary(
    series: pd.Series,
    col_name: str,
    output_format: str = DEFAULT_DATE_OUTPUT_FORMAT,
    ambiguity_choices: dict[str, str] | None = None,
    page: int = 1,
    page_size: int = 20,
    q: str = "",
    reason_filter: str = "",
) -> dict[str, Any]:
    """
    Analyze a date column and return ONLY summary counts, format groups, ambiguity banners,
    <=5 live preview samples, and paginated grouped Needs-attention items.
    NEVER returns all rows or valid rows.
    """
    if output_format not in DATE_OUTPUT_FORMATS:
        output_format = DEFAULT_DATE_OUTPUT_FORMAT

    ev = _vectorized_evaluate_series(series, col_name, ambiguity_choices=ambiguity_choices)
    n = ev["n"]
    status = ev["status"]
    reason = ev["reason"]
    pattern_key = ev["pattern_key"]
    pattern_display = ev["pattern_display"]
    y_arr = ev["y"]
    m_arr = ev["m"]
    d_arr = ev["d"]
    raw_str = ev["raw_str"]
    group_ambiguity = ev["group_ambiguity"]
    ambiguity_banners = ev["ambiguity_banners"]

    valid_parsed_mask = status == 1
    missing_mask = status == 0
    attention_mask = status == 2

    formatted = _format_ymd_arrays(y_arr, m_arr, d_arr, valid_parsed_mask, output_format)
    raw_vals_arr = raw_str.copy()
    already_target_mask = valid_parsed_mask & (raw_vals_arr == formatted.to_numpy(dtype=object))
    auto_fix_mask = valid_parsed_mask & (~already_target_mask)

    total = int(n)
    valid_count = int(already_target_mask.sum())
    auto_fixable_count = int(auto_fix_mask.sum())
    missing_count = int(missing_mask.sum())
    needs_attention_count = int(attention_mask.sum())

    group_mask = valid_parsed_mask | np.isin(reason, ["ambiguous", "conflict"])
    format_groups: list[dict[str, Any]] = []
    sample_previews: list[dict[str, Any]] = []

    if group_mask.any():
        grp_df = pd.DataFrame({
            "pos": np.flatnonzero(group_mask),
            "pdisp": pattern_display[group_mask],
            "pkey": pattern_key[group_mask],
            "raw": raw_vals_arr[group_mask],
            "ok": valid_parsed_mask[group_mask],
            "y": y_arr[group_mask],
            "m": m_arr[group_mask],
            "d": d_arr[group_mask],
        })
        counts_by_group = grp_df.groupby(["pdisp", "pkey"], sort=False).size()
        sorted_groups = sorted(counts_by_group.items(), key=lambda kv: -int(kv[1]))
        for (pdisp, pkey), cnt in sorted_groups:
            sub = grp_df[(grp_df["pdisp"] == pdisp) & (grp_df["pkey"] == pkey)]
            ex_rows = sub.drop_duplicates(subset=["raw"]).head(3)
            examples = [str(v) for v in ex_rows["raw"].tolist()]
            amb = group_ambiguity.get(pkey, "n/a")

            ex_output = ""
            ex_outputs_by_fmt: dict[str, str] = {}
            valid_sub = ex_rows[ex_rows["ok"]]
            if not valid_sub.empty:
                r0 = valid_sub.iloc[0]
                yy, mm, dd = int(r0["y"]), int(r0["m"]), int(r0["d"])
                ex_output = format_ymd(yy, mm, dd, output_format)
                for fmt in DATE_OUTPUT_FORMATS:
                    ex_outputs_by_fmt[fmt] = format_ymd(yy, mm, dd, fmt)
                if len(sample_previews) < 5:
                    sample_previews.append({
                        "before": str(r0["raw"]),
                        "pattern": str(pdisp),
                        "after": ex_output,
                        "after_by_format": ex_outputs_by_fmt,
                    })
            elif amb in ("unresolved", "conflict"):
                ex_output = "Needs order confirmation"

            format_groups.append({
                "pattern": str(pdisp),
                "pattern_key": str(pkey),
                "count": int(cnt),
                "examples": examples,
                "example_output": ex_output,
                "example_outputs_by_format": ex_outputs_by_fmt,
                "ambiguity": amb,
            })

    if len(sample_previews) < 5 and valid_parsed_mask.any():
        seen_samples = {sp["before"] for sp in sample_previews}
        pref_idx = np.flatnonzero(auto_fix_mask)
        if len(pref_idx) == 0:
            pref_idx = np.flatnonzero(valid_parsed_mask)
        for pos in pref_idx[:200]:
            rv = str(raw_vals_arr[pos])
            if rv in seen_samples:
                continue
            seen_samples.add(rv)
            yy, mm, dd = int(y_arr[pos]), int(m_arr[pos]), int(d_arr[pos])
            by_fmt = {fmt: format_ymd(yy, mm, dd, fmt) for fmt in DATE_OUTPUT_FORMATS}
            sample_previews.append({
                "before": rv,
                "pattern": str(pattern_display[pos]),
                "after": by_fmt.get(output_format, format_ymd(yy, mm, dd, output_format)),
                "after_by_format": by_fmt,
            })
            if len(sample_previews) >= 5:
                break

    reason_counts: dict[str, int] = {}
    if attention_mask.any():
        att_reasons = pd.Series(reason[attention_mask]).value_counts()
        reason_counts = {str(k): int(v) for k, v in att_reasons.items()}

    page = max(1, int(page))
    page_size = max(1, min(int(page_size), 100))
    groups_out: list[dict[str, Any]] = []
    total_groups = 0

    if attention_mask.any():
        att_pos = np.flatnonzero(attention_mask)
        att_df = pd.DataFrame({
            "pos": att_pos,
            "raw_value": raw_vals_arr[att_pos],
            "reason": reason[att_pos],
        })
        if reason_filter:
            att_df = att_df[att_df["reason"] == reason_filter]
        if q:
            q_lower = q.strip().lower()
            if q_lower:
                att_df = att_df[
                    att_df["raw_value"].astype(str).str.lower().str.contains(q_lower, regex=False)
                    | att_df["reason"].astype(str).str.lower().str.contains(q_lower, regex=False)
                ]

        if not att_df.empty:
            grouped = (
                att_df.groupby(["raw_value", "reason"], sort=False)["pos"]
                .agg(count="count")
                .reset_index()
                .sort_values(by="count", ascending=False, kind="stable")
            )
            total_groups = int(len(grouped))
            start = (page - 1) * page_size
            end = start + page_size
            page_slice = grouped.iloc[start:end]

            for _, grow in page_slice.iterrows():
                rv = grow["raw_value"]
                rsn = grow["reason"]
                matching_rows = att_df[(att_df["raw_value"] == rv) & (att_df["reason"] == rsn)]["pos"].to_numpy()
                groups_out.append({
                    "raw_value": str(rv),
                    "count": int(grow["count"]),
                    "reason": str(rsn),
                    "row_numbers": [int(p) + 1 for p in matching_rows[:20]],
                })

    return {
        "column": col_name,
        "total": total,
        "valid": valid_count,
        "auto_fixable": auto_fixable_count,
        "missing": missing_count,
        "needs_attention_count": needs_attention_count,
        "output_format": output_format,
        "default_style": DEFAULT_DATE_OUTPUT_FORMAT,
        "default_target_format": DEFAULT_DATE_OUTPUT_FORMAT,
        "styles": list(DATE_OUTPUT_FORMATS),
        "format_groups": format_groups,
        "ambiguity_banners": ambiguity_banners,
        "reason_counts": reason_counts,
        "sample_previews": sample_previews,
        "attention": {
            "page": page,
            "page_size": page_size,
            "total_groups": total_groups,
            "groups": groups_out,
        },
    }


def transform_date_series(
    series: pd.Series,
    col_name: str,
    output_format: str = DEFAULT_DATE_OUTPUT_FORMAT,
    ambiguity_choices: dict[str, str] | None = None,
    overrides: dict[str, str] | None = None,
    resolve_remaining_blank: bool = False,
) -> dict[str, Any]:
    """Execute bulk date cleaning & standardization in memory."""
    if output_format not in DATE_OUTPUT_FORMATS:
        output_format = DEFAULT_DATE_OUTPUT_FORMAT

    ev = _vectorized_evaluate_series(series, col_name, ambiguity_choices=ambiguity_choices)
    n = ev["n"]
    status = ev["status"]
    reason = ev["reason"]
    pattern_display = ev["pattern_display"]
    y_arr = ev["y"]
    m_arr = ev["m"]
    d_arr = ev["d"]
    raw_vals_arr = ev["raw_str"].copy()

    valid_parsed_mask = status == 1
    missing_mask = status == 0
    attention_mask = status == 2

    out_series = pd.Series(raw_vals_arr.copy(), index=series.index, dtype=object)
    out_series.iloc[np.flatnonzero(missing_mask)] = None

    formatted = _format_ymd_arrays(y_arr, m_arr, d_arr, valid_parsed_mask, output_format)
    formatted_arr = formatted.to_numpy(dtype=object)
    valid_pos = np.flatnonzero(valid_parsed_mask)
    if len(valid_pos) > 0:
        out_series.iloc[valid_pos] = formatted_arr[valid_pos]

    invalid_flag = np.zeros(n, dtype=bool)
    ambiguous_flag = np.zeros(n, dtype=bool)
    row_status_label = np.full(n, "kept", dtype=object)

    same_as_raw = valid_parsed_mask & (raw_vals_arr == formatted_arr)
    row_status_label[same_as_raw] = "already_valid"
    row_status_label[valid_parsed_mask & (~same_as_raw)] = "converted"
    row_status_label[missing_mask] = "missing"

    overrides = dict(overrides or {})
    if overrides.pop("__resolve_remaining__", None) == "__blank__":
        resolve_remaining_blank = True

    overridden_mask = np.zeros(n, dtype=bool)
    fixed_by_override_count = 0
    blanked_flagged_count = 0
    kept_count = 0

    if overrides and attention_mask.any():
        raw_trimmed_arr = pd.Series(raw_vals_arr, dtype=object).astype(str).str.strip().to_numpy(dtype=object)
        for raw_key, action_val in overrides.items():
            rk = str(raw_key)
            target_mask = attention_mask & (raw_vals_arr == rk)
            if not target_mask.any():
                target_mask = attention_mask & (raw_trimmed_arr == rk.strip())
            if not target_mask.any():
                continue

            pos = np.flatnonzero(target_mask)
            overridden_mask[pos] = True
            act = str(action_val)

            if act == "__blank__":
                out_series.iloc[pos] = None
                invalid_flag[pos] = True
                row_status_label[pos] = "blanked_flagged"
                blanked_flagged_count += len(pos)
            elif act == "__keep__":
                out_series.iloc[pos] = raw_vals_arr[pos]
                row_status_label[pos] = "kept"
                kept_count += len(pos)
            else:
                parsed_d, _ = parse_single_date(act, date_order="day_first")
                formatted_custom = (
                    format_ymd(parsed_d.year, parsed_d.month, parsed_d.day, output_format)
                    if parsed_d is not None else act.strip()
                )
                out_series.iloc[pos] = formatted_custom
                row_status_label[pos] = "fixed_by_override"
                fixed_by_override_count += len(pos)

    rem_att_mask = attention_mask & (~overridden_mask)
    if rem_att_mask.any():
        is_amb = rem_att_mask & np.isin(reason, ["ambiguous", "conflict"])
        is_err = rem_att_mask & (~is_amb)

        if is_amb.any():
            amb_pos = np.flatnonzero(is_amb)
            if resolve_remaining_blank:
                out_series.iloc[amb_pos] = None
                invalid_flag[amb_pos] = True
                row_status_label[amb_pos] = "blanked_flagged"
                blanked_flagged_count += len(amb_pos)
            else:
                out_series.iloc[amb_pos] = raw_vals_arr[amb_pos]
                ambiguous_flag[amb_pos] = True
                row_status_label[amb_pos] = "kept"
                kept_count += len(amb_pos)

        if is_err.any():
            err_pos = np.flatnonzero(is_err)
            out_series.iloc[err_pos] = None
            invalid_flag[err_pos] = True
            row_status_label[err_pos] = "blanked_flagged"
            blanked_flagged_count += len(err_pos)

    converted_count = int((row_status_label == "converted").sum())
    already_valid_count = int((row_status_label == "already_valid").sum())
    missing_count = int(missing_mask.sum())

    samples: list[dict[str, Any]] = []
    seen_patterns: set[str] = set()
    candidate_positions = np.concatenate([
        np.flatnonzero(row_status_label == "converted")[:500],
        np.flatnonzero(valid_parsed_mask)[:500],
        np.flatnonzero(attention_mask)[:500],
    ])
    for pos in candidate_positions:
        p = str(pattern_display[pos] or reason[pos] or "other")
        if p in seen_patterns:
            continue
        seen_patterns.add(p)
        after_v = out_series.iloc[pos]
        samples.append({
            "row_number": int(pos) + 1,
            "before": str(raw_vals_arr[pos]),
            "after": "(blank + flagged)" if after_v is None else str(after_v),
            "pattern": p,
            "status": str(row_status_label[pos]),
        })
        if len(samples) >= 10:
            break

    if len(samples) < 10:
        picked_rows = {s["row_number"] for s in samples}
        for label in ("converted", "fixed_by_override", "blanked_flagged", "kept"):
            for pos in np.flatnonzero(row_status_label == label)[:20]:
                rn = int(pos) + 1
                if rn in picked_rows:
                    continue
                picked_rows.add(rn)
                after_v = out_series.iloc[pos]
                samples.append({
                    "row_number": rn,
                    "before": str(raw_vals_arr[pos]),
                    "after": "(blank + flagged)" if after_v is None else str(after_v),
                    "pattern": str(pattern_display[pos] or reason[pos] or label),
                    "status": label,
                })
                if len(samples) >= 10:
                    break
            if len(samples) >= 10:
                break

    return {
        "series": out_series,
        "invalid_mask": pd.Series(invalid_flag, index=series.index, dtype=bool),
        "ambiguous_mask": pd.Series(ambiguous_flag, index=series.index, dtype=bool),
        "counts": {
            "converted": converted_count,
            "already_valid": already_valid_count,
            "fixed_by_override": fixed_by_override_count,
            "blanked_flagged": blanked_flagged_count,
            "kept": kept_count,
            "missing": missing_count,
            "output_format": output_format,
        },
        "samples": samples[:10],
    }


def is_date_column_fast(series: pd.Series, col_name: str, inferred_type: str = "") -> bool:
    """Fast detection of date/datetime/DOB columns without full-column slow pandas mixed parsing."""
    inf = (inferred_type or "").lower()
    if inf in ("datetime", "date", "dob"):
        return True
    if pd.api.types.is_datetime64_any_dtype(series.dtype):
        return True

    sample = series.dropna().head(150)
    if sample.empty:
        return False

    ev = _vectorized_evaluate_series(sample, col_name)
    non_missing = int((ev["status"] != 0).sum())
    if non_missing == 0:
        return False
    valid_or_ambig = int(((ev["status"] == 1) | np.isin(ev["reason"], ["ambiguous", "conflict", "impossible", "year out of range", "future date"])).sum())
    matched_pattern = int((ev["pattern_key"] != "").sum())
    ratio = matched_pattern / non_missing

    cl = str(col_name or "").lower()
    if any(k in cl for k in ("date", "dob", "timestamp", "time")):
        return ratio >= 0.35 or valid_or_ambig >= 1
    return len(sample) >= 3 and ratio >= 0.65

