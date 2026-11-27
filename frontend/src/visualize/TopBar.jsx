/**
 * frontend/src/visualize/TopBar.jsx
 * Top bar header with dashboard name, save, undo/redo, edit/view toggle,
 * generate dashboard, and export menu.
 */

import React, { useState, useRef, useEffect } from "react";
import { useDashboard } from "./dashboardContext";

export function TopBar({
  onSave,
  saveTime,
  isSaving,
  onGenerateDashboard,
  onExportPdf,
  onExportPng,
  onExportCsv,
  toggleLeftDrawer,
  toggleRightDrawer,
  isFullscreen = false,
  onToggleFullscreen,
  theme = "dark",
  onToggleTheme,
}) {
  const { state, dispatch } = useDashboard();
  const { present, past, future } = state;
  const [isEditingName, setIsEditingName] = useState(false);
  const [nameVal, setNameVal] = useState(present.name);
  const [exportMenuOpen, setExportMenuOpen] = useState(false);
  const [overflowMenuOpen, setOverflowMenuOpen] = useState(false);
  const [exportTheme, setExportTheme] = useState("current");
  // Responsive tiers via ResizeObserver:
  // 0 = full labels, 1 = icon-only labels, 2 = secondary items moved to "..." menu
  const [respTier, setRespTier] = useState(0);
  const [scrollXMode, setScrollXMode] = useState(false);

  const barRef = useRef(null);
  const outerRef = useRef(null);
  const exportBtnRef = useRef(null);
  const overflowBtnRef = useRef(null);
  const [menuPos, setMenuPos] = useState({ right: 8 });

  useEffect(() => {
    setNameVal(present.name);
  }, [present.name]);

  // ResizeObserver on the bar itself to progressively adapt without overlapping
  useEffect(() => {
    const bar = barRef.current;
    if (!bar) return;

    const evaluateWidth = () => {
      const w = bar.clientWidth;
      const winSmall = window.innerWidth < 900;
      setScrollXMode(winSmall || w < 520);
      if (w < 640) {
        setRespTier(2);
      } else if (w < 1120) {
        setRespTier(1);
      } else {
        setRespTier(0);
      }
    };

    evaluateWidth();
    let ro;
    if (window.ResizeObserver) {
      ro = new ResizeObserver(evaluateWidth);
      ro.observe(bar);
    }
    window.addEventListener("resize", evaluateWidth);
    return () => {
      if (ro) ro.disconnect();
      window.removeEventListener("resize", evaluateWidth);
    };
  }, []);

  useEffect(() => {
    if (!exportMenuOpen && !overflowMenuOpen) return;
    function handleClickOutside(e) {
      if (outerRef.current && !outerRef.current.contains(e.target)) {
        setExportMenuOpen(false);
        setOverflowMenuOpen(false);
      }
    }
    document.addEventListener("mousedown", handleClickOutside);
    return () => document.removeEventListener("mousedown", handleClickOutside);
  }, [exportMenuOpen, overflowMenuOpen]);

  const openPopoverRight = (btnEl) => {
    const outer = outerRef.current;
    if (!outer || !btnEl) return 8;
    const oRect = outer.getBoundingClientRect();
    const bRect = btnEl.getBoundingClientRect();
    return Math.max(8, Math.round(oRect.right - bRect.right));
  };

  const handleNameBlur = () => {
    setIsEditingName(false);
    if (nameVal.trim() && nameVal !== present.name) {
      dispatch({ type: "SET_DASHBOARD_NAME", payload: nameVal.trim() });
    } else {
      setNameVal(present.name);
    }
  };

  const handleNameKeyDown = (e) => {
    if (e.key === "Enter") {
      handleNameBlur();
    } else if (e.key === "Escape") {
      setNameVal(present.name);
      setIsEditingName(false);
    }
  };

  const showLabels = respTier === 0;
  const moveSecondaryToOverflow = respTier >= 2;
  const isEdit = present.mode === "edit";

  return (
    <div className="rpt-topbar-outer" ref={outerRef}>
      <header
        ref={barRef}
        data-rpt="topbar"
        className={`rpt-topbar ${showLabels ? "" : "compact-labels"} ${scrollXMode ? "scroll-x" : ""}`}
      >
        {/* Mobile drawer toggle (hidden > 768px) */}
        {toggleLeftDrawer && (
          <button
            type="button"
            className="rpt-btn rpt-mobile-drawer-btn"
            onClick={toggleLeftDrawer}
            title="Toggle Build Panel"
            aria-label="Toggle Build Panel"
          >
            ☰
          </button>
        )}

        {/* 1. Dashboard Name (flex: 1 1 140px; min: 100px; max: 260px) */}
        <div className="rpt-dash-name-wrap">
          {isEditingName ? (
            <input
              type="text"
              className="rpt-dash-name-input"
              value={nameVal}
              onChange={(e) => setNameVal(e.target.value)}
              onBlur={handleNameBlur}
              onKeyDown={handleNameKeyDown}
              autoFocus
            />
          ) : (
            <span
              className="rpt-dash-name-input"
              onClick={() => setIsEditingName(true)}
              title="Click to rename dashboard"
              style={{ cursor: "pointer" }}
            >
              {present.name || "Untitled Dashboard"}
            </span>
          )}
        </div>

        <span className="rpt-bar-divider" aria-hidden="true" />

        {/* 2. Save */}
        <button
          type="button"
          className="rpt-btn"
          onClick={onSave}
          disabled={isSaving}
          title="Save dashboard"
          aria-label="Save dashboard"
        >
          <span className="rpt-btn-icon">💾</span>
          {showLabels && <span className="rpt-btn-label">Save</span>}
        </button>
        {showLabels && saveTime && (
          <span className="rpt-save-status">Saved {saveTime}</span>
        )}

        <span className="rpt-bar-divider" aria-hidden="true" />

        {/* 3. Undo, Redo, [Paste] */}
        <button
          type="button"
          className="rpt-btn"
          disabled={past.length === 0}
          onClick={() => dispatch({ type: "UNDO" })}
          title="Undo (Ctrl+Z)"
          aria-label="Undo"
        >
          <span className="rpt-btn-icon">↩</span>
          {showLabels && <span className="rpt-btn-label">Undo</span>}
        </button>
        <button
          type="button"
          className="rpt-btn"
          disabled={future.length === 0}
          onClick={() => dispatch({ type: "REDO" })}
          title="Redo (Ctrl+Y)"
          aria-label="Redo"
        >
          <span className="rpt-btn-icon">↪</span>
          {showLabels && <span className="rpt-btn-label">Redo</span>}
        </button>
        {!moveSecondaryToOverflow && (
          <button
            type="button"
            className="rpt-btn"
            disabled={!isEdit || !present.clipboard || present.clipboard.length === 0}
            onClick={() => dispatch({ type: "PASTE_TILES" })}
            title="Paste (Ctrl+V)"
            aria-label="Paste"
          >
            <span className="rpt-btn-icon">📋</span>
            {showLabels && (
              <span className="rpt-btn-label">
                Paste{present.clipboard?.length ? ` (${present.clipboard.length})` : ""}
              </span>
            )}
          </button>
        )}

        <span className="rpt-bar-divider" aria-hidden="true" />

        {/* 4. Segmented Edit | View toggle, [Snap], [Grid] */}
        <div className="rpt-mode-toggle" role="group" aria-label="Mode selector">
          <button
            type="button"
            className={`rpt-mode-btn ${isEdit ? "active edit" : ""}`}
            onClick={() => dispatch({ type: "SET_MODE", payload: "edit" })}
          >
            Edit
          </button>
          <button
            type="button"
            className={`rpt-mode-btn ${!isEdit ? "active" : ""}`}
            onClick={() => dispatch({ type: "SET_MODE", payload: "view" })}
          >
            View
          </button>
        </div>

        {!moveSecondaryToOverflow && (
          <>
            <button
              type="button"
              className={`rpt-btn ${isEdit && present.settings?.snap ? "rpt-btn-primary" : ""}`}
              disabled={!isEdit}
              onClick={() =>
                dispatch({
                  type: "SET_SETTINGS",
                  payload: { snap: !present.settings?.snap },
                })
              }
              title="Toggle Snap to Grid"
              aria-label="Snap to Grid"
            >
              <span className="rpt-btn-icon">🧲</span>
              {showLabels && <span className="rpt-btn-label">Snap</span>}
            </button>

            <button
              type="button"
              className={`rpt-btn ${isEdit && present.settings?.showGrid ? "rpt-btn-primary" : ""}`}
              disabled={!isEdit}
              onClick={() =>
                dispatch({
                  type: "SET_SETTINGS",
                  payload: { showGrid: !present.settings?.showGrid },
                })
              }
              title="Toggle Grid Dots"
              aria-label="Toggle Grid"
            >
              <span className="rpt-btn-icon">▦</span>
              {showLabels && <span className="rpt-btn-label">Grid</span>}
            </button>
          </>
        )}

        <span className="rpt-bar-divider" aria-hidden="true" />

        {/* 5. Generate, Export */}
        <button
          type="button"
          className="rpt-btn rpt-btn-primary"
          onClick={onGenerateDashboard}
          title="Generate Dashboard"
          aria-label="Generate Dashboard"
        >
          <span className="rpt-btn-icon">✨</span>
          {showLabels && <span className="rpt-btn-label">Generate</span>}
        </button>

        <button
          ref={exportBtnRef}
          type="button"
          className="rpt-btn"
          onClick={() => {
            setOverflowMenuOpen(false);
            setMenuPos({ right: openPopoverRight(exportBtnRef.current) });
            setExportMenuOpen((v) => !v);
          }}
          title="Export Dashboard"
        >
          <span>Export ▾</span>
        </button>

        <span className="rpt-bar-divider" aria-hidden="true" />

        {/* 6. Theme, Fullscreen (or "..." overflow when Tier 2) */}
        {moveSecondaryToOverflow && (
          <button
            ref={overflowBtnRef}
            type="button"
            className="rpt-btn"
            onClick={() => {
              setExportMenuOpen(false);
              setMenuPos({ right: openPopoverRight(overflowBtnRef.current) });
              setOverflowMenuOpen((v) => !v);
            }}
            title="More toolbar options"
            aria-label="More toolbar options"
          >
            ⋯
          </button>
        )}

        {!moveSecondaryToOverflow && (
          <button
            type="button"
            className="rpt-btn rpt-theme-toggle-btn"
            onClick={() => onToggleTheme?.()}
            title={`Switch to ${theme === "light" ? "dark" : "light"} theme (Ctrl+Shift+T)`}
            aria-label={`Switch to ${theme === "light" ? "dark" : "light"} theme`}
          >
            <span className="rpt-btn-icon">{theme === "light" ? "🌙" : "☀️"}</span>
            {showLabels && <span className="rpt-btn-label">{theme === "light" ? "Dark" : "Light"}</span>}
          </button>
        )}

        {onToggleFullscreen && (
          <button
            type="button"
            className="rpt-btn"
            onClick={onToggleFullscreen}
            title={isFullscreen ? "Exit Fullscreen (Esc)" : "Fullscreen Workspace"}
            aria-label={isFullscreen ? "Exit Fullscreen" : "Fullscreen"}
          >
            <span className="rpt-btn-icon">{isFullscreen ? "🗗" : "⛶"}</span>
            {showLabels && <span className="rpt-btn-label">{isFullscreen ? "Exit" : "Full"}</span>}
          </button>
        )}

        {toggleRightDrawer && (
          <button
            type="button"
            className="rpt-btn rpt-mobile-drawer-btn"
            onClick={toggleRightDrawer}
            title="Toggle Properties Panel"
            aria-label="Toggle Properties Panel"
          >
            ▤
          </button>
        )}
      </header>

      {/* Export Menu Popover (outside bar header so scroll-x never clips it) */}
      {exportMenuOpen && (
        <div className="rpt-export-menu" style={{ right: menuPos.right }}>
          <div style={{ padding: "6px 14px 8px 14px", borderBottom: "1px solid var(--rpt-border)" }}>
            <div style={{ fontSize: 10, color: "var(--rpt-muted)", textTransform: "uppercase", fontWeight: 700, marginBottom: 4 }}>
              Export Theme
            </div>
            <select
              value={exportTheme}
              onChange={(e) => setExportTheme(e.target.value)}
              style={{
                width: "100%",
                border: "1px solid var(--rpt-border)",
                borderRadius: 4,
                padding: "3px 6px",
                fontSize: 11,
                outline: "none",
              }}
            >
              <option value="current">Current ({theme})</option>
              <option value="light">Light</option>
              <option value="dark">Dark</option>
            </select>
          </div>
          <button
            type="button"
            className="rpt-export-menu-item"
            onClick={() => {
              setExportMenuOpen(false);
              onExportPdf?.(exportTheme);
            }}
          >
            📄 Export PDF (All Pages)
          </button>
          <button
            type="button"
            className="rpt-export-menu-item"
            onClick={() => {
              setExportMenuOpen(false);
              onExportPng?.(exportTheme);
            }}
          >
            🖼️ Export PNG (Current Page)
          </button>
          <button
            type="button"
            className="rpt-export-menu-item"
            onClick={() => {
              setExportMenuOpen(false);
              onExportCsv?.();
            }}
          >
            📊 Export CSV Data
          </button>
        </div>
      )}

      {/* "..." Overflow Menu Popover for Tier 2 narrow bars */}
      {overflowMenuOpen && moveSecondaryToOverflow && (
        <div className="rpt-export-menu" style={{ right: menuPos.right }}>
          <button
            type="button"
            className="rpt-export-menu-item"
            disabled={!isEdit || !present.clipboard || present.clipboard.length === 0}
            onClick={() => {
              setOverflowMenuOpen(false);
              dispatch({ type: "PASTE_TILES" });
            }}
          >
            📋 Paste{present.clipboard?.length ? ` (${present.clipboard.length})` : ""}
          </button>
          <button
            type="button"
            className="rpt-export-menu-item"
            disabled={!isEdit}
            onClick={() => {
              setOverflowMenuOpen(false);
              dispatch({ type: "SET_SETTINGS", payload: { snap: !present.settings?.snap } });
            }}
          >
            🧲 Snap: {present.settings?.snap ? "ON" : "OFF"}
          </button>
          <button
            type="button"
            className="rpt-export-menu-item"
            disabled={!isEdit}
            onClick={() => {
              setOverflowMenuOpen(false);
              dispatch({ type: "SET_SETTINGS", payload: { showGrid: !present.settings?.showGrid } });
            }}
          >
            ▦ Grid: {present.settings?.showGrid ? "ON" : "OFF"}
          </button>
          <button
            type="button"
            className="rpt-export-menu-item"
            onClick={() => {
              setOverflowMenuOpen(false);
              onToggleTheme?.();
            }}
          >
            {theme === "light" ? "🌙 Switch to Dark" : "☀️ Switch to Light"}
          </button>
        </div>
      )}
    </div>
  );
}
