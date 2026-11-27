/**
 * frontend/src/visualize/DashboardShell.jsx
 * Root shell orchestrating the 3-column Power BI dashboard layout,
 * state reducer, keyboard shortcuts, and storage persistence.
 */

import React, { useReducer, useState, useEffect, useRef, useCallback } from "react";
import "./visualize.css";
import { makeInitialDashboard, clampTilePx } from "./utils";
import { dashboardReducer, createInitialState } from "./dashboardReducer";
import { DashboardProvider } from "./dashboardContext";
import { TopBar } from "./TopBar";
import { PageTabs } from "./PageTabs";
import { LeftPanel } from "./LeftPanel";
import { RightPanel } from "./RightPanel";
import { Canvas } from "./Canvas";
import {
  exportDashboardPdf,
  exportElementAsPng,
  exportDataAsCsv,
} from "./exportService";
import { generateAutoDashboardPage } from "./autoDashboard";

export function DashboardShell({
  reportState,
  setReportState,
  datasetId,
  columns = [],
  datasetFilename = "Dashboard",
  userId = "default",
  renderTileContent,
  onExportPdf,
  onExportPng,
  onExportCsv,
  onGenerateDashboard,
}) {
  const storageKey = `datalyst_dash_${userId}_${datasetId || "temp"}`;

  // Initialize from parent reportState (survives tab unmount/remount), else localStorage, else default
  const getInitialState = () => {
    if (reportState && reportState.__datasetId === datasetId && Array.isArray(reportState.pages) && reportState.pages.length > 0) {
      const { __past, __future, __datasetId, __zoomMode, ...cleanPresent } = reportState;
      return {
        past: Array.isArray(__past) ? __past : [],
        present: cleanPresent,
        future: Array.isArray(__future) ? __future : [],
      };
    }
    try {
      if (datasetId) {
        const saved = localStorage.getItem(storageKey);
        if (saved) {
          const parsed = JSON.parse(saved);
          if (parsed && Array.isArray(parsed.pages) && parsed.pages.length > 0) {
            return createInitialState({ ...parsed, mode: "edit", selectedTileIds: [] });
          }
        }
      }
    } catch (e) {
      console.warn("Could not read dashboard from localStorage", e);
    }
    return createInitialState(makeInitialDashboard(datasetFilename));
  };

  const [state, dispatch] = useReducer(dashboardReducer, null, getInitialState);
  const [saveTime, setSaveTime] = useState("");
  const [isSaving, setIsSaving] = useState(false);
  const [exportProgress, setExportProgress] = useState(null);
  const [toastMsg, setToastMsg] = useState("");
  const [leftDrawerOpen, setLeftDrawerOpen] = useState(false);
  const [rightDrawerOpen, setRightDrawerOpen] = useState(false);
  const [isFullscreen, setIsFullscreen] = useState(false);

  const showToast = useCallback((msg) => {
    setToastMsg(msg);
    setTimeout(() => setToastMsg(""), 3000);
  }, []);

  // Panel visibility remembered in session
  const [leftPanelVisible, setLeftPanelVisible] = useState(() => {
    try {
      const s = sessionStorage.getItem("datalyst_viz_left_visible");
      return s !== null ? JSON.parse(s) : true;
    } catch {
      return true;
    }
  });
  const [rightPanelVisible, setRightPanelVisible] = useState(() => {
    try {
      const s = sessionStorage.getItem("datalyst_viz_right_visible");
      return s !== null ? JSON.parse(s) : true;
    } catch {
      return true;
    }
  });

  const toggleLeftPanel = useCallback(() => {
    setLeftPanelVisible((prev) => {
      const next = !prev;
      try { sessionStorage.setItem("datalyst_viz_left_visible", JSON.stringify(next)); } catch { }
      return next;
    });
  }, []);

  const toggleRightPanel = useCallback(() => {
    setRightPanelVisible((prev) => {
      const next = !prev;
      try { sessionStorage.setItem("datalyst_viz_right_visible", JSON.stringify(next)); } catch { }
      return next;
    });
  }, []);

  const canvasRef = useRef(null);
  const rootRef = useRef(null);
  const [zoomMode, setZoomMode] = useState(() => reportState?.__datasetId === datasetId && reportState.__zoomMode !== undefined ? reportState.__zoomMode : "fitPage"); // "fitPage" | "fitWidth" | number
  const [scale, setScale] = useState(1);
  const [fitScale, setFitScale] = useState(1);

  // Sync live state to App wrapper so unmounting on tab switch preserves state & history
  useEffect(() => {
    if (!setReportState) return;
    setReportState({
      ...state.present,
      __past: state.past,
      __future: state.future,
      __datasetId: datasetId,
      __zoomMode: zoomMode,
    });
  }, [state.present, state.past, state.future, datasetId, zoomMode, setReportState]);

  const lastTopRef = useRef(-1);

  // Measure workspace top offset (in normal flow) for STEP 2 height calculation, and attach rpt-active body class
  const measureTop = useCallback(() => {
    if (!rootRef.current) return;
    const topVal = document.fullscreenElement
      ? 0
      : Math.max(0, Math.round(rootRef.current.getBoundingClientRect().top + (window.scrollY || window.pageYOffset || 0)));
    if (topVal !== lastTopRef.current) {
      lastTopRef.current = topVal;
      rootRef.current.style.setProperty("--rpt-top", `${topVal}px`);
    }
  }, []);

  useEffect(() => {
    document.body.classList.add("rpt-active");
    window.scrollTo(0, 0);
    measureTop();
    window.addEventListener("resize", measureTop);
    const onFsMeasure = () => measureTop();
    document.addEventListener("fullscreenchange", onFsMeasure);
    let ro;
    if (window.ResizeObserver) {
      ro = new ResizeObserver(measureTop);
      ro.observe(document.body);
    }
    return () => {
      try {
        window.removeEventListener("resize", measureTop);
        document.removeEventListener("fullscreenchange", onFsMeasure);
        if (ro) ro.disconnect();
        if (document.fullscreenElement) {
          document.exitFullscreen().catch(() => {});
        }
      } finally {
        document.body.classList.remove("rpt-active");
      }
    };
  }, [measureTop]);

  useEffect(() => {
    const onFsChange = () => {
      setIsFullscreen(!!document.fullscreenElement);
    };
    document.addEventListener("fullscreenchange", onFsChange);
    return () => document.removeEventListener("fullscreenchange", onFsChange);
  }, []);

  // Dev-mode self-check helper for automated layout & overlap assertions
  useEffect(() => {
    if (!import.meta.env.DEV) return;

    window.__rptSelfCheck = () => {
      const tb = document.querySelector('[data-rpt="topbar"]');
      const rootEl = document.querySelector(".rpt-dashboard-root");
      const sb = document.querySelector('[data-rpt="statusbar"]');

      const overlaps = [];
      if (tb) {
        const items = Array.from(
          tb.querySelectorAll('button, input, select, [class*="badge"]')
        ).filter((el) => {
          if (el.closest(".rpt-topbar-popover, .rpt-export-menu")) return false;
          const st = window.getComputedStyle(el);
          if (st.display === "none" || st.visibility === "hidden" || parseFloat(st.opacity) === 0) {
            return false;
          }
          const r = el.getBoundingClientRect();
          return r.width > 0 && r.height > 0;
        });

        const describeEl = (el) =>
          (el.getAttribute("aria-label") ||
            el.getAttribute("title") ||
            el.textContent?.trim() ||
            el.value ||
            el.className ||
            el.tagName).slice(0, 40);

        for (let i = 0; i < items.length; i++) {
          const a = items[i];
          const r1 = a.getBoundingClientRect();
          for (let j = i + 1; j < items.length; j++) {
            const b = items[j];
            if (a.contains(b) || b.contains(a)) continue;
            const r2 = b.getBoundingClientRect();
            const ix = Math.min(r1.right, r2.right) - Math.max(r1.left, r2.left);
            const iy = Math.min(r1.bottom, r2.bottom) - Math.max(r1.top, r2.top);
            if (ix > 1 && iy > 1) {
              overlaps.push({
                a: describeEl(a),
                b: describeEl(b),
                ix: Math.round(ix),
                iy: Math.round(iy),
              });
            }
          }
        }
      }

      const rootRect = rootEl ? rootEl.getBoundingClientRect() : null;
      const sbRect = sb ? sb.getBoundingClientRect() : null;
      const workspaceBottomGap = rootRect
        ? Math.round(window.innerHeight - rootRect.bottom)
        : null;
      const statusBarVisible = Boolean(
        sbRect &&
          sbRect.height > 0 &&
          sbRect.top >= -1 &&
          sbRect.bottom <= window.innerHeight + 1
      );
      const pageScrollable =
        document.documentElement.scrollHeight > document.documentElement.clientHeight + 2 ||
        document.body.scrollHeight > document.body.clientHeight + 2;
      const topbarOverflowing = Boolean(tb && tb.scrollWidth > tb.clientWidth + 2);

      return {
        overlaps,
        workspaceBottomGap,
        statusBarVisible,
        pageScrollable,
        topbarOverflowing,
      };
    };

    return () => {
      try {
        delete window.__rptSelfCheck;
      } catch {
        window.__rptSelfCheck = undefined;
      }
    };
  }, []);

  const handleToggleFullscreen = async () => {
    try {
      if (!document.fullscreenElement) {
        if (rootRef.current?.requestFullscreen) {
          await rootRef.current.requestFullscreen();
        }
      } else {
        if (document.exitFullscreen) {
          await document.exitFullscreen();
        }
      }
    } catch (err) {
      console.warn("Fullscreen toggle error:", err);
      showToast("Fullscreen blocked by browser");
    }
  };

  const activePage = state.present.pages.find((p) => p.id === state.present.activePageId) || state.present.pages[0];
  const theme = state.present.settings?.theme || "light";

  const handleToggleTheme = useCallback((targetTheme) => {
    const next = targetTheme || (theme === "light" ? "dark" : "light");
    try {
      localStorage.setItem("datalyst_viz_theme", next);
    } catch { }
    dispatch({
      type: "SET_SETTINGS",
      payload: { theme: next },
    });
    showToast(`Switched to ${next} theme`);
  }, [theme, dispatch, showToast]);

  const handleGenerateDashboard = () => {
    const autoPage = generateAutoDashboardPage(columns, state.present.pages);
    dispatch({ type: "ADD_GENERATED_PAGE", payload: autoPage });
  };

  const handleExportPdf = async (exportTheme = "current") => {
    try {
      await exportDashboardPdf({
        dashboard: state.present,
        datasetFilename,
        canvasRef,
        exportTheme,
        currentTheme: theme,
        onProgress: (msg) => setExportProgress(msg),
        onSwitchPage: (pageId) => dispatch({ type: "SET_ACTIVE_PAGE", payload: pageId }),
      });
    } catch (err) {
      console.error("PDF export failed", err);
      alert(`Export failed: ${err.message}`);
    } finally {
      setExportProgress(null);
    }
  };

  const handleExportPng = async (exportTheme = "current") => {
    if (canvasRef.current) {
      await exportElementAsPng(
        canvasRef.current,
        `${datasetFilename}_${activePage?.name || "page"}`,
        exportTheme,
        theme
      );
    }
  };

  const handleExportCsv = () => {
    // Collect sample rows from columns or tiles
    const rows = [];
    const colNames = (columns || []).map((c) => (typeof c === "string" ? c : c.name));
    for (let i = 0; i < 20; i++) {
      const row = {};
      columns.forEach((c) => {
        const name = typeof c === "string" ? c : c.name;
        row[name] = c.sample_values ? c.sample_values[i] : "";
      });
      rows.push(row);
    }
    exportDataAsCsv(`${datasetFilename}_data.csv`, rows, colNames);
  };

  // Autosave draft (debounced by 2 seconds)
  useEffect(() => {
    if (!datasetId) return;
    const timer = setTimeout(() => {
      try {
        localStorage.setItem(storageKey, JSON.stringify(state.present));
      } catch (err) {
        console.warn("Autosave to localStorage failed", err);
      }
    }, 2000);
    return () => clearTimeout(timer);
  }, [state.present, datasetId, storageKey]);

  // Explicit Save
  const handleSave = useCallback(() => {
    setIsSaving(true);
    try {
      if (datasetId) {
        localStorage.setItem(storageKey, JSON.stringify(state.present));
      }
      const now = new Date();
      const timeStr = `${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}`;
      setSaveTime(timeStr);
    } catch (err) {
      console.error("Save failed", err);
    } finally {
      setIsSaving(false);
    }
  }, [datasetId, storageKey, state.present]);

  // ONE keyboard listener attached directly to the workspace root (never window/document)
  const handleRootKeyDown = useCallback((e) => {
    const targetEl = e.target;
    const tag = targetEl?.tagName?.toLowerCase();
    if (tag === "input" || tag === "textarea" || tag === "select" || targetEl?.isContentEditable) {
      return;
    }

    const activePg = state.present.pages.find((p) => p.id === state.present.activePageId) || state.present.pages[0];
    const selectedIds = state.present.selectedTileIds || [];
    const isEdit = state.present.mode === "edit";
    const isMac = navigator.platform.toUpperCase().indexOf("MAC") >= 0;
    const modKey = isMac ? e.metaKey : e.ctrlKey;

    // Arrow key nudge ONLY when in edit mode and at least one tile is selected
    if (
      isEdit &&
      selectedIds.length > 0 &&
      (e.key === "ArrowLeft" || e.key === "ArrowRight" || e.key === "ArrowUp" || e.key === "ArrowDown")
    ) {
      e.preventDefault();
      const step = state.present.settings?.snap ? 20 : 1;
      const nudgeStep = e.shiftKey ? step * 10 : step;
      const dx = e.key === "ArrowLeft" ? -nudgeStep : e.key === "ArrowRight" ? nudgeStep : 0;
      const dy = e.key === "ArrowUp" ? -nudgeStep : e.key === "ArrowDown" ? nudgeStep : 0;
      const pageW = activePg?.size?.w || 1920;
      const pageH = activePg?.size?.h || 1080;
      const updates = [];
      (activePg?.tiles || []).forEach((t) => {
        if (selectedIds.includes(t.id)) {
          const clamped = clampTilePx(t.x + dx, t.y + dy, t.w, t.h, pageW, pageH);
          updates.push({ tileId: t.id, ...clamped });
        }
      });
      if (updates.length > 0) {
        dispatch({ type: "UPDATE_TILES_LAYOUT", payload: updates });
      }
      return;
    }

    if (e.key === "Delete" || e.key === "Backspace") {
      if (isEdit && selectedIds.length > 0) {
        e.preventDefault();
        dispatch({ type: "DELETE_TILES" });
      }
    } else if (modKey && e.key.toLowerCase() === "z" && !e.shiftKey) {
      e.preventDefault();
      dispatch({ type: "UNDO" });
    } else if ((modKey && e.key.toLowerCase() === "y") || (modKey && e.shiftKey && e.key.toLowerCase() === "z")) {
      e.preventDefault();
      dispatch({ type: "REDO" });
    } else if (modKey && e.key.toLowerCase() === "c") {
      if (selectedIds.length > 0 && !window.getSelection()?.toString()) {
        e.preventDefault();
        dispatch({ type: "COPY_TILES" });
      }
    } else if (modKey && e.key.toLowerCase() === "v") {
      if (isEdit && state.present.clipboard?.length > 0) {
        e.preventDefault();
        dispatch({ type: "PASTE_TILES" });
      }
    } else if (modKey && e.key.toLowerCase() === "d") {
      if (isEdit && selectedIds.length > 0) {
        e.preventDefault();
        dispatch({ type: "DUPLICATE_TILES" });
      }
    } else if (modKey && e.shiftKey && e.key.toLowerCase() === "t") {
      e.preventDefault();
      handleToggleTheme();
    }
  }, [state.present, handleToggleTheme]);

  const handleRootPointerDown = useCallback((e) => {
    const t = e.target;
    const tag = t?.tagName?.toLowerCase();
    if (tag === "input" || tag === "textarea" || tag === "select" || t?.isContentEditable) {
      return;
    }
    if (rootRef.current && document.activeElement !== rootRef.current) {
      rootRef.current.focus({ preventScroll: true });
    }
  }, []);

  const contextValue = {
    state,
    dispatch,
    theme,
    activePage: state.present.pages.find((p) => p.id === state.present.activePageId) || state.present.pages[0],
    zoom: {
      zoomMode,
      setZoomMode,
      scale,
      setScale,
      fitScale,
      setFitScale,
    },
  };

  return (
    <DashboardProvider value={contextValue}>
      {/* Normal-flow Workspace Root */}
      <div
        ref={rootRef}
        tabIndex={-1}
        onKeyDown={handleRootKeyDown}
        onPointerDown={handleRootPointerDown}
        className="rpt-dashboard-root"
        data-theme={theme}
        style={isFullscreen ? { height: "100dvh", width: "100vw" } : undefined}
      >
        {/* Floating Toast (scoped inside workspace root, no position:fixed) */}
        {toastMsg && (
          <div
            className="rpt-toast"
            style={{
              position: "absolute",
              bottom: 44,
              left: "50%",
              transform: "translateX(-50%)",
              zIndex: 300,
              background: "#8b5cf6",
              color: "#ffffff",
              padding: "8px 18px",
              borderRadius: 20,
              fontSize: 12,
              fontWeight: 600,
              boxShadow: "0 6px 20px rgba(0,0,0,0.5)",
              pointerEvents: "none",
            }}
          >
            {toastMsg}
          </div>
        )}
        {/* LEFT PANEL (240px or 32px collapsed rail) */}
        <LeftPanel
          columns={columns}
          isOpen={leftDrawerOpen}
          isCollapsed={!leftPanelVisible}
          onToggleCollapse={toggleLeftPanel}
        />

        {/* CENTER WORKSPACE */}
        <div className="rpt-center-col">
          {exportProgress && (
            <div
              style={{
                position: "absolute",
                top: 56,
                left: "50%",
                transform: "translateX(-50%)",
                zIndex: 200,
                background: "#8b5cf6",
                color: "#ffffff",
                padding: "8px 16px",
                borderRadius: 20,
                fontSize: 12,
                fontWeight: 600,
                boxShadow: "0 6px 20px rgba(0,0,0,0.5)",
              }}
            >
              ⏳ {exportProgress}
            </div>
          )}

          <TopBar
            onSave={handleSave}
            saveTime={saveTime}
            isSaving={isSaving}
            onGenerateDashboard={onGenerateDashboard || handleGenerateDashboard}
            onExportPdf={handleExportPdf}
            onExportPng={handleExportPng}
            onExportCsv={onExportCsv || handleExportCsv}
            isFullscreen={isFullscreen}
            onToggleFullscreen={handleToggleFullscreen}
            theme={theme}
            onToggleTheme={handleToggleTheme}
            toggleLeftDrawer={() => {
              if (window.innerWidth <= 768) {
                setLeftDrawerOpen(!leftDrawerOpen);
              } else {
                toggleLeftPanel();
              }
            }}
            toggleRightDrawer={() => {
              if (window.innerWidth <= 768) {
                setRightDrawerOpen(!rightDrawerOpen);
              } else {
                toggleRightPanel();
              }
            }}
          />

          <Canvas
            datasetId={datasetId}
            columns={columns}
            renderTileContent={renderTileContent}
            canvasRef={canvasRef}
          />

          <PageTabs />
        </div>

        {/* RIGHT PANEL (280px or 32px collapsed rail) */}
        <RightPanel
          columns={columns}
          datasetId={datasetId}
          isOpen={rightDrawerOpen}
          isCollapsed={!rightPanelVisible}
          onToggleCollapse={toggleRightPanel}
        />
      </div>
    </DashboardProvider>
  );
}
