"""
AI-powered cleaning suggestions.

Key design principles:
  - Gemini reasons about MEANING (semantic grouping), not just character similarity.
    Active/Inactive are never merged because they mean opposite things, even though
    difflib would group them due to shared characters.
  - standardize_category mappings come from Gemini's semantic analysis of ALL
    distinct values + counts (not just 5 samples).
  - Mechanical sanity checks are applied on top of Gemini's output:
      * Edit-distance check: reject variant if it differs from canonical by > 50%
        of canonical length (guards against obviously wrong groupings).
      * Large-group flag: if a group covers > 40% of column rows, mark as
        recommended=False with a review warning.
  - If ANY Gemini call fails, fall back to the difflib-based rule engine.
  - Every suggestion is validated before it reaches apply_pipeline.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import uuid
from typing import Any

import difflib
import pandas as pd

from app.cleaning import (
    suggest_cleaning_steps,
    find_near_duplicate_categories,
    cluster_categorical_column,
    is_antonym_or_prefix_pair,
)
from app.date_engine import (
    DATE_OUTPUT_FORMATS,
    DEFAULT_DATE_OUTPUT_FORMAT,
    analyze_date_series_summary,
    format_ymd,
    is_date_column_fast,
    _vectorized_evaluate_series,
)
from app.gemini_config import GEMINI_MODELS_TO_TRY

logger = logging.getLogger(__name__)

# Deterministic cache for AI semantic grouping keyed by hash of (column_name, distinct value counts)
_AI_GROUPING_CACHE: dict[str, list[dict[str, Any]]] = {}

# ---------------------------------------------------------------------------
# Allowed operations -- must match exactly what apply_pipeline() handles.
# ---------------------------------------------------------------------------
ALLOWED_OPERATIONS: set[str] = {
    "drop_duplicates",
    "drop_column",
    "drop_missing",
    "fill_missing",
    "flag_missing",
    "trim_whitespace",
    "normalize_case",
    "standardize_category",
    "standardize_date_format",
    "coerce_numeric",
    "flag_negative_values",
    "clip_negative_to_null",
    "remove_outliers",
    "manual_value_override",
    "flag_invalid_email",
    "flag_invalid_phone",
    "flag_invalid_name",
    "flag_invalid_age",
    "flag_invalid_gender",
    "flag_invalid_boolean",
    "flag_invalid_currency",
    "flag_invalid_percentage",
    "flag_invalid_zipcode",
    "flag_invalid_id",
    "flag_invalid_dob",
    "flag_invalid_date",
    "flag_invalid_time",
    "flag_invalid_datetime",
    "flag_invalid_salary",
    "flag_invalid_cgpa",
    "flag_invalid_gpa",
    "flag_invalid_marks",
    "flag_invalid_rating",
    "flag_invalid_url",
    "flag_invalid_ip_address",
    "flag_invalid_uuid",
    "flag_invalid_product_code",
    "flag_invalid_address",
    "flag_invalid_country",
    "flag_invalid_state",
    "flag_invalid_city",
    "flag_invalid_handle",
    "flag_invalid_payment_id",
    "flag_invalid_transaction_id",
    "flag_invalid_quantity",
    "flag_invalid_weight",
    "flag_invalid_height_measure",
    "flag_invalid_temperature",
    "flag_invalid_distance",
    "flag_invalid_boolean_flag",
    "flag_invalid_status",
    "flag_invalid_education",
    "flag_invalid_department",
    "flag_invalid_experience",
    "flag_invalid_time_duration",
    "flag_invalid_filepath",
    "flag_invalid_category",
    "flag_invalid_age_group",
    "flag_invalid_integer",
    "flag_invalid_decimal",
    "flag_invalid_latitude",
    "flag_invalid_longitude",
    "flag_zero_values",
    "flag_suspect_values",
    "flag_possible_duplicates",
}

ALLOWED_SEVERITIES: set[str] = {"high", "medium", "low"}

# Max fraction of column rows a single standardize_category group may cover before
# we flag it as requiring manual review (recommended=False).
_MAX_GROUP_FRACTION = 0.40

# Max ratio of edit distance to canonical length before we reject a variant pairing.
_MAX_EDIT_DISTANCE_RATIO = 0.50


# ---------------------------------------------------------------------------
# Sanity checks (mechanical, no AI trust involved)
# ---------------------------------------------------------------------------

def _edit_distance(a: str, b: str) -> int:
    """Levenshtein distance between two strings."""
    la, lb = len(a), len(b)
    dp = list(range(lb + 1))
    for i in range(1, la + 1):
        prev = dp[0]
        dp[0] = i
        for j in range(1, lb + 1):
            tmp = dp[j]
            dp[j] = prev if a[i - 1] == b[j - 1] else 1 + min(prev, dp[j], dp[j - 1])
            prev = tmp
    return dp[lb]


def _is_abbreviation_or_initial(canonical: str, variant: str) -> bool:
    """Check if variant could be an abbreviation/initial of canonical."""
    canon_l = canonical.strip().lower()
    var_l = variant.strip().lower()
    if not canon_l or not var_l:
        return False
    # Single initial (e.g. 'm' for 'male', 'f' for 'female')
    if len(var_l) == 1 and canon_l.startswith(var_l):
        return True
    # Prefix abbreviation (e.g. 'mgmt' for 'management', 'eng' for 'engineering')
    if canon_l.startswith(var_l):
        return True
    # Consonant contraction / subsequence (e.g. 'mgmt' in 'management')
    it = iter(canon_l)
    return all(ch in it for ch in var_l)


def _passes_edit_distance_check(canonical: str, variant: str, confidence: str = "high") -> bool:
    """Return True if the variant is close enough to the canonical to be plausible."""
    canon_l = canonical.strip().lower()
    var_l = variant.strip().lower()
    if canon_l == var_l:
        return True  # case-only difference, always OK
    if confidence == "low" or _is_abbreviation_or_initial(canonical, variant):
        return True
    max_allowed = max(1, int(len(canon_l) * _MAX_EDIT_DISTANCE_RATIO))
    return _edit_distance(canon_l, var_l) <= max_allowed


# ---------------------------------------------------------------------------
# Date-format standardization helpers
# ---------------------------------------------------------------------------

DATE_STYLES = list(DATE_OUTPUT_FORMATS)


def _is_datetime_column(series: pd.Series, col_meta: dict[str, Any]) -> bool:
    """Check if a column is a date/datetime column."""
    col_name = str(col_meta.get("name") or series.name or "")
    return is_date_column_fast(series, col_name, col_meta.get("inferred_type") or "")


def _format_timestamp(ts: pd.Timestamp | None, style: str) -> str:
    """Format a Timestamp into one of the supported date styles."""
    if ts is None or pd.isna(ts):
        return ""
    try:
        return format_ymd(int(ts.year), int(ts.month), int(ts.day), style)
    except Exception:
        return ""


def _analyze_date_column(series: pd.Series, col_name: str, include_items: bool = True) -> dict[str, Any]:
    """
    Analyze a date column using shared vectorized date_engine.
    Returns summary metadata (plus legacy date_items only for small direct Python callers).
    """
    summary = analyze_date_series_summary(
        series,
        col_name,
        output_format=DEFAULT_DATE_OUTPUT_FORMAT,
        page=1,
        page_size=20,
    )

    if include_items and len(series) <= 500:
        ev = _vectorized_evaluate_series(series, col_name)
        non_null_mask = ev["status"] != 0
        raw_arr = ev["raw_str"]
        counts: dict[str, int] = {}
        first_pos: dict[str, int] = {}
        for pos in range(ev["n"]):
            if non_null_mask[pos]:
                rv = str(raw_arr[pos])
                counts[rv] = counts.get(rv, 0) + 1
                if rv not in first_pos:
                    first_pos[rv] = pos

        items: list[dict[str, Any]] = []
        default_map: dict[str, str] = {}
        for rv, cnt in sorted(counts.items(), key=lambda kv: -kv[1]):
            pos = first_pos[rv]
            st = int(ev["status"][pos])
            rsn = str(ev["reason"][pos])
            amb = rsn in ("ambiguous", "conflict")
            formats: dict[str, str] = {}
            alt_formats: dict[str, str] = {}
            dayfirst_prev = None
            monthfirst_prev = None
            if st == 1:
                yy, mm, dd = int(ev["y"][pos]), int(ev["m"][pos]), int(ev["d"][pos])
                for style in DATE_OUTPUT_FORMATS:
                    formats[style] = format_ymd(yy, mm, dd, style)
                dayfirst_prev = formats.get("DD Mon YYYY")
                monthfirst_prev = dayfirst_prev
                if formats.get(DEFAULT_DATE_OUTPUT_FORMAT) and formats[DEFAULT_DATE_OUTPUT_FORMAT] != rv:
                    default_map[rv] = formats[DEFAULT_DATE_OUTPUT_FORMAT]
            elif amb:
                m_x = re.match(r"^\s*(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})\s*$", rv)
                if m_x:
                    p1, p2, yr = int(m_x.group(1)), int(m_x.group(2)), int(m_x.group(3))
                    try:
                        from datetime import date as _dt
                        d_df = _dt(yr, p2, p1)
                        dayfirst_prev = format_ymd(yr, p2, p1, "DD Mon YYYY")
                        for style in DATE_OUTPUT_FORMATS:
                            formats[style] = format_ymd(yr, p2, p1, style)
                    except ValueError:
                        pass
                    try:
                        from datetime import date as _dt
                        d_mf = _dt(yr, p1, p2)
                        monthfirst_prev = format_ymd(yr, p1, p2, "DD Mon YYYY")
                        for style in DATE_OUTPUT_FORMATS:
                            alt_formats[style] = format_ymd(yr, p1, p2, style)
                    except ValueError:
                        pass

            items.append({
                "raw": rv,
                "count": int(cnt),
                "ambiguous": amb,
                "parsed": st == 1,
                "formats": formats,
                "alt_formats": alt_formats,
                "dayfirst_preview": dayfirst_prev,
                "monthfirst_preview": monthfirst_prev,
            })

        summary["date_items"] = items
        summary["distinct_values"] = counts
        summary["default_map"] = default_map
    else:
        summary["distinct_values"] = {}
        summary["default_map"] = {}

    return summary


# ---------------------------------------------------------------------------
# Compact profile summary builder
# ---------------------------------------------------------------------------

def _build_compact_summary(profile: dict[str, Any]) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "row_count": profile.get("row_count", 0),
        "column_count": profile.get("column_count", 0),
        "duplicate_row_count": profile.get("duplicate_row_count", 0),
        "columns": [],
    }
    for col in profile.get("columns", []):
        col_entry: dict[str, Any] = {
            "name": col["name"],
            "dtype": col.get("dtype", "object"),
            "inferred_type": col.get("inferred_type", "text"),
            "missing_count": col.get("missing_count", 0),
            "missing_pct": col.get("missing_pct", 0),
            "unique_count": col.get("unique_count", 0),
            "sample_values": col.get("sample_values", []),
        }
        ns = col.get("numeric_stats")
        if ns:
            col_entry["numeric_stats"] = {
                "min": ns.get("min"),
                "max": ns.get("max"),
                "mean": ns.get("mean"),
                "outlier_count": ns.get("outlier_count", 0),
            }
        summary["columns"].append(col_entry)
    return summary


# ---------------------------------------------------------------------------
# Phase 1: AI-driven semantic grouping per categorical column
# ---------------------------------------------------------------------------

def _semantic_grouping_prompt(column_name: str, value_counts: dict[str, int]) -> str:
    vc_str = json.dumps(value_counts, indent=2)
    return f"""You are a data quality expert analysing the column "{column_name}".

