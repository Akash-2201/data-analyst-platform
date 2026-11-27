/**
 * frontend/src/visualize/charts/ScatterChartRenderer.jsx
 * Custom Power BI-style Scatter Plot renderer.
 */

import React, { useMemo } from "react";
import {
  ResponsiveContainer,
  ScatterChart,
  Scatter,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  Legend,
} from "recharts";
import { PALETTES } from "../constants";

export function ScatterChartRenderer({
  data,
  format = {},
  chartConfig = {},
  crossFilter = null,
  onPointClick = null,
  isInteractive = false,
}) {
  const chartData = useMemo(() => {
    if (!data || !Array.isArray(data.labels) || !Array.isArray(data.values)) {
      return [];
    }
    return data.labels.map((label, idx) => {
      const numX = parseFloat(label);
      const xVal = isNaN(numX) ? idx + 1 : numX;
      const yVal = typeof data.values[idx] === "number" ? data.values[idx] : 0;
      return { x: xVal, y: yVal, label: String(label) };
    });
  }, [data]);

  if (chartData.length === 0) {
    return (
      <div style={{ display: "flex", alignItems: "center", justifyContent: "center", height: "100%", color: "#71717a", fontSize: 12 }}>
        No scatter points to display
      </div>
    );
  }

  const paletteColors = PALETTES[format.palette] || PALETTES.violet;
  const primaryColor = format.color || paletteColors[0];
  const xAxisTitle = format.showXTitle !== false ? (format.xTitle || data.x_label || chartConfig.xCol || "") : "";
  const yAxisTitle = format.showYTitle !== false ? (format.yTitle || data.y_label || chartConfig.yCol || "") : "";

  return (
    <ResponsiveContainer width="100%" height="100%">
      <ScatterChart margin={{ top: 12, right: 16, bottom: xAxisTitle ? 32 : 24, left: yAxisTitle ? 14 : 0 }}>
        <CartesianGrid strokeDasharray="3 3" stroke="var(--rpt-chart-grid, #27272a)" />
        <XAxis
          dataKey="x"
          name={data.x_label || "X"}
          stroke="var(--rpt-muted, #71717a)"
          fontSize={11}
          tickLine={false}
          label={xAxisTitle ? { value: xAxisTitle, position: "insideBottom", offset: -16, fontSize: 10, fill: "var(--rpt-chart-text, #a1a1aa)" } : undefined}
          tick={{ fill: "var(--rpt-chart-text, #a1a1aa)", fontSize: 10 }}
        />
        <YAxis
          dataKey="y"
          name={data.y_label || "Y"}
          stroke="var(--rpt-muted, #71717a)"
          fontSize={11}
          tickLine={false}
          axisLine={false}
          label={yAxisTitle ? { value: yAxisTitle, angle: -90, position: "insideLeft", fontSize: 10, fill: "var(--rpt-chart-text, #a1a1aa)" } : undefined}
          tickFormatter={(v) => (v >= 1000 ? `${(v / 1000).toFixed(1)}k` : v)}
        />
        <Tooltip
          cursor={{ strokeDasharray: "3 3" }}
          contentStyle={{
            backgroundColor: "var(--rpt-tooltip-bg, #18181b)",
            borderColor: "var(--rpt-border, #3f3f46)",
            borderRadius: 6,
            fontSize: 12,
            color: "var(--rpt-tooltip-text, #f4f4f5)",
          }}
        />
        {format.showLegend && <Legend wrapperStyle={{ fontSize: 11, color: "var(--rpt-chart-text, #a1a1aa)" }} />}
        <Scatter
          name={data.x_label || "Points"}
          data={chartData}
          fill={primaryColor}
          isAnimationActive={false}
          cursor={isInteractive ? "pointer" : "default"}
          onClick={(entry) => {
            if (isInteractive && onPointClick && entry) {
              onPointClick({ label: entry.label, value: entry.y });
            }
          }}
        />
      </ScatterChart>
    </ResponsiveContainer>
  );
}
