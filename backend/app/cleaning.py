"""
Cleaning rules engine.

Provides automated, rule-based suggestions based on profiling reports,
and executes pipeline steps sequentially on a pandas DataFrame.
"""

from __future__ import annotations

import difflib
import math
import re
import uuid
from datetime import datetime, timezone
from typing import Any

import numpy as np
import pandas as pd


OPPOSITES: set[tuple[str, str]] = {
    ("male", "female"), ("female", "male"),
    ("active", "inactive"), ("inactive", "active"),
    ("yes", "no"), ("no", "yes"),
    ("true", "false"), ("false", "true"),
    ("pass", "fail"), ("fail", "pass"),
    ("open", "closed"), ("closed", "open"),
    ("in", "out"), ("out", "in"),
    ("on", "off"), ("off", "on"),
    ("high", "low"), ("low", "high"),
    ("good", "bad"), ("bad", "good"),
    ("m", "f"), ("f", "m"),
}

# ---------------------------------------------------------------------------
# COLUMN_TYPE_RULES — delegates to centralised validation_rules.py
# ---------------------------------------------------------------------------
# The canonical validation logic lives in validation_rules.py.
# This adapter converts ValidationIssue objects to the legacy dict format
# that the existing UI / pipeline expects (row_index, raw_value,
# suggested_value, reason).

from app.validation_rules import (
    COLUMN_VALIDATION_RULES,
    DOMAIN_RULES,
    UNITS_DICT,
    TENS_DICT,
    SCALES_DICT,
    words_to_number,
    validate_column,
    detect_semantic_type,
    validate_email as _vr_validate_email,
    validate_phone as _vr_validate_phone,
    validate_name as _vr_validate_name,
    validate_age as _vr_validate_age,
    validate_gender as _vr_validate_gender,
    validate_boolean as _vr_validate_boolean,
    validate_currency as _vr_validate_currency,
    validate_salary as _vr_validate_salary,
    validate_percentage as _vr_validate_percentage,
    validate_zipcode as _vr_validate_zipcode,
    validate_id as _vr_validate_id,
    validate_date as _vr_validate_date,
    validate_latitude as _vr_validate_latitude,
    validate_longitude as _vr_validate_longitude,
    validate_quantity as _vr_validate_quantity,
    detect_outliers_iqr,
    detect_dataset_level_issues,
    run_all_cross_column_validations,
)


def _adapt_validation_issues(issues_list) -> list[dict]:
    """Convert ValidationIssue objects to legacy flagged_values dict format."""
    return [
        {
            "row_index": i.row_index,
            "raw_value": i.raw_value,
            "suggested_value": i.suggested_value,
            "reason": i.issue,
            "confidence": i.confidence,
            "severity": i.severity,
        }
        for i in issues_list
    ]


def _make_type_adapter(validator_fn):
    """Create a COLUMN_TYPE_RULES-compatible adapter for a validation_rules validator."""
    def adapter(series: pd.Series, column_name: str) -> list[dict]:
        issues = validator_fn(series, column_name)
        return _adapt_validation_issues(issues)
    return adapter


# Registry: maps inferred_type / semantic_type → validation function.
# Each function signature: (series: pd.Series, column_name: str) -> list[dict]
# Delegates to the canonical validators in validation_rules.py.
COLUMN_TYPE_RULES: dict[str, callable] = {
    "phone": _make_type_adapter(_vr_validate_phone),
    "email": _make_type_adapter(_vr_validate_email),
    "name": _make_type_adapter(_vr_validate_name),
    "age": _make_type_adapter(_vr_validate_age),
    "gender": _make_type_adapter(_vr_validate_gender),
    "boolean": _make_type_adapter(_vr_validate_boolean),
    "currency": _make_type_adapter(_vr_validate_currency),
    "salary": _make_type_adapter(_vr_validate_salary),
    "percentage": _make_type_adapter(_vr_validate_percentage),
    "zipcode": _make_type_adapter(_vr_validate_zipcode),
    "id": _make_type_adapter(_vr_validate_id),
    "date": _make_type_adapter(_vr_validate_date),
    "latitude": _make_type_adapter(_vr_validate_latitude),
    "longitude": _make_type_adapter(_vr_validate_longitude),
    "quantity": _make_type_adapter(_vr_validate_quantity),
}

MISSING_TOKENS: set[str] = {
    "", "na", "n/a", "n.a.", "null", "none", "nan", "-", "?", "unknown", "not available", "n/d", "nil"
}


_WS_INVIS_RE = re.compile(r"[\u00a0\u200b\ufeff\u200e\u200f]")
_WS_SPACE_RE = re.compile(r"[ \t\r\n]+")
_NUM_DASH_PAIR_RE = re.compile(r"\d-\d")
_NUM_CURR_WORDS_RE = re.compile(r"(?i)\b(rs|inr|usd|eur|gbp)\.?\s*")
_NUM_CURR_SYM_RE = re.compile(r"[$€£₹¥%]")
_NUM_NONDIGIT_RE = re.compile(r"[^\d.]")
_NAME_BAD_CHAR_RE = re.compile(r"[^a-zA-Z\s.'\-]")
_NAME_SPACE_RE = re.compile(r"\s+")
_EMAIL_WS_RE = re.compile(r"\s+")
_EMAIL_MULTI_AT_RE = re.compile(r"@+")
_PHONE_ALPHA_RE = re.compile(r"[a-zA-Z]")
_PHONE_NONDIGIT_RE = re.compile(r"\D")


def normalize_whitespace_string(s: str) -> str:
    """Strip NBSP, zero-width chars, leading/trailing whitespace, and collapse inner space runs."""
    if type(s) is not str:
        s = str(s)
    s = _WS_INVIS_RE.sub("", s)
    s = _WS_SPACE_RE.sub(" ", s)
    return s.strip()


def clean_numeric_value(val: Any) -> Any:
    """Normalize numeric values by stripping currency symbols, commas, and whitespace, parsing number words."""
    if val is None:
        return None
    t = type(val)
    if t is int:
        return val
    if t is float:
        return None if math.isnan(val) else val
    if t is not str:
        if pd.isna(val):
            return None
        if isinstance(val, (int, float)):
            return val
        s = normalize_whitespace_string(str(val))
    else:
        s = normalize_whitespace_string(val)
    if not s or s.lower() in MISSING_TOKENS:
        return None

    # Check for English number words (e.g. Twenty -> 20, Ten -> 10)
    word_num = words_to_number(s)
    if word_num is not None:
        return word_num

    # Check for negative format: leading minus, negative sign, or parentheses e.g. (1,000)
    is_neg = False
    if (s.startswith("(") and s.endswith(")")) or s.startswith("-") or ("-" in s and not _NUM_DASH_PAIR_RE.search(s)):
        is_neg = True

    # Strip currency words and symbols
    s_clean = _NUM_CURR_WORDS_RE.sub("", s)
    s_clean = _NUM_CURR_SYM_RE.sub("", s_clean).strip()

    cleaned = _NUM_NONDIGIT_RE.sub("", s_clean)
    if not cleaned or cleaned == ".":
        return None
    try:
        num = float(cleaned) if "." in cleaned else int(cleaned)
        return -num if is_neg else num
    except (ValueError, TypeError):
        return cleaned


def _to_clean_numeric_series(series: pd.Series) -> pd.Series:
    """Vectorized / memoized equivalent of pd.to_numeric(series.apply(clean_numeric_value), errors='coerce')."""
    if pd.api.types.is_numeric_dtype(series.dtype) and not pd.api.types.is_bool_dtype(series.dtype):
        if isinstance(series.dtype, pd.api.extensions.ExtensionDtype):
            if series.isna().any():
                return pd.Series(series.to_numpy(dtype="float64", na_value=np.nan), index=series.index)
            if pd.api.types.is_integer_dtype(series.dtype):
                return pd.Series(series.to_numpy(dtype="int64"), index=series.index)
            return pd.Series(series.to_numpy(dtype="float64"), index=series.index)
        return pd.to_numeric(series, errors="coerce")
    cache: dict[Any, Any] = {}
    out: list[Any] = []
    for val in series.tolist():
        if val is None:
            out.append(None)
            continue
        t = type(val)
        if t is float and math.isnan(val):
            out.append(None)
            continue
        try:
            key = (t, val)
            if key in cache:
                out.append(cache[key])
            else:
                res = clean_numeric_value(val)
                cache[key] = res
                out.append(res)
        except TypeError:
            out.append(clean_numeric_value(val))
    return pd.to_numeric(pd.Series(out, index=series.index, dtype=object), errors="coerce")


DEFAULT_PHONE_COUNTRY: str = "IN"

KNOWN_DOMAIN_TYPOS: dict[str, str] = {
    "gmial.com": "gmail.com",
    "gamil.com": "gmail.com",
    "gmai.com": "gmail.com",
    "gmaill.com": "gmail.com",
    "yahooo.com": "yahoo.com",
    "yaho.com": "yahoo.com",
    "hotmial.com": "hotmail.com",
    "outlok.com": "outlook.com",
}

EMAIL_RFC_REGEX = re.compile(r"^[a-zA-Z0-9_.+'\-]+@[a-zA-Z0-9\-]+(?:\.[a-zA-Z0-9\-]+)*\.[a-zA-Z]{2,}$")

EXPLICIT_DATE_FORMATS: list[str] = [
    "%Y-%m-%d", "%Y/%m/%d", "%B %d, %Y", "%b %d, %Y",
    "%d %B %Y", "%d %b %Y", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"
]

DMY_DATE_FORMATS: list[str] = ["%d/%m/%Y", "%d-%m-%Y"]
MDY_DATE_FORMATS: list[str] = ["%m/%d/%Y", "%m-%d-%Y"]
_SLASH_OR_DASH_DMY_RE = re.compile(r"^(\d{1,2})([/-])(\d{1,2})\2(\d{4})$")


def analyze_column_date_order(series: pd.Series) -> str:
    """Detect whether dd/mm vs mm/dd dates in a column can be disambiguated.
    If any value has first part > 12 (and second <= 12) -> 'DMY'.
    If any value has second part > 12 (and first <= 12) -> 'MDY'.
    If ambiguous dd/mm vs mm/dd values exist with neither > 12 -> 'AMBIGUOUS'.
    Otherwise -> 'UNAMBIGUOUS'.
    """
    has_first_gt_12 = False
    has_second_gt_12 = False
    has_ambig_candidate = False
    for val in series.dropna():
        s = normalize_whitespace_string(str(val))
        m = _SLASH_OR_DASH_DMY_RE.match(s)
        if not m:
            continue
        p1, p2 = int(m.group(1)), int(m.group(3))
        if p1 > 12 and p2 <= 12:
            has_first_gt_12 = True
        elif p2 > 12 and p1 <= 12:
            has_second_gt_12 = True
        elif 1 <= p1 <= 12 and 1 <= p2 <= 12 and p1 != p2:
            has_ambig_candidate = True

    if has_first_gt_12 and not has_second_gt_12:
        return "DMY"
    if has_second_gt_12 and not has_first_gt_12:
        return "MDY"
    if has_ambig_candidate:
        return "AMBIGUOUS"
    return "DMY"


def clean_name_value(val: Any) -> tuple[str, bool]:
    """Clean a customer name: strip whitespace/NBSP, remove digits and symbols except ' - . and space.
    Change case ONLY if the whole value is all-lowercase or all-uppercase (-> Title Case).
    Preserve mixed-case (McDonald, O'Brien, De Silva).
    """
    if val is None or (type(val) is float and math.isnan(val)) or (type(val) is not str and pd.isna(val)):
        return "", False
    s = normalize_whitespace_string(val)
    if not s or s.lower() in MISSING_TOKENS:
        return "", False
    s_cleaned = _NAME_BAD_CHAR_RE.sub("", s)
    s_cleaned = _NAME_SPACE_RE.sub(" ", s_cleaned).strip()
    if not s_cleaned:
        return "", True
    if s_cleaned.islower() or s_cleaned.isupper():
        s_cased = s_cleaned.title()
    else:
        s_cased = s_cleaned
    return s_cased, (s_cased != str(val))