Below is a dictionary of all distinct values and their occurrence counts in this column.

YOUR TASK: Group values that represent the SAME real-world concept under one canonical form.

RULES (read carefully, these are non-negotiable):
1. Values with OPPOSITE or DIFFERENT meanings MUST NEVER be grouped together.
   Examples of things that must NOT be merged:
   - Active / Inactive  (opposites)
   - Yes / No  (opposites)
   - True / False  (opposites)
   - Pass / Fail  (opposites)
   - Open / Closed  (opposites)
2. Only group values that are clearly typos, case variants, or misspellings of the SAME meaning.
   Examples of things that SHOULD be merged:
   - "Bengaluru" / "bangalore" / "BANGALORE" / "Banglore"  (same city, different spelling/case)
   - "Marketing" / "Marekting" / "MARKETING"  (same department, typo/case)
   - "active" / "ACTIVE" / "ACTVE"  (same status word, case + typo)
3. Also identify abbreviations or initials that likely represent the same category as a longer form already in the list — e.g. 'M' as an abbreviation of 'Male', 'F' of 'Female', 'Mgmt' of 'Management'. Include these as candidate variants, but mark them with a lower confidence level than exact-case/typo matches, since abbreviations can occasionally be ambiguous.
4. The canonical form should be the most common or most correctly spelled variant.
5. Include a "reasoning" field explaining why you grouped (or did not group) values.
6. If no grouping is needed (all values are semantically distinct), return an empty list [].

