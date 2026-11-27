/**
 * frontend/src/visualize/csvFallback.js
 * Client-side CSV fetch, parsing, date normalization, and aggregation fallback
 * when backend /chart-data rejects dirty/object-typed numeric columns or lacks min/max/median.
 */

import { supabase } from "../supabaseClient";

const API_BASE =
  typeof window !== "undefined" && window.location.hostname === "127.0.0.1"
    ? "http://127.0.0.1:8000"
    : "http://localhost:8000";

const datasetCache = new Map(); // datasetId -> Promise<{ headers, rows } | null>

export function parseNum(val) {
  if (typeof val === "number") return Number.isFinite(val) ? val : NaN;
  if (val === null || val === undefined) return NaN;
  const s = String(val).trim();
  if (!s) return NaN;
  const low = s.toLowerCase();
  if (
    low === "null" ||
    low === "na" ||
    low === "n/a" ||
    low === "nan" ||
    low === "none" ||
    low === "unknown" ||
    low === "not available" ||
    low === "-" ||
    low === "--"
  ) {
    return NaN;
  }
  const stripped = s.replace(/[₹$€£,\s]/g, "");
  if (!stripped || !/^[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?$/.test(stripped)) return NaN;
  const num = Number(stripped);
  return Number.isFinite(num) ? num : NaN;
}

export function normalizeDateIso(raw) {
  if (raw === null || raw === undefined) return null;
  const s = String(raw).trim();
  if (!s || /^(null|na|n\/a|nan|none|unknown|not available)$/i.test(s)) return null;

  // YYYY-MM-DD or YYYY/MM/DD
  const mIso = s.match(/^(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:[T\s].*)?$/);
  if (mIso) {
    const y = Number(mIso[1]);
    const mo = Number(mIso[2]);
    const d = Number(mIso[3]);
    if (mo >= 1 && mo <= 12 && d >= 1 && d <= 31 && y >= 1900 && y <= 2100) {
      return `${y}-${String(mo).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
    }
    return null;
  }

  // YYYY-MM
  const mYm = s.match(/^(\d{4})[-/](\d{1,2})$/);
  if (mYm) {
    const y = Number(mYm[1]);
    const mo = Number(mYm[2]);
    if (mo >= 1 && mo <= 12 && y >= 1900 && y <= 2100) {
      return `${y}-${String(mo).padStart(2, "0")}-01`;
    }
    return null;
  }

  // DD-MM-YYYY or DD/MM/YYYY (default Indian/ISO DMY; swap if middle > 12)
  const mDmy = s.match(/^(\d{1,2})[-/](\d{1,2})[-/](\d{4})(?:\s.*)?$/);
  if (mDmy) {
    const a = Number(mDmy[1]);
    const b = Number(mDmy[2]);
    const y = Number(mDmy[3]);
    let mo = b;
    let d = a;
    if (b > 12 && a <= 12) {
      mo = a;
      d = b;
    }
    if (mo >= 1 && mo <= 12 && d >= 1 && d <= 31 && y >= 1900 && y <= 2100) {
      return `${y}-${String(mo).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
    }
    return null;
  }

  return null;
}

export function parseCsvText(text) {
  if (!text) return { headers: [], rows: [] };
  const cleanText = text.charCodeAt(0) === 0xfeff ? text.slice(1) : text;
  const records = [];
  let row = [];
  let field = "";
  let inQuotes = false;

  for (let i = 0; i < cleanText.length; i++) {
    const ch = cleanText[i];
    if (inQuotes) {
      if (ch === '"') {
        if (cleanText[i + 1] === '"') {
          field += '"';
          i++;
        } else {
          inQuotes = false;
        }
      } else {
        field += ch;
      }
    } else if (ch === '"') {
      inQuotes = true;
    } else if (ch === ",") {
      row.push(field);
      field = "";
    } else if (ch === "\r") {
      if (cleanText[i + 1] === "\n") i++;
      row.push(field);
      records.push(row);
      row = [];
      field = "";
    } else if (ch === "\n") {
      row.push(field);
      records.push(row);
      row = [];
      field = "";
    } else {
      field += ch;
    }
  }
  if (field.length > 0 || row.length > 0) {
    row.push(field);
    records.push(row);
  }
  if (records.length === 0) return { headers: [], rows: [] };

  const headers = records[0].map((h) => String(h || "").trim());
  const rows = [];
  for (let r = 1; r < records.length; r++) {
    const vals = records[r];
    if (!vals || (vals.length === 1 && vals[0] === "")) continue;
    const obj = {};
    for (let c = 0; c < headers.length; c++) {
      obj[headers[c]] = vals[c] !== undefined ? vals[c] : "";
    }
    rows.push(obj);
  }
  return { headers, rows };
}

export async function fetchCleanedDatasetRows(datasetId) {
  if (!datasetId) return null;
  if (datasetCache.has(datasetId)) {
    return datasetCache.get(datasetId);
  }

  const p = (async () => {
    try {
      const { data } = await supabase.auth.getSession();
      const token = data?.session?.access_token || null;
      const headers = token ? { Authorization: `Bearer ${token}` } : {};
      const res = await fetch(`${API_BASE}/datasets/${datasetId}/download-cleaned?format=csv`, { headers });
      if (!res.ok) return null;
      const csvText = await res.text();
      return parseCsvText(csvText);
    } catch (err) {
      console.warn("Cleaned CSV fallback unavailable:", err);
      return null;
    }
  })();

  datasetCache.set(datasetId, p);
  return p;
}

function aggregateValues(nums, agg) {
  if (!nums || nums.length === 0) return 0;
  const a = (agg || "sum").toLowerCase();
  if (a === "count") return nums.length;
  const sum = nums.reduce((acc, v) => acc + v, 0);
  if (a === "avg" || a === "average" || a === "mean") {
    return Math.round((sum / nums.length) * 100) / 100;
  }
  if (a === "min") return Math.round(Math.min(...nums) * 100) / 100;
  if (a === "max") return Math.round(Math.max(...nums) * 100) / 100;
  if (a === "median") {
    const sorted = [...nums].sort((x, y) => x - y);
    const mid = Math.floor(sorted.length / 2);
    const med = sorted.length % 2 === 0 ? (sorted[mid - 1] + sorted[mid]) / 2 : sorted[mid];
    return Math.round(med * 100) / 100;
  }
  return Math.round(sum * 100) / 100;
}

export function computeClientChartData(datasetObj, chartConfig) {
  if (!datasetObj || !Array.isArray(datasetObj.rows) || datasetObj.rows.length === 0) return null;
  const { headers, rows } = datasetObj;
  const { chartType = "bar", xCol, yCol, stackCol, agg = "sum" } = chartConfig || {};

  if (chartType === "table") {
    return {
      chart_type: "table",
      cols: headers,
      rows: rows.slice(0, 500),
      row_count: rows.length,
    };
  }

  if (chartType === "kpi") {
    const targetCol = yCol || xCol || headers[0];
    const nums = [];
    let nonNull = 0;
    const uniq = new Set();
    rows.forEach((r) => {
      const raw = String(r[targetCol] ?? "").trim();
      if (!raw || /^(null|na|n\/a|nan|none)$/i.test(raw)) return;
      nonNull++;
      uniq.add(raw);
      const n = parseNum(raw);
      if (!isNaN(n)) nums.push(n);
    });
    const isNum = nums.length > 0;
    const stats = isNum
      ? {
          sum: aggregateValues(nums, "sum"),
          mean: aggregateValues(nums, "mean"),
          min: aggregateValues(nums, "min"),
          max: aggregateValues(nums, "max"),
          median: aggregateValues(nums, "median"),
          count: nonNull,
          unique: uniq.size,
        }
      : { count: nonNull, unique: uniq.size, total_rows: rows.length };
    const a = (agg || "sum").toLowerCase();
    const key = a === "avg" || a === "average" ? "mean" : a;
    return {
      chart_type: "kpi",
      column: targetCol,
      is_numeric: isNum,
      metric: key,
      value: stats[key] !== undefined ? stats[key] : nonNull,
      stats,
      x_label: targetCol,
      y_label: key.toUpperCase(),
      row_count: rows.length,
    };
  }

  if (chartType === "scatter") {
    const xC = xCol || headers[0];
    const yC = yCol || headers[1] || headers[0];
    const labels = [];
    const values = [];
    for (let i = 0; i < rows.length && labels.length < 250; i++) {
      const xv = parseNum(rows[i][xC]);
      const yv = parseNum(rows[i][yC]);
      if (!isNaN(xv) && !isNaN(yv)) {
        labels.push(String(xv));
        values.push(yv);
      }
    }
    return {
      chart_type: "scatter",
      labels,
      values,
      x_label: xC,
      y_label: yC,
      row_count: rows.length,
      group_count: labels.length,
    };
  }

  if (chartType === "stacked_bar" || chartType === "stacked_bar_100") {
    const xC = xCol || headers[0];
    const sC = stackCol || yCol || headers[1];
    const counts = new Map();
    const xSet = new Set();
    const ySet = new Set();
    rows.forEach((r) => {
      const xv = String(r[xC] ?? "").trim();
      const yv = String(r[sC] ?? "").trim();
      if (!xv || !yv || /^(null|na|n\/a|nan|none)$/i.test(xv) || /^(null|na|n\/a|nan|none)$/i.test(yv)) return;
      xSet.add(xv);
      ySet.add(yv);
      const k = `${xv}\u0000${yv}`;
      counts.set(k, (counts.get(k) || 0) + 1);
    });
    const xVals = Array.from(xSet).slice(0, 50);
    const yVals = Array.from(ySet).slice(0, 20);
    const series = yVals.map((yv) => ({
      name: yv,
      data: xVals.map((xv) => {
        const rawC = counts.get(`${xv}\u0000${yv}`) || 0;
        if (chartType === "stacked_bar_100") {
          const tot = yVals.reduce((s, yy) => s + (counts.get(`${xv}\u0000${yy}`) || 0), 0);
          return tot > 0 ? Math.round((rawC / tot) * 1000) / 10 : 0;
        }
        return rawC;
      }),
    }));
    return {
      chart_type: chartType,
      labels: xVals,
      series,
      values: [],
      x_label: xC,
      y_label: chartType === "stacked_bar_100" ? "% Share" : sC,
      row_count: rows.length,
      group_count: xVals.length,
    };
  }

  const xC = xCol || headers[0];
  const a = (agg || "sum").toLowerCase();
  const groups = new Map(); // key -> { rawCount, nums }
  let validDates = 0;
  let nonEmptyX = 0;

  rows.forEach((r) => {
    const rawX = String(r[xC] ?? "").trim();
    if (!rawX || /^(null|na|n\/a|nan|none|not available)$/i.test(rawX)) return;
    nonEmptyX++;
    const iso = normalizeDateIso(rawX);
    if (iso) validDates++;
    const key = iso || rawX;
    let entry = groups.get(key);
    if (!entry) {
      entry = { rawCount: 0, nums: [] };
      groups.set(key, entry);
    }
    entry.rawCount++;
    if (yCol) {
      const n = parseNum(r[yCol]);
      if (!isNaN(n)) entry.nums.push(n);
    }
  });

  const isDateAxis = nonEmptyX > 0 && validDates / nonEmptyX >= 0.5;
  let pairs = Array.from(groups.entries()).map(([label, entry]) => {
    let val;
    if (!yCol || a === "count") {
      val = yCol && entry.nums.length > 0 && a === "count" ? entry.rawCount : entry.rawCount;
    } else {
      val = aggregateValues(entry.nums, a);
    }
    return { label, value: val };
  });

  if (isDateAxis) {
    pairs.sort((p1, p2) => p1.label.localeCompare(p2.label));
    pairs = pairs.slice(0, 250);
  } else {
    pairs.sort((p1, p2) => p2.value - p1.value);
    pairs = pairs.slice(0, 50);
  }

  return {
    labels: pairs.map((p) => p.label),
    values: pairs.map((p) => p.value),
    chart_type: chartType,
    x_label: xC,
    y_label: !yCol || a === "count" ? "Count" : `${a.toUpperCase()} of ${yCol}`,
    row_count: rows.length,
    group_count: pairs.length,
  };
}
