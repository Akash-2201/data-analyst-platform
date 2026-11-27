/**
 * frontend/src/visualize/LeftPanel.jsx
 * Left panel (260px): Visualizations gallery and dataset fields grouped by type.
 */

import React, { useState, useMemo, useRef, useEffect } from "react";
import { useDashboard } from "./dashboardContext";
import {
  VISUALIZATION_TYPES,
  MORE_VISUALIZATION_TYPES,
} from "./constants";
import { createDefaultTile, findFirstFreeSpot, classifyColumn } from "./utils";
import { getSmartRecommendations } from "./autoDashboard";

const VIZ_ICONS = {
  bar: "📊",
  line: "📈",
  area: "🏔️",
  pie: "🥧",
  donut: "🍩",
  scatter: "⚬",
  histogram: "📶",
  box_plot: "⊟",
  heatmap: "▦",
  table: "▤",
  kpi: "🔢",
  map: "🗺️",
  slicer: "🔍",
  text: "T",
};

export function LeftPanel({ columns = [], isOpen = false, isCollapsed = false, onToggleCollapse }) {
  const { state, dispatch } = useDashboard();
  const { present } = state;
  const { activePageId, pages, mode, selectedTileIds } = present;
  const [vizSectionOpen, setVizSectionOpen] = useState(true);
  const [recSectionOpen, setRecSectionOpen] = useState(false);
  const [dataFieldsSectionOpen, setDataFieldsSectionOpen] = useState(true);
  const [showMore, setShowMore] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const vizWrapRef = useRef(null);

  useEffect(() => {
    if (!showMore) return;
    const onDocDown = (e) => {
      if (vizWrapRef.current && !vizWrapRef.current.contains(e.target)) {
        setShowMore(false);
      }
    };
    document.addEventListener("mousedown", onDocDown);
    return () => document.removeEventListener("mousedown", onDocDown);
  }, [showMore]);

  // Sub-group accordions inside Data Fields
  const [numOpen, setNumOpen] = useState(true);
  const [textOpen, setTextOpen] = useState(true);
  const [dateOpen, setDateOpen] = useState(true);
  const [locOpen, setLocOpen] = useState(true);
  const [flagsOpen, setFlagsOpen] = useState(false);
  const [toastMsg, setToastMsg] = useState("");

  const showToast = (msg) => {
    setToastMsg(msg);
    setTimeout(() => setToastMsg(""), 2500);
  };

  const activePage = pages.find((p) => p.id === activePageId) || pages[0];
  const selectedTile = activePage?.tiles.find((t) => selectedTileIds?.includes(t.id));

  const recommendations = useMemo(() => getSmartRecommendations(columns), [columns]);

  const handleAddRecommendation = (rec) => {
    if (mode === "view") return;
    const pw = activePage?.size?.w || 1920;
    const ph = activePage?.size?.h || 1080;
    const freeSpot = findFirstFreeSpot(activePage?.tiles || [], 640, 360, pw, ph);
    const newTile = createDefaultTile("chart", {
      spot: freeSpot,
      title: rec.label,
      chartConfig: {
        chartType: rec.chartType,
        xCol: rec.xCol,
        yCol: rec.yCol,
        agg: rec.agg || "sum",
        dateGrain: rec.dateGrain || "month",
        sort: rec.sort || "none",
      },
    }, pw, ph);
    dispatch({ type: "ADD_TILE", payload: newTile });
  };

  const handleAddTile = (typeId) => {
    if (mode === "view") return;
    const pw = activePage?.size?.w || 1920;
    const ph = activePage?.size?.h || 1080;
    const kind = typeId === "text" ? "text" : typeId === "slicer" ? "slicer" : "chart";
    const defW = kind === "slicer" ? 280 : kind === "text" ? 440 : Math.round((pw / 3) / 20) * 20;
    const defH = kind === "slicer" ? 180 : kind === "text" ? 100 : Math.round((ph / 3) / 20) * 20;
    const freeSpot = findFirstFreeSpot(activePage?.tiles || [], defW, defH, pw, ph);

    let initialCfg = { chartType: typeId };
    if (typeId === "map") {
      const latCol = (columns || []).find((c) => /^lat(itude)?$/i.test(typeof c === "string" ? c : c.name));
      const lonCol = (columns || []).find((c) => /^(lon|lng|longitude)$/i.test(typeof c === "string" ? c : c.name));
      if (latCol && lonCol) {
        initialCfg.xCol = typeof lonCol === "string" ? lonCol : lonCol.name;
        initialCfg.yCol = typeof latCol === "string" ? latCol : latCol.name;
      }
    }

    const newTile = createDefaultTile(kind, {
      spot: freeSpot,
      title: typeId === "text" ? "Dashboard Title" : typeId === "slicer" ? "Slicer Filter" : `${typeId.replace(/_/g, " ").toUpperCase()}`,
      chartConfig: initialCfg,
    }, pw, ph);
    dispatch({ type: "ADD_TILE", payload: newTile });
  };

  // Rigorous client-side column classification
  const categorized = useMemo(() => {
    const res = {
      numerical: [],
      date: [],
      location: [],
      flags: [],
      text: [],
    };

    (columns || []).forEach((col) => {
      const info = classifyColumn(col);
      if (info.group === "Flags") {
        res.flags.push(info);
      } else if (info.group === "LOCATION") {
        res.location.push(info);
      } else if (info.group === "DATE") {
        res.date.push(info);
      } else if (info.group === "NUMERICAL") {
        res.numerical.push(info);
      } else {
        res.text.push(info);
      }
    });

    return res;
  }, [columns]);

  // Search filtered fields
  const filteredCategorized = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return categorized;
    const match = (c) => c.name.toLowerCase().includes(q);
    return {
      numerical: categorized.numerical.filter(match),
      date: categorized.date.filter(match),
      location: categorized.location.filter(match),
      flags: categorized.flags.filter(match),
      text: categorized.text.filter(match),
    };
  }, [categorized, searchQuery]);

  // Click-to-assign field to currently selected chart tile
  const handleFieldClick = (colInfo) => {
    if (mode === "view") return;

    if (!selectedTile) {
      showToast("Select a tile to assign this field");
      return;
    }

    const colName = colInfo.name;
    const isNum = colInfo.group === "NUMERICAL";

    if (selectedTile.kind === "slicer") {
      dispatch({
        type: "UPDATE_TILE",
        payload: {
          tileId: selectedTile.id,
          updates: {
            slicer: { ...selectedTile.slicer, col: colName },
          },
        },
      });
      return;
    }

    if (selectedTile.kind !== "chart") return;

    const cfg = selectedTile.chartConfig || {};
    const cType = cfg.chartType || "bar";
    let updates = {};

    if (cType === "map") {
      if (/^lat/i.test(colName)) {
        updates = { yCol: colName };
      } else if (/^(lon|lng)/i.test(colName)) {
        updates = { xCol: colName };
      } else if (!cfg.xCol) {
        updates = { xCol: colName };
      } else {
        updates = { yCol: colName };
      }
    } else if (cType === "histogram" || cType === "box_plot") {
      if (cType === "box_plot" && !isNum && cfg.xCol) {
        updates = { yCol: colName };
      } else {
        updates = { xCol: colName };
      }
    } else if (cType === "kpi") {
      updates = { yCol: colName, xCol: cfg.xCol || colName, agg: isNum ? (colInfo.defaultAgg || "sum") : "count" };
    } else if (cType === "scatter") {
      if (!cfg.xCol) {
        updates = { xCol: colName };
      } else {
        updates = { yCol: colName, agg: "avg" };
      }
    } else if (cType === "stacked_bar" || cType === "stacked_bar_100") {
      if (!cfg.xCol) {
        updates = { xCol: colName };
      } else {
        updates = { stackCol: colName };
      }
    } else {
      // Standard category (X) + measure (Y) assignment
      if (isNum) {
        if (!cfg.yCol) {
          updates = { yCol: colName, agg: colInfo.defaultAgg || "sum" };
        } else if (!cfg.xCol) {
          updates = { xCol: colName };
        } else {
          updates = { yCol: colName, agg: colInfo.defaultAgg || "sum" };
        }
      } else {
        updates = { xCol: colName };
      }
    }

    dispatch({
      type: "UPDATE_TILE",
      payload: {
        tileId: selectedTile.id,
        updates: {
          chartConfig: {
            ...cfg,
            ...updates,
          },
        },
      },
    });
  };

  if (isCollapsed) {
    return (
      <aside className={`rpt-left-panel collapsed ${isOpen ? "drawer-open" : ""}`} aria-label="Collapsed Build Panel">
        <button
          type="button"
          className="rpt-rail-expand-btn"
          onClick={onToggleCollapse}
          title="Expand Build Panel"
          aria-label="Expand Build Panel"
        >
          »
        </button>
        <span className="rpt-rail-label" onClick={onToggleCollapse}>Build</span>
      </aside>
    );
  }

  return (
    <aside className={`rpt-left-panel ${isOpen ? "drawer-open" : ""}`}>
      {/* Panel Top Title + Collapse Chevron */}
      <div className="rpt-pane-top-bar">
        <span className="rpt-pane-top-title">Build</span>
        {onToggleCollapse && (
          <button
            type="button"
            className="rpt-pane-collapse-btn"
            onClick={onToggleCollapse}
            title="Collapse Build Panel"
            aria-label="Collapse Build Panel"
          >
            «
          </button>
        )}
      </div>
      {/* =========================================================================
          SECTION 1: VISUALIZATIONS (6-col icon-only grid, <=150px, More popover)
          ========================================================================= */}
      <div ref={vizWrapRef} className="rpt-viz-section">
        <div
          className="rpt-panel-header"
          style={{ cursor: "pointer", userSelect: "none" }}
          onClick={() => setVizSectionOpen(!vizSectionOpen)}
        >
          <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
            <span>📊 Visualizations</span>
            {selectedTile && (
              <span style={{ fontSize: 9, color: "var(--rpt-accent)", textTransform: "none" }}>
                (Active)
              </span>
            )}
          </span>
          <span style={{ fontSize: 11, color: "var(--rpt-muted)" }}>{vizSectionOpen ? "▴" : "▾"}</span>
        </div>

        {vizSectionOpen && (
          <div className="rpt-viz-grid-wrap">
            <div className="rpt-viz-grid">
              {VISUALIZATION_TYPES.map((v) => (
                <button
                  key={v.id}
                  type="button"
                  className="rpt-btn rpt-viz-icon-btn"
                  onClick={() => handleAddTile(v.id)}
                  title={v.label}
                  aria-label={v.label}
                >
                  <span>{VIZ_ICONS[v.id] || "📊"}</span>
                </button>
              ))}
              <button
                type="button"
                className={`rpt-btn rpt-viz-icon-btn ${showMore ? "rpt-btn-primary" : ""}`}
                onClick={() => setShowMore((prev) => !prev)}
                title="More chart types"
                aria-label="More chart types"
              >
                <span>⋯</span>
              </button>
            </div>

            {showMore && (
              <div className="rpt-more-viz-popover">
                <div className="rpt-more-viz-title">More Visuals</div>
                <div className="rpt-more-viz-list">
                  {MORE_VISUALIZATION_TYPES.map((v) => (
                    <button
                      key={v.id}
                      type="button"
                      className="rpt-btn rpt-more-viz-item"
                      onClick={() => {
                        handleAddTile(v.id);
                        setShowMore(false);
                      }}
                      title={v.label}
                      aria-label={v.label}
                    >
                      <span>📈</span>
                      <span className="rpt-more-viz-label">{v.label}</span>
                    </button>
                  ))}
                </div>
              </div>
            )}
          </div>
        )}
      </div>

      {/* =========================================================================
          SECTION 2: SMART RECOMMENDATIONS (Collapsible, default COLLAPSED)
          ========================================================================= */}
      {recommendations.length > 0 && (
        <div style={{ flexShrink: 0 }}>
          <div
            className="rpt-panel-header"
            style={{ cursor: "pointer", userSelect: "none", color: "var(--rpt-accent)" }}
            onClick={() => setRecSectionOpen(!recSectionOpen)}
          >
            <span>✨ Recommendations ({recommendations.length})</span>
            <span style={{ fontSize: 11, color: "var(--rpt-muted)" }}>{recSectionOpen ? "▴" : "▾"}</span>
          </div>

          {recSectionOpen && (
            <div style={{ padding: "8px 10px", display: "flex", flexDirection: "column", gap: 6, maxHeight: 160, overflowY: "auto", borderBottom: "1px solid var(--rpt-border)" }}>
              {recommendations.slice(0, 4).map((rec) => (
                <div
                  key={rec.id}
                  onClick={() => handleAddRecommendation(rec)}
                  className="rpt-rec-chip rpt-recommendation-card"
                  title={`${rec.reason}: click to add to canvas`}
                  style={{
                    background: "rgba(139, 92, 246, 0.12)",
                    border: "1px solid rgba(139, 92, 246, 0.3)",
                    borderRadius: 6,
                    padding: "6px 8px",
                    cursor: "pointer",
                    display: "flex",
                    flexDirection: "column",
                    gap: 2,
                  }}
                >
                  <div style={{ fontSize: 10, fontWeight: 600, color: "var(--rpt-text)", display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                    <span>+ {rec.chartType.toUpperCase()}</span>
                    <span style={{ fontSize: 8, color: "var(--rpt-accent)" }}>Click to Add</span>
                  </div>
                  <div style={{ fontSize: 10, color: "var(--rpt-muted)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {rec.label}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {/* =========================================================================
          SECTION 3: DATA FIELDS (flex: 1 1 auto, min-height: 0, sticky search, scroll)
          ========================================================================= */}
      <div style={{ display: "flex", flexDirection: "column", flex: "1 1 auto", minHeight: 0, overflow: "hidden" }}>
        {/* DATA FIELDS Header */}
        <div
          className="rpt-panel-header"
          style={{ cursor: "pointer", userSelect: "none", flexShrink: 0 }}
          onClick={() => setDataFieldsSectionOpen(!dataFieldsSectionOpen)}
        >
          <span>Data Fields</span>
          <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
            <span className="rpt-badge" style={{ fontSize: 10, background: "var(--rpt-panel-2)", border: "1px solid var(--rpt-border)", color: "var(--rpt-muted)", padding: "1px 6px", borderRadius: 10 }}>
              {columns.length}
            </span>
            <span style={{ fontSize: 11, color: "var(--rpt-muted)" }}>{dataFieldsSectionOpen ? "▴" : "▾"}</span>
          </div>
        </div>

        {dataFieldsSectionOpen && (
          <div className="rpt-fields-scroll">
            {/* Sticky Search Box */}
            <div className="rpt-fields-search-sticky">
              <input
                type="text"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="🔍 Search fields..."
                style={{
                  width: "100%",
                  padding: "5px 8px",
                  fontSize: 11,
                  border: "1px solid var(--rpt-border)",
                  borderRadius: 4,
                  outline: "none",
                }}
              />
            </div>

            {/* Tip for Field Assignment */}
            {selectedTile && selectedTile.kind === "chart" && (
              <div style={{ padding: "4px 6px", marginBottom: 4, background: "rgba(139, 92, 246, 0.1)", borderRadius: 4, fontSize: 10, color: "var(--rpt-accent)" }}>
                💡 Click field: Number → Y, Text/Date → X
              </div>
            )}

            {/* Fields Groups */}
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              {/* Numerical */}
              {filteredCategorized.numerical.length > 0 && (
                <div>
                  <div
                    className="rpt-section-title"
                    onClick={() => setNumOpen(!numOpen)}
                    style={{ padding: "2px 0 4px 0", color: "#60a5fa", cursor: "pointer", display: "flex", justifyContent: "space-between", alignItems: "center" }}
                  >
                    <span># Numerical ({filteredCategorized.numerical.length})</span>
                    <span style={{ fontSize: 9 }}>{numOpen ? "▴" : "▾"}</span>
                  </div>
                  {numOpen && filteredCategorized.numerical.map((col) => (
                    <div
                      key={col.name}
                      className="rpt-field-item"
                      onClick={() => handleFieldClick(col)}
                      title={selectedTile ? `Assign ${col.name} to selected visual` : col.name}
                      style={{
                        padding: "3px 6px",
                        fontSize: 11,
                        color: "var(--rpt-text)",
                        cursor: "pointer",
                        borderRadius: 4,
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "space-between",
                        backgroundColor: selectedTile?.chartConfig?.yCol === col.name ? "rgba(59, 130, 246, 0.2)" : "transparent",
                        border: selectedTile?.chartConfig?.yCol === col.name ? "1px solid #3b82f6" : "1px solid transparent",
                      }}
                    >
                      <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{col.name}</span>
                      <span style={{ fontSize: 9, color: "#3b82f6", fontWeight: 600 }}>
                        {selectedTile?.chartConfig?.yCol === col.name ? "Y-Axis" : col.defaultAgg || "123"}
                      </span>
                    </div>
                  ))}
                </div>
              )}

              {/* Text */}
              {filteredCategorized.text.length > 0 && (
                <div>
                  <div
                    className="rpt-section-title"
                    onClick={() => setTextOpen(!textOpen)}
                    style={{ padding: "2px 0 4px 0", color: "#10b981", cursor: "pointer", display: "flex", justifyContent: "space-between", alignItems: "center" }}
                  >
                    <span>Aa Text ({filteredCategorized.text.length})</span>
                    <span style={{ fontSize: 9 }}>{textOpen ? "▴" : "▾"}</span>
                  </div>
                  {textOpen && filteredCategorized.text.map((col) => (
                    <div
                      key={col.name}
                      className="rpt-field-item"
                      onClick={() => handleFieldClick(col)}
                      title={selectedTile ? `Assign ${col.name} to selected visual` : col.name}
                      style={{
                        padding: "3px 6px",
                        fontSize: 11,
                        color: "var(--rpt-text)",
                        cursor: "pointer",
                        borderRadius: 4,
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "space-between",
                        backgroundColor: selectedTile?.chartConfig?.xCol === col.name ? "rgba(16, 185, 129, 0.2)" : "transparent",
                        border: selectedTile?.chartConfig?.xCol === col.name ? "1px solid #10b981" : "1px solid transparent",
                      }}
                    >
                      <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{col.name}</span>
                      <span style={{ fontSize: 9, color: "#10b981", fontWeight: 600 }}>
                        {selectedTile?.chartConfig?.xCol === col.name ? "X-Axis" : (col.subType === "Identifier" ? "id" : "txt")}
                      </span>
                    </div>
                  ))}
                </div>
              )}

              {/* Date */}
              {filteredCategorized.date.length > 0 && (
                <div>
                  <div
                    className="rpt-section-title"
                    onClick={() => setDateOpen(!dateOpen)}
                    style={{ padding: "2px 0 4px 0", color: "#f59e0b", cursor: "pointer", display: "flex", justifyContent: "space-between", alignItems: "center" }}
                  >
                    <span>📅 Date ({filteredCategorized.date.length})</span>
                    <span style={{ fontSize: 9 }}>{dateOpen ? "▴" : "▾"}</span>
                  </div>
                  {dateOpen && filteredCategorized.date.map((col) => (
                    <div
                      key={col.name}
                      className="rpt-field-item"
                      onClick={() => handleFieldClick(col)}
                      title={selectedTile ? `Assign ${col.name} to selected visual` : col.name}
                      style={{
                        padding: "3px 6px",
                        fontSize: 11,
                        color: "var(--rpt-text)",
                        cursor: "pointer",
                        borderRadius: 4,
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "space-between",
                        backgroundColor: selectedTile?.chartConfig?.xCol === col.name ? "rgba(245, 158, 11, 0.2)" : "transparent",
                        border: selectedTile?.chartConfig?.xCol === col.name ? "1px solid #f59e0b" : "1px solid transparent",
                      }}
                    >
                      <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{col.name}</span>
                      <span style={{ fontSize: 9, color: "#f59e0b", fontWeight: 600 }}>
                        {selectedTile?.chartConfig?.xCol === col.name ? "X-Axis" : "date"}
                      </span>
                    </div>
                  ))}
                </div>
              )}

              {/* Location */}
              {filteredCategorized.location.length > 0 && (
                <div>
                  <div
                    className="rpt-section-title"
                    onClick={() => setLocOpen(!locOpen)}
                    style={{ padding: "2px 0 4px 0", color: "#ec4899", cursor: "pointer", display: "flex", justifyContent: "space-between", alignItems: "center" }}
                  >
                    <span>📍 Location ({filteredCategorized.location.length})</span>
                    <span style={{ fontSize: 9 }}>{locOpen ? "▴" : "▾"}</span>
                  </div>
                  {locOpen && filteredCategorized.location.map((col) => (
                    <div
                      key={col.name}
                      className="rpt-field-item"
                      onClick={() => handleFieldClick(col)}
                      title={selectedTile ? `Assign ${col.name} to selected visual` : col.name}
                      style={{
                        padding: "3px 6px",
                        fontSize: 11,
                        color: "var(--rpt-text)",
                        cursor: "pointer",
                        borderRadius: 4,
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "space-between",
                      }}
                    >
                      <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{col.name}</span>
                      <span style={{ fontSize: 9, color: "#ec4899", fontWeight: 600 }}>geo</span>
                    </div>
                  ))}
                </div>
              )}

              {/* Flags (Collapsed by default) */}
              {filteredCategorized.flags.length > 0 && (
                <div>
                  <div
                    className="rpt-section-title"
                    onClick={() => setFlagsOpen(!flagsOpen)}
                    style={{ padding: "2px 0 4px 0", color: "var(--rpt-muted)", cursor: "pointer", display: "flex", justifyContent: "space-between", alignItems: "center" }}
                  >
                    <span>🚩 Flags ({filteredCategorized.flags.length})</span>
                    <span style={{ fontSize: 9 }}>{flagsOpen ? "▴" : "▾"}</span>
                  </div>
                  {flagsOpen && filteredCategorized.flags.map((col) => (
                    <div key={col.name} className="rpt-field-item" onClick={() => handleFieldClick(col)} style={{ fontSize: 11, color: "var(--rpt-muted)", padding: "3px 6px", cursor: "pointer", borderRadius: 4 }}>
                      {col.name}
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        )}
      </div>

      {toastMsg && <div className="rpt-toast">{toastMsg}</div>}
    </aside>
  );
}