Return ONLY a JSON array. No markdown, no prose. Schema:
[
  {{
    "canonical": "the target value",
    "variants": [
      {{
        "value": "variant1",
        "confidence": "high"
      }},
      {{
        "value": "variant2",
        "confidence": "low"
      }}
    ],
    "reasoning": "one sentence explanation"
  }}
]

VALUE COUNTS FOR "{column_name}":
{vc_str}
"""


def _ai_semantic_grouping(
    series: pd.Series,
    column_name: str,
    client: Any,
    models_to_try: list[str],
) -> list[dict[str, Any]] | None:
    """
    Ask Gemini to semantically group values in a categorical column.
    Returns list of {canonical, variants, reasoning} dicts, or None on failure.
    """
    from google.genai import types as genai_types

    non_null = series.dropna().astype(str)
    if non_null.empty or non_null.nunique() < 2:
        return []

    # Send ONLY distinct values + counts (capped at 200, no row data)
    value_counts: dict[str, int] = non_null.value_counts().head(200).to_dict()
    # Convert numpy int64 keys/values to plain Python ints for JSON serialisation
    value_counts = {str(k): int(v) for k, v in value_counts.items()}

    # Deterministic hash cache keyed by (column_name, sorted distinct values + counts)
    cache_payload = json.dumps(
        {"col": column_name, "vc": sorted(value_counts.items())},
        sort_keys=True,
    )
    cache_key = hashlib.sha256(cache_payload.encode("utf-8")).hexdigest()
    if cache_key in _AI_GROUPING_CACHE:
        return _AI_GROUPING_CACHE[cache_key]

    prompt = _semantic_grouping_prompt(column_name, value_counts)

    last_error: Exception | None = None
    for model_name in models_to_try:
        try:
            # Define structured output schema with confidence per variant
            grouping_schema = genai_types.Schema(
                type=genai_types.Type.ARRAY,
                items=genai_types.Schema(
                    type=genai_types.Type.OBJECT,
                    properties={
                        "canonical": genai_types.Schema(type=genai_types.Type.STRING),
                        "variants": genai_types.Schema(
                            type=genai_types.Type.ARRAY,
                            items=genai_types.Schema(
                                type=genai_types.Type.OBJECT,
                                properties={
                                    "value": genai_types.Schema(type=genai_types.Type.STRING),
                                    "confidence": genai_types.Schema(
                                        type=genai_types.Type.STRING,
                                        description="Confidence: 'high' for exact-case/typos, 'low' for abbreviations/initials",
                                    ),
                                },
                                required=["value", "confidence"],
                            ),
                        ),
                        "reasoning": genai_types.Schema(type=genai_types.Type.STRING),
                    },
                    required=["canonical", "variants", "reasoning"],
                ),
            )

            response = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=genai_types.GenerateContentConfig(
                    temperature=0.0,
                    response_mime_type="application/json",
                    response_schema=grouping_schema,
                ),
            )
            groups: list[dict] = json.loads(response.text)
            if not isinstance(groups, list):
                logger.warning("Semantic grouping for %r: unexpected JSON shape", column_name)
                return None
            _AI_GROUPING_CACHE[cache_key] = groups
            return groups
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            logger.warning("Semantic grouping model %s failed for %r: %s", model_name, column_name, exc)
            continue

    logger.warning("All models failed for semantic grouping of %r: %s", column_name, last_error)
    return None  # Signals: fall back to difflib for this column


def _build_mapping_from_ai_groups(
    groups: list[dict[str, Any]],
    series: pd.Series,
    total_rows: int,
) -> tuple[dict[str, str], bool, str | None, dict[str, Any]]:
    """
    Convert AI semantic groups into a variant→canonical mapping and extra metadata.

    Returns:
        mapping:        {variant: canonical, ...}  (high-confidence defaults)
        recommended:    False if the group is suspiciously large (> 40% of rows)
        warning_desc:   Optional description override when recommended=False
        extra_info:     dict containing distinct_values, variant_confidences, and parsed groups
    """
    mapping: dict[str, str] = {}
    variant_confidences: dict[str, str] = {}
    total_mapped_rows = 0
    warning_desc: str | None = None
    recommended = True

    non_null = series.dropna().astype(str)
    value_counts = non_null.value_counts()
    distinct_values = {str(k): int(v) for k, v in value_counts.items()}

    parsed_groups = []

    for group in groups:
        canonical = str(group.get("canonical", "")).strip()
        raw_variants = group.get("variants", [])
        reasoning = str(group.get("reasoning", "")).strip()
        if not canonical or not raw_variants:
            continue

        group_mapping: dict[str, str] = {}
        group_variant_list = []

        for item in raw_variants:
            if isinstance(item, dict):
                variant = str(item.get("value", "")).strip()
                raw_conf = item.get("confidence", "high")
                if isinstance(raw_conf, (int, float)):
                    conf = "high" if float(raw_conf) >= 0.80 else "low"
                else:
                    conf = str(raw_conf).lower()
                    if conf not in ("high", "low"):
                        conf = "high"
            else:
                variant = str(item).strip()
                conf = "low" if len(variant) <= 2 and len(canonical) > 2 else "high"

            if not variant:
                continue

            if variant == canonical:
                group_variant_list.append({"value": variant, "confidence": conf, "count": int(value_counts.get(variant, 0))})
                continue  # no-op mapping

            # Antonym / negative-prefix guardrail (e.g. Active/Inactive never merge)
            if is_antonym_or_prefix_pair(canonical, variant):
                logger.warning(
                    "Rejected AI grouping: %r → %r (antonym/prefix pair)", variant, canonical
                )
                continue

            # Mechanical sanity check: reject implausible variant pairings
            if not _passes_edit_distance_check(canonical, variant, confidence=conf):
                logger.warning(
                    "Rejected AI grouping: %r → %r (edit distance too large)", variant, canonical
                )
                continue

            # Make sure the variant actually exists in the column (Gemini may hallucinate)
            if variant not in value_counts.index:
                logger.warning(
                    "Rejected AI grouping: %r not found in column (hallucinated?)", variant
                )
                continue

            variant_confidences[variant] = conf
            group_variant_list.append({"value": variant, "confidence": conf, "count": int(value_counts.get(variant, 0))})

            # High confidence mappings are applied by default; low confidence (abbreviations) are suggested for manual review
            if conf == "high":
                group_mapping[variant] = canonical
            total_mapped_rows += int(value_counts.get(variant, 0))

        mapping.update(group_mapping)
        parsed_groups.append({
            "canonical": canonical,
            "reasoning": reasoning,
            "variants": group_variant_list,
        })

    # Large-group flag: if this mapping would touch > 40% of rows, require manual review
    if total_rows > 0 and mapping and (total_mapped_rows / total_rows) > _MAX_GROUP_FRACTION:
        recommended = False
        warning_desc = (
            f"This standardization would affect {total_mapped_rows}/{total_rows} rows "
            f"({100 * total_mapped_rows / total_rows:.0f}%) — review carefully before applying."
        )

    extra_info = {
        "distinct_values": distinct_values,
        "variant_confidences": variant_confidences,
        "groups": parsed_groups,
    }

    return mapping, recommended, warning_desc, extra_info


def _fill_standardize_mapping_ai(
    df: pd.DataFrame,
    column: str,
    client: Any,
    models_to_try: list[str],
) -> tuple[dict[str, str], bool, str | None, dict[str, Any]]:
    """
    Rules-first, AI-second categorical clustering:
      1. Run deterministic 3-stage clustering (normalized key, aliases, dominant fuzzy).
      2. If Gemini is available, send ONLY remaining unresolved values to Gemini.
      3. Rules are authoritative: AI never overrides a rule mapping.
    """
    series = df[column]
    total_rows = len(df)

    # Stage 1-3: Deterministic rules first
    rule_res = cluster_categorical_column(series, max_distinct=60)
    rule_mapping = dict(rule_res.get("mapping", {}))
    rule_confs = dict(rule_res.get("variant_confidences", {}))
    rule_groups = list(rule_res.get("groups", []))
    distinct_values = dict(rule_res.get("distinct_values", {}))

    # Identify unresolved values (not already mapped by deterministic rules)
    unresolved_series = series[~series.astype(str).isin(rule_mapping.keys())]
    unresolved_distinct = unresolved_series.dropna().astype(str).nunique()

    if unresolved_distinct < 2 or unresolved_distinct > 60:
        extra_info = {
            "distinct_values": distinct_values,
            "variant_confidences": rule_confs,
            "groups": rule_groups,
        }
        return rule_mapping, True, None, extra_info

    # Stage 4: Remaining unresolved values -> Gemini
    groups = _ai_semantic_grouping(unresolved_series, column, client, models_to_try)

    if groups is None:
        logger.info("Gemini semantic grouping unavailable for %r; using deterministic rules only", column)
        extra_info = {
            "distinct_values": distinct_values,
            "variant_confidences": rule_confs,
            "groups": rule_groups,
        }
        return rule_mapping, True, None, extra_info

    ai_mapping, ai_rec, ai_warn, ai_extra = _build_mapping_from_ai_groups(groups, unresolved_series, total_rows)

    # Merge: rules are authoritative and NEVER overridden by AI
    merged_mapping = dict(ai_mapping)
    merged_mapping.update(rule_mapping)

    merged_confs = dict(ai_extra.get("variant_confidences", {}))
    merged_confs.update(rule_confs)

    merged_groups = list(rule_groups) + [
        g for g in ai_extra.get("groups", [])
        if g.get("canonical") not in {rg.get("canonical") for rg in rule_groups}
    ]

    extra_info = {
        "distinct_values": distinct_values,
        "variant_confidences": merged_confs,
        "groups": merged_groups,
    }
    return merged_mapping, ai_rec, ai_warn, extra_info


def _fill_standardize_mapping_difflib(
    df: pd.DataFrame, column: str
) -> tuple[dict[str, str], bool, str | None, dict[str, Any]]:
    """Fallback: deterministic 3-stage clustering."""
    if column not in df.columns:
        return {}, True, None, {}
    cat_res = cluster_categorical_column(df[column], max_distinct=60)
    extra_info = {
        "distinct_values": cat_res.get("distinct_values", {}),
        "variant_confidences": cat_res.get("variant_confidences", {}),
        "groups": cat_res.get("groups", []),
    }
    return cat_res.get("mapping", {}), True, None, extra_info


# ---------------------------------------------------------------------------
# Main suggestions prompt (unchanged structure, no mapping generation)
# ---------------------------------------------------------------------------

def _build_prompt(summary: dict[str, Any]) -> str:
    allowed_ops = ", ".join(sorted(ALLOWED_OPERATIONS))
    return f"""You are a data quality expert. Analyse the dataset summary below and return a JSON object (no markdown, no prose) with exactly two keys:

