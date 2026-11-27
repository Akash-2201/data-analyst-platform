/**
 * frontend/src/visualize/charts/KpiRenderer.jsx
 * Custom Power BI-style KPI Card renderer with Indian number formatting (en-IN).
 */

import React from "react";
import { formatIndianNumber } from "../utils";

export function KpiRenderer({
  data,
  kpi = {},
  chartConfig = {},
  format = {},
}) {
  const rawAgg = (chartConfig.agg || "sum").toLowerCase();
  let displayValue = "-";
  let metricLabel = rawAgg.toUpperCase();
  let colName = chartConfig.yCol || chartConfig.xCol || "Total Records";

  if (data) {
    const stats = data.stats || {};
    let chosen;
    if (rawAgg === "min" && stats.min !== undefined) chosen = stats.min;
    else if (rawAgg === "max" && stats.max !== undefined) chosen = stats.max;
    else if (rawAgg === "median" && stats.median !== undefined) chosen = stats.median;
    else if (rawAgg === "count" && stats.count !== undefined) chosen = stats.count;
    else if ((rawAgg === "avg" || rawAgg === "average" || rawAgg === "mean") && stats.mean !== undefined) chosen = stats.mean;
    else if (rawAgg === "sum" && stats.sum !== undefined) chosen = stats.sum;
    else if (data.value !== undefined && data.value !== null) chosen = data.value;
    else if (Array.isArray(data.values) && data.values.length > 0) {
      chosen = data.values.reduce((acc, v) => acc + (typeof v === "number" ? v : 0), 0);
    } else if (data.row_count !== undefined) {
      chosen = data.row_count;
    }

    if (chosen !== undefined && chosen !== null) {
      displayValue = typeof chosen === "number" ? formatIndianNumber(chosen) : String(chosen);
    }
  }

  const prefix = kpi.prefix || "";
  const suffix = kpi.suffix || "";

  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        alignItems: "center",
        justifyContent: "center",
        height: "100%",
        padding: "16px 20px",
        textAlign: "center",
      }}
    >
      <div
        style={{
          fontSize: 12,
          fontWeight: 600,
          color: "var(--rpt-muted, #a1a1aa)",
          textTransform: "uppercase",
          letterSpacing: "0.05em",
          marginBottom: 8,
        }}
      >
        {metricLabel} OF {colName}
      </div>

      <div
        style={{
          fontSize: 36,
          fontWeight: 800,
          color: format.color || "var(--rpt-accent, #8b5cf6)",
          letterSpacing: "-0.02em",
          lineHeight: 1.1,
          wordBreak: "break-word",
        }}
      >
        {prefix}{displayValue}{suffix}
      </div>

      {data?.stats && (
        <div
          style={{
            marginTop: 10,
            fontSize: 11,
            color: "var(--rpt-muted, #71717a)",
            display: "flex",
            gap: 12,
          }}
        >
          {data.stats.min !== undefined && <span>Min: {formatIndianNumber(data.stats.min)}</span>}
          {data.stats.max !== undefined && <span>Max: {formatIndianNumber(data.stats.max)}</span>}
          {data.stats.median !== undefined && <span>Med: {formatIndianNumber(data.stats.median)}</span>}
        </div>
      )}
    </div>
  );
}
