/**
 * frontend/src/visualize/ChartTileContent.jsx
 * Fetches chart data and renders tile content via ChartRouter (chart, text, slicer, kpi).
 */

import React, { useState, useEffect, useMemo } from "react";
import { getChartData } from "../api";
import { ChartRouter } from "./charts/ChartRouter";
import { SlicerRenderer } from "./charts/SlicerRenderer";
import {
  fetchCleanedDatasetRows,
  computeClientChartData,
  normalizeDateIso,
} from "./csvFallback";

const chartDataMemoryCache = new Map();

export async function fetchTileChartData(datasetId, chartConfig) {
  const { chartType, xCol, yCol, stackCol, agg } = chartConfig || {};
  if (!datasetId) return null;
  const isHeatmap = chartType === "heatmap";
  const isKPI = chartType === "kpi";
  const isTable = chartType === "table";
  const isMap = chartType === "map";
  if (!isHeatmap && !isKPI && !isTable && !isMap && !xCol) return null;

  // Cache key: KPI always gets all 6 stats in one response, so omit specific agg from cache key
  const kpiKeyCol = yCol || xCol || "";
  const cacheKey = isKPI
    ? `${datasetId}:kpi:${kpiKeyCol}`
    : `${datasetId}:${chartType}:${xCol || ""}:${yCol || ""}:${stackCol || ""}:${agg || ""}`;

  if (chartDataMemoryCache.has(cacheKey)) {
    return chartDataMemoryCache.get(cacheKey);
  }

  // Table with cleaned CSV rows gives full pagination instead of 5 profile samples
  if (isTable) {
    const csvData = await fetchCleanedDatasetRows(datasetId);
    if (csvData) {
      const tableRes = computeClientChartData(csvData, chartConfig);
      if (tableRes) {
        chartDataMemoryCache.set(cacheKey, tableRes);
        return tableRes;
      }
    }
  }

  // Min / Max / Median on grouped charts (bar, line, area, pie, donut, funnel, treemap)
  const lowerAgg = (agg || "").toLowerCase();
  const isGroupExtendedAgg =
    !isKPI &&
    !isHeatmap &&
    !isTable &&
    !isMap &&
    chartType !== "histogram" &&
    chartType !== "box_plot" &&
    yCol &&
    (lowerAgg === "min" || lowerAgg === "max" || lowerAgg === "median");

  if (isGroupExtendedAgg) {
    const csvData = await fetchCleanedDatasetRows(datasetId);
    if (csvData) {
      const resClient = computeClientChartData(csvData, chartConfig);
      if (resClient && resClient.labels?.length > 0) {
        chartDataMemoryCache.set(cacheKey, resClient);
        return resClient;
      }
    }
    try {
      const bp = await getChartData(datasetId, {
        chartType: "box_plot",
        x: yCol,
        y: xCol,
        agg: "mean",
        useCleaned: true,
      });
      if (bp && Array.isArray(bp.labels) && Array.isArray(bp.box_stats)) {
        const resBp = {
          labels: bp.labels,
          values: bp.box_stats.map((s) => s[lowerAgg] ?? s.median ?? 0),
          chart_type: chartType,
          x_label: xCol,
          y_label: `${lowerAgg.toUpperCase()} of ${yCol}`,
          row_count: bp.row_count,
          group_count: bp.labels.length,
        };
        chartDataMemoryCache.set(cacheKey, resBp);
        return resBp;
      }
    } catch {
      // fall through
    }
  }

  // Line / Area on date axes: prefer full client-side CSV so >50 dates preserve all day/month/year buckets
  if ((chartType === "line" || chartType === "area") && xCol) {
    const csvData = await fetchCleanedDatasetRows(datasetId);
    if (csvData) {
      const resClient = computeClientChartData(csvData, chartConfig);
      if (resClient && resClient.labels?.length > 0) {
        chartDataMemoryCache.set(cacheKey, resClient);
        return resClient;
      }
    }
  }

  let fetchY;
  if (chartType === "stacked_bar" || chartType === "stacked_bar_100") fetchY = stackCol || yCol;
  else if (chartType === "kpi") fetchY = yCol || xCol;
  else if (chartType === "box_plot" && yCol) fetchY = yCol;
  else fetchY = yCol || undefined;

  let aggParam = agg;
  if (agg === "avg" || agg === "average") aggParam = "mean";
  else if (agg === "min" || agg === "max" || agg === "median") aggParam = "mean";
  else if (agg === "none") aggParam = "mean";

  try {
    const res = await getChartData(datasetId, {
      chartType,
      x: xCol || undefined,
      y: fetchY,
      agg: aggParam,
      useCleaned: true,
    });
    chartDataMemoryCache.set(cacheKey, res);
    return res;
  } catch (err) {
    // Fallback 1: Client-side cleaned CSV parsing (handles object/dirty numeric columns cleanly)
    const csvData = await fetchCleanedDatasetRows(datasetId);
    if (csvData) {
      const resClient = computeClientChartData(csvData, chartConfig);
      if (resClient) {
        chartDataMemoryCache.set(cacheKey, resClient);
        return resClient;
      }
    }

    // Fallback 2 (raw uncleaned files without cleaned CSV): waterfall supports pd.to_numeric sum
    if (xCol && yCol && lowerAgg === "sum" && chartType !== "histogram" && chartType !== "heatmap") {
      try {
        const wf = await getChartData(datasetId, {
          chartType: "waterfall",
          x: xCol,
          y: yCol,
          agg: "sum",
          useCleaned: true,
        });
        if (wf && Array.isArray(wf.labels) && wf.labels.length > 1) {
          const labels = wf.labels[wf.labels.length - 1] === "Total" ? wf.labels.slice(0, -1) : wf.labels;
          const values = wf.labels[wf.labels.length - 1] === "Total" ? wf.values.slice(0, -1) : wf.values;
          const wfRes = {
            labels,
            values,
            chart_type: chartType,
            x_label: xCol,
            y_label: `Sum of ${yCol}`,
            row_count: wf.row_count,
            group_count: labels.length,
          };
          chartDataMemoryCache.set(cacheKey, wfRes);
          return wfRes;
        }
      } catch {
        // continue
      }
    }

    // Fallback 3 (raw uncleaned avg/scatter): box_plot uses pd.to_numeric median/groups, or count
    if (xCol && yCol && chartType !== "histogram" && chartType !== "heatmap") {
      try {
        const bp = await getChartData(datasetId, {
          chartType: "box_plot",
          x: yCol,
          y: xCol,
          agg: "mean",
          useCleaned: true,
        });
        if (bp && Array.isArray(bp.labels) && Array.isArray(bp.values) && bp.labels.length > 0) {
          const cleanLabels = [];
          const cleanVals = [];
          const n = Math.min(bp.labels.length, bp.values.length);
          for (let i = 0; i < n; i++) {
            const lbl = String(bp.labels[i] ?? "").trim();
            if (!lbl || /^(null|na|n\/a|nan|none|not available)$/i.test(lbl)) continue;
            cleanLabels.push(lbl);
            cleanVals.push(bp.values[i]);
          }
          const bpRes = {
            labels: cleanLabels,
            values: cleanVals,
            chart_type: chartType,
            x_label: xCol,
            y_label: `Median of ${yCol}`,
            row_count: bp.row_count,
            group_count: cleanLabels.length,
          };
          chartDataMemoryCache.set(cacheKey, bpRes);
          return bpRes;
        }
      } catch {
        // continue
      }
    }

    throw err;
  }
}