"suggestions": a list of per-column issue objects.
"general_notes": a list of strings for dataset-level observations (cross-column inconsistencies, suspicious patterns). Can be empty list.

Each object in "suggestions" MUST have:
  "column": the exact column name from the summary
  "issue": a short label (e.g. "missing_values", "negative_values", "mixed_case", "near_duplicate_categories", "non_numeric_in_numeric", "outliers")
  "description": a clear, specific human-readable explanation referencing actual values or statistics
  "operation": MUST be exactly one of: {allowed_ops}
  "params": a dict of parameters appropriate for the operation
  "severity": one of "high", "medium", "low"
  "reason": one sentence explaining why you chose this operation

OPERATION PARAMETER NOTES:
- fill_missing: params must include "column" (str) and "strategy" (one of "median", "mean", "mode", "value")
- normalize_case: params must include "column" (str) and "case" (one of "lower", "title", "upper")
- standardize_category: params must include only "column" (str). DO NOT include "mapping" key.
- standardize_date_format: params must include only "column" (str). DO NOT include "value_map" key.
- trim_whitespace / coerce_numeric / flag_negative_values / clip_negative_to_null / remove_outliers / drop_column / drop_missing: params must include "column" (str)
- drop_duplicates: params must be {{}}

CRITICAL RULES:
1. ONLY use operations from the allowed list. NEVER invent a new operation name.
2. Each "column" value must be the exact column name string from the summary.
3. For standardize_category, DO NOT include "mapping" in params.
4. You may suggest multiple issues for the same column if genuinely distinct problems exist.
5. For general_notes, only include genuine cross-column observations. Don't pad with filler.

