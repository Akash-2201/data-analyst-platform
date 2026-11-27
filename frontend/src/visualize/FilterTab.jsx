/**
 * frontend/src/visualize/FilterTab.jsx
 * FILTERS tab in RightPanel: per-page filter list with checkbox values,
 * Select All / Clear, and active filter badge.
 */

import React, { useState, useEffect } from "react";
import { useDashboard } from "./dashboardContext";
import { fetchColumnDistinctValues } from "./ChartTileContent";

export function FilterTab({ columns = [], datasetId }) {
  const { state, dispatch } = useDashboard();
  const { present } = state;
  const { activePageId, pages } = present;
  const activePage = pages.find((p) => p.id === activePageId) || pages[0];
  const pageFilters = activePage?.filters || [];

  const [selectedColToAdd, setSelectedColToAdd] = useState("");
  const [colValuesMap, setColValuesMap] = useState({});

  const colNames = (columns || []).map((c) => (typeof c === "string" ? c : c.name));

  useEffect(() => {
    let alive = true;
    pageFilters.forEach((f) => {
      if (!f.col || colValuesMap[f.col]) return;
      fetchColumnDistinctValues(datasetId, f.col, columns).then((vals) => {
        if (alive && vals.length > 0) {
          setColValuesMap((prev) => ({ ...prev, [f.col]: vals }));
        }
      });
    });
    return () => { alive = false; };
  }, [pageFilters, datasetId, columns, colValuesMap]);

  const getAvailableValues = (colName) => {
    if (colValuesMap[colName]?.length > 0) return colValuesMap[colName];
    const colObj = columns.find((c) => (typeof c === "string" ? c === colName : c.name === colName));
    return (colObj?.sample_values || []).map(String);
  };

  const handleAddFilter = async (colName) => {
    if (!colName) return;
    const vals = await fetchColumnDistinctValues(datasetId, colName, columns);
    const list = vals.length > 0 ? vals : getAvailableValues(colName);
    if (list.length > 0) {
      setColValuesMap((prev) => ({ ...prev, [colName]: list }));
    }
    dispatch({
      type: "SET_PAGE_FILTER",
      payload: { col: colName, values: list.length > 0 ? list : ["Value 1", "Value 2"] },
    });
    setSelectedColToAdd("");
  };

  const handleRemoveFilter = (colName) => {
    dispatch({
      type: "CLEAR_PAGE_FILTER",
      payload: { col: colName },
    });
  };

  const handleToggleValue = (colName, val) => {
    const existing = pageFilters.find((f) => f.col === colName);
    if (!existing) return;
    const currentVals = (existing.values || []).map(String);
    const sVal = String(val);
    const newVals = currentVals.includes(sVal)
      ? currentVals.filter((v) => v !== sVal)
      : [...currentVals, sVal];
    dispatch({
      type: "SET_PAGE_FILTER",
      payload: { col: colName, values: newVals },
    });
  };

  const handleSelectAll = (colName) => {
    const allVals = getAvailableValues(colName);
    dispatch({
      type: "SET_PAGE_FILTER",
      payload: { col: colName, values: allVals.length > 0 ? allVals : ["Value 1", "Value 2"] },
    });
  };

  const handleClearAll = (colName) => {
    dispatch({
      type: "SET_PAGE_FILTER",
      payload: { col: colName, values: [] },
    });
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      <div>
        <div style={{ fontSize: 11, fontWeight: 600, color: "var(--rpt-muted)", textTransform: "uppercase", marginBottom: 6 }}>
          Filters on {activePage?.name || "Page"}
        </div>
        <div style={{ fontSize: 11, color: "var(--rpt-muted)", marginBottom: 8 }}>
          Filters configured here apply across all visuals on this page.
        </div>

        {/* Add Filter Dropdown */}
        <div style={{ display: "flex", gap: 6 }}>
          <select
            value={selectedColToAdd}
            onChange={(e) => setSelectedColToAdd(e.target.value)}
            style={{
              flex: 1,
              border: "1px solid var(--rpt-border)",
              padding: "5px 8px",
              borderRadius: 6,
              fontSize: 11,
            }}
          >
            <option value="">+ Add Column Filter...</option>
            {colNames.map((c) => (
              <option key={c} value={c} disabled={pageFilters.some((f) => f.col === c)}>
                {c}
              </option>
            ))}
          </select>
          <button
            type="button"
            className="rpt-btn rpt-btn-primary"
            disabled={!selectedColToAdd}
            onClick={() => handleAddFilter(selectedColToAdd)}
            style={{ fontSize: 11, padding: "4px 8px" }}
          >
            Add
          </button>
        </div>
      </div>

      {/* Filter Cards */}
      {pageFilters.length === 0 ? (
        <div className="rpt-empty-state-hint" style={{ padding: "24px 8px" }}>
          <span>🔍</span>
          <span>No filters applied to this page yet.</span>
        </div>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          {pageFilters.map((filt) => {
            const avail = getAvailableValues(filt.col);
            const availableValues = avail.length > 0 ? avail : (filt.values || []);

            return (
              <div
                key={filt.col}
                style={{
                  background: "var(--rpt-panel-2)",
                  border: "1px solid var(--rpt-border)",
                  borderRadius: 6,
                  padding: 10,
                  display: "flex",
                  flexDirection: "column",
                  gap: 8,
                }}
              >
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                  <span style={{ fontSize: 12, fontWeight: 600, color: "var(--rpt-text)" }}>
                    {filt.col}
                  </span>
                  <button
                    type="button"
                    className="rpt-hover-icon-btn danger"
                    onClick={() => handleRemoveFilter(filt.col)}
                    title="Remove filter"
                  >
                    ✕
                  </button>
                </div>

                <div style={{ display: "flex", gap: 6 }}>
                  <button
                    type="button"
                    className="rpt-btn"
                    style={{ fontSize: 10, padding: "2px 6px" }}
                    onClick={() => handleSelectAll(filt.col)}
                  >
                    Select All
                  </button>
                  <button
                    type="button"
                    className="rpt-btn"
                    style={{ fontSize: 10, padding: "2px 6px" }}
                    onClick={() => handleClearAll(filt.col)}
                  >
                    Clear
                  </button>
                </div>

                {/* Values Checkbox List */}
                <div style={{ display: "flex", flexDirection: "column", gap: 4, maxHeight: 140, overflowY: "auto" }}>
                  {availableValues.map((val) => {
                    const isChecked = (filt.values || []).map(String).includes(String(val));
                    return (
                      <label
                        key={String(val)}
                        style={{
                          display: "flex",
                          alignItems: "center",
                          gap: 6,
                          fontSize: 11,
                          color: isChecked ? "var(--rpt-text)" : "var(--rpt-muted)",
                          cursor: "pointer",
                        }}
                      >
                        <input
                          type="checkbox"
                          checked={isChecked}
                          onChange={() => handleToggleValue(filt.col, val)}
                          style={{ accentColor: "var(--rpt-accent)" }}
                        />
                        <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                          {String(val)}
                        </span>
                      </label>
                    );
                  })}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