export async function fetchColumnDistinctValues(datasetId, colName, columns = []) {
  const colObj = (columns || []).find((c) => (typeof c === "string" ? c === colName : c.name === colName));
  const fallback = Array.isArray(colObj?.sample_values) ? colObj.sample_values.map(String) : [];
  if (!datasetId || !colName) return fallback;
  try {
    const csvData = await fetchCleanedDatasetRows(datasetId);
    if (csvData && Array.isArray(csvData.rows)) {
      const uniq = new Set();
      csvData.rows.forEach((r) => {
        const v = String(r[colName] ?? "").trim();
        if (v && !/^(null|na|n\/a|nan|none|not available)$/i.test(v)) uniq.add(v);
      });
      if (uniq.size > 0) {
        return Array.from(uniq).sort().slice(0, 100);
      }
    }
    const res = await fetchTileChartData(datasetId, { chartType: "bar", xCol: colName, agg: "count" });
    if (res && Array.isArray(res.labels) && res.labels.length > 0) {
      return res.labels.map(String);
    }
  } catch (err) {
    console.warn("Distinct values fallback:", err);
  }
  return fallback;
}

function applyDateGrainBucket(labels, values, dateGrain, agg) {
  if (!dateGrain || dateGrain === "day" || !Array.isArray(labels) || !Array.isArray(values)) {
    return { labels, values };
  }
  const buckets = new Map();
  let parsedAny = false;
  for (let i = 0; i < labels.length; i++) {
    const raw = String(labels[i] ?? "").trim();
    const val = typeof values[i] === "number" ? values[i] : 0;
    const iso = normalizeDateIso(raw);
    let key = raw;
    if (iso) {
      parsedAny = true;
      key = dateGrain === "year" ? iso.slice(0, 4) : iso.slice(0, 7);
    }
    const prev = buckets.get(key) || { sum: 0, count: 0 };
    buckets.set(key, { sum: prev.sum + val, count: prev.count + 1 });
  }
  if (!parsedAny) return { labels, values };
  const keys = Array.from(buckets.keys()).sort();
  return {
    labels: keys,
    values: keys.map((k) => {
      const b = buckets.get(k);
      if (agg === "avg" || agg === "average" || agg === "mean") {
        return Math.round((b.sum / Math.max(1, b.count)) * 100) / 100;
      }
      return Math.round(b.sum * 100) / 100;
    }),
  };
}

class VisualErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { hasError: false };
  }
  static getDerivedStateFromError() {
    return { hasError: true };
  }
  componentDidCatch(err) {
    console.warn("Visual render caught error:", err);
  }
  render() {
    if (this.state.hasError) {
      return (
        <div style={{ display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", height: "100%", color: "#a1a1aa", fontSize: 11, padding: 8, textAlign: "center" }}>
          <span>Visual Rendering Notice</span>
          <span style={{ fontSize: 9, color: "#71717a" }}>Configure valid X / Y columns</span>
        </div>
      );
    }
    return this.props.children;
  }
}

export function ChartTileContent({
  tile,
  datasetId,
  columns = [],
  pageFilters = [],
  crossFilter = null,
  onPointClick = null,
  isInteractive = false,
}) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);

  const { kind, chartConfig, format, kpi, interaction } = tile;

  useEffect(() => {
    let active = true;
    if (kind !== "chart" || !datasetId || !chartConfig) {
      setData(null);
      setLoading(false);
      return;
    }

    const targetCol = chartConfig.yCol || chartConfig.xCol || "";
    const isSameKpiCol = chartConfig.chartType === "kpi" && data?.chart_type === "kpi" && data?.column === targetCol;
    if (!isSameKpiCol) {
      setLoading(true);
    }
    setError(null);

    fetchTileChartData(datasetId, chartConfig)
      .then((res) => {
        if (active) {
          setData(res);
          setLoading(false);
        }
      })
      .catch((err) => {
        if (active) {
          setError(err.message || "Failed to load chart data");
          setLoading(false);
        }
      });

    return () => {
      active = false;
    };
  }, [datasetId, kind, chartConfig]);

  // Apply page filters, dateGrain bucketing, and crossFilter ("filter" vs "highlight" vs "none")
  const processedData = useMemo(() => {
    if (!data) return data;
    let next = data;

    // 1. Standard label/value series filtering (dateGrain + pageFilters + crossFilter in filter mode)
    if (Array.isArray(next.labels) && Array.isArray(next.values)) {
      let labels = next.labels;
      let values = next.values;

      // Page filter matching xCol (or dateRange filter)
      const matchingFilter = (pageFilters || []).find((f) => f.col && f.col === chartConfig?.xCol);
      if (matchingFilter) {
        const keepIndices = [];
        for (let i = 0; i < labels.length; i++) {
          const lbl = String(labels[i] ?? "");
          let ok = true;
          if (matchingFilter.values && matchingFilter.values.length > 0) {
            ok = matchingFilter.values.map(String).includes(lbl);
          }
          if (ok && matchingFilter.dateRange) {
            const { from, to } = matchingFilter.dateRange;
            const dStr = normalizeDateIso(lbl) || lbl.slice(0, 10);
            if (from && dStr < from) ok = false;
            if (to && dStr > to) ok = false;
          }
          if (ok) keepIndices.push(i);
        }
        labels = keepIndices.map((i) => labels[i]);
        values = keepIndices.map((i) => values[i]);
      }

      // Cross-filter when interaction === "filter" and source is another tile
      if (
        crossFilter &&
        crossFilter.sourceTileId !== tile.id &&
        (interaction === "filter" || !interaction) &&
        (!crossFilter.col || crossFilter.col === chartConfig?.xCol)
      ) {
        const idxKeep = [];
        for (let i = 0; i < labels.length; i++) {
          if (String(labels[i] ?? "") === String(crossFilter.value)) {
            idxKeep.push(i);
          }
        }
        if (idxKeep.length > 0 || labels.some((l) => String(l) === String(crossFilter.value))) {
          labels = idxKeep.map((i) => labels[i]);
          values = idxKeep.map((i) => values[i]);
        }
      }

      // Date grain bucketing
      if (chartConfig?.dateGrain && chartConfig.dateGrain !== "day") {
        const bucketed = applyDateGrainBucket(labels, values, chartConfig.dateGrain, chartConfig.agg);
        labels = bucketed.labels;
        values = bucketed.values;
      }

      next = { ...next, labels, values };
    }

    return next;
  }, [data, pageFilters, crossFilter, interaction, tile.id, chartConfig]);

  // Text tile
  if (kind === "text") {
    return (
      <div
        style={{
          width: "100%",
          height: "100%",
          display: "flex",
          alignItems: "center",
          padding: "8px 12px",
          textAlign: tile.text?.align || "left",
          fontSize: tile.text?.size === "title" ? 22 : tile.text?.size === "subtitle" ? 16 : 13,
          fontWeight: tile.text?.bold ? 700 : 400,
          color: "var(--rpt-text, #f4f4f5)",
          wordBreak: "break-word",
        }}
      >
        {tile.text?.value || "Enter text..."}
      </div>
    );
  }

  // Slicer tile
  if (kind === "slicer") {
    return (
      <SlicerRenderer
        tile={tile}
        datasetId={datasetId}
        columns={columns}
        isInteractive={isInteractive}
      />
    );
  }

  if (loading) {
    return (
      <div style={{ display: "flex", alignItems: "center", justifyContent: "center", height: "100%", color: "var(--rpt-muted, #71717a)", fontSize: 12 }}>
        Loading visual...
      </div>
    );
  }

  if (error) {
    return (
      <div style={{ display: "flex", alignItems: "center", justifyContent: "center", height: "100%", color: "#f87171", fontSize: 12, padding: 12, textAlign: "center" }}>
        {error}
      </div>
    );
  }

  if (!processedData) {
    return (
      <div style={{ display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", height: "100%", color: "var(--rpt-muted, #71717a)", fontSize: 12, gap: 4 }}>
        <span>Configure visual in DATA panel</span>
        <span style={{ fontSize: 10, opacity: 0.7 }}>Select X / Y columns</span>
      </div>
    );
  }

  // Highlight passed only when interaction === "highlight" (or filter on non-matching crossFilter)
  const effectiveCrossFilter =
    interaction === "none"
      ? null
      : interaction === "highlight"
      ? crossFilter
      : null;

  return (
    <VisualErrorBoundary>
      <ChartRouter
        chartType={chartConfig.chartType}
        data={processedData}
        columns={columns}
        format={format}
        chartConfig={chartConfig}
        kpi={kpi}
        crossFilter={effectiveCrossFilter}
        onPointClick={onPointClick}
        isInteractive={isInteractive}
      />
    </VisualErrorBoundary>
  );
}