DATASET SUMMARY:
{json.dumps(summary, indent=2)}
"""


def _fill_standardize_mapping(df: pd.DataFrame, column: str) -> dict[str, str]:
    """Helper alias for tests."""
    mapping, _, _, _ = _fill_standardize_mapping_difflib(df, column)
    return mapping


# ---------------------------------------------------------------------------
# Validation + enrichment
# ---------------------------------------------------------------------------

def _validate_and_enrich(
    raw: dict[str, Any],
    df: pd.DataFrame,
    mapping_cache: dict[str, dict[str, Any]],
    ai_client: Any | None = None,
    models_to_try: list[str] | None = None,
    date_cache: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    if models_to_try is None:
        models_to_try = GEMINI_MODELS_TO_TRY
    operation = raw.get("operation", "")
    column = raw.get("column", "")

    if operation not in ALLOWED_OPERATIONS:
        logger.warning("AI suggestion rejected -- unknown operation %r", operation)
        return None

    if operation != "drop_duplicates" and column not in df.columns:
        logger.warning("AI suggestion rejected -- column %r not in dataframe", column)
        return None

    params: dict[str, Any] = dict(raw.get("params") or {})
    if operation != "drop_duplicates":
        params["column"] = column

    recommended = True
    description = raw.get("description", f"Fix issue in '{column}'")

    if operation == "standardize_date_format":
        cached = date_cache.get(column) if date_cache else None
        if cached is None and column in df.columns:
            cached = _analyze_date_column(df[column], column, include_items=False)
            if date_cache is not None:
                date_cache[column] = cached

        if not cached or (not cached.get("format_groups") and cached.get("needs_attention_count", 0) == 0):
            logger.warning("standardize_date_format for %r: no date items found -- skipping", column)
            return None

        params["column"] = column
        params["output_format"] = params.get("output_format") or params.get("target_format") or cached.get("default_style", "YYYY-MM-DD")
        params["target_format"] = params["output_format"]
        params["styles"] = cached.get("styles", DATE_STYLES)

    elif operation == "standardize_category":
        # Never standardize date columns as categories
        if date_cache and column in date_cache:
            logger.info("Rejected standardize_category for date column %r", column)
            return None

        if column not in mapping_cache:
            if ai_client is not None:
                mapping, rec, warn_desc, extra_info = _fill_standardize_mapping_ai(
                    df, column, ai_client, models_to_try
                )
            else:
                mapping, rec, warn_desc, extra_info = _fill_standardize_mapping_difflib(df, column)

            mapping_cache[column] = {
                "mapping": mapping,
                "recommended": rec,
                "warn_desc": warn_desc,
                "extra_info": extra_info,
            }

        cached = mapping_cache[column]
        mapping = cached["mapping"]
        recommended = cached["recommended"]
        warn_desc = cached.get("warn_desc")
        extra_info = cached.get("extra_info", {})

        params["mapping"] = mapping
        params["distinct_values"] = extra_info.get("distinct_values", {})
        params["variant_confidences"] = extra_info.get("variant_confidences", {})
        params["groups"] = extra_info.get("groups", [])

        # If there are no groups / distinct variants, skip
        if not mapping and not extra_info.get("groups"):
            logger.warning("standardize_category for %r: no clusters found -- skipping", column)
            return None

        if not recommended and warn_desc:
            description = warn_desc

    col_lower = column.lower()
    is_phone = (col_lower in ("phone", "mobile", "contact_no")) or ("phone" in col_lower)
    is_email = (col_lower in ("email", "e-mail", "mail")) or ("email" in col_lower)
    if is_phone and operation in ("coerce_numeric", "flag_negative_values", "clip_negative_to_null", "remove_outliers"):
        logger.info("Rejected numeric operation %r for phone column %r", operation, column)
        return None

    # Block fill_missing with mode/mean/median for PII / unique-per-person columns.
    # Filling an email column with the mode would copy a real person's actual email
    # to rows where it doesn't belong — factually false data.
    _PII_TYPES = {
        "email", "phone", "name", "id", "handle", "address",
        "uuid", "payment_id", "transaction_id", "product_code",
        "url", "ip_address", "filepath",
    }
    if operation == "fill_missing" and column in df.columns:
        strategy = (raw.get("params") or {}).get("strategy", "")
        if strategy in ("mode", "mean", "median"):
            is_pii = is_phone or is_email
            if not is_pii:
                # Check by inferred name hints
                from app.validation_rules import detect_semantic_type
                eff_type = detect_semantic_type(df[column], column)
                if eff_type in _PII_TYPES:
                    is_pii = True
            if is_pii:
                logger.info(
                    "Rejected fill_missing(strategy=%r) for PII column %r — "
                    "would fabricate real values",
                    strategy, column,
                )
                return None

    if operation == "manual_value_override":
        params["overrides"] = params.get("overrides", {})

    severity = raw.get("severity", "medium")
    if severity not in ALLOWED_SEVERITIES:
        severity = "medium"

    result = {
        "id": str(uuid.uuid4()),
        "action": operation,
        "params": params,
        "description": description,
        "severity": severity,
        "ai_reason": raw.get("reason"),
        "recommended": recommended,
    }
    if "flagged_values" in raw:
        result["flagged_values"] = raw["flagged_values"]
    return result


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def _build_guaranteed_column_response(
    df: pd.DataFrame,
    profile: dict[str, Any],
    all_suggestions: list[dict[str, Any]],
    date_cache: dict[str, dict],
    mapping_cache: dict[str, dict],
    general_notes: list[str],
    source: str,
) -> dict[str, Any]:
    """
    Given all validated/discovered suggestions, build a dictionary keyed by column name first
    for all N columns in profile["columns"]. Then emit exactly N column_results objects in the
    exact order of profile["columns"].
    """
    columns_meta = profile.get("columns", [])

    # 1. Authoritative registry of all N columns in profile order
    column_entries: dict[str, dict[str, Any]] = {}
    for col_meta in columns_meta:
        col_name = col_meta.get("name", "")
        inferred = (col_meta.get("inferred_type") or "").lower()
        col_lower = col_name.lower()
        if (inferred == "phone") or any(k in col_lower for k in ("phone", "mobile", "contact")):
            inferred = "phone"
        elif (inferred == "email") or any(k in col_lower for k in ("email", "e-mail")):
            inferred = "email"

        column_entries[col_name] = {
            "name": col_name,
            "column": col_name,
            "status": "clean",
            "inferred_type": inferred,
            "issues": [],
            "card_type": "clean",
            "date_analysis": None,
            "categorical_analysis": None,
        }

    dataset_issues: list[dict[str, Any]] = []

    # 2. Attach date analysis summary to date columns (never return valid rows over HTTP)
    for col_name, date_data in date_cache.items():
        if col_name in column_entries and date_data and (
            date_data.get("format_groups") or date_data.get("needs_attention_count", 0) > 0
        ):
            summary_only = {k: v for k, v in date_data.items() if k not in ("date_items", "distinct_values", "default_map")}
            entry = column_entries[col_name]
            entry["date_analysis"] = summary_only
            entry["card_type"] = "date"
            entry["status"] = "has_issues"
            entry["issues"].append({
                "id": str(uuid.uuid4()),
                "action": "standardize_date_format",
                "params": {
                    "column": col_name,
                    "output_format": summary_only.get("default_style", "YYYY-MM-DD"),
                    "target_format": summary_only.get("default_style", "YYYY-MM-DD"),
                    "default_target_format": summary_only.get("default_style", "YYYY-MM-DD"),
                    "styles": summary_only.get("styles", DATE_STYLES),
                },
                "description": f"Standardize date format in '{col_name}'",
                "severity": "medium",
                "ai_reason": "Bulk date standardization & errored-value attention summary.",
                "recommended": True,
            })

    # 3. Attach categorical analysis to categorical columns (excluding date columns)
    for col_name, cat_data in mapping_cache.items():
        if col_name in column_entries and col_name not in date_cache:
            extra_info = cat_data.get("extra_info", {})
            if cat_data.get("mapping") or extra_info.get("groups"):
                entry = column_entries[col_name]
                entry["categorical_analysis"] = {
                    "mapping": cat_data.get("mapping", {}),
                    "distinct_values": extra_info.get("distinct_values", {}),
                    "variant_confidences": extra_info.get("variant_confidences", {}),
                    "groups": extra_info.get("groups", []),
                }
                entry["card_type"] = "categorical"
                entry["status"] = "has_issues"
                entry["issues"].append({
                    "id": str(uuid.uuid4()),
                    "action": "standardize_category",
                    "params": {
                        "column": col_name,
                        "mapping": cat_data.get("mapping", {}),
                        "distinct_values": extra_info.get("distinct_values", {}),
                        "variant_confidences": extra_info.get("variant_confidences", {}),
                        "groups": extra_info.get("groups", []),
                    },
                    "description": f"Standardize categories in '{col_name}'",
                    "severity": "medium",
                    "ai_reason": "Deterministic or semantic groupings found.",
                    "recommended": cat_data.get("recommended", True),
                })

    # 4. Merge all other suggestions into their respective column or dataset_issues
    for sug in all_suggestions:
        action = sug.get("action")
        col = (sug.get("params") or {}).get("column")
        if not col or action == "drop_duplicates":
            if not any(d.get("action") == action for d in dataset_issues):
                dataset_issues.append(sug)
            continue

        if col in column_entries:
            entry = column_entries[col]
            # Disallow standardize_category on date columns
            if action == "standardize_category" and entry["card_type"] == "date":
                continue
            # Deduplicate by action name within the same column (except flag_invalid_* actions
            # which may each surface distinct typed-validation results)
            existing_actions = {iss.get("action") for iss in entry["issues"]}
            if action.startswith("flag_invalid_") or action not in existing_actions:
                entry["issues"].append(sug)
                entry["status"] = "has_issues"
                if entry["card_type"] == "clean":
                    if action in ("coerce_numeric", "flag_negative_values", "clip_negative_to_null", "remove_outliers") and entry["inferred_type"] != "phone":
                        entry["card_type"] = "numeric"
                    elif action in ("standardize_category", "normalize_case"):
                        entry["card_type"] = "categorical"
                    else:
                        entry["card_type"] = "structural"

    # 5. Check duplicate row count at dataset level
    dup_rows = profile.get("duplicate_row_count", 0)
    if dup_rows > 0 and not any(d.get("action") == "drop_duplicates" for d in dataset_issues):
        dataset_issues.insert(0, {
            "id": str(uuid.uuid4()),
            "action": "drop_duplicates",
            "params": {},
            "description": f"Remove {dup_rows} duplicate row{'s' if dup_rows > 1 else ''}",
            "severity": "high",
            "ai_reason": None,
            "recommended": True,
        })

    # 6. Final resolution of status and card_type, and emit exactly N ordered items
    column_results: list[dict[str, Any]] = []
    for col_meta in columns_meta:
        col_name = col_meta.get("name", "")
        if col_name in column_entries:
            entry = column_entries[col_name]
            if not entry["issues"]:
                entry["status"] = "clean"
                entry["card_type"] = "clean"
            else:
                entry["status"] = "has_issues"
            column_results.append(entry)

    # 7. Flatten all suggestions for legacy compatibility
    flat_suggestions = list(dataset_issues)
    for cr in column_results:
        flat_suggestions.extend(cr["issues"])

    return {
        "column_results": column_results,
        "dataset_issues": dataset_issues,
        "general_notes": general_notes,
        "source": source,
        "suggestions": flat_suggestions,
    }


def _generate_rule_based_pipeline(
    df: pd.DataFrame,
    profile: dict[str, Any],
    general_notes: list[str] | None = None,
) -> dict[str, Any]:
    raw_rule_sug = suggest_cleaning_steps(df, profile)
    date_cache: dict[str, dict] = {}
    mapping_cache: dict[str, dict] = {}

    for col_meta in profile.get("columns", []):
        col_name = col_meta.get("name", "")
        if "_flag_" in col_name or col_name.endswith("_outlier"):
            continue
        if col_name in df.columns:
            if _is_datetime_column(df[col_name], col_meta):
                date_cache[col_name] = _analyze_date_column(df[col_name], col_name, include_items=False)

    for s in raw_rule_sug:
        if s.get("action") == "standardize_category":
            col = (s.get("params") or {}).get("column")
            if col and col not in date_cache:
                if col not in mapping_cache:
                    mapping_cache[col] = {
                        "mapping": dict(s["params"].get("mapping", {})),
                        "recommended": s.get("recommended", True),
                        "extra_info": {
                            "distinct_values": dict(s["params"].get("distinct_values", {})),
                            "variant_confidences": dict(s["params"].get("variant_confidences", {})),
                            "groups": list(s["params"].get("groups", [])),
                        },
                    }
                else:
                    mapping_cache[col]["mapping"].update(s["params"].get("mapping", {}))
                    mapping_cache[col]["extra_info"]["variant_confidences"].update(
                        s["params"].get("variant_confidences", {})
                    )
                    mapping_cache[col]["extra_info"]["groups"].extend(s["params"].get("groups", []))

    return _build_guaranteed_column_response(
        df,
        profile,
        all_suggestions=raw_rule_sug,
        date_cache=date_cache,
        mapping_cache=mapping_cache,
        general_notes=list(general_notes or []),
        source="rule_based_fallback",
    )


def generate_ai_suggestions(
    df: pd.DataFrame,
    profile: dict[str, Any],
) -> dict[str, Any]:
    """
    Generate AI-powered cleaning suggestions.
    Guaranteed: Returns exactly N column_results objects corresponding 1-to-1
    with profile["columns"] in original file order.
    """
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        logger.info("No GEMINI_API_KEY -- using rule-based fallback")
        return _generate_rule_based_pipeline(df, profile)

    try:
        from google import genai
        from google.genai import types as genai_types

        client = genai.Client(api_key=api_key)
        models_to_try = GEMINI_MODELS_TO_TRY

        # ------------------------------------------------------------------
        # Phase 0: Deterministic per-column categorical & date grouping.
        # Check all eligible columns. Date columns are routed directly to
        # date format analysis (never clustered as categories). Categorical
        # columns are sent through _ai_semantic_grouping.
        # ------------------------------------------------------------------
        _CATEGORICAL_INFERRED_TYPES = {"categorical", "text", "string", "object", "datetime"}

        mapping_cache: dict[str, dict] = {}
        date_cache: dict[str, dict] = {}
        for col_meta in profile.get("columns", []):
            inferred = (col_meta.get("inferred_type") or "").lower()
            col_name = col_meta.get("name", "")
            if col_name not in df.columns:
                continue

            col_lower = col_name.lower()
            if "_flag_" in col_name or col_name.endswith("_outlier"):
                continue
            is_phone = (inferred == "phone") or any(k in col_lower for k in ("phone", "mobile", "contact"))
            is_email = (inferred == "email") or any(k in col_lower for k in ("email", "e-mail"))
            is_name_or_id = inferred in ("name", "id", "identifier") or any(k in col_lower for k in ("name", "_id", "record_id"))

            if _is_datetime_column(df[col_name], col_meta):
                date_data = _analyze_date_column(df[col_name], col_name, include_items=False)
                date_cache[col_name] = date_data
                logger.info(
                    "Phase-0 date analysis for %r: %d needs_attention, %d valid",
                    col_name,
                    date_data.get("needs_attention_count", 0),
                    date_data.get("valid", 0),
                )
            elif not is_phone and not is_email and not is_name_or_id and inferred in _CATEGORICAL_INFERRED_TYPES:
                mapping, rec, warn, extra = _fill_standardize_mapping_ai(
                    df, col_name, client, models_to_try
                )
                mapping_cache[col_name] = {
                    "mapping": mapping,
                    "recommended": rec,
                    "warn_desc": warn,
                    "extra_info": extra,
                }
                logger.info(
                    "Phase-0 grouping for %r: %d group(s), %d high-conf mappings",
                    col_name,
                    len(extra.get("groups", [])),
                    len(mapping),
                )

        summary = _build_compact_summary(profile)
        prompt = _build_prompt(summary)

        raw_text: str | None = None
        last_error: Exception | None = None
        for model_name in models_to_try:
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=genai_types.GenerateContentConfig(response_mime_type="application/json"),
                )
                raw_text = response.text
                break
            except Exception as exc:
                last_error = exc
                logger.warning("Model %s failed: %s", model_name, exc)
                continue

        if raw_text is None:
            raise RuntimeError(f"All Gemini models failed. Last error: {last_error}")

        parsed: dict[str, Any] = json.loads(raw_text)
        raw_suggestions: list[dict] = parsed.get("suggestions", [])
        general_notes: list[str] = [str(n) for n in parsed.get("general_notes", []) if n]
        validated: list[dict[str, Any]] = []
        for raw_sug in raw_suggestions:
            result = _validate_and_enrich(raw_sug, df, mapping_cache, client, models_to_try, date_cache=date_cache)
            if result is not None:
                validated.append(result)

        # Supplementary safety net: inject essential structural fixes from rule engine
        rule_suggestions = suggest_cleaning_steps(df, profile)
        covered_actions_by_col: dict[str, set[str]] = {}
        for s in validated:
            c = (s.get("params") or {}).get("column")
            if c:
                covered_actions_by_col.setdefault(c, set()).add(s.get("action"))

        for rs in rule_suggestions:
            r_col = rs.get("params", {}).get("column")
            r_act = rs.get("action")
            if not r_col:
                continue
            if r_act in ("standardize_category", "standardize_date_format"):
                continue
            # flag_invalid_* suggestions from the rule engine are authoritative --
            # they carry real flagged_values, unlike any same-named placeholder
            # Gemini's general prompt might propose. The rule engine's version
            # always wins for these, even if Gemini already proposed one.
            if r_act.startswith("flag_invalid_"):
                validated[:] = [
                    v for v in validated
                    if not (
                        v.get("action") == r_act
                        and (v.get("params") or {}).get("column") == r_col
                        and not v.get("flagged_values")
                    )
                ]
                if not any(
                    v.get("action") == r_act and (v.get("params") or {}).get("column") == r_col
                    for v in validated
                ):
                    validated.append(rs)
                    covered_actions_by_col.setdefault(r_col, set()).add(r_act)
            elif r_act not in covered_actions_by_col.get(r_col, set()):
                validated.append(rs)
                covered_actions_by_col.setdefault(r_col, set()).add(r_act)

        logger.info(
            "AI suggestions: %d valid out of %d from Gemini, %d general notes",
            len(validated), len(raw_suggestions), len(general_notes),
        )

        return _build_guaranteed_column_response(
            df,
            profile,
            all_suggestions=validated,
            date_cache=date_cache,
            mapping_cache=mapping_cache,
            general_notes=general_notes,
            source="ai",
        )

    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "AI suggestions failed (%s: %s) -- falling back to rule-based engine",
            type(exc).__name__, exc,
        )
        return _generate_rule_based_pipeline(
            df,
            profile,
            general_notes=[f"AI unavailable ({type(exc).__name__}) — completed with deterministic rules only."],
        )