def clean_email_value(val: Any) -> tuple[str | None, str, bool]:
    """Clean email value: trim, lowercase, remove inner spaces, collapse repeated @.
    Fix known domain typos & tld typos (.con -> .com, .cmo -> .com).
    Returns (cleaned_val_or_None, status: 'valid'|'invalid'|'missing', changed: bool).
    """
    if val is None or (type(val) is float and math.isnan(val)) or (type(val) is not str and pd.isna(val)):
        return None, "missing", False
    s = normalize_whitespace_string(str(val)).lower()
    if not s or s in MISSING_TOKENS:
        return None, "missing", False
    s = _EMAIL_WS_RE.sub("", s)
    s = _EMAIL_MULTI_AT_RE.sub("@", s)
    if "@" not in s:
        return None, "invalid", True
    parts = s.split("@", 1)
    local_part, domain_part = parts[0], parts[1]
    if domain_part in KNOWN_DOMAIN_TYPOS:
        domain_part = KNOWN_DOMAIN_TYPOS[domain_part]
    elif domain_part.endswith(".con"):
        domain_part = domain_part[:-4] + ".com"
    elif domain_part.endswith(".cmo"):
        domain_part = domain_part[:-4] + ".com"
    candidate = f"{local_part}@{domain_part}"
    if not EMAIL_RFC_REGEX.match(candidate):
        return None, "invalid", True
    return candidate, "valid", (candidate != str(val))


def clean_phone_value(val: Any, default_country: str = DEFAULT_PHONE_COUNTRY) -> tuple[str | None, str, bool]:
    """Clean phone value: strip non-digits, drop 91/0 for IN, require 10 digits starting 6-9.
    Returns (cleaned_phone_or_None, status: 'valid'|'invalid'|'missing', changed: bool).
    """
    if val is None or (type(val) is float and math.isnan(val)) or (type(val) is not str and pd.isna(val)):
        return None, "missing", False
    s = normalize_whitespace_string(str(val))
    if s.endswith(".0"):
        s = s[:-2]
    if not s or s.lower() in MISSING_TOKENS:
        return None, "missing", False
    # If alphabetic characters exist, invalid
    if _PHONE_ALPHA_RE.search(s):
        return None, "invalid", True
    digits = _PHONE_NONDIGIT_RE.sub("", s)
    if default_country == "IN":
        if len(digits) == 12 and digits.startswith("91"):
            digits = digits[2:]
        elif len(digits) == 11 and digits.startswith("0"):
            digits = digits[1:]
        if len(digits) == 10 and digits[0] in ("6", "7", "8", "9"):
            return digits, "valid", (digits != str(val))
        return None, "invalid", True
    if 7 <= len(digits) <= 15:
        return digits, "valid", (digits != str(val))
    return None, "invalid", True


def parse_explicit_date(val: Any, date_order: str = "DMY") -> tuple[str | None, str, bool]:
    """Parse date with explicit format list, detect ambiguous/impossible dates and year bounds.
    Returns (formatted_or_None, status: 'valid'|'invalid'|'missing'|'ambiguous'|'suspect', changed: bool).
    """
    if val is None or pd.isna(val):
        return None, "missing", False
    if isinstance(val, (pd.Timestamp, datetime)):
        parsed_dt = val.to_pydatetime() if hasattr(val, "to_pydatetime") else val
        current_year = datetime.now().year
        out_str = parsed_dt.strftime("%Y-%m-%d")
        if parsed_dt.year < 1900 or parsed_dt.year > current_year + 5:
            return out_str, "suspect", (out_str != str(val))
        return out_str, "valid", (out_str != str(val))
    s = normalize_whitespace_string(str(val))
    if not s:
        return None, "missing", False
    if s.lower() in ("not available", "unknown", "tbd", "tba", "invalid"):
        return None, "invalid", True
    if s.lower() in MISSING_TOKENS:
        return None, "missing", False

    parsed_dt = None
    m = _SLASH_OR_DASH_DMY_RE.match(s)
    if m:
        p1, p2 = int(m.group(1)), int(m.group(3))
        if date_order == "AMBIGUOUS" and 1 <= p1 <= 12 and 1 <= p2 <= 12 and p1 != p2:
            return str(val), "ambiguous", False
        fmts_to_try = DMY_DATE_FORMATS if date_order != "MDY" else MDY_DATE_FORMATS
        for fmt in fmts_to_try:
            try:
                parsed_dt = datetime.strptime(s, fmt)
                break
            except (ValueError, TypeError):
                continue
    else:
        for fmt in EXPLICIT_DATE_FORMATS:
            try:
                parsed_dt = datetime.strptime(s, fmt)
                break
            except (ValueError, TypeError):
                continue

    if parsed_dt is None:
        return None, "invalid", True

    current_year = datetime.now().year
    if parsed_dt.year < 1900 or parsed_dt.year > current_year + 5:
        out_str = parsed_dt.strftime("%Y-%m-%d")
        return out_str, "suspect", (out_str != str(val))

    out_str = parsed_dt.strftime("%Y-%m-%d")
    return out_str, "valid", (out_str != str(val))


CATEGORY_ALIASES: dict[str, str] = {
    "bangalore": "bengaluru",
    "bombay": "mumbai",
    "madras": "chennai",
    "calcutta": "kolkata",
    "gurgaon": "gurugram",
    "mysore": "mysuru",
    "cochin": "kochi",
    "trivandrum": "thiruvananthapuram",
    "poona": "pune",
    "baroda": "vadodara",
    "benares": "varanasi",
    "banaras": "varanasi",
    "mangalore": "mangaluru",
    "hubli": "hubballi",
    "belgaum": "belagavi",
    "cawnpore": "kanpur",
    "alleppey": "alappuzha",
    "pondicherry": "puducherry",
    "orissa": "odisha",
    "uttaranchal": "uttarakhand",
}

_ANTONYM_PREFIXES: tuple[str, ...] = (
    "in", "un", "im", "il", "ir", "non", "dis", "de", "anti",
)


def is_antonym_or_prefix_pair(a: str, b: str) -> bool:
    """Return True if two strings are known opposites or negative-prefix pairs (e.g. Active/Inactive)."""
    la = re.sub(r"[^a-z0-9]", "", str(a).strip().lower())
    lb = re.sub(r"[^a-z0-9]", "", str(b).strip().lower())
    if not la or not lb or la == lb:
        return False
    if (la, lb) in OPPOSITES or (lb, la) in OPPOSITES:
        return True
    for pfx in _ANTONYM_PREFIXES:
        if (la == pfx + lb and len(lb) >= 3) or (lb == pfx + la and len(la) >= 3):
            return True
    return False


