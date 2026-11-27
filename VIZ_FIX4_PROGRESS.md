# VIZ_FIX4_PROGRESS — Dashboard Builder Round 4

Project root: `c:\Users\j9698\OneDrive\Desktop\data-analyst-platform\data-analyst-platform`

## Steps
- [x] STEP 0: DIAGNOSE (no edits)
- [x] STEP 1: FIX SCROLLING (P1)
- [x] STEP 2: FULL-HEIGHT WORKSPACE (P2, P3)
- [x] STEP 3: POWER BI-STYLE FRAME (P3, P6)
- [x] STEP 4: TOP TOOLBAR WITHOUT OVERLAP (P4)
- [x] STEP 5: LEFT PANEL (P5)
- [x] STEP 6: FULL FUNCTIONAL AUDIT (P7)
- [ ] STEP 7: SELF-CHECK HELPER

## STEP 0 Diagnosis (real browser measurements @ 1920x950 & 1920x1080)

### 0a. Scroll Hunt
- Listeners found across `frontend/src`:
  - `Canvas.jsx:63`: `window.addEventListener("resize", handleResize)` (cleanup line 70)
  - `Canvas.jsx:97`: `el.addEventListener("wheel", handleWheel, { passive: false })` on `.rpt-canvas-viewport` (cleanup line 98)
  - `Canvas.jsx:184-185, 303-304`: `window.addEventListener("pointermove"|"pointerup")` during drag/resize (cleanup on up)
  - `Canvas.jsx:444`: `window.addEventListener("keydown")` (on `window`, active even when inactive!)
  - `DashboardShell.jsx:130`: `window.addEventListener("resize", measureTop)` (cleanup line 134)
  - `DashboardShell.jsx:143`: `document.addEventListener("fullscreenchange", onFsChange)` (cleanup line 144)
  - `DashboardShell.jsx:300`: `window.addEventListener("keydown")` (on `window`, active even when inactive!)
  - `TopBar.jsx:44`: `document.addEventListener("mousedown", handleClickOutside)` when export menu open (cleanup line 46)
  - `DashboardShell.jsx:128`: previously mutated `document.body.style.overflow = "hidden"` and `window.scrollTo(0, 0)` every 600ms; `App.jsx:2537` kept Visualize mounted via `display: none` instead of unmounting.
  - Real wheel/PageDown/Space tests on `Clean & Review`:
    - Fresh load (`1920x950`): scrolled (`winY: 0 -> 500 -> 1000`, `PageDown -> 831`, `Space -> 1451`), because `visualize.css` `.page.has-report-bg:not(.viz-active)` overrides `App.css:20` `.page.has-report-bg { overflow: hidden }` with `overflow-y: auto !important; overflow-x: hidden !important;`. Note `.page` having `overflow-x: hidden; overflow-y: auto` turns `.page` into an overflow box (breaking sticky navbar) unless `overflow-x: clip; overflow-y: visible` is used.
    - After visiting Visualize: scrolled when returning normally.
    - After Fullscreen -> Clean tab while `fullscreenElement` still active (`fsEl: true`): **`html` got `overflow: hidden`**, `elementsFromPoint(960,400)` hit only `[HTML]`, and Wheel/PageDown/Space ALL failed (`0 -> 0`).

### 0b. Whitespace Chain & Bottom Cut-off (P2, P3)
Measured at `1920x950` on Visualize tab:
- `.app-navbar`: `t: 0, b: 56, h: 56, pos: relative`
- `.masthead`: `display: none` (margin `0 0 32px`, padding-top `32px` when shown)
- `.report-wrapper.fadeInUp`: `t: 56, h: 894, pos: relative` — CRITICAL: `App.css:582` `animation: fadeInUp 0.4s ease-out forwards` ends at `transform: translateY(0)` which creates a CSS containing block for `position: fixed` descendants starting at `top: 56px`!
- `.tab-switcher`: `t: 60, b: 107, h: 47, margin: 4px 0 6px`
- `.viz-tab-container`: `t: 113, b: 940, h: 827`
- `.rpt-dashboard-root`: `pos: fixed`, `top: 113px` relative to `.report-wrapper` (`56px`) => **rendered at `t: 169` (`56px` blank gap under tab bar!)** and `h: calc(100vh - 113px) = 837px` => **`b: 1006` (`workspaceBottomGap: -56`, `.rpt-page-tabs` bottom status bar at `t: 968..1006` completely cut off below `950px` viewport!)**. Same `-56px` cutoff happened at `1920x1080` (`b: 1136`).

### 0c. Top Toolbar Overlap (P4)
- Separate `Edit Mode` badge (`rpt-mode-badge`) still rendered beside `Edit | View` toggle.
- Sections use `rpt-topbar-left/center/right` with `flex: 0 0 auto`, NO `ResizeObserver` compaction or overflow menu (`...`), so narrower viewports (`1280` / `1366` / `1536`) squeeze/overflow controls.

### 0d. Left Panel (P5)
- `VISUALIZATIONS` uses a 4-col × 56px tall icon+text grid inside `maxHeight: 220px overflowY: auto`, visibly clipping row 4 (`Slicer`, `Text`) and hiding `More Charts` below fold.
- At `1080px`: Visualizations header `40px` + grid `220px` + Recommendations header `40px` + Data Fields `666px` (`minHeight: 240px` squeezes on shorter windows).

### Root Causes Summary
1. **P1**: Window-level keydown listeners + `body.style.overflow` history + `.page.has-report-bg { overflow: hidden }` in `App.css` + Visualize staying mounted hidden + Fullscreen not exited on tab leave.
2. **P2 & P3**: `.report-wrapper.fadeInUp` `transform: translateY(0)` shifts `position: fixed` `.rpt-dashboard-root` down by 56px (`top: 169`, `bottom: 1006`), creating the blank gap and pushing the bottom `.rpt-page-tabs` status bar off-screen.
3. **P4**: Redundant badge + fixed-flex 3-group toolbar with no `ResizeObserver` progressive collapse / overflow menu.
4. **P5**: Oversized 4-col × 56px Visualization grid (`maxHeight: 220`) clips icons and squeezes Data Fields.
5. **P6**: Default `fitWidth` instead of `fitPage`, noisy dot sheet, 38px tab bar with inline action buttons, collapsed panels hidden (`display:none`) instead of 32px rail.
