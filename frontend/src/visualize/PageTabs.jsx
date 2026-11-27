/**
 * frontend/src/visualize/PageTabs.jsx
 * Bottom page tab bar: Add, Rename (double-click), Duplicate, Delete,
 * Hide/Show toggle, and Reorder.
 */

import React, { useState, useRef, useEffect } from "react";
import { useDashboard } from "./dashboardContext";

export function PageTabs() {
  const { state, dispatch, zoom } = useDashboard();
  const { present } = state;
  const { pages, activePageId, mode } = present;
  const { zoomMode, setZoomMode, scale, fitScale } = zoom || {};

  const [editingPageId, setEditingPageId] = useState(null);
  const [renameText, setRenameText] = useState("");
  const [draggedIdx, setDraggedIdx] = useState(null);
  const [showZoomMenu, setShowZoomMenu] = useState(false);
  const [openPageMenu, setOpenPageMenu] = useState(null); // { pageId, left }
  const footerRef = useRef(null);
  const zoomWrapRef = useRef(null);

  const ZOOM_PRESETS = [0.5, 0.75, 1.0, 1.25, 1.5, 2.0];

  useEffect(() => {
    if (!showZoomMenu && !openPageMenu) return;
    const onDocDown = (e) => {
      if (openPageMenu && footerRef.current && !footerRef.current.contains(e.target)) {
        setOpenPageMenu(null);
      }
      if (showZoomMenu && zoomWrapRef.current && !zoomWrapRef.current.contains(e.target)) {
        setShowZoomMenu(false);
      }
    };
    document.addEventListener("mousedown", onDocDown);
    return () => document.removeEventListener("mousedown", onDocDown);
  }, [showZoomMenu, openPageMenu]);

  const currentPct = Math.round((scale || fitScale || 1) * 100);

  const handleZoomOut = () => {
    if (!setZoomMode) return;
    const cur = (zoomMode === "fit" || zoomMode === "fitPage" || zoomMode === "fitWidth")
      ? (fitScale || scale || 1)
      : (scale || 1);
    const nextPct = Math.max(25, Math.round((cur * 100 - 10) / 5) * 5);
    setZoomMode(nextPct / 100);
  };

  const handleZoomIn = () => {
    if (!setZoomMode) return;
    const cur = (zoomMode === "fit" || zoomMode === "fitPage" || zoomMode === "fitWidth")
      ? (fitScale || scale || 1)
      : (scale || 1);
    const nextPct = Math.min(200, Math.round((cur * 100 + 10) / 5) * 5);
    setZoomMode(nextPct / 100);
  };

  // In view mode, filter out hidden pages
  const visiblePages = mode === "view" ? pages.filter((p) => !p.hidden) : pages;
  const activeIdx = Math.max(0, visiblePages.findIndex((p) => p.id === activePageId));

  const handleStartRename = (page, e) => {
    if (e) e.stopPropagation();
    if (mode === "view" || editingPageId === page.id) return;
    setOpenPageMenu(null);
    setEditingPageId(page.id);
    setRenameText(page.name);
  };

  const handleFinishRename = (pageId) => {
    setEditingPageId(null);
    if (renameText.trim()) {
      dispatch({
        type: "RENAME_PAGE",
        payload: { id: pageId, name: renameText.trim() },
      });
    }
  };

  const handleDeletePage = (pageId, pageName, e) => {
    if (e) e.stopPropagation();
    setOpenPageMenu(null);
    if (pages.length <= 1) {
      alert("Dashboard must have at least one page.");
      return;
    }
    const confirmed = window.confirm(`Delete page "${pageName}"? This cannot be undone.`);
    if (confirmed) {
      dispatch({ type: "DELETE_PAGE", payload: { pageId } });
    }
  };

  const handleDuplicatePage = (pageId, e) => {
    if (e) e.stopPropagation();
    setOpenPageMenu(null);
    dispatch({ type: "DUPLICATE_PAGE", payload: { pageId } });
  };

  const handleToggleHide = (pageId, e) => {
    if (e) e.stopPropagation();
    setOpenPageMenu(null);
    dispatch({ type: "TOGGLE_HIDE_PAGE", payload: { pageId } });
  };

  const handleMovePage = (idx, dir, e) => {
    if (e) e.stopPropagation();
    setOpenPageMenu(null);
    const dest = idx + dir;
    if (dest < 0 || dest >= pages.length) return;
    dispatch({
      type: "REORDER_PAGES",
      payload: { sourceIndex: idx, destIndex: dest },
    });
  };

  // Drag to reorder
  const handleDragStart = (idx, e) => {
    if (mode === "view") return;
    setDraggedIdx(idx);
    e.dataTransfer.effectAllowed = "move";
  };

  const handleDragOver = (idx, e) => {
    e.preventDefault();
    if (draggedIdx === null || draggedIdx === idx) return;
    dispatch({
      type: "REORDER_PAGES",
      payload: { sourceIndex: draggedIdx, destIndex: idx },
    });
    setDraggedIdx(idx);
  };

  const openMenuForPage = (page, e) => {
    e.stopPropagation();
    if (openPageMenu?.pageId === page.id) {
      setOpenPageMenu(null);
      return;
    }
    const fRect = footerRef.current?.getBoundingClientRect();
    const bRect = e.currentTarget.getBoundingClientRect();
    const left = fRect ? Math.max(4, Math.min(fRect.width - 150, bRect.left - fRect.left)) : 8;
    setOpenPageMenu({ pageId: page.id, left });
  };

  const menuPage = openPageMenu ? pages.find((p) => p.id === openPageMenu.pageId) : null;
  const menuPageIdx = menuPage ? pages.findIndex((p) => p.id === menuPage.id) : -1;

  return (
    <footer ref={footerRef} className="rpt-page-tabs" data-rpt="statusbar">
      {/* Left: Scrollable Page Tabs + '+' Button + 'Page X of Y' */}
      <div className="rpt-tabs-scroll">
        {visiblePages.map((page, idx) => {
          const isActive = page.id === activePageId;
          const isEditing = editingPageId === page.id;

          return (
            <div
              key={page.id}
              className={`rpt-page-tab ${isActive ? "active" : ""} ${page.hidden ? "hidden-page" : ""}`}
              onClick={(e) => {
                if (isEditing) return;
                if (e.detail >= 2) {
                  handleStartRename(page, e);
                  return;
                }
                dispatch({ type: "SET_ACTIVE_PAGE", payload: page.id });
              }}
              onDoubleClick={(e) => handleStartRename(page, e)}
              draggable={mode === "edit" && !isEditing}
              onDragStart={(e) => handleDragStart(idx, e)}
              onDragOver={(e) => handleDragOver(idx, e)}
              onDragEnd={() => setDraggedIdx(null)}
              title={mode === "edit" ? "Double-click to rename, drag to reorder" : page.name}
            >
              {isEditing ? (
                <input
                  type="text"
                  value={renameText}
                  onChange={(e) => setRenameText(e.target.value)}
                  onFocus={(e) => e.target.select()}
                  onPointerDown={(e) => e.stopPropagation()}
                  onBlur={() => handleFinishRename(page.id)}
                  onKeyDown={(e) => {
                    e.stopPropagation();
                    if (e.key === "Enter") handleFinishRename(page.id);
                    if (e.key === "Escape") setEditingPageId(null);
                  }}
                  autoFocus
                  style={{
                    border: "1px solid var(--rpt-accent)",
                    fontSize: 11,
                    padding: "1px 4px",
                    borderRadius: 3,
                    outline: "none",
                    width: 90,
                  }}
                  onClick={(e) => e.stopPropagation()}
                />
              ) : (
                <span className="rpt-page-tab-name">
                  {page.name}{page.hidden ? " (Hidden)" : ""}
                </span>
              )}

              {mode === "edit" && !isEditing && (
                <button
                  type="button"
                  className="rpt-tab-action-btn"
                  onClick={(e) => openMenuForPage(page, e)}
                  title="Page options"
                  aria-label={`Page options for ${page.name}`}
                >
                  ⋮
                </button>
              )}
            </div>
          );
        })}

        {mode === "edit" && (
          <button
            type="button"
            className="rpt-add-tab-btn"
            onClick={() => dispatch({ type: "ADD_PAGE" })}
            title="Add a new empty page"
            aria-label="Add Page"
          >
            +
          </button>
        )}

        <span className="rpt-page-counter">
          Page {activeIdx + 1} of {visiblePages.length}
        </span>
      </div>

      {/* Per-tab popover menu anchored in footer (no clipping, no position:fixed) */}
      {openPageMenu && menuPage && mode === "edit" && (
        <div
          className="rpt-page-popover"
          style={{ left: openPageMenu.left }}
          onClick={(e) => e.stopPropagation()}
        >
          <button type="button" className="rpt-zoom-menu-item" onClick={(e) => handleStartRename(menuPage, e)}>
            Rename
          </button>
          <button type="button" className="rpt-zoom-menu-item" onClick={(e) => handleDuplicatePage(menuPage.id, e)}>
            Duplicate page
          </button>
          <button type="button" className="rpt-zoom-menu-item" onClick={(e) => handleToggleHide(menuPage.id, e)}>
            {menuPage.hidden ? "Show page" : "Hide page"}
          </button>
          {menuPageIdx > 0 && (
            <button type="button" className="rpt-zoom-menu-item" onClick={(e) => handleMovePage(menuPageIdx, -1, e)}>
              Move left
            </button>
          )}
          {menuPageIdx < pages.length - 1 && (
            <button type="button" className="rpt-zoom-menu-item" onClick={(e) => handleMovePage(menuPageIdx, 1, e)}>
              Move right
            </button>
          )}
          {pages.length > 1 && (
            <button
              type="button"
              className="rpt-zoom-menu-item rpt-menu-danger"
              onClick={(e) => handleDeletePage(menuPage.id, menuPage.name, e)}
            >
              Delete page
            </button>
          )}
        </div>
      )}

      {/* Right: [-] [Slider 25..200 step 5] [+] [54% menu] [Fit-to-page] */}
      {zoom && (
        <div className="rpt-zoom-bar" ref={zoomWrapRef}>
          <button
            type="button"
            className="rpt-zoom-btn"
            onClick={handleZoomOut}
            title="Zoom Out"
            aria-label="Zoom Out"
          >
            −
          </button>
          <input
            type="range"
            className="rpt-zoom-slider"
            min={25}
            max={200}
            step={5}
            value={Math.min(200, Math.max(25, currentPct))}
            onChange={(e) => setZoomMode(Number(e.target.value) / 100)}
            aria-label="Zoom level"
            title={`Zoom ${currentPct}%`}
          />
          <button
            type="button"
            className="rpt-zoom-btn"
            onClick={handleZoomIn}
            title="Zoom In"
            aria-label="Zoom In"
          >
            +
          </button>
          <div style={{ position: "relative" }}>
            <button
              type="button"
              className="rpt-zoom-value"
              onClick={() => setShowZoomMenu(!showZoomMenu)}
              title="Zoom presets (Fit page / Fit width)"
            >
              {currentPct}%
            </button>
            {showZoomMenu && (
              <div className="rpt-zoom-menu">
                <button
                  type="button"
                  className={`rpt-zoom-menu-item ${zoomMode === "fitPage" || zoomMode === "fit" ? "active" : ""}`}
                  onClick={() => {
                    setZoomMode("fitPage");
                    setShowZoomMenu(false);
                  }}
                >
                  Fit page
                </button>
                <button
                  type="button"
                  className={`rpt-zoom-menu-item ${zoomMode === "fitWidth" ? "active" : ""}`}
                  onClick={() => {
                    setZoomMode("fitWidth");
                    setShowZoomMenu(false);
                  }}
                >
                  Fit width
                </button>
                {ZOOM_PRESETS.map((p) => (
                  <button
                    key={p}
                    type="button"
                    className={`rpt-zoom-menu-item ${zoomMode === p ? "active" : ""}`}
                    onClick={() => {
                      setZoomMode(p);
                      setShowZoomMenu(false);
                    }}
                  >
                    {Math.round(p * 100)}%
                  </button>
                ))}
              </div>
            )}
          </div>
          <button
            type="button"
            className={`rpt-zoom-btn rpt-fit-page-btn ${zoomMode === "fitPage" || zoomMode === "fit" ? "active" : ""}`}
            onClick={() => setZoomMode("fitPage")}
            title="Fit to page"
            aria-label="Fit to page"
          >
            ⊞
          </button>
        </div>
      )}
    </footer>
  );
}