def _levenshtein_distance(a: str, b: str) -> int:
    """Exact Levenshtein edit distance (stdlib only, no extra deps)."""
    if a == b:
        return 0
    if len(a) < len(b):
        a, b = b, a
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i]
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            curr.append(min(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def _token_sort_ratio(a: str, b: str) -> float:
    """Token-sorted similarity ratio in 0..100."""
    ta = " ".join(sorted(re.findall(r"[a-z0-9]+", str(a).lower())))
    tb = " ".join(sorted(re.findall(r"[a-z0-9]+", str(b).lower())))
    if not ta or not tb:
        return 0.0
    return difflib.SequenceMatcher(None, ta, tb).ratio() * 100.0


def _normalize_cat_key(s: str) -> str:
    """Lowercase and strip all punctuation and spaces."""
    return re.sub(r"[^a-z0-9]", "", normalize_whitespace_string(str(s)).lower())


def _singularize_key(k: str) -> str:
    """Light singular/plural folding ('groceries' -> 'grocery', 'electronics' stays 'electronic' if paired)."""
    if len(k) > 4 and k.endswith("ies"):
        return k[:-3] + "y"
    if len(k) > 4 and k.endswith(("ses", "xes", "zes", "ches", "shes")):
        return k[:-2]
    if len(k) > 3 and k.endswith("s") and not k.endswith("ss"):
        return k[:-1]
    return k


def cluster_categorical_column(
    series: pd.Series, max_distinct: int = 60
) -> dict[str, Any]:
    """Deterministic 3-stage categorical clustering (rules first):
      1. Normalized key (lowercase, strip punct/spaces) + light singular/plural folding.
      2. Alias dictionary (CATEGORY_ALIASES).
      3. Fuzzy match against DOMINANT values only (target freq >= 3x source freq AND
         edit distance <= 2 or token-sort ratio >= 90 AND not antonym/prefix pair).
    Canonical form = most frequent surface form after trimming (tie -> Title Case).
    Values already equal to canonical are never touched.
    """
    non_null = series.dropna().astype(str)
    if non_null.empty:
        return {"mapping": {}, "clusters": [], "groups": [], "distinct_values": {}, "variant_confidences": {}}

    raw_counts = non_null.value_counts()
    val_counts: dict[str, int] = {
        str(k): int(v)
        for k, v in raw_counts.items()
        if normalize_whitespace_string(str(k)) and normalize_whitespace_string(str(k)).lower() not in MISSING_TOKENS
    }
    trimmed_distinct = {normalize_whitespace_string(k) for k in val_counts}
    if len(val_counts) < 2 or len(trimmed_distinct) > max_distinct:
        return {"mapping": {}, "clusters": [], "groups": [], "distinct_values": val_counts, "variant_confidences": {}}

    # Stage 1a: Group by normalized key (lowercase, strip punctuation & spaces)
    key_groups: dict[str, dict[str, Any]] = {}
    for raw_v, cnt in val_counts.items():
        nk = _normalize_cat_key(raw_v)
        if not nk:
            continue
        if nk not in key_groups:
            key_groups[nk] = {"raws": [], "count": 0, "reasons": set(), "alias_target": False}
        key_groups[nk]["raws"].append(raw_v)
        key_groups[nk]["count"] += cnt

    # Stage 1b: Light singular/plural folding across distinct normalized keys
    sing_buckets: dict[str, list[str]] = {}
    for nk in key_groups:
        sk = _singularize_key(nk)
        sing_buckets.setdefault(sk, []).append(nk)

    for sk, nks in sing_buckets.items():
        if len(nks) <= 1:
            continue
        nks_sorted = sorted(nks, key=lambda k: key_groups[k]["count"], reverse=True)
        dominant_k = nks_sorted[0]
        for other_k in nks_sorted[1:]:
            if is_antonym_or_prefix_pair(dominant_k, other_k):
                continue
            key_groups[dominant_k]["raws"].extend(key_groups[other_k]["raws"])
            key_groups[dominant_k]["count"] += key_groups[other_k]["count"]
            key_groups[dominant_k]["reasons"].add("singular/plural folding")
            del key_groups[other_k]

    # Stage 2: Alias dictionary (CATEGORY_ALIASES)
    alias_merges: list[tuple[str, str]] = []
    for nk in list(key_groups.keys()):
        if nk in CATEGORY_ALIASES:
            tgt = CATEGORY_ALIASES[nk]
            if tgt in key_groups and tgt != nk:
                alias_merges.append((nk, tgt))

    for src_k, tgt_k in alias_merges:
        if src_k in key_groups and tgt_k in key_groups:
            key_groups[tgt_k]["raws"].extend(key_groups[src_k]["raws"])
            key_groups[tgt_k]["count"] += key_groups[src_k]["count"]
            key_groups[tgt_k]["reasons"].add("alias dictionary")
            key_groups[tgt_k]["alias_target"] = True
            del key_groups[src_k]

    # Stage 3: Fuzzy match against DOMINANT values only
    # Sort keys by count descending so dominant groups are checked first
    keys_by_freq = sorted(key_groups.keys(), key=lambda k: key_groups[k]["count"], reverse=True)
    merged_keys: set[str] = set()
    for src_k in reversed(keys_by_freq):
        if src_k in merged_keys or src_k not in key_groups:
            continue
        if len(src_k) < 4:
            continue
        src_cnt = key_groups[src_k]["count"]
        src_rep = normalize_whitespace_string(key_groups[src_k]["raws"][0])
        best_tgt = None
        best_dist = 999
        best_tgt_cnt = -1

        for tgt_k in keys_by_freq:
            if tgt_k == src_k or tgt_k in merged_keys or tgt_k not in key_groups:
                continue
            if len(tgt_k) < 4:
                continue
            tgt_cnt = key_groups[tgt_k]["count"]
            # Require target frequency >= 3x source frequency
            if tgt_cnt < 3 * src_cnt:
                continue
            if is_antonym_or_prefix_pair(src_k, tgt_k):
                continue
            dist = _levenshtein_distance(src_k, tgt_k)
            tgt_rep = normalize_whitespace_string(key_groups[tgt_k]["raws"][0])
            tsr = _token_sort_ratio(src_rep, tgt_rep)
            if dist <= 2 or tsr >= 90.0:
                if dist < best_dist or (dist == best_dist and tgt_cnt > best_tgt_cnt):
                    best_dist = dist
                    best_tgt = tgt_k
                    best_tgt_cnt = tgt_cnt

        if best_tgt is not None:
            key_groups[best_tgt]["raws"].extend(key_groups[src_k]["raws"])
            key_groups[best_tgt]["count"] += key_groups[src_k]["count"]
            key_groups[best_tgt]["reasons"].add("fuzzy match to dominant value")
            del key_groups[src_k]
            merged_keys.add(src_k)

    # Pick canonical surface form for each group that has > 1 raw variant (or trimmed != raw)
    mapping: dict[str, str] = {}
    variant_confidences: dict[str, str] = {}
    clusters: list[list[str]] = []
    groups_meta: list[dict[str, Any]] = []

    for nk, g in sorted(key_groups.items(), key=lambda kv: kv[1]["count"], reverse=True):
        raws = g["raws"]
        # Count trimmed surface forms
        trimmed_counts: dict[str, int] = {}
        for rv in raws:
            tv = normalize_whitespace_string(rv)
            trimmed_counts[tv] = trimmed_counts.get(tv, 0) + val_counts.get(rv, 0)

        # If alias_target, prefer trimmed forms whose normalized key matches the target key nk
        candidate_forms = list(trimmed_counts.keys())
        if g["alias_target"]:
            target_forms = [tv for tv in candidate_forms if _normalize_cat_key(tv) == nk]
            if target_forms:
                candidate_forms = target_forms

        # Canonical = most frequent trimmed surface form; tie -> Title Case
        canonical = max(
            candidate_forms,
            key=lambda tv: (trimmed_counts[tv], 1 if tv.istitle() else 0, tv),
        )
        # If top candidates tied and none is Title Case (e.g. all lowercase vs all uppercase), use Title Case
        max_cnt = trimmed_counts[canonical]
        tied = [tv for tv in candidate_forms if trimmed_counts[tv] == max_cnt]
        if len(tied) > 1 and not canonical.istitle():
            canonical = canonical.title()

        variants = [rv for rv in raws if rv != canonical]
        if not variants:
            continue

        for rv in variants:
            mapping[rv] = canonical
            variant_confidences[rv] = "high"

        cluster_list = [canonical] + variants
        clusters.append(cluster_list)
        reason_str = ", ".join(sorted(g["reasons"])) if g["reasons"] else "normalized whitespace/case"
        groups_meta.append({
            "canonical": canonical,
            "reasoning": f"Deterministic clustering ({reason_str}) to '{canonical}'",
            "variants": [
                {"value": v, "confidence": "high", "count": int(val_counts.get(v, 0))}
                for v in ([canonical] if canonical in val_counts else []) + variants
            ],
        })

    return {
        "mapping": mapping,
        "clusters": clusters,
        "groups": groups_meta,
        "distinct_values": val_counts,
        "variant_confidences": variant_confidences,
    }


def find_near_duplicate_categories(
    series: pd.Series, cutoff: float = 0.6
) -> list[list[str]]:
    """Cluster near-duplicate text values in a Series using deterministic 3-stage rules.
    Returns a list of clusters, where each cluster is [canonical_variant, variant2, variant3, ...].
    """
    res = cluster_categorical_column(series)
    return res["clusters"]


find_near_duplicate_category_clusters = find_near_duplicate_categories


def suggest_cleaning_steps(df: pd.DataFrame, profile: dict[str, Any]) -> list[dict[str, Any]]:
    """Generate rule-based cleaning step suggestions from a dataframe and its profile report."""
    suggestions: list[dict[str, Any]] = []

    # 1. Duplicate rows check
    dup_rows = profile.get("duplicate_row_count", 0)
    if dup_rows > 0:
        suggestions.append({
            "id": str(uuid.uuid4()),
            "action": "drop_duplicates",
            "params": {},
            "description": f"Remove {dup_rows} duplicate row{'s' if dup_rows > 1 else ''}",
            "severity": "high",
        })

    # 1b. Possible duplicate rows (same non-blank email or phone with different row data — flag only, never delete)
    dedup_preview = df.drop_duplicates()
    if len(dedup_preview) >= 2:
        dup_key_cols: list[str] = []
        poss_dup_mask = pd.Series(False, index=dedup_preview.index, dtype=bool)
        for col_meta in profile.get("columns", []):
            cname = col_meta["name"]
            if cname not in dedup_preview.columns or "_flag_" in cname or cname.endswith("_outlier"):
                continue
            ctype = col_meta.get("inferred_type", "text")
            clow = cname.lower()
            is_em = (ctype == "email") or any(k in clow for k in ("email", "e-mail"))
            is_ph = (ctype == "phone") or any(k in clow for k in ("phone", "mobile", "contact"))
            if not (is_em or is_ph):
                continue
            s_vals = dedup_preview[cname].dropna().astype(str).map(normalize_whitespace_string)
            if is_em:
                s_vals = s_vals.str.replace(r"\s+", "", regex=True).str.replace(r"@+", "@", regex=True).str.lower()
            elif is_ph:
                s_vals = s_vals.map(lambda v: re.sub(r"\D", "", v[:-2] if v.endswith(".0") else v))
                s_vals = s_vals.map(lambda d: d[-10:] if len(d) == 12 and d.startswith("91") else d)
            s_vals = s_vals[(s_vals != "") & (~s_vals.str.lower().isin(MISSING_TOKENS))]
            if len(s_vals) >= 2:
                # Only treat as person-level duplicate key when column is predominantly unique (>50%)
                if (s_vals.nunique() / len(s_vals)) > 0.5:
                    dups = s_vals[s_vals.duplicated(keep=False)]
                    if not dups.empty:
                        dup_key_cols.append(cname)
                        poss_dup_mask.loc[dups.index] = True
        if dup_key_cols and poss_dup_mask.any():
            cnt = int(poss_dup_mask.sum())
            suggestions.append({
                "id": str(uuid.uuid4()),
                "action": "flag_possible_duplicates",
                "params": {"columns": dup_key_cols},
                "description": f"Flag {cnt} possible duplicate rows sharing the same {', '.join(dup_key_cols)} (no rows deleted)",
                "severity": "medium",
            })

    # 2. Column missing values, text cleanliness, fuzzy categories, and numeric validity checks
    for col in profile.get("columns", []):
        col_name = col["name"]
        if col_name not in df.columns:
            continue
        # Skip generated flag / outlier columns to guarantee idempotency (G5)
        if "_flag_" in col_name or col_name.endswith("_outlier"):
            continue

        col_series = df[col_name]
        missing_count = col.get("missing_count", 0)
        missing_pct = col.get("missing_pct", 0)
        inferred_type = col.get("inferred_type", "text")
        col_lower = col_name.lower()
        is_phone_col = (inferred_type == "phone") or any(k in col_lower for k in ("phone", "mobile", "contact"))
        is_email_col = (inferred_type == "email") or any(k in col_lower for k in ("email", "e-mail"))

        # Missing values
        # PII / unique-per-person column types must NEVER be offered
        # fill_mode/fill_mean/fill_median — doing so would fabricate a real
        # person's actual value on a row where it doesn't belong.  The only
        # valid options for these types are drop_missing (remove the row) or
        # flag_missing (leave as null).
        _PII_TYPES = {
            "email", "phone", "name", "id", "handle", "address",
            "uuid", "payment_id", "transaction_id", "product_code",
            "url", "ip_address", "filepath",
        }
        is_pii_col = is_phone_col or is_email_col or inferred_type in _PII_TYPES
        # Also catch by effective_type (which runs the full 47-type detector)
        if not is_pii_col:
            _eff = detect_semantic_type(col_series, col_name)
            if _eff in _PII_TYPES:
                is_pii_col = True

        # Exclude rows already explained by {col}_flag_invalid so reruns stay idempotent (G5)
        unexplained_missing_count = missing_count
        if missing_count > 0 and f"{col_name}_flag_invalid" in df.columns:
            _inv_mask = df[f"{col_name}_flag_invalid"].fillna(False).astype(bool)
            _cur_miss = col_series.isna() | col_series.astype(str).str.strip().str.lower().isin(MISSING_TOKENS)
            unexplained_missing_count = int((_cur_miss & (~_inv_mask)).sum())

        if unexplained_missing_count > 0:
            if missing_pct >= 50.0:
                suggestions.append({
                    "id": str(uuid.uuid4()),
                    "action": "drop_column",
                    "params": {"column": col_name},
                    "description": f"Drop column '{col_name}' ({missing_pct}% missing values)",
                    "severity": "high",
                })
            elif is_pii_col:
                # PII columns: NEVER drop rows (G2 hard gate). Leave as null and flag.
                suggestions.append({
                    "id": str(uuid.uuid4()),
                    "action": "flag_missing",
                    "params": {"column": col_name},
                    "description": (
                        f"Flag {unexplained_missing_count} missing value{'s' if unexplained_missing_count > 1 else ''} "
                        f"in '{col_name}' (unique-per-person column — row retained as null)"
                    ),
                    "severity": "medium",
                })
            elif (
                inferred_type in ("numeric", "non_negative_numeric", "identifier", "currency", "salary", "percentage", "marks", "rating", "integer", "float")
                or (col_name in df.columns and pd.api.types.is_numeric_dtype(df[col_name]))
            ):
                suggestions.append({
                    "id": str(uuid.uuid4()),
                    "action": "flag_missing",
                    "params": {"column": col_name},
                    "description": f"Flag {unexplained_missing_count} missing value{'s' if unexplained_missing_count > 1 else ''} in '{col_name}'",
                    "severity": "medium",
                })
                suggestions.append({
                    "id": str(uuid.uuid4()),
                    "action": "fill_missing",
                    "params": {"column": col_name, "strategy": "median"},
                    "description": f"Fill {unexplained_missing_count} missing value{'s' if unexplained_missing_count > 1 else ''} in '{col_name}' with median",
                    "severity": "low",
                    "recommended": False,
                })
            else:
                suggestions.append({
                    "id": str(uuid.uuid4()),
                    "action": "flag_missing",
                    "params": {"column": col_name},
                    "description": f"Flag {unexplained_missing_count} missing value{'s' if unexplained_missing_count > 1 else ''} in '{col_name}'",
                    "severity": "medium",
                })
                suggestions.append({
                    "id": str(uuid.uuid4()),
                    "action": "fill_missing",
                    "params": {"column": col_name, "strategy": "mode"},
                    "description": f"Fill {unexplained_missing_count} missing value{'s' if unexplained_missing_count > 1 else ''} in '{col_name}' with mode",
                    "severity": "low",
                    "recommended": False,
                })

        # Centralised per-type validation via COLUMN_TYPE_RULES registry.
        # Uses the full 47-type semantic detection from validation_rules.py.
        # Determines effective type for this column and runs the registered
        # validator if one exists.
        effective_type = detect_semantic_type(col_series, col_name)
        # Backward compat overrides:
        if is_phone_col:
            effective_type = "phone"
        elif is_email_col:
            effective_type = "email"

        is_coord_col = effective_type in ("latitude", "longitude")
        is_name_col = effective_type == "name"
        is_qty_col = effective_type == "quantity" or col_lower in ("quantity", "qty")
        is_amount_col = effective_type in ("currency", "salary") or col_lower in ("amount", "price", "salary", "revenue", "cost")

        rule_fn = COLUMN_TYPE_RULES.get(effective_type)
        if rule_fn is not None:
            flagged_items = rule_fn(col_series, col_name)
            if flagged_items:
                action_name = f"flag_invalid_{effective_type}"
                sample_details = ""
                raw_samples = []
                for it in flagged_items:
                    rv = it.get("raw_value")
                    if rv is None:
                        rv = it.get("value")
                    if pd.notna(rv) and str(rv).strip():
                        raw_samples.append(str(rv).strip())
                if raw_samples:
                    sample_details = f" ({', '.join(raw_samples[:4])})"
                step_params: dict[str, Any] = {"column": col_name, "flagged_count": len(flagged_items)}
                if effective_type == "date":
                    step_params["date_order"] = analyze_column_date_order(col_series)
                suggestions.append({
                    "id": str(uuid.uuid4()),
                    "action": action_name,
                    "params": step_params,
                    "description": (
                        f"Flag {len(flagged_items)} {effective_type} value"
                        f"{'s' if len(flagged_items) > 1 else ''}"
                        f" with invalid format in '{col_name}'{sample_details}"
                    ),
                    "severity": "medium",
                    "recommended": True,
                    "flagged_values": flagged_items,
                })


        cached_coerced_all: pd.Series | None = None
        # Phase 3a & 4: Non-numeric text values or formatted numbers in numeric-typed columns (excluding phone)
        if not is_phone_col and not is_email_col and (
            inferred_type in ("numeric", "non_negative_numeric", "identifier", "currency", "salary", "age", "integer", "float", "quantity", "decimal")
            or effective_type in ("numeric", "non_negative_numeric", "currency", "salary", "age", "integer", "float", "quantity", "decimal", "latitude", "longitude")
            or pd.api.types.is_numeric_dtype(col_series)
        ):
            non_null = col_series.dropna()
            if not non_null.empty:
                raw_coerced = pd.to_numeric(non_null, errors="coerce")
                raw_fails = int((non_null.notna() & raw_coerced.isna()).sum())

                coerced = _to_clean_numeric_series(non_null)
                failed_mask = non_null.notna() & coerced.isna()
                unparseable_count = int(failed_mask.sum())
                cached_coerced_all = coerced.reindex(col_series.index)

                is_stored_as_text = str(col_series.dtype) == "object" or not pd.api.types.is_numeric_dtype(col_series)

                if unparseable_count > 0:
                    suggestions.append({
                        "id": str(uuid.uuid4()),
                        "action": "coerce_numeric",
                        "params": {"column": col_name},
                        "description": f"Convert {unparseable_count} non-numeric text value{'s' if unparseable_count > 1 else ''} in '{col_name}' to NaN",
                        "severity": "high",
                    })
                elif is_stored_as_text and (inferred_type in ("numeric", "non_negative_numeric") or raw_fails > 0):
                    suggestions.append({
                        "id": str(uuid.uuid4()),
                        "action": "coerce_numeric",
                        "params": {"column": col_name},
                        "description": f"Convert '{col_name}' to numeric (strip currency symbols and commas)",
                        "severity": "medium",
                    })

        # Phase 4b: Fallback — detect currency/comma-formatted numeric columns that profiling typed as text
        # This catches columns like "Revenue" containing "₹1,500" where pd.to_numeric() alone fails,
        # causing the profiler to label them as "text" instead of "numeric".
        elif not is_phone_col and not is_email_col and (
            inferred_type in ("text", "categorical")
            and str(col_series.dtype) == "object"
        ):
            non_null = col_series.dropna()
            if len(non_null) >= 2:
                coerced_vals = _to_clean_numeric_series(non_null)
                valid_count = int(coerced_vals.notna().sum())
                # If ≥50% of non-null values become valid numbers after stripping
                # currency symbols and commas, this is a numeric column in disguise
                if valid_count >= max(2, len(non_null) * 0.5):
                    # Check that raw pd.to_numeric would actually fail on some values
                    # (otherwise there's nothing to clean and no suggestion needed)
                    raw_coerced = pd.to_numeric(non_null, errors="coerce")
                    raw_valid = int(raw_coerced.notna().sum())
                    if raw_valid < valid_count:
                        suggestions.append({
                            "id": str(uuid.uuid4()),
                            "action": "coerce_numeric",
                            "params": {"column": col_name},
                            "description": f"Convert '{col_name}' to numeric (strip currency symbols and commas)",
                            "severity": "medium",
                        })

        # Phase 3b: Negative values in numeric / non_negative_numeric columns (excluding phone & coordinates)
        if not is_phone_col and not is_email_col and not is_coord_col and (
            inferred_type in ("non_negative_numeric", "numeric", "currency", "salary", "age", "integer", "float", "quantity")
            or effective_type in ("currency", "salary", "age", "quantity")
            or pd.api.types.is_numeric_dtype(col_series)
        ):
            coerced_nums = cached_coerced_all if cached_coerced_all is not None else _to_clean_numeric_series(col_series)
            neg_mask = coerced_nums < 0
            neg_count = int(neg_mask.sum())
            if neg_count > 0:
                neg_pos = np.flatnonzero(neg_mask.to_numpy())
                idx_vals = col_series.index[neg_pos].tolist()
                raw_vals = col_series.iloc[neg_pos].tolist()
                num_vals = coerced_nums.iloc[neg_pos].tolist()
                flagged_items = []
                for idx, raw_v, num_v in zip(idx_vals, raw_vals, num_vals):
                    sugg_v = abs(num_v) if pd.notna(num_v) else 0
                    if hasattr(sugg_v, "item"):
                        sugg_v = sugg_v.item()
                    raw_out = raw_v
                    if hasattr(raw_out, "item"):
                        raw_out = raw_out.item()
                    elif not isinstance(raw_out, (int, float, str)):
                        raw_out = str(raw_out)

                    flagged_items.append({
                        "row_index": int(idx),
                        "raw_value": raw_out,
                        "suggested_value": sugg_v,
                        "reason": f"Negative value ({raw_v}) in non-negative column",
                    })
                val_previews = ", ".join(str(f["raw_value"]) for f in flagged_items[:3])
                suggestions.append({
                    "id": str(uuid.uuid4()),
                    "action": "flag_negative_values",
                    "params": {"column": col_name},
                    "description": f"Flag {neg_count} negative value{'s' if neg_count > 1 else ''} in '{col_name}': {val_previews}",
                    "severity": "medium",
                    "flagged_values": flagged_items,
                })

            # Phase 3c: Zero values in quantity columns (keep value + flag_zero)
            if is_qty_col:
                zero_mask = coerced_nums == 0
                zero_count = int(zero_mask.sum())
                if zero_count > 0:
                    suggestions.append({
                        "id": str(uuid.uuid4()),
                        "action": "flag_zero_values",
                        "params": {"column": col_name},
                        "description": f"Flag {zero_count} zero value{'s' if zero_count > 1 else ''} in '{col_name}' (value kept)",
                        "severity": "medium",
                    })

            # Phase 3d: Sentinel values in amount/salary/price columns (keep value + flag_suspect)
            if is_amount_col:
                sentinels = DOMAIN_RULES["amount"]["sentinels"]
                sentinel_mask = coerced_nums.isin(sentinels)
                sentinel_count = int(sentinel_mask.sum())
                if sentinel_count > 0:
                    suggestions.append({
                        "id": str(uuid.uuid4()),
                        "action": "flag_suspect_values",
                        "params": {"column": col_name},
                        "description": f"Flag {sentinel_count} suspect sentinel value{'s' if sentinel_count > 1 else ''} in '{col_name}' (value kept)",
                        "severity": "medium",
                    })

        # Text cleanliness checks for text/categorical columns (excluding phone)
        if not is_phone_col and (inferred_type in ("text", "categorical", "email") or str(col_series.dtype) == "object"):
            non_null_str = col_series.dropna().astype(str)
            if not non_null_str.empty:
                # 1a. Extra spaces
                space_mask = non_null_str.str.contains(r"^\s|\s$|\s{2,}", regex=True)
                space_count = int(space_mask.sum())
                if space_count > 0:
                    suggestions.append({
                        "id": str(uuid.uuid4()),
                        "action": "trim_whitespace",
                        "params": {"column": col_name},
                        "description": f"Trim leading/trailing and extra internal spaces in '{col_name}' ({space_count} value{'s' if space_count > 1 else ''})",
                        "severity": "low",
                    })

                # 1b. Deterministic 3-stage category consistency (standardize_category)
                has_category_clusters = False
                is_date_col = inferred_type in ("datetime", "date") or effective_type == "date" or any(k in col_name.lower() for k in ("date", "dob"))
                is_non_cat = is_date_col or is_name_col or is_email_col or is_phone_col or effective_type in ("id", "latitude", "longitude", "age", "quantity", "currency", "salary")
                if not is_non_cat and inferred_type not in ("numeric", "non_negative_numeric", "identifier", "email") and (
                    inferred_type in ("categorical", "text")
                    or (str(col_series.dtype) == "object" and col_series.nunique() <= 60)
                ):
                    cat_res = cluster_categorical_column(col_series, max_distinct=60)
                    mapping = cat_res["mapping"]
                    groups_meta = cat_res["groups"]
                    val_counts = cat_res["distinct_values"]
                    variant_confidences = cat_res["variant_confidences"]
                    if mapping:
                        sample_pairs = [f"'{k}' → '{v}'" for k, v in list(mapping.items())[:4]]
                        suggestions.append({
                            "id": str(uuid.uuid4()),
                            "action": "standardize_category",
                            "params": {
                                "column": col_name,
                                "mapping": mapping,
                                "distinct_values": val_counts,
                                "variant_confidences": variant_confidences,
                                "groups": groups_meta,
                            },
                            "description": f"Standardize {len(mapping)} category variant{'s' if len(mapping) > 1 else ''} in '{col_name}' ({', '.join(sample_pairs)})",
                            "severity": "medium",
                            "recommended": True,
                        })
                        has_category_clusters = True

                # 1c. Inconsistent capitalization (skip names/emails/ids/dates so mixed-case names like McDonald stay intact)
                if not is_non_cat:
                    stripped_str = non_null_str.str.strip()
                    lower_groups = stripped_str.groupby(stripped_str.str.lower()).nunique()
                    inconsistent_groups = lower_groups[lower_groups > 1]
                    if not inconsistent_groups.empty:
                        title_cnt = int(stripped_str.apply(lambda s: s.istitle()).sum())
                        lower_cnt = int(stripped_str.apply(lambda s: s.islower()).sum())
                        case_param = "title" if title_cnt >= lower_cnt else "lower"

                        suggestions.append({
                            "id": str(uuid.uuid4()),
                            "action": "normalize_case",
                            "params": {"column": col_name, "case": case_param},
                            "description": f"Normalize inconsistent capitalization in '{col_name}' ({len(inconsistent_groups)} variant group{'s' if len(inconsistent_groups) > 1 else ''})",
                            "severity": "low",
                        })

        # 3. Numeric outlier checks (excluding phone)
        if not is_phone_col:
            numeric_stats = col.get("numeric_stats")
            if numeric_stats and numeric_stats.get("outlier_count", 0) > 0:
                outlier_cnt = numeric_stats["outlier_count"]
                suggestions.append({
                    "id": str(uuid.uuid4()),
                    "action": "remove_outliers",
                    "params": {"column": col_name, "method": "iqr"},
                    "description": f"Flag {outlier_cnt} outlier{'s' if outlier_cnt > 1 else ''} in '{col_name}' with IQR method (adds '{col_name}_outlier' column)",
                    "severity": "medium",
                })

    return suggestions


CLEANING_LOG_COLUMNS: list[str] = [
    "row_id", "column", "old", "new", "rule", "confidence", "source", "timestamp"
]


def cleaning_log_to_csv_bytes(cell_log: list[dict[str, Any]]) -> bytes:
    """Serialize cell-level cleaning log rows to UTF-8 CSV bytes."""
    log_df = pd.DataFrame(cell_log, columns=CLEANING_LOG_COLUMNS)
    return log_df.to_csv(index=False).encode("utf-8")


def _find_id_column(df: pd.DataFrame) -> str | None:
    """Find the primary ID column name (e.g. Record_ID, id) for human-readable row_id logging."""
    for c in df.columns:
        cl = str(c).lower().strip()
        if cl in ("record_id", "id", "row_id", "order_id", "customer_id", "user_id"):
            return c
    return None


_STRICT_NUM_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")


def _is_null_scalar(val: Any) -> bool:
    if val is None or val is pd.NA or val is pd.NaT:
        return True
    if isinstance(val, (float, np.floating)):
        return math.isnan(float(val))
    try:
        res = pd.isna(val)
        return bool(res) if isinstance(res, (bool, np.bool_)) else False
    except Exception:
        return False


def _parse_override_numeric(val: Any) -> tuple[float | int | None, bool]:
    """Parse strict numeric or English number-word override values without stripping arbitrary text."""
    if _is_null_scalar(val):
        return None, True
    if isinstance(val, bool):
        return None, False
    if isinstance(val, (int, np.integer)):
        return int(val), False
    if isinstance(val, (float, np.floating)):
        return float(val), False
    if isinstance(val, str):
        s = normalize_whitespace_string(val)
        if not s or s.lower() in MISSING_TOKENS:
            return None, True
        if _STRICT_NUM_RE.match(s):
            return float(s), False
        word_num = words_to_number(s)
        if word_num is not None:
            return word_num, False
    return None, False


def _safe_fillna_series(series: pd.Series, fill_val: Any) -> pd.Series:
    """Fill missing values safely without raising pandas dtype TypeError."""
    if _is_null_scalar(fill_val):
        return series
    dtype = series.dtype
    if pd.api.types.is_integer_dtype(dtype):
        parsed, _ = _parse_override_numeric(fill_val)
        if parsed is not None:
            f = float(parsed)
            if math.isfinite(f) and f.is_integer():
                return series.fillna(int(f))
            if math.isfinite(f):
                target_dtype = "Float64" if str(dtype) == "Int64" else float
                return series.astype(target_dtype).fillna(f)
        return series.astype(object).fillna(fill_val)
    if pd.api.types.is_float_dtype(dtype):
        parsed, _ = _parse_override_numeric(fill_val)
        if parsed is not None:
            return series.fillna(float(parsed))
        return series.astype(object).fillna(fill_val)
    if pd.api.types.is_datetime64_any_dtype(dtype) and not isinstance(fill_val, (pd.Timestamp, datetime)):
        return series.astype(object).fillna(fill_val)
    if isinstance(dtype, pd.CategoricalDtype):
        return series.astype(object).fillna(fill_val)
    return series.fillna(fill_val)


def _safe_assign_column_values(
    df: pd.DataFrame,
    col: str,
    new_val: Any,
    row_idx: Any = None,
    mask: pd.Series | None = None,
) -> None:
    """Safely assign scalar/override value into df[col] by index or boolean mask, promoting dtype if required."""
    dtype = df[col].dtype
    parsed_num, is_missing = _parse_override_numeric(new_val)
    assign_val: Any = new_val

    if pd.api.types.is_integer_dtype(dtype):
        if is_missing:
            if str(dtype) != "Int64":
                df[col] = df[col].astype("Int64")
            assign_val = pd.NA
        elif parsed_num is not None:
            f = float(parsed_num)
            if math.isfinite(f) and f.is_integer():
                assign_val = int(f)
            elif math.isfinite(f):
                df[col] = df[col].astype("Float64" if str(dtype) == "Int64" else float)
                assign_val = f
            else:
                df[col] = df[col].astype(object)
                assign_val = new_val
        else:
            df[col] = df[col].astype(object)
            assign_val = new_val
    elif pd.api.types.is_float_dtype(dtype):
        if is_missing:
            assign_val = pd.NA if str(dtype) == "Float64" else np.nan
        elif parsed_num is not None:
            assign_val = float(parsed_num)
        else:
            df[col] = df[col].astype(object)
            assign_val = new_val
    elif pd.api.types.is_bool_dtype(dtype):
        if is_missing:
            df[col] = df[col].astype(object)
            assign_val = None
        elif not isinstance(new_val, (bool, np.bool_)):
            df[col] = df[col].astype(object)
            assign_val = new_val
    elif pd.api.types.is_datetime64_any_dtype(dtype):
        if is_missing:
            assign_val = pd.NaT
        else:
            df[col] = df[col].astype(object)
            assign_val = new_val
    elif isinstance(dtype, (pd.StringDtype, pd.CategoricalDtype)):
        df[col] = df[col].astype(object)
        assign_val = None if _is_null_scalar(new_val) else new_val
    elif _is_null_scalar(new_val):
        assign_val = None

    if row_idx is not None:
        df.at[row_idx, col] = assign_val
    elif mask is not None and mask.any():
        df.loc[mask, col] = assign_val


def collect_column_flagged_values(series: pd.Series, col_name: str) -> list[dict[str, Any]]:
    """Collect all flagged_values items for a single column (mirrors suggest_cleaning_steps)."""
    col_lower = col_name.lower()
    is_phone_col = any(k in col_lower for k in ("phone", "mobile", "contact"))
    is_email_col = any(k in col_lower for k in ("email", "e-mail"))

    effective_type = detect_semantic_type(series, col_name)
    if is_phone_col:
        effective_type = "phone"
    elif is_email_col:
        effective_type = "email"

    items: list[dict[str, Any]] = []
    rule_fn = COLUMN_TYPE_RULES.get(effective_type)
    if rule_fn is not None:
        items.extend(rule_fn(series, col_name))

    is_coord_col = effective_type in ("latitude", "longitude")
    non_neg_hints = ("age", "salary", "experience", "income", "years", "price", "amount", "cost", "quantity")
    if not is_phone_col and not is_email_col and not is_coord_col and (
        effective_type in ("currency", "salary", "age", "quantity")
        or pd.api.types.is_numeric_dtype(series)
        or any(k in col_lower for k in non_neg_hints)
    ):
        coerced_nums = _to_clean_numeric_series(series)
        neg_mask = coerced_nums < 0
        if neg_mask.any():
            neg_pos = np.flatnonzero(neg_mask.to_numpy())
            idx_vals = series.index[neg_pos].tolist()
            raw_vals = series.iloc[neg_pos].tolist()
            num_vals = coerced_nums.iloc[neg_pos].tolist()
            for idx, raw_v, num_v in zip(idx_vals, raw_vals, num_vals):
                sugg_v = abs(num_v) if pd.notna(num_v) else 0
                if hasattr(sugg_v, "item"):
                    sugg_v = sugg_v.item()
                raw_out = raw_v
                if hasattr(raw_out, "item"):
                    raw_out = raw_out.item()
                elif not isinstance(raw_out, (int, float, str)):
                    raw_out = str(raw_out)
                items.append({
                    "row_index": int(idx),
                    "raw_value": raw_out,
                    "suggested_value": sugg_v,
                    "reason": f"Negative value ({raw_v}) in non-negative column",
                })
    return items


def apply_pipeline(
    df: pd.DataFrame, steps: list[Any], copy_df: bool = True
) -> tuple[pd.DataFrame, list[dict[str, Any]]]:
    """Execute a list of cleaning steps sequentially on a DataFrame and return (cleaned_df, log).
    Also attaches cell-level audit entries to cleaned_df.attrs['cleaning_log'].
    """
    precomputed_auto_overrides: dict[str, dict[str, str]] = {}
    for st in steps:
        st_act = st.action if hasattr(st, "action") else st.get("action", "")
        st_prm = (st.params if hasattr(st, "params") else st.get("params")) or {}
        if st_act == "manual_value_override" and st_prm.get("apply_all_suggested"):
            scol = st_prm.get("column")
            if scol and scol in df.columns and scol not in precomputed_auto_overrides:
                auto_map: dict[str, str] = {}
                for fv in collect_column_flagged_values(df[scol], scol):
                    sv = fv.get("suggested_value")
                    if sv is not None and str(sv).strip() != "":
                        k = str(fv["row_index"]) if fv.get("row_index") is not None else str(fv.get("raw_value"))
                        auto_map[k] = str(sv)
                precomputed_auto_overrides[scol] = auto_map

    cleaned_df = df.copy() if copy_df else df
    original_index = df.index.copy() if not copy_df else df.index
    original_cols = set(df.columns)
    log: list[dict[str, Any]] = []
    cell_log: list[dict[str, Any]] = []
    col_date_orders: dict[str, str] = {}
    handled_date_cols: set[str] = set()
    date_preview_stats: dict[str, dict[str, Any]] = {}
    id_col = _find_id_column(cleaned_df)

    def _row_id_for(idx: Any) -> str:
        if id_col and id_col in cleaned_df.columns and idx in cleaned_df.index:
            v = cleaned_df.at[idx, id_col]
            if v is not None and not pd.isna(v) and str(v).strip():
                return str(v).strip()
        return str(idx)

    for step in steps:
        if hasattr(step, "action"):
            action = step.action
            params = step.params or {}
            description = step.description
            step_source = getattr(step, "source", None) or ("ai" if getattr(step, "ai_reason", None) else "rule")
            step_conf = getattr(step, "confidence", None)
        else:
            action = step.get("action", "")
            params = step.get("params") or {}
            description = step.get("description", "")
            step_source = step.get("source") or ("ai" if step.get("ai_reason") else "rule")
            step_conf = step.get("confidence")

        if step_conf is None:
            step_conf = 1.0 if step_source == "rule" else 0.90
        step_ts = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

        rows_before = len(cleaned_df)
        target_col = params.get("column")
        before_col_series = (
            cleaned_df[target_col].copy()
            if (target_col and target_col in cleaned_df.columns)
            else None
        )

        if action == "drop_duplicates":
            dup_mask = cleaned_df.duplicated(keep="first")
            if dup_mask.any():
                for idx in cleaned_df.index[dup_mask]:
                    cell_log.append({
                        "row_id": _row_id_for(idx),
                        "column": "(row)",
                        "old": "exact_duplicate",
                        "new": "removed",
                        "rule": "drop_duplicates",
                        "confidence": 1.0,
                        "source": step_source,
                        "timestamp": step_ts,
                    })
                cleaned_df.drop_duplicates(inplace=True)
        elif action == "drop_column":
            col = params.get("column")
            if col and col in cleaned_df.columns:
                cleaned_df.drop(columns=[col], inplace=True)
        elif action == "drop_missing":
            col = params.get("column")
            if col and col in cleaned_df.columns:
                cleaned_df.dropna(subset=[col], inplace=True)
            else:
                cleaned_df.dropna(inplace=True)
        elif action == "fill_missing":
            col = params.get("column")
            strategy = params.get("strategy", "median")
            if col and col in cleaned_df.columns:
                if strategy == "median":
                    num = pd.to_numeric(cleaned_df[col], errors="coerce")
                    num = num.mask(~np.isfinite(num.astype(float)), np.nan)
                    fill_val = num.median() if not num.dropna().empty else 0
                    cleaned_df[col] = _safe_fillna_series(cleaned_df[col], fill_val)
                elif strategy == "mean":
                    num = pd.to_numeric(cleaned_df[col], errors="coerce")
                    num = num.mask(~np.isfinite(num.astype(float)), np.nan)
                    fill_val = num.mean() if not num.dropna().empty else 0
                    cleaned_df[col] = _safe_fillna_series(cleaned_df[col], fill_val)
                elif strategy == "mode":
                    non_na_vals = cleaned_df[col].dropna()
                    if non_na_vals.empty:
                        fill_val = "Unknown"
                    else:
                        try:
                            mode_res = non_na_vals.mode()
                            fill_val = mode_res.iloc[0] if not mode_res.empty else "Unknown"
                        except TypeError:
                            # Mixed incomparable types in object column (e.g. Timestamp + str)
                            counts = non_na_vals.astype(str).value_counts()
                            fill_val = counts.index[0] if not counts.empty else "Unknown"
                    cleaned_df[col] = _safe_fillna_series(cleaned_df[col], fill_val)
                else:
                    fill_val = params.get("value", "Unknown")
                    cleaned_df[col] = _safe_fillna_series(cleaned_df[col], fill_val)
        elif action == "trim_whitespace":
            col = params.get("column")
            if col and col in cleaned_df.columns:
                non_null_mask = cleaned_df[col].notna()
                if non_null_mask.any():
                    if not pd.api.types.is_object_dtype(cleaned_df[col].dtype):
                        cleaned_df[col] = cleaned_df[col].astype(object)
                    raw_vals = cleaned_df[col].tolist()
                    mask_list = non_null_mask.tolist()
                    ws_cache: dict[Any, str] = {}
                    for i, (is_nn, val) in enumerate(zip(mask_list, raw_vals)):
                        if not is_nn:
                            continue
                        t = type(val)
                        try:
                            key = (t, val)
                            res = ws_cache.get(key)
                            if res is None:
                                res = normalize_whitespace_string(str(val))
                                ws_cache[key] = res
                            raw_vals[i] = res
                        except TypeError:
                            raw_vals[i] = normalize_whitespace_string(str(val))
                    cleaned_df[col] = pd.Series(raw_vals, index=cleaned_df.index, dtype=object)
        elif action == "flag_missing":
            col = params.get("column")
            if col and col in cleaned_df.columns:
                col_s = cleaned_df[col]
                missing_mask = col_s.isna() | col_s.astype(str).str.strip().str.lower().isin(MISSING_TOKENS)
                invalid_col = f"{col}_flag_invalid"
                if invalid_col in cleaned_df.columns:
                    missing_mask = missing_mask & (~cleaned_df[invalid_col].fillna(False).astype(bool))
                if missing_mask.any():
                    if str(cleaned_df[col].dtype) != "Int64" and pd.api.types.is_integer_dtype(cleaned_df[col].dtype):
                        cleaned_df[col] = cleaned_df[col].astype("Int64")
                    cleaned_df.loc[missing_mask, col] = None
                    cleaned_df[f"{col}_flag_missing"] = missing_mask
        elif action == "normalize_case":
            col = params.get("column")
            case = params.get("case", "title")
            if col and col in cleaned_df.columns:
                non_null_mask = cleaned_df[col].notna()
                if non_null_mask.any():
                    if not pd.api.types.is_object_dtype(cleaned_df[col].dtype):
                        cleaned_df[col] = cleaned_df[col].astype(object)
                    # When a style is applied, also strip leading/trailing whitespace and collapse internal double-spaces
                    trimmed = (
                        cleaned_df.loc[non_null_mask, col]
                        .astype(str)
                        .str.strip()
                        .str.replace(r"\s+", " ", regex=True)
                    )
                    if case == "title":
                        cleaned_df.loc[non_null_mask, col] = trimmed.str.title()
                    elif case == "lower":
                        cleaned_df.loc[non_null_mask, col] = trimmed.str.lower()
                    elif case == "upper":
                        cleaned_df.loc[non_null_mask, col] = trimmed.str.upper()
        elif action == "standardize_category":
            col = params.get("column")
            mapping = params.get("mapping", {})
            if col and col in cleaned_df.columns and mapping:
                # Phase 3: Build mapping ONCE per distinct raw value before touching any rows
                norm_map: dict[str, str] = {}
                for k, v in mapping.items():
                    k_str = str(k)
                    if k_str not in norm_map:
                        norm_map[k_str] = v
                    k_strip = k_str.strip()
                    if k_strip not in norm_map:
                        norm_map[k_strip] = v
                    k_lower = k_strip.lower()
                    if k_lower not in norm_map:
                        norm_map[k_lower] = v

                distinct_vals = cleaned_df[col].dropna().unique()
                lookup: dict[Any, Any] = {}
                for val in distinct_vals:
                    v_str = str(val)
                    v_strip = v_str.strip()
                    v_lower = v_strip.lower()
                    if v_str in mapping:
                        lookup[val] = mapping[v_str]
                    elif v_strip in mapping:
                        lookup[val] = mapping[v_strip]
                    elif v_str in norm_map:
                        lookup[val] = norm_map[v_str]
                    elif v_strip in norm_map:
                        lookup[val] = norm_map[v_strip]
                    elif v_lower in norm_map:
                        lookup[val] = norm_map[v_lower]

                if lookup:
                    cleaned_df[col] = cleaned_df[col].replace(lookup)
        elif action == "standardize_date_format":
            from app.date_engine import DEFAULT_DATE_OUTPUT_FORMAT, is_date_column_fast, transform_date_series

            col = params.get("column")
            value_map = params.get("value_map") or {}
            has_bulk_params = (
                "output_format" in params
                or "ambiguity_choices" in params
                or "overrides" in params
                or "resolve_remaining_blank" in params
                or "apply_to_all_date_columns" in params
                or not value_map
            )
            if has_bulk_params and col and col in cleaned_df.columns:
                output_format = params.get("output_format") or params.get("target_format") or DEFAULT_DATE_OUTPUT_FORMAT
                ambiguity_choices = params.get("ambiguity_choices") or {}
                overrides = params.get("overrides") or {}
                resolve_remaining_blank = bool(params.get("resolve_remaining_blank"))
                apply_to_all = bool(params.get("apply_to_all_date_columns"))

                explicit_date_cols = set()
                for st in steps:
                    st_act = st.action if hasattr(st, "action") else st.get("action")
                    st_prm = (st.params if hasattr(st, "params") else st.get("params")) or {}
                    if st_act == "standardize_date_format" and st_prm.get("column"):
                        explicit_date_cols.add(st_prm["column"])

                target_cols = [col]
                if apply_to_all:
                    for c_other in cleaned_df.columns:
                        if (
                            c_other != col
                            and c_other not in handled_date_cols
                            and c_other not in explicit_date_cols
                            and "_flag_" not in c_other
                            and not c_other.endswith("_outlier")
                            and is_date_column_fast(cleaned_df[c_other], c_other)
                        ):
                            target_cols.append(c_other)

                for tcol in target_cols:
                    tx = transform_date_series(
                        cleaned_df[tcol],
                        tcol,
                        output_format=output_format,
                        ambiguity_choices=ambiguity_choices if tcol == col else {},
                        overrides=overrides if tcol == col else {},
                        resolve_remaining_blank=resolve_remaining_blank if tcol == col else False,
                    )
                    cleaned_df[tcol] = tx["series"]
                    if tx["invalid_mask"].any():
                        inv_col = f"{tcol}_flag_invalid"
                        if inv_col in cleaned_df.columns:
                            cleaned_df[inv_col] = cleaned_df[inv_col].fillna(False).astype(bool) | tx["invalid_mask"]
                        else:
                            cleaned_df[inv_col] = tx["invalid_mask"]
                    if tx["ambiguous_mask"].any():
                        amb_col = f"{tcol}_flag_ambiguous"
                        if amb_col in cleaned_df.columns:
                            cleaned_df[amb_col] = cleaned_df[amb_col].fillna(False).astype(bool) | tx["ambiguous_mask"]
                        else:
                            cleaned_df[amb_col] = tx["ambiguous_mask"]
                    handled_date_cols.add(tcol)
                    date_preview_stats[tcol] = {"counts": tx["counts"], "samples": tx["samples"]}
            elif col and col in cleaned_df.columns and value_map:
                if col not in col_date_orders:
                    col_date_orders[col] = analyze_column_date_order(cleaned_df[col])
                if pd.api.types.is_datetime64_any_dtype(cleaned_df[col].dtype):
                    cleaned_df[col] = cleaned_df[col].astype(object)
                cleaned_df[col] = cleaned_df[col].replace(value_map)
                resilient_map = {}
                for k, v in value_map.items():
                    k_str = str(k)
                    resilient_map[k_str] = v
                    resilient_map[k_str.strip()] = v
                cleaned_df[col] = cleaned_df[col].replace(resilient_map)
        elif action == "coerce_numeric":
            col = params.get("column")
            if col and col in cleaned_df.columns:
                # Explicitly exclude phone and id columns from coerce_numeric
                col_lower = col.lower()
                is_phone = (col_lower in ("phone", "mobile", "contact_no")) or ("phone" in col_lower)
                is_id = (col_lower in ("id", "record_id", "user_id")) or ("id" in col_lower and not col_lower.endswith("_idx"))
                if not is_phone and not is_id:
                    num = _to_clean_numeric_series(cleaned_df[col])
                    num = num.mask(~np.isfinite(num.astype(float)), np.nan)
                    non_null = num.dropna()
                    if not non_null.empty and (non_null % 1 == 0).all():
                        cleaned_df[col] = num.astype("Int64")
                    else:
                        cleaned_df[col] = num
        elif action == "flag_negative_values":
            col = params.get("column")
            if col and col in cleaned_df.columns:
                num = _to_clean_numeric_series(cleaned_df[col])
                neg_mask = (num < 0).fillna(False).astype(bool)
                if neg_mask.any():
                    cleaned_df[f"{col}_flag_negative"] = neg_mask
        elif action == "flag_zero_values":
            col = params.get("column")
            if col and col in cleaned_df.columns:
                num = _to_clean_numeric_series(cleaned_df[col])
                zero_mask = (num == 0).fillna(False).astype(bool)
                if zero_mask.any():
                    cleaned_df[f"{col}_flag_zero"] = zero_mask
        elif action == "flag_suspect_values":
            col = params.get("column")
            if col and col in cleaned_df.columns:
                num = _to_clean_numeric_series(cleaned_df[col])
                sentinels = DOMAIN_RULES["amount"]["sentinels"]
                suspect_mask = num.isin(sentinels).fillna(False).astype(bool)
                if suspect_mask.any():
                    cleaned_df[f"{col}_flag_suspect"] = suspect_mask
        elif action == "flag_invalid_name":
            col = params.get("column")
            if col and col in cleaned_df.columns:
                vals = cleaned_df[col].tolist()
                n_rows = len(vals)
                inv_arr = [False] * n_rows
                any_inv = False
                any_chg = False
                memo: dict[Any, tuple[int, Any]] = {}
                for i, val in enumerate(vals):
                    if val is None or (type(val) is float and math.isnan(val)) or (type(val) is not str and pd.isna(val)):
                        continue
                    t = type(val)
                    try:
                        key = (t, val)
                        cached = memo.get(key)
                    except TypeError:
                        key = None
                        cached = None
                    if cached is None:
                        s_raw = normalize_whitespace_string(str(val))
                        if not s_raw or s_raw.lower() in MISSING_TOKENS:
                            cached = (0, val)
                        else:
                            cleaned_val, changed = clean_name_value(val)
                            if not cleaned_val:
                                cached = (1, None)
                            elif changed:
                                cached = (2, cleaned_val)
                            else:
                                cached = (0, val)
                        if key is not None:
                            memo[key] = cached
                    code, out_v = cached
                    if code == 1:
                        vals[i] = None
                        inv_arr[i] = True
                        any_inv = True
                        any_chg = True
                    elif code == 2:
                        vals[i] = out_v
                        any_chg = True
                if any_chg:
                    cleaned_df[col] = pd.Series(vals, index=cleaned_df.index, dtype=object)
                if any_inv:
                    cleaned_df[f"{col}_flag_invalid"] = pd.Series(inv_arr, index=cleaned_df.index, dtype=bool)
        elif action == "flag_invalid_email":
            col = params.get("column")
            if col and col in cleaned_df.columns:
                vals = cleaned_df[col].tolist()
                n_rows = len(vals)
                inv_arr = [False] * n_rows
                any_inv = False
                any_chg = False
                memo: dict[Any, tuple[int, Any]] = {}
                for i, val in enumerate(vals):
                    if val is None or (type(val) is float and math.isnan(val)) or (type(val) is not str and pd.isna(val)):
                        continue
                    t = type(val)
                    try:
                        key = (t, val)
                        cached = memo.get(key)
                    except TypeError:
                        key = None
                        cached = None
                    if cached is None:
                        cleaned_val, status, changed = clean_email_value(val)
                        if status == "invalid":
                            cached = (1, None)
                        elif status == "valid" and changed:
                            cached = (2, cleaned_val)
                        else:
                            cached = (0, val)
                        if key is not None:
                            memo[key] = cached
                    code, out_v = cached
                    if code == 1:
                        vals[i] = None
                        inv_arr[i] = True
                        any_inv = True
                        any_chg = True
                    elif code == 2:
                        vals[i] = out_v
                        any_chg = True
                if any_chg:
                    cleaned_df[col] = pd.Series(vals, index=cleaned_df.index, dtype=object)
                if any_inv:
                    cleaned_df[f"{col}_flag_invalid"] = pd.Series(inv_arr, index=cleaned_df.index, dtype=bool)
        elif action == "flag_invalid_phone":
            col = params.get("column")
            if col and col in cleaned_df.columns:
                if not pd.api.types.is_object_dtype(cleaned_df[col].dtype):
                    cleaned_df[col] = cleaned_df[col].astype(object)
                vals = cleaned_df[col].tolist()
                n_rows = len(vals)
                inv_arr = [False] * n_rows
                any_inv = False
                any_chg = False
                memo: dict[Any, tuple[int, Any]] = {}
                for i, val in enumerate(vals):
                    if val is None or (type(val) is float and math.isnan(val)) or (type(val) is not str and pd.isna(val)):
                        continue
                    t = type(val)
                    try:
                        key = (t, val)
                        cached = memo.get(key)
                    except TypeError:
                        key = None
                        cached = None
                    if cached is None:
                        cleaned_val, status, changed = clean_phone_value(val)
                        if status == "invalid":
                            cached = (1, None)
                        elif status == "valid" and (changed or not isinstance(val, str)):
                            cached = (2, cleaned_val)
                        else:
                            cached = (0, val)
                        if key is not None:
                            memo[key] = cached
                    code, out_v = cached
                    if code == 1:
                        vals[i] = None
                        inv_arr[i] = True
                        any_inv = True
                        any_chg = True
                    elif code == 2:
                        vals[i] = out_v
                        any_chg = True
                if any_chg:
                    cleaned_df[col] = pd.Series(vals, index=cleaned_df.index, dtype=object)
                if any_inv:
                    cleaned_df[f"{col}_flag_invalid"] = pd.Series(inv_arr, index=cleaned_df.index, dtype=bool)
        elif action == "flag_invalid_age":
            col = params.get("column")
            if col and col in cleaned_df.columns:
                min_age = DOMAIN_RULES["age"]["min"]
                max_age = DOMAIN_RULES["age"]["max"]
                vals = cleaned_df[col].tolist()
                n_rows = len(vals)
                inv_arr = [False] * n_rows
                new_vals: list[Any] = [None] * n_rows
                any_inv = False
                memo: dict[Any, tuple[bool, Any]] = {}
                for i, val in enumerate(vals):
                    if val is None or (type(val) is float and math.isnan(val)) or (type(val) is not str and pd.isna(val)):
                        continue
                    t = type(val)
                    try:
                        key = (t, val)
                        cached = memo.get(key)
                    except TypeError:
                        key = None
                        cached = None
                    if cached is None:
                        s_raw = normalize_whitespace_string(str(val))
                        if not s_raw or s_raw.lower() in MISSING_TOKENS:
                            cached = (False, None)
                        else:
                            parsed = clean_numeric_value(val)
                            try:
                                num = float(parsed)
                                if pd.isna(num) or not math.isfinite(num):
                                    raise ValueError
                                if num < min_age or num > max_age:
                                    cached = (True, None)
                                else:
                                    cached = (False, int(num) if num % 1 == 0 else num)
                            except (ValueError, TypeError):
                                cached = (True, None)
                        if key is not None:
                            memo[key] = cached
                    is_inv, out_v = cached
                    new_vals[i] = out_v
                    if is_inv:
                        inv_arr[i] = True
                        any_inv = True
                num_series = pd.to_numeric(pd.Series(new_vals, index=cleaned_df.index), errors="coerce")
                non_null = num_series.dropna()
                if not non_null.empty and (non_null % 1 == 0).all():
                    cleaned_df[col] = num_series.astype("Int64")
                else:
                    cleaned_df[col] = num_series
                if any_inv:
                    cleaned_df[f"{col}_flag_invalid"] = pd.Series(inv_arr, index=cleaned_df.index, dtype=bool)
        elif action in ("flag_invalid_currency", "flag_invalid_salary"):
            col = params.get("column")
            if col and col in cleaned_df.columns:
                sentinels = DOMAIN_RULES["amount"]["sentinels"]
                vals = cleaned_df[col].tolist()
                n_rows = len(vals)
                inv_arr = [False] * n_rows
                sus_arr = [False] * n_rows
                new_vals: list[Any] = [None] * n_rows
                any_inv = False
                any_sus = False
                changed_any = False
                memo: dict[Any, tuple[bool, bool, bool, Any]] = {}
                for i, val in enumerate(vals):
                    if val is None or (type(val) is float and math.isnan(val)) or (type(val) is not str and pd.isna(val)):
                        new_vals[i] = val
                        continue
                    t = type(val)
                    try:
                        key = (t, val)
                        cached = memo.get(key)
                    except TypeError:
                        key = None
                        cached = None
                    if cached is None:
                        s_raw = normalize_whitespace_string(str(val))
                        if not s_raw or s_raw.lower() in MISSING_TOKENS:
                            cached = (False, False, True, None)
                        else:
                            parsed = clean_numeric_value(val)
                            try:
                                num = float(parsed)
                                if pd.isna(num) or not math.isfinite(num):
                                    raise ValueError
                                if num < 0:
                                    cached = (True, False, True, None)
                                elif num in sentinels:
                                    cached = (False, True, False, val)
                                elif isinstance(val, str):
                                    cached = (False, False, True, num)
                                else:
                                    cached = (False, False, False, val)
                            except (ValueError, TypeError):
                                cached = (True, False, True, None)
                        if key is not None:
                            memo[key] = cached
                    is_inv, is_sus, chg, out_v = cached
                    new_vals[i] = out_v
                    if is_inv:
                        inv_arr[i] = True
                        any_inv = True
                    if is_sus:
                        sus_arr[i] = True
                        any_sus = True
                    if chg:
                        changed_any = True
                if changed_any:
                    cleaned_df[col] = pd.to_numeric(pd.Series(new_vals, index=cleaned_df.index), errors="coerce")
                if any_inv:
                    cleaned_df[f"{col}_flag_invalid"] = pd.Series(inv_arr, index=cleaned_df.index, dtype=bool)
                if any_sus:
                    cleaned_df[f"{col}_flag_suspect"] = pd.Series(sus_arr, index=cleaned_df.index, dtype=bool)
        elif action in ("flag_invalid_latitude", "flag_invalid_longitude"):
            col = params.get("column")
            if col and col in cleaned_df.columns:
                rule_key = "latitude" if action == "flag_invalid_latitude" else "longitude"
                min_v = DOMAIN_RULES[rule_key]["min"]
                max_v = DOMAIN_RULES[rule_key]["max"]
                vals = cleaned_df[col].tolist()
                n_rows = len(vals)
                inv_arr = [False] * n_rows
                new_vals = [None] * n_rows
                any_inv = False
                memo: dict[Any, tuple[bool, Any]] = {}
                for i, val in enumerate(vals):
                    if val is None or (type(val) is float and math.isnan(val)) or (type(val) is not str and pd.isna(val)):
                        continue
                    t = type(val)
                    try:
                        key = (t, val)
                        cached = memo.get(key)
                    except TypeError:
                        key = None
                        cached = None
                    if cached is None:
                        s_raw = normalize_whitespace_string(str(val))
                        if not s_raw:
                            cached = (False, None)
                        elif s_raw.lower() in MISSING_TOKENS:
                            cached = (s_raw.lower() in ("unknown", "not available"), None)
                        else:
                            try:
                                num = float(s_raw)
                                if pd.isna(num) or not math.isfinite(num):
                                    raise ValueError
                                if num < min_v or num > max_v:
                                    cached = (True, None)
                                else:
                                    cached = (False, num)
                            except (ValueError, TypeError):
                                cached = (True, None)
                        if key is not None:
                            memo[key] = cached
                    is_inv, out_v = cached
                    new_vals[i] = out_v
                    if is_inv:
                        inv_arr[i] = True
                        any_inv = True
                cleaned_df[col] = pd.to_numeric(pd.Series(new_vals, index=cleaned_df.index), errors="coerce")
                if any_inv:
                    cleaned_df[f"{col}_flag_invalid"] = pd.Series(inv_arr, index=cleaned_df.index, dtype=bool)
        elif action in ("flag_invalid_date", "flag_invalid_dob"):
            col = params.get("column")
            if col and col in cleaned_df.columns and col not in handled_date_cols:
                date_order = params.get("date_order") or col_date_orders.get(col) or analyze_column_date_order(cleaned_df[col])
                if pd.api.types.is_datetime64_any_dtype(cleaned_df[col].dtype):
                    cleaned_df[col] = cleaned_df[col].astype(object)
                vals = cleaned_df[col].tolist()
                n_rows = len(vals)
                inv_arr = [False] * n_rows
                amb_arr = [False] * n_rows
                sus_arr = [False] * n_rows
                any_inv = False
                any_amb = False
                any_sus = False
                any_chg = False
                memo: dict[Any, tuple[int, Any]] = {}
                for i, val in enumerate(vals):
                    if val is None or (type(val) is float and math.isnan(val)) or (type(val) is not str and pd.isna(val)):
                        continue
                    t = type(val)
                    try:
                        key = (t, val)
                        cached = memo.get(key)
                    except TypeError:
                        key = None
                        cached = None
                    if cached is None:
                        parsed_val, status, changed = parse_explicit_date(val, date_order=date_order)
                        if status == "invalid":
                            cached = (1, None)
                        elif status == "ambiguous":
                            cached = (2, val)
                        elif status == "suspect":
                            cached = (3, parsed_val if (changed and parsed_val is not None) else val)
                        elif status == "valid" and changed and parsed_val is not None:
                            cached = (4, parsed_val)
                        else:
                            cached = (0, val)
                        if key is not None:
                            memo[key] = cached
                    code, out_v = cached
                    if code == 1:
                        vals[i] = None
                        inv_arr[i] = True
                        any_inv = True
                        any_chg = True
                    elif code == 2:
                        amb_arr[i] = True
                        any_amb = True
                    elif code == 3:
                        if out_v is not val:
                            vals[i] = out_v
                            any_chg = True
                        sus_arr[i] = True
                        any_sus = True
                    elif code == 4:
                        vals[i] = out_v
                        any_chg = True
                if any_chg:
                    cleaned_df[col] = pd.Series(vals, index=cleaned_df.index, dtype=object)
                if any_inv:
                    cleaned_df[f"{col}_flag_invalid"] = pd.Series(inv_arr, index=cleaned_df.index, dtype=bool)
                if any_amb:
                    cleaned_df[f"{col}_flag_ambiguous"] = pd.Series(amb_arr, index=cleaned_df.index, dtype=bool)
                if any_sus:
                    cleaned_df[f"{col}_flag_suspect"] = pd.Series(sus_arr, index=cleaned_df.index, dtype=bool)
        elif action == "flag_invalid_quantity":
            col = params.get("column")
            if col and col in cleaned_df.columns:
                vals = cleaned_df[col].tolist()
                n_rows = len(vals)
                inv_arr = [False] * n_rows
                neg_arr = [False] * n_rows
                zero_arr = [False] * n_rows
                new_vals = [None] * n_rows
                any_inv = False
                any_neg = False
                any_zero = False
                memo: dict[Any, tuple[bool, bool, bool, Any]] = {}
                for i, val in enumerate(vals):
                    if val is None or (type(val) is float and math.isnan(val)) or (type(val) is not str and pd.isna(val)):
                        continue
                    t = type(val)
                    try:
                        key = (t, val)
                        cached = memo.get(key)
                    except TypeError:
                        key = None
                        cached = None
                    if cached is None:
                        s_raw = normalize_whitespace_string(str(val))
                        if not s_raw or s_raw.lower() in MISSING_TOKENS:
                            cached = (False, False, False, None)
                        else:
                            parsed = clean_numeric_value(val)
                            try:
                                num = float(parsed)
                                if pd.isna(num) or not math.isfinite(num):
                                    raise ValueError
                                is_neg = num < 0
                                is_zero = num == 0
                                is_frac = num % 1 != 0
                                out_v = int(num) if not is_frac else num
                                cached = (is_frac, is_neg, is_zero, out_v)
                            except (ValueError, TypeError):
                                cached = (True, False, False, None)
                        if key is not None:
                            memo[key] = cached
                    is_inv, is_neg, is_zero, out_v = cached
                    new_vals[i] = out_v
                    if is_inv:
                        inv_arr[i] = True
                        any_inv = True
                    if is_neg:
                        neg_arr[i] = True
                        any_neg = True
                    if is_zero:
                        zero_arr[i] = True
                        any_zero = True
                num_series = pd.to_numeric(pd.Series(new_vals, index=cleaned_df.index), errors="coerce")
                non_null = num_series.dropna()
                if not non_null.empty and (non_null % 1 == 0).all():
                    cleaned_df[col] = num_series.astype("Int64")
                else:
                    cleaned_df[col] = num_series
                if any_inv:
                    cleaned_df[f"{col}_flag_invalid"] = pd.Series(inv_arr, index=cleaned_df.index, dtype=bool)
                if any_neg:
                    cleaned_df[f"{col}_flag_negative"] = pd.Series(neg_arr, index=cleaned_df.index, dtype=bool)
                if any_zero:
                    cleaned_df[f"{col}_flag_zero"] = pd.Series(zero_arr, index=cleaned_df.index, dtype=bool)
        elif action == "flag_invalid_id":
            col = params.get("column")
            if col and col in cleaned_df.columns:
                if not pd.api.types.is_object_dtype(cleaned_df[col].dtype):
                    cleaned_df[col] = cleaned_df[col].astype(object)
                vals = cleaned_df[col].tolist()
                n_rows = len(vals)
                reas_arr = [False] * n_rows
                any_reas = False
                any_chg = False

                # Detect dominant ID pattern (e.g. REC-1001 -> prefix='REC-', width=4, max_num=1115)
                id_pattern_re = re.compile(r"^([A-Za-z_\-\s]*?)(\d+)$")
                prefix_counts: dict[str, int] = {}
                prefix_max: dict[str, int] = {}
                prefix_width: dict[str, int] = {}
                all_existing_ids: set[str] = set()

                for val in vals:
                    if val is None or (type(val) is float and math.isnan(val)) or (type(val) is not str and pd.isna(val)):
                        continue
                    s = normalize_whitespace_string(str(val))
                    if not s or s.lower() in MISSING_TOKENS:
                        continue
                    all_existing_ids.add(s)
                    m = id_pattern_re.match(s)
                    if m:
                        pfx, num_str = m.group(1), m.group(2)
                        num_val = int(num_str)
                        prefix_counts[pfx] = prefix_counts.get(pfx, 0) + 1
                        prefix_max[pfx] = max(prefix_max.get(pfx, 0), num_val)
                        prefix_width[pfx] = max(prefix_width.get(pfx, 0), len(num_str))

                if prefix_counts:
                    dom_prefix = max(prefix_counts, key=lambda p: prefix_counts[p])
                    next_num = prefix_max[dom_prefix] + 1
                    num_width = prefix_width[dom_prefix]
                else:
                    dom_prefix = "ID-"
                    next_num = 1
                    num_width = 4

                seen_so_far: set[str] = set()
                for i, val in enumerate(vals):
                    s = ""
                    if not (val is None or (type(val) is float and math.isnan(val)) or (type(val) is not str and pd.isna(val))):
                        s = normalize_whitespace_string(str(val))
                    is_blank = (not s) or (s.lower() in MISSING_TOKENS)
                    is_collision = (not is_blank) and (s in seen_so_far)

                    if is_blank or is_collision:
                        while True:
                            candidate = f"{dom_prefix}{str(next_num).zfill(num_width)}"
                            next_num += 1
                            if candidate not in all_existing_ids and candidate not in seen_so_far:
                                break
                        vals[i] = candidate
                        all_existing_ids.add(candidate)
                        seen_so_far.add(candidate)
                        reas_arr[i] = True
                        any_reas = True
                        any_chg = True
                    else:
                        if s != str(val):
                            vals[i] = s
                            any_chg = True
                        seen_so_far.add(s)

                if any_chg:
                    cleaned_df[col] = pd.Series(vals, index=cleaned_df.index, dtype=object)
                if any_reas:
                    cleaned_df[f"{col}_flag_reassigned"] = pd.Series(reas_arr, index=cleaned_df.index, dtype=bool)
        elif action == "flag_possible_duplicates":
            key_cols = params.get("columns") or []
            if key_cols:
                poss_mask = pd.Series(False, index=cleaned_df.index, dtype=bool)
                for cname in key_cols:
                    if cname not in cleaned_df.columns:
                        continue
                    clow = cname.lower()
                    is_em = any(k in clow for k in ("email", "e-mail"))
                    is_ph = any(k in clow for k in ("phone", "mobile", "contact"))
                    s_vals = cleaned_df[cname].dropna().astype(str).map(normalize_whitespace_string)
                    if is_em:
                        s_vals = s_vals.str.replace(r"\s+", "", regex=True).str.replace(r"@+", "@", regex=True).str.lower()
                    elif is_ph:
                        s_vals = s_vals.map(lambda v: re.sub(r"\D", "", v[:-2] if v.endswith(".0") else v))
                        s_vals = s_vals.map(lambda d: d[-10:] if len(d) == 12 and d.startswith("91") else d)
                    s_vals = s_vals[(s_vals != "") & (~s_vals.str.lower().isin(MISSING_TOKENS))]
                    if len(s_vals) >= 2 and (s_vals.nunique() / len(s_vals)) > 0.5:
                        dups = s_vals[s_vals.duplicated(keep=False)]
                        if not dups.empty:
                            poss_mask.loc[dups.index] = True
                if poss_mask.any():
                    cleaned_df["_flag_possible_duplicate"] = poss_mask
        elif action == "clip_negative_to_null":
            col = params.get("column")
            if col and col in cleaned_df.columns:
                num = _to_clean_numeric_series(cleaned_df[col])
                neg_mask = (num < 0).fillna(False)
                if neg_mask.any():
                    if str(cleaned_df[col].dtype) != "Int64" and pd.api.types.is_integer_dtype(cleaned_df[col].dtype):
                        cleaned_df[col] = cleaned_df[col].astype("Int64")
                    cleaned_df.loc[neg_mask, col] = None
        elif action == "manual_value_override":
            # Phase 6: Direct cell value overrides by row index or matching raw value
            col = params.get("column")
            user_overrides = params.get("overrides") or {}
            if params.get("apply_all_suggested") and col in precomputed_auto_overrides:
                overrides = dict(precomputed_auto_overrides[col])
                overrides.update(user_overrides)
            else:
                overrides = user_overrides

            if col and col in cleaned_df.columns and overrides:
                if len(overrides) <= 50:
                    for key, new_val in overrides.items():
                        if key in cleaned_df.index:
                            _safe_assign_column_values(cleaned_df, col, new_val, row_idx=key)
                            continue

                        try:
                            idx = int(key)
                        except (ValueError, TypeError):
                            idx = None

                        if idx is not None:
                            if idx in cleaned_df.index:
                                _safe_assign_column_values(cleaned_df, col, new_val, row_idx=idx)
                                continue
                            if idx in original_index:
                                # Row existed in original dataset (e.g. removed by drop_duplicates); never match cell values.
                                continue

                        mask = cleaned_df[col].astype(str) == str(key)
                        if mask.any():
                            _safe_assign_column_values(cleaned_df, col, new_val, mask=mask)
                else:
                    # Bulk path for large override maps (e.g. Apply All across 10k-100k rows)
                    pos_by_idx = {idx_v: pos for pos, idx_v in enumerate(cleaned_df.index.tolist())}
                    row_updates: list[tuple[int, Any]] = []
                    value_updates: list[tuple[Any, Any]] = []
                    for key, new_val in overrides.items():
                        if key in pos_by_idx:
                            row_updates.append((pos_by_idx[key], new_val))
                            continue
                        try:
                            idx = int(key)
                        except (ValueError, TypeError):
                            idx = None
                        if idx is not None:
                            if idx in pos_by_idx:
                                row_updates.append((pos_by_idx[idx], new_val))
                                continue
                            if idx in original_index:
                                continue
                        value_updates.append((key, new_val))

                    if row_updates:
                        col_dtype = cleaned_df[col].dtype
                        vals = cleaned_df[col].tolist()
                        is_int_col = pd.api.types.is_integer_dtype(col_dtype)
                        is_float_col = pd.api.types.is_float_dtype(col_dtype)
                        is_bool_col = pd.api.types.is_bool_dtype(col_dtype)
                        is_dt_col = pd.api.types.is_datetime64_any_dtype(col_dtype)
                        need_object = isinstance(col_dtype, (pd.StringDtype, pd.CategoricalDtype))
                        need_float = False
                        need_nullable_int = False

                        resolved_updates: list[tuple[int, Any]] = []
                        for pos, new_val in row_updates:
                            parsed_num, is_missing = _parse_override_numeric(new_val)
                            if is_int_col:
                                if is_missing:
                                    need_nullable_int = True
                                    resolved_updates.append((pos, pd.NA))
                                elif parsed_num is not None:
                                    f = float(parsed_num)
                                    if math.isfinite(f) and f.is_integer():
                                        resolved_updates.append((pos, int(f)))
                                    elif math.isfinite(f):
                                        need_float = True
                                        resolved_updates.append((pos, f))
                                    else:
                                        need_object = True
                                        resolved_updates.append((pos, new_val))
                                else:
                                    need_object = True
                                    resolved_updates.append((pos, new_val))
                            elif is_float_col:
                                if is_missing:
                                    resolved_updates.append((pos, pd.NA if str(col_dtype) == "Float64" else np.nan))
                                elif parsed_num is not None:
                                    resolved_updates.append((pos, float(parsed_num)))
                                else:
                                    need_object = True
                                    resolved_updates.append((pos, new_val))
                            elif is_bool_col:
                                if is_missing:
                                    need_object = True
                                    resolved_updates.append((pos, None))
                                elif not isinstance(new_val, (bool, np.bool_)):
                                    need_object = True
                                    resolved_updates.append((pos, new_val))
                                else:
                                    resolved_updates.append((pos, new_val))
                            elif is_dt_col:
                                if is_missing:
                                    resolved_updates.append((pos, pd.NaT))
                                else:
                                    need_object = True
                                    resolved_updates.append((pos, new_val))
                            else:
                                resolved_updates.append((pos, None if _is_null_scalar(new_val) else new_val))

                        for pos, out_v in resolved_updates:
                            vals[pos] = out_v

                        if need_object:
                            cleaned_df[col] = pd.Series(vals, index=cleaned_df.index, dtype=object)
                        elif is_int_col and need_float:
                            target_dt = "Float64" if str(col_dtype) == "Int64" else float
                            cleaned_df[col] = pd.Series(vals, index=cleaned_df.index, dtype=target_dt)
                        elif is_int_col and need_nullable_int:
                            cleaned_df[col] = pd.Series(vals, index=cleaned_df.index, dtype="Int64")
                        else:
                            cleaned_df[col] = pd.Series(vals, index=cleaned_df.index, dtype=col_dtype)

                    for key, new_val in value_updates:
                        mask = cleaned_df[col].astype(str) == str(key)
                        if mask.any():
                            _safe_assign_column_values(cleaned_df, col, new_val, mask=mask)
        elif action == "remove_outliers":
            # Non-destructive: add a boolean flag column instead of deleting rows.
            col = params.get("column")
            if col and col in cleaned_df.columns:
                col_lower = col.lower()
                is_phone = (col_lower in ("phone", "mobile", "contact_no")) or ("phone" in col_lower)
                if not is_phone:
                    num = _to_clean_numeric_series(cleaned_df[col])
                    non_null = num.dropna()
                    if not non_null.empty:
                        q1 = non_null.quantile(0.25)
                        q3 = non_null.quantile(0.75)
                        iqr = q3 - q1
                        lower_fence = q1 - 1.5 * iqr
                        upper_fence = q3 + 1.5 * iqr
                        outlier_mask = ((num < lower_fence) | (num > upper_fence)).fillna(False).astype(bool)
                        if outlier_mask.any():
                            cleaned_df[f"{col}_outlier"] = outlier_mask

        # Record per-cell changes for the touched column (vectorized diff for performance)
        if (
            before_col_series is not None
            and target_col in cleaned_df.columns
            and len(cleaned_df) == len(before_col_series)
        ):
            after_col_series = cleaned_df[target_col]
            both_na = before_col_series.isna() & after_col_series.isna()
            same_str = before_col_series.astype(str) == after_col_series.astype(str)
            changed_mask = ~(both_na | same_str)
            if changed_mask.any():
                chg_pos = np.flatnonzero(changed_mask.to_numpy())
                old_arr = before_col_series.iloc[chg_pos].tolist()
                new_arr = after_col_series.iloc[chg_pos].tolist()
                idx_vals = cleaned_df.index[chg_pos].tolist()
                if id_col and id_col in cleaned_df.columns:
                    raw_ids = cleaned_df[id_col].iloc[chg_pos].tolist()
                else:
                    raw_ids = [None] * len(chg_pos)
                for idx, old_v, new_v, rid_raw in zip(idx_vals, old_arr, new_arr, raw_ids):
                    if pd.notna(old_v) and pd.notna(new_v):
                        try:
                            if isinstance(old_v, (int, float)) and isinstance(new_v, (int, float)) and float(old_v) == float(new_v):
                                continue
                        except (ValueError, TypeError):
                            pass
                    rule_label = action
                    if pd.notna(old_v) and isinstance(old_v, str) and words_to_number(old_v.strip()) is not None:
                        rule_label = "number_word_to_int"
                    rid = str(rid_raw).strip() if (rid_raw is not None and not pd.isna(rid_raw) and str(rid_raw).strip()) else str(idx)
                    cell_log.append({
                        "row_id": rid,
                        "column": target_col,
                        "old": "" if pd.isna(old_v) else str(old_v),
                        "new": "" if pd.isna(new_v) else str(new_v),
                        "rule": rule_label,
                        "confidence": step_conf,
                        "source": step_source,
                        "timestamp": step_ts,
                    })

        rows_after = len(cleaned_df)
        rows_affected = max(0, rows_before - rows_after)
        del before_col_series

        log.append({
            "action": action,
            "description": description,
            "rows_before": rows_before,
            "rows_after": rows_after,
            "rows_affected": rows_affected,
        })

    # Flag hygiene: drop any newly created flag/outlier column that has 0 True values
    for c in list(cleaned_df.columns):
        if c not in original_cols and ("_flag_" in c or c.endswith("_outlier")):
            try:
                if not cleaned_df[c].fillna(False).astype(bool).any():
                    cleaned_df.drop(columns=[c], inplace=True)
            except Exception:
                pass

    cleaned_df.attrs["cleaning_log"] = cell_log
    cleaned_df.attrs["date_preview_stats"] = date_preview_stats
    return cleaned_df, log