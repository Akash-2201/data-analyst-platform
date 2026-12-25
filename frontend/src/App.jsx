import { useCallback, useEffect, useRef, useState } from "react";
import html2canvas from "html2canvas";
import { jsPDF } from "jspdf";
import {
  uploadDataset,
  getSuggestions,
  getFlaggedValuesPage,
  savePipeline,
  applyPipeline,
  previewPipeline,
  downloadCleanedFile,
  sendChatMessage,
  getChartData,
  getDateColumnAnalysis,
  listDatasets,
} from "./api";
import { supabase } from "./supabaseClient";
import AuthScreen from "./AuthScreen";
import DataStreamBackground from "./DataStreamBackground";
import ReactMarkdown from "react-markdown";
import "./App.css";
import "./Pagination.css";
import LoadingIndicator, { estimateShapeFromFile } from "./LoadingIndicator";
import {
  CHART_COLORS,
  CHART_GALLERY_TYPES,
  TYPE_ICON_MAP,
  getTypeInfo,
  isNumericType,
  isCategoricalType,
  ChartPanel,
  renderSharedChart,
} from "./ChartComponents";
import VisualizeTab, { makeInitialReportState } from "./VisualizeTab";

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

/** Convert a proposed_action from the chat API into a pipeline step shape. */
function proposedActionToStep(proposed_action) {
  const { column, operation, reasoning, severity = "medium" } = proposed_action;
  const params = operation === "drop_duplicates" ? {} : { column };
  return {
    action: operation,
    params,
    description: reasoning,
    severity,
  };
}

function ChatBot({ datasetId, onPreviewChatAction, chartContext }) {
  const [isOpen, setIsOpen] = useState(false);
  const [messages, setMessages] = useState([
    { sender: "assistant", text: "Ask me anything about your data" },
  ]);
  const [inputMsg, setInputMsg] = useState("");
  const [loading, setLoading] = useState(false);
  // Track inline pending action cards: array of { msgIdx, proposed_action, previewLoading }
  const [pendingActions, setPendingActions] = useState([]);

  const chatEndRef = useRef(null);

  useEffect(() => {
    if (isOpen) {
      chatEndRef.current?.scrollIntoView({ behavior: "smooth" });
    }
  }, [messages, loading, isOpen]);

  const handleSend = async (e) => {
    e.preventDefault();
    if (!inputMsg.trim() || loading) return;

    const userText = inputMsg.trim();
    setInputMsg("");
    setMessages((prev) => [...prev, { sender: "user", text: userText }]);
    setLoading(true);

    try {
      const res = await sendChatMessage(userText, datasetId, chartContext || null);
      const newMsgIdx = messages.length + 1; // +1 for user msg just added
      setMessages((prev) => [
        ...prev,
        { sender: "assistant", text: res.reply || "No response received.", proposed_action: res.proposed_action || null },
      ]);
      if (res.proposed_action) {
        setPendingActions((prev) => [
          ...prev,
          { msgIdx: newMsgIdx, proposed_action: res.proposed_action, previewLoading: false },
        ]);
      }
    } catch (err) {
      setMessages((prev) => [
        ...prev,
        { sender: "assistant", text: `Error: ${err.message}` },
      ]);
    } finally {
      setLoading(false);
    }
  };

  const handlePreviewFix = async (proposed_action, actionIdx) => {
    if (!datasetId || !onPreviewChatAction) return;
    // Mark this action as loading
    setPendingActions((prev) =>
      prev.map((a, i) => (i === actionIdx ? { ...a, previewLoading: true } : a))
    );
    try {
      const step = proposedActionToStep(proposed_action);
      const previewResult = await previewPipeline(datasetId, [step]);
      // Lift to App — pass both the preview data AND the step so App knows what to apply
      onPreviewChatAction(previewResult, [step]);
    } catch (err) {
      setMessages((prev) => [
        ...prev,
        { sender: "assistant", text: `Preview failed: ${err.message}` },
      ]);
    } finally {
      setPendingActions((prev) =>
        prev.map((a, i) => (i === actionIdx ? { ...a, previewLoading: false } : a))
      );
    }
  };

  return (
    <>
      <button
        className="chat-toggle-btn"
        onClick={() => setIsOpen((prev) => !prev)}
        aria-label="Toggle Data Assistant"
      >
        <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
          <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
        </svg>
      </button>

      {isOpen && (
        <div className="chat-panel fadeInUp">
          <div className="chat-header">
            <div className="chat-title">Data Assistant</div>
            <div className="chat-header-actions">
              <button
                className="chat-icon-btn"
                onClick={() => setIsOpen(false)}
                title="Close"
              >
                ✕
              </button>
            </div>
          </div>

          <div className="chat-body">
            <div className="chat-messages">
              {messages.map((msg, idx) => {
                // Find action card entries associated with this message index
                const actionEntry = msg.proposed_action
                  ? pendingActions.find((a) => {
                    // Match by proposed_action reference (same column+operation)
                    return (
                      a.proposed_action.column === msg.proposed_action.column &&
                      a.proposed_action.operation === msg.proposed_action.operation
                    );
                  })
                  : null;

                return (
                  <div key={idx} className="chat-message-group">
                    {msg.sender === "user" ? (
                      <div className="chat-bubble user">{msg.text}</div>
                    ) : (
                      <>
                        {/* Assistant explanation text — always in a normal bubble */}
                        <div className="chat-bubble assistant">
                          <div className="chat-markdown">
                            <ReactMarkdown>{msg.text}</ReactMarkdown>
                          </div>
                        </div>
                        {/* Compact action card — only when there's a proposed fix */}
                        {msg.proposed_action && actionEntry !== undefined && (
                          <div className="chat-action-card">
                            <div className="chat-action-summary">
                              <span className="chat-action-icon">🔧</span>
                              <span className="chat-action-label">
                                Suggested: <strong>{msg.proposed_action.operation}</strong>
                                {msg.proposed_action.column && <> on <strong>'{msg.proposed_action.column}'</strong></>}
                              </span>
                            </div>
                            <button
                              className="chat-preview-btn"
                              disabled={actionEntry?.previewLoading || !datasetId}
                              onClick={() => {
                                const idx2 = pendingActions.findIndex(
                                  (a) =>
                                    a.proposed_action.column === msg.proposed_action.column &&
                                    a.proposed_action.operation === msg.proposed_action.operation
                                );
                                handlePreviewFix(msg.proposed_action, idx2);
                              }}
                            >
                              {actionEntry?.previewLoading ? "Loading preview…" : "Preview this fix"}
                            </button>
                          </div>
                        )}
                      </>
                    )}
                  </div>
                );
              })}
              {loading && (
                <div className="chat-bubble assistant typing-indicator">
                  <span>Assistant is typing...</span>
                </div>
              )}
              <div ref={chatEndRef} />
            </div>
            <form className="chat-input-area" onSubmit={handleSend}>
              <input
                type="text"
                placeholder="Ask a question..."
                value={inputMsg}
                onChange={(e) => setInputMsg(e.target.value)}
                disabled={loading}
              />
              <button type="submit" disabled={loading || !inputMsg.trim()}>
                Send
              </button>
            </form>
          </div>
        </div>
      )}
    </>
  );
}

function Dropzone({ onFile, disabled, uploadMeta = null }) {
  const inputRef = useRef(null);
  const [dragging, setDragging] = useState(false);

  const handleDrop = useCallback(
    (e) => {
      e.preventDefault();
      setDragging(false);
      const file = e.dataTransfer.files?.[0];
      if (file && !disabled) onFile(file);
    },
    [onFile, disabled]
  );

  return (
    <div
      className={`dropzone${dragging ? " dragging" : ""}${disabled ? " loading" : ""}`}
      onClick={() => !disabled && inputRef.current?.click()}
      onDragOver={(e) => {
        e.preventDefault();
        if (!disabled) setDragging(true);
      }}
      onDragLeave={() => setDragging(false)}
      onDrop={handleDrop}
    >
      {disabled ? (
        <LoadingIndicator
          active={true}
          operation="upload"
          title="Uploading & profiling dataset…"
          hint="Analyzing types, missing values & quality metrics"
          rows={uploadMeta?.rows}
          cols={uploadMeta?.cols}
          filename={uploadMeta?.filename || ""}
          testId="upload-loading-indicator"
        />
      ) : (
        <>
          <div className="label">Drop a CSV or Excel file, or click to browse</div>
          <div className="hint">.csv, .xlsx, .xls</div>
        </>
      )}
      <input
        ref={inputRef}
        type="file"
        accept=".csv,.xlsx,.xls"
        disabled={disabled}
        onChange={(e) => {
          const file = e.target.files?.[0];
          if (file) onFile(file);
          e.target.value = "";
        }}
      />
    </div>
  );
}

function QualityBars({ column }) {
  const [mounted, setMounted] = useState(false);

  // Reset animation whenever the column name changes (new dataset uploaded).
  // This allows the CSS transition to re-run from 0% each time.
  useEffect(() => {
    setMounted(false);
    const timer = setTimeout(() => setMounted(true), 50);
    return () => clearTimeout(timer);
    // Deps include the actual pct values so the animation re-triggers whenever the data
    // changes — critical for large datasets where unique_pct can be very small (e.g. 0.01%)
    // and for re-uploads where column names stay the same but values differ.
  }, [column.name, column.missing_pct, column.unique_pct]); // ← Phase 1 fix: data-value deps

  // Clamp to [0, 100] to guard against NaN or floating-point drift exceeding 100%
  const missingPct = Math.min(100, Math.max(0, column.missing_pct || 0));
  const missingDisplay = Math.max(missingPct, missingPct > 0 ? 4 : 0); // min visible width
  const uniquePct = Math.min(100, Math.max(0, column.unique_pct || 0));

  return (
    <div className="quality-cell">
      <div className="bar-row">
        <span className="bar-label">missing</span>
        <div className="bar-track">
          <div
            className={`bar-fill${column.missing_pct > 0 ? " flagged" : ""}`}
            style={{ width: mounted ? `${missingDisplay}%` : "0%" }}
          />
        </div>
        <span className="bar-value">{column.missing_pct}%</span>
      </div>
      <div className="bar-row">
        <span className="bar-label">unique</span>
        <div className="bar-track">
          <div
            className="bar-fill"
            style={{ width: mounted ? `${uniquePct}%` : "0%" }}
          />
        </div>
        <span className="bar-value">{column.unique_pct}%</span>
      </div>
      {column.numeric_stats && (
        <div className="numeric-note">
          min {column.numeric_stats.min} · mean {column.numeric_stats.mean} · max{" "}
          {column.numeric_stats.max}
          {column.numeric_stats.outlier_count > 0 && (
            <> · {column.numeric_stats.outlier_count} outliers</>
          )}
        </div>
      )}
    </div>
  );
}

function ColumnRow({ column, index }) {
  const samplePreview = column.sample_values.join(", ");
  return (
    <div className="column-row" style={{ animationDelay: `${index * 50}ms` }}>
      <div className="name-cell">
        <div className="name">{column.name}</div>
        <span className="type-badge">{column.inferred_type}</span>
      </div>
      <div className="dtype">{column.dtype}</div>
      <QualityBars column={column} />
      <div className="samples-cell" title={samplePreview}>
        {samplePreview}
      </div>
      <button className="column-action-menu" title="Actions" onClick={(e) => e.stopPropagation()}>⋯</button>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Shared chart renderers — moved to ChartComponents.jsx (imported above)
// ---------------------------------------------------------------------------
// (renderSharedHistogram, renderSharedStackedBar, renderSharedArea, etc.
//  are all in ChartComponents.jsx — imported as renderSharedChart)

// (renderShared* functions moved to ChartComponents.jsx)

// (CHART_GALLERY_TYPES, all renderShared* functions, renderSharedChart, TYPE_ICON_MAP,
//  getTypeInfo, isNumericType, isCategoricalType — all moved to ChartComponents.jsx)

// ---------------------------------------------------------------------------
// ChartBuilder — interactive chart section rendered below the profiling report
// (renderShared* functions moved to ChartComponents.jsx)
// ---------------------------------------------------------------------------

function ChartBuilder({ datasetId, columns, onChartDataFetched }) {
  const allCols = columns || [];
  const catCols = allCols.filter(
    (c) => c.inferred_type === "categorical" || c.dtype === "object"
  );
  const numCols = allCols.filter(
    (c) =>
      c.inferred_type === "numeric" ||
      c.inferred_type === "non_negative_numeric" ||
      ["int64", "float64", "int32", "float32", "int16", "float16"].includes(c.dtype)
  );

  const defaultX = (catCols[0] || allCols[0])?.name || "";
  const defaultNumX = numCols[0]?.name || "";
  const defaultY = numCols[0]?.name || "";
  const defaultStack = (catCols[1] || catCols[0])?.name || "";

  const [chartType, setChartType] = useState("bar");
  const [xCol, setXCol] = useState(defaultX);
  const [yCol, setYCol] = useState(defaultY);
  const [stackCol, setStackCol] = useState(defaultStack);
  const [agg, setAgg] = useState("count");
  const [chartData, setChartData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);

  const needsY =
    chartType === "line" ||
    chartType === "scatter" ||
    (chartType === "bar" && agg !== "count");
  const needsStack = chartType === "stacked_bar";
  const isHistOrBox = chartType === "histogram" || chartType === "box_plot";

  const doFetch = async (overrides = {}) => {
    const ct = overrides.chartType ?? chartType;
    const xc = overrides.xCol ?? xCol;
    const yc = overrides.yCol ?? yCol;
    const sc = overrides.stackCol ?? stackCol;
    const ag = overrides.agg ?? agg;

    if (!datasetId || !xc) return;
    const needsYNow = ct === "line" || ct === "scatter" || (ct === "bar" && ag !== "count");
    if (needsYNow && !yc) return;
    if (ct === "stacked_bar" && !sc) return;

    setLoading(true);
    setError(null);
    try {
      let fetchY;
      if (ct === "stacked_bar") fetchY = sc;
      else if (needsYNow) fetchY = yc;
      else if (ct === "box_plot" && yc) fetchY = yc; // optional grouping
      else fetchY = undefined;

      const data = await getChartData(datasetId, {
        chartType: ct, x: xc, y: fetchY, agg: ag, useCleaned: true,
      });
      setChartData(data);
      if (onChartDataFetched) {
        onChartDataFetched({ chartType: ct, x: xc, y: fetchY, agg: ag, ...data });
      }
    } catch (err) {
      setError(err.message);
      setChartData(null);
    } finally {
      setLoading(false);
    }
  };

  // Auto-fetch on mount with sensible defaults
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { if (datasetId && defaultX) doFetch(); }, []);

  const handleChartTypeChange = (e) => {
    const newType = e.target.value;
    setChartType(newType);
    if ((newType === "histogram" || newType === "box_plot") && defaultNumX) {
      if (!numCols.find((c) => c.name === xCol)) setXCol(defaultNumX);
    }
    if (newType === "stacked_bar") {
      if (catCols.length > 0 && !catCols.find((c) => c.name === xCol))
        setXCol(catCols[0]?.name || xCol);
      setStackCol(catCols[1]?.name || catCols[0]?.name || "");
    }
    if ((newType === "line" || newType === "scatter") && !yCol && defaultY) {
      setYCol(defaultY);
    }
  };

  // Delegate to shared renderers
  const renderChartInner = () => renderSharedChart(chartData, chartType);

  return (
    <div className="chart-section smooth-expand">
      <div className="ledger-header">Visualise your data</div>

      <div className="chart-controls">
        <div className="chart-control-group">
          <label className="chart-label" htmlFor="chart-type-select">Chart type</label>
          <select id="chart-type-select" className="chart-select" value={chartType} onChange={handleChartTypeChange}>
            <option value="bar">Bar</option>
            <option value="line">Line</option>
            <option value="scatter">Scatter</option>
            <option value="pie">Pie</option>
            <option value="histogram">Histogram</option>
            <option value="stacked_bar">Stacked Bar</option>
            <option value="box_plot">Box Plot</option>
          </select>
        </div>

        <div className="chart-control-group">
          <label className="chart-label" htmlFor="chart-x-select">
            {isHistOrBox ? "Numeric column" : "X axis"}
          </label>
          <select id="chart-x-select" className="chart-select" value={xCol} onChange={(e) => setXCol(e.target.value)}>
            {(isHistOrBox ? (numCols.length > 0 ? numCols : allCols) : allCols).map((c) => (
              <option key={c.name} value={c.name}>{c.name}</option>
            ))}
          </select>
        </div>

        {needsY && (
          <div className="chart-control-group">
            <label className="chart-label" htmlFor="chart-y-select">Y axis</label>
            <select id="chart-y-select" className="chart-select" value={yCol} onChange={(e) => setYCol(e.target.value)}>
              {(numCols.length > 0 ? numCols : allCols).map((c) => (
                <option key={c.name} value={c.name}>{c.name}</option>
              ))}
            </select>
          </div>
        )}

        {needsStack && (
          <div className="chart-control-group">
            <label className="chart-label" htmlFor="chart-stack-select">Stack by</label>
            <select id="chart-stack-select" className="chart-select" value={stackCol} onChange={(e) => setStackCol(e.target.value)}>
              {(catCols.length > 0 ? catCols : allCols).map((c) => (
                <option key={c.name} value={c.name}>{c.name}</option>
              ))}
            </select>
          </div>
        )}

        {chartType === "box_plot" && catCols.length > 0 && (
          <div className="chart-control-group">
            <label className="chart-label" htmlFor="chart-group-select">Group by (optional)</label>
            <select id="chart-group-select" className="chart-select" value={yCol} onChange={(e) => setYCol(e.target.value)}>
              <option value="">— None —</option>
              {catCols.map((c) => (<option key={c.name} value={c.name}>{c.name}</option>))}
            </select>
          </div>
        )}

        {!isHistOrBox && chartType !== "stacked_bar" && (
          <div className="chart-control-group">
            <label className="chart-label" htmlFor="chart-agg-select">Aggregation</label>
            <select id="chart-agg-select" className="chart-select" value={agg} onChange={(e) => setAgg(e.target.value)}
              disabled={chartType === "scatter" || chartType === "pie"}>
              <option value="count">Count</option>
              <option value="sum">Sum</option>
              <option value="mean">Mean</option>
            </select>
          </div>
        )}

        <button id="chart-generate-btn" className="apply-button chart-go-btn"
          onClick={() => doFetch()}
          disabled={loading || !xCol || (needsY && !yCol) || (needsStack && !stackCol)}>
          {loading ? "Loading…" : "Generate chart"}
        </button>
      </div>

      {error && <div className="error-banner">{error}</div>}

      <div className="chart-container">
        {loading && (
          <div className="chart-loading">
            <div className="ledger-loading-track" style={{ width: 200 }}>
              <div className="ledger-loading-bar" />
            </div>
            <span className="chart-loading-label">Generating chart…</span>
          </div>
        )}
        {!loading && !chartData && (
          <div className="chart-empty">
            Select columns and click <strong>Generate chart</strong>
          </div>
        )}
        {!loading && chartData && renderChartInner()}
      </div>

      {chartData && !loading && (
        <div className="chart-meta">
          {chartData.group_count} groups&nbsp;·&nbsp;{chartData.row_count?.toLocaleString()} rows
          &nbsp;·&nbsp;{chartData.x_label}{chartData.y_label && chartData.y_label !== "Count" ? ` → ${chartData.y_label}` : ""}
        </div>
      )}
    </div>
  );
}

// ChartPanel & VisualizeWorkspace — moved to ChartComponents.jsx & VisualizeTab.jsx

function PreviewPanel({ previewData, onConfirm, onCancel, loading, onPageColumnDiff, reportMeta = null }) {
  if (!previewData) return null;

  const { original_row_count, cleaned_row_count, column_diffs, step_log } = previewData;
  const [pagingCol, setPagingCol] = useState(null);

  const handleColPage = async (colName, nextPage) => {
    if (!onPageColumnDiff) return;
    setPagingCol(colName);
    try {
      await onPageColumnDiff(colName, nextPage);
    } finally {
      setPagingCol(null);
    }
  };

  return (
    <div className="preview-panel smooth-expand">
      <div className="preview-header">
        <div className="preview-title">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z" />
            <circle cx="12" cy="12" r="3" />
          </svg>
          Preview — review before applying
        </div>
        <button className="preview-close-btn" onClick={onCancel} title="Dismiss preview">✕</button>
      </div>

      {/* Scrollable body — everything between header and the sticky footer */}
      <div className="preview-body">
        <div className="preview-summary-bar">
          <span className="preview-summary-label">Rows</span>
          <span className="preview-summary-val">{original_row_count?.toLocaleString()}</span>
          <span className="preview-summary-arrow">→</span>
          <span className={`preview-summary-val${cleaned_row_count !== original_row_count ? " changed" : ""}`}>
            {cleaned_row_count?.toLocaleString()}
          </span>
          {cleaned_row_count !== original_row_count && (
            <span className="preview-summary-delta">
              ({original_row_count - cleaned_row_count} removed)
            </span>
          )}
        </div>

        {column_diffs && column_diffs.length > 0 ? (
          <div className="preview-diffs">
            {column_diffs
              .filter((d) => d.column !== "(row count)")
              .map((diff, idx) => (
                <div className="preview-column-diff" key={idx}>
                  <div className="preview-col-header">
                    <span className="preview-col-name">{diff.column}</span>
                    {diff.summary && <span className="preview-col-summary">{diff.summary}</span>}
                    {diff.note && <span className="preview-col-note">{diff.note}</span>}
                  </div>

                  {diff.is_date_column && diff.date_summary ? (
                    <div style={{ marginTop: 8 }}>
                      <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginBottom: 8, fontSize: 12 }}>
                        <span style={{ padding: "2px 8px", borderRadius: 4, background: "#eef2ff", color: "#3730a3", fontWeight: 600 }}>
                          Format: {diff.date_summary.output_format}
                        </span>
                        <span style={{ padding: "2px 8px", borderRadius: 4, background: "#ecfdf5", color: "#065f46" }}>
                          Converted: {(diff.date_summary.converted || 0).toLocaleString()}
                        </span>
                        <span style={{ padding: "2px 8px", borderRadius: 4, background: "#f0f9ff", color: "#0369a1" }}>
                          Fixed by override: {(diff.date_summary.fixed_by_override || 0).toLocaleString()}
                        </span>
                        <span style={{ padding: "2px 8px", borderRadius: 4, background: "#fef2f2", color: "#991b1b" }}>
                          Blanked + flagged: {(diff.date_summary.blanked_flagged || 0).toLocaleString()}
                        </span>
                        <span style={{ padding: "2px 8px", borderRadius: 4, background: "#fffbeb", color: "#92400e" }}>
                          Kept: {(diff.date_summary.kept || 0).toLocaleString()}
                        </span>
                        <span style={{ padding: "2px 8px", borderRadius: 4, background: "#f4f4f5", color: "#52525b" }}>
                          Missing: {(diff.date_summary.missing || 0).toLocaleString()}
                        </span>
                      </div>
                      {Array.isArray(diff.date_samples) && diff.date_samples.length > 0 && (
                        <div className="preview-value-table">
                          <div className="preview-value-header">
                            <span>Pattern (Row)</span>
                            <span>Before</span>
                            <span>After</span>
                            <span>Result</span>
                          </div>
                          {diff.date_samples.slice(0, 10).map((s, sIdx) => (
                            <div className="preview-value-row changed" key={sIdx}>
                              <span className="preview-val-name" title={s.pattern}>
                                {s.pattern} (#{s.row_number})
                              </span>
                              <span className="preview-val-count" style={{ fontFamily: "monospace" }}>
                                {s.before}
                              </span>
                              <span className="preview-val-count" style={{ fontFamily: "monospace", fontWeight: 600 }}>
                                {s.after}
                              </span>
                              <span className="preview-val-delta" style={{ fontSize: 11 }}>
                                {s.status}
                              </span>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  ) : (
                    diff.before && Object.keys(diff.before).length > 0 && (
                      <div className="preview-value-table">
                        <div className="preview-value-header">
                          <span>Value</span>
                          <span>Before</span>
                          <span>After</span>
                          <span>Change</span>
                        </div>
                        {(() => {
                          const allKeys = new Set([
                            ...Object.keys(diff.before || {}),
                            ...Object.keys(diff.after || {}),
                          ]);
                          return [...allKeys].sort().map((key) => {
                            const before = diff.before?.[key] ?? 0;
                            const after = diff.after?.[key] ?? 0;
                            const delta = after - before;
                            const isRemoved = after === 0 && before > 0;
                            const isNew = before === 0 && after > 0;
                            return (
                              <div
                                className={`preview-value-row${
                                  isRemoved ? " removed" : isNew ? " added" : delta !== 0 ? " changed" : ""
                                }`}
                                key={key}
                              >
                                <span className="preview-val-name" title={key}>{key}</span>
                                <span className="preview-val-count">{before || "—"}</span>
                                <span className="preview-val-count">{after || "—"}</span>
                                <span className={`preview-val-delta${delta > 0 ? " pos" : delta < 0 ? " neg" : ""}`}>
                                  {delta === 0 ? "" : delta > 0 ? `+${delta}` : delta}
                                </span>
                              </div>
                            );
                          });
                        })()}
                      </div>
                    )
                  )}
                  {(() => {
                    const totalChanges = diff.total_changes ?? 0;
                    const page = diff.page ?? 1;
                    const pageSize = diff.page_size ?? 50;
                    const totalPages = diff.total_pages ?? 1;
                    if (totalPages <= 1 && !diff.has_more && page <= 1) return null;
                    const startRow = totalChanges === 0 ? 0 : (page - 1) * pageSize + 1;
                    const endRow = Math.min(page * pageSize, totalChanges);
                    const isBusy = pagingCol === diff.column;
                    return (
                      <div className="server-pagination-bar" data-testid={`preview-pagination-${diff.column}`}>
                        <span>
                          Showing {startRow.toLocaleString()}–{endRow.toLocaleString()} of {totalChanges.toLocaleString()} values
                        </span>
                        <div className="server-pagination-controls">
                          <button
                            type="button"
                            className="server-pagination-btn"
                            disabled={page <= 1 || isBusy}
                            onClick={() => handleColPage(diff.column, page - 1)}
                          >
                            Prev
                          </button>
                          <span className="server-pagination-page-label">
                            Page {page} / {totalPages}
                          </span>
                          <button
                            type="button"
                            className="server-pagination-btn"
                            disabled={!diff.has_more || isBusy}
                            onClick={() => handleColPage(diff.column, page + 1)}
                          >
                            Next
                          </button>
                        </div>
                      </div>
                    );
                  })()}
                </div>
              ))}
          </div>
        ) : (
          <div className="preview-no-changes">No value-level changes detected. Only structural operations will run.</div>
        )}

        {step_log && step_log.length > 0 && (
          <div className="preview-step-log">
            <div className="preview-step-log-title">Operations to execute</div>
            {step_log.map((item, idx) => (
              <div className="preview-step-row" key={idx}>
                <span className="log-action">{item.action}</span>
                <span className="log-desc">{item.description}</span>
              </div>
            ))}
          </div>
        )}
      </div>{/* end .preview-body */}

      <LoadingIndicator
        active={loading}
        operation="apply"
        title="Applying cleaning pipeline…"
        hint="Cleaning cells, profiling result & writing outputs"
        rows={reportMeta?.rows}
        cols={reportMeta?.cols}
        filename={reportMeta?.filename || ""}
        testId="apply-loading-indicator"
      />

      <div className="preview-actions">
        <button
          className="apply-button confirm"
          onClick={onConfirm}
          disabled={loading}
        >
          {loading ? "Applying…" : "Confirm & Apply"}
        </button>
        <button
          className="apply-button cancel"
          onClick={onCancel}
          disabled={loading}
        >
          Cancel
        </button>
      </div>
    </div>
  );
}

const DATE_STYLE_OPTIONS = [
  { key: "YYYY-MM-DD", label: "YYYY-MM-DD (2026-03-22)", hint: "2026-03-22" },
  { key: "DD-MM-YYYY", label: "DD-MM-YYYY (22-03-2026)", hint: "22-03-2026" },
  { key: "DD/MM/YYYY", label: "DD/MM/YYYY (22/03/2026)", hint: "22/03/2026" },
  { key: "MM/DD/YYYY", label: "MM/DD/YYYY (03/22/2026)", hint: "03/22/2026" },
  { key: "YYYY/MM/DD", label: "YYYY/MM/DD (2026/03/22)", hint: "2026/03/22" },
  { key: "DD Mon YYYY", label: "DD Mon YYYY (22 Mar 2026)", hint: "22 Mar 2026" },
  { key: "D Month YYYY", label: "D Month YYYY (22 March 2026)", hint: "22 March 2026" },
];

const _MONTH_MAP = {
  jan: 1, january: 1, feb: 2, february: 2, mar: 3, march: 3, apr: 4, april: 4,
  may: 5, jun: 6, june: 6, jul: 7, july: 7, aug: 8, august: 8,
  sep: 9, sept: 9, september: 9, oct: 10, october: 10, nov: 11, november: 11, dec: 12, december: 12,
};

function isValidCalendarYMD(y, m, d) {
  const maxYear = new Date().getFullYear() + 5;
  if (y < 1900 || y > maxYear || m < 1 || m > 12 || d < 1) return false;
  const leap = y % 4 === 0 && (y % 100 !== 0 || y % 400 === 0);
  const daysInMonth = [0, 31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  return d <= daysInMonth[m];
}

function validateDateInputForFormat(val, fmt) {
  const s = String(val || "").trim();
  if (!s) return false;
  let y = 0, m = 0, d = 0, match = null;
  if (fmt === "YYYY-MM-DD" || fmt === "YYYY/MM/DD") {
    const rx = fmt === "YYYY-MM-DD" ? /^(\d{4})-(\d{2})-(\d{2})$/ : /^(\d{4})\/(\d{2})\/(\d{2})$/;
    match = s.match(rx);
    if (!match) return false;
    y = Number(match[1]); m = Number(match[2]); d = Number(match[3]);
  } else if (fmt === "DD-MM-YYYY" || fmt === "DD/MM/YYYY") {
    const rx = fmt === "DD-MM-YYYY" ? /^(\d{2})-(\d{2})-(\d{4})$/ : /^(\d{2})\/(\d{2})\/(\d{4})$/;
    match = s.match(rx);
    if (!match) return false;
    d = Number(match[1]); m = Number(match[2]); y = Number(match[3]);
  } else if (fmt === "MM/DD/YYYY") {
    match = s.match(/^(\d{2})\/(\d{2})\/(\d{4})$/);
    if (!match) return false;
    m = Number(match[1]); d = Number(match[2]); y = Number(match[3]);
  } else if (fmt === "DD Mon YYYY") {
    match = s.match(/^(\d{2})\s+([A-Za-z]{3,9}\.?)\s+(\d{4})$/);
    if (!match) return false;
    d = Number(match[1]);
    m = _MONTH_MAP[match[2].replace(/\.$/, "").toLowerCase()] || 0;
    y = Number(match[3]);
  } else if (fmt === "D Month YYYY") {
    match = s.match(/^(\d{1,2})\s+([A-Za-z]{3,9})\s+(\d{4})$/);
    if (!match) return false;
    d = Number(match[1]);
    m = _MONTH_MAP[match[2].toLowerCase()] || 0;
    y = Number(match[3]);
  }
  return isValidCalendarYMD(y, m, d);
}

function DateAttentionSection({
  datasetId,
  column,
  outputFormat = "YYYY-MM-DD",
  ambiguityChoices = {},
  initialSummary = null,
  overrides = {},
  resolveRemainingBlank = false,
  onSetOverride,
  onResolveAllRemainingBlank,
  onSummaryLoaded,
}) {
  const [page, setPage] = useState(1);
  const [searchQ, setSearchQ] = useState("");
  const [reasonFilter, setReasonFilter] = useState("");
  const [analysisData, setAnalysisData] = useState(initialSummary);
  const [loading, setLoading] = useState(false);
  const [fetchErr, setFetchErr] = useState(null);
  const [expandedRows, setExpandedRows] = useState({});
  const [customDrafts, setCustomDrafts] = useState({});
  const [editingCustomKeys, setEditingCustomKeys] = useState({});

  const ambKey = JSON.stringify(ambiguityChoices || {});

  useEffect(() => {
    if (!datasetId || !column) return;
    let cancelled = false;
    setLoading(true);
    setFetchErr(null);
    getDateColumnAnalysis(datasetId, column, {
      page,
      pageSize: 20,
      q: searchQ,
      reason: reasonFilter,
      outputFormat,
      ambiguityChoices,
    })
      .then((res) => {
        if (!cancelled) {
          setAnalysisData(res);
          if (onSummaryLoaded) onSummaryLoaded(column, res);
        }
      })
      .catch((err) => {
        if (!cancelled) setFetchErr(err?.message || "Failed to load attention rows");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [datasetId, column, page, searchQ, reasonFilter, outputFormat, ambKey]);

  const data = analysisData || initialSummary || {};
  const attention = data.attention || { page: 1, page_size: 20, total_groups: 0, groups: [] };
  const groups = (attention.groups || []).slice(0, 20);
  const totalGroups = attention.total_groups || 0;
  const totalPages = Math.max(1, Math.ceil(totalGroups / (attention.page_size || 20)));
  const needsAttCount = data.needs_attention_count ?? 0;
  const reasonCounts = data.reason_counts || {};
  const fmtHint = DATE_STYLE_OPTIONS.find((o) => o.key === outputFormat)?.hint || "2026-03-22";

  if (needsAttCount === 0) {
    return (
      <div
        style={{
          padding: "10px 14px",
          borderRadius: 8,
          background: "#ecfdf5",
          border: "1px solid #a7f3d0",
          color: "#065f46",
          fontSize: 13,
          fontWeight: 500,
        }}
      >
        ✓ All non-missing rows converted automatically — 0 values need attention.
      </div>
    );
  }

  const handleBulkBlank = () => {
    if (onResolveAllRemainingBlank) {
      onResolveAllRemainingBlank(
        column,
        groups.map((g) => g.raw_value)
      );
    }
  };

  return (
    <div style={{ marginTop: 10 }}>
      <div
        style={{
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 8,
          marginBottom: 8,
        }}
      >
        <div style={{ fontSize: 13, fontWeight: 600, color: "#18181b" }}>
          Needs attention ({needsAttCount.toLocaleString()} rows in {totalGroups.toLocaleString()} group{totalGroups === 1 ? "" : "s"})
          {resolveRemainingBlank && (
            <span
              style={{
                marginLeft: 8,
                fontSize: 11,
                padding: "2px 7px",
                borderRadius: 999,
                background: "#fee2e2",
                color: "#991b1b",
              }}
            >
              Remaining → Blank &amp; flag
            </span>
          )}
        </div>
        <button
          type="button"
          onClick={handleBulkBlank}
          style={{
            padding: "5px 10px",
            fontSize: 12,
            fontWeight: 600,
            borderRadius: 6,
            border: "1px solid #fca5a5",
            background: "#fef2f2",
            color: "#991b1b",
            cursor: "pointer",
          }}
        >
          Resolve all remaining as: Blank and flag
        </button>
      </div>

      <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginBottom: 10 }}>
        <input
          type="text"
          value={searchQ}
          onChange={(e) => {
            setSearchQ(e.target.value);
            setPage(1);
          }}
          placeholder="Search errored values..."
          style={{
            flex: "1 1 180px",
            minWidth: 140,
            padding: "6px 10px",
            fontSize: 12,
            borderRadius: 6,
            border: "1px solid #d4d4d8",
            background: "#ffffff",
            color: "#18181b",
          }}
        />
        <select
          value={reasonFilter}
          onChange={(e) => {
            setReasonFilter(e.target.value);
            setPage(1);
          }}
          style={{
            padding: "6px 10px",
            fontSize: 12,
            borderRadius: 6,
            border: "1px solid #d4d4d8",
            background: "#ffffff",
            color: "#18181b",
          }}
        >
          <option value="">All reasons ({needsAttCount.toLocaleString()})</option>
          {Object.entries(reasonCounts).map(([rsn, cnt]) => (
            <option key={rsn} value={rsn}>
              {rsn} ({cnt})
            </option>
          ))}
        </select>
      </div>

      {fetchErr && (
        <div style={{ fontSize: 12, color: "#b91c1c", marginBottom: 8 }}>{fetchErr}</div>
      )}

      {loading && groups.length === 0 ? (
        <div style={{ fontSize: 12, color: "#52525b", padding: 8 }}>Loading attention groups…</div>
      ) : groups.length === 0 ? (
        <div style={{ fontSize: 12, color: "#52525b", padding: 8 }}>No matching attention groups for current filter.</div>
      ) : (
        <div style={{ border: "1px solid #e4e4e7", borderRadius: 8, overflow: "hidden", background: "#ffffff" }}>
          {groups.map((grp) => {
            const rv = grp.raw_value;
            const currentOverride = overrides?.[rv];
            const isBlank = currentOverride === "__blank__";
            const isKeep = currentOverride === "__keep__";
            const isCustomMode =
              Boolean(editingCustomKeys[rv]) ||
              (currentOverride !== undefined && currentOverride !== "__blank__" && currentOverride !== "__keep__");
            const selectVal = isCustomMode
              ? "__custom__"
              : isKeep
              ? "__keep__"
              : isBlank
              ? "__blank__"
              : "";
            const draftVal =
              customDrafts[rv] !== undefined
                ? customDrafts[rv]
                : currentOverride && currentOverride !== "__blank__" && currentOverride !== "__keep__"
                ? currentOverride
                : "";
            const validCustom = draftVal ? validateDateInputForFormat(draftVal, outputFormat) : true;
            const rowsExpanded = Boolean(expandedRows[rv]);

            return (
              <div
                key={`${rv}::${grp.reason}`}
                style={{
                  padding: "9px 12px",
                  borderBottom: "1px solid #f4f4f5",
                  display: "flex",
                  flexDirection: "column",
                  gap: 6,
                }}
              >
                <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8, justifyContent: "space-between" }}>
                  <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8, minWidth: 0 }}>
                    <span className="raw-val-chip date-chip" title={rv}>
                      {rv}
                    </span>
                    <span style={{ fontSize: 12, color: "#52525b", fontWeight: 500 }}>
                      {grp.count.toLocaleString()} row{grp.count === 1 ? "" : "s"}
                    </span>
                    <span
                      style={{
                        fontSize: 11,
                        padding: "2px 8px",
                        borderRadius: 999,
                        background:
                          grp.reason === "ambiguous" || grp.reason === "conflict"
                            ? "#fef3c7"
                            : "#fee2e2",
                        color:
                          grp.reason === "ambiguous" || grp.reason === "conflict"
                            ? "#92400e"
                            : "#991b1b",
                        fontWeight: 600,
                      }}
                    >
                      {grp.reason}
                    </span>
                    <button
                      type="button"
                      onClick={() => setExpandedRows((p) => ({ ...p, [rv]: !p[rv] }))}
                      style={{
                        fontSize: 11,
                        padding: "2px 7px",
                        borderRadius: 5,
                        border: "1px solid #d4d4d8",
                        background: "#fafafa",
                        color: "#3f3f46",
                        cursor: "pointer",
                      }}
                    >
                      {rowsExpanded ? "Hide rows" : "Show rows"}
                    </button>
                  </div>

                  <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 6 }}>
                    <select
                      aria-label={`Action for ${rv}`}
                      value={selectVal}
                      onChange={(e) => {
                        const choice = e.target.value;
                        if (choice === "__custom__") {
                          setEditingCustomKeys((p) => ({ ...p, [rv]: true }));
                        } else {
                          setEditingCustomKeys((p) => ({ ...p, [rv]: false }));
                          if (onSetOverride) {
                            onSetOverride(column, rv, choice === "" ? null : choice);
                          }
                        }
                      }}
                      style={{
                        padding: "5px 8px",
                        fontSize: 12,
                        borderRadius: 6,
                        border: "1px solid #d4d4d8",
                        background: isBlank ? "#fef2f2" : isKeep ? "#fffbeb" : "#ffffff",
                        color: "#18181b",
                      }}
                    >
                      <option value="">Default (Blank &amp; flag)</option>
                      <option value="__blank__">Blank and flag</option>
                      <option value="__custom__">Enter a date</option>
                      <option value="__keep__">Keep as text</option>
                    </select>

                    {isCustomMode && (
                      <div style={{ display: "flex", alignItems: "center", gap: 4 }}>
                        <input
                          type="text"
                          value={draftVal}
                          placeholder={fmtHint}
                          onChange={(e) => {
                            const nextV = e.target.value;
                            setCustomDrafts((p) => ({ ...p, [rv]: nextV }));
                            if (validateDateInputForFormat(nextV, outputFormat) && onSetOverride) {
                              onSetOverride(column, rv, nextV.trim());
                            }
                          }}
                          style={{
                            width: 132,
                            padding: "5px 8px",
                            fontSize: 12,
                            borderRadius: 6,
                            border: `1px solid ${validCustom ? "#86efac" : "#f87171"}`,
                            fontFamily: "monospace",
                          }}
                        />
                        {!validCustom && (
                          <span style={{ fontSize: 11, color: "#dc2626" }}>
                            Use {outputFormat}
                          </span>
                        )}
                      </div>
                    )}
                  </div>
                </div>

                {rowsExpanded && Array.isArray(grp.row_numbers) && (
                  <div style={{ fontSize: 11, color: "#52525b", paddingLeft: 2 }}>
                    Row numbers (first 20): {grp.row_numbers.map((rn) => `#${rn}`).join(", ")}
                    {grp.count > grp.row_numbers.length ? ` … (+${(grp.count - grp.row_numbers.length).toLocaleString()} more)` : ""}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {totalPages > 1 && (
        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            marginTop: 8,
            fontSize: 12,
            color: "#52525b",
          }}
        >
          <span>
            Page {page} of {totalPages} ({totalGroups.toLocaleString()} groups)
          </span>
          <div style={{ display: "flex", gap: 6 }}>
            <button
              type="button"
              disabled={page <= 1 || loading}
              onClick={() => setPage((p) => Math.max(1, p - 1))}
              style={{
                padding: "4px 10px",
                borderRadius: 5,
                border: "1px solid #d4d4d8",
                background: "#ffffff",
                cursor: page <= 1 ? "not-allowed" : "pointer",
              }}
            >
              Prev
            </button>
            <button
              type="button"
              disabled={page >= totalPages || loading}
              onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
              style={{
                padding: "4px 10px",
                borderRadius: 5,
                border: "1px solid #d4d4d8",
                background: "#ffffff",
                cursor: page >= totalPages ? "not-allowed" : "pointer",
              }}
            >
              Next
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

function DateReviewCard({
  datasetId,
  column,
  dateAnalysis = null,
  selectedStyle = "YYYY-MM-DD",
  onStyleChange,
  applyFormatToAll = false,
  onToggleApplyFormatToAll,
  ambiguityChoices = {},
  onResolveAmbiguityGroup,
  dateOverrides = {},
  resolveRemainingBlank = false,
  onSetDateOverride,
  onResolveAllRemainingBlank,
  extraIssues = [],
  selectedStructuralIds,
  onToggleStructural,
}) {
  const [liveAnalysis, setLiveAnalysis] = useState(dateAnalysis);

  useEffect(() => {
    setLiveAnalysis(dateAnalysis);
  }, [dateAnalysis]);

  const summary = liveAnalysis || dateAnalysis || {};
  const total = summary.total ?? 0;
  const validCount = summary.valid ?? 0;
  const autoFixable = summary.auto_fixable ?? 0;
  const missingCount = summary.missing ?? 0;
  const needsAttentionCount = summary.needs_attention_count ?? 0;
  const formatGroups = summary.format_groups || [];
  const ambiguityBanners = summary.ambiguity_banners || [];
  const samplePreviews = (summary.sample_previews || []).slice(0, 5);

  return (
    <details className="review-accordion date-accordion" open>
      <summary>
        <div className="review-summary-left" style={{ flexWrap: "wrap", gap: 6 }}>
          <span className="review-summary-title">{column}</span>
          <span className="review-summary-badge date-badge">
            {total.toLocaleString()} rows: {validCount.toLocaleString()} valid, {autoFixable.toLocaleString()} auto-converted, {missingCount.toLocaleString()} missing, {needsAttentionCount.toLocaleString()} need attention
          </span>
        </div>
        <span className="review-summary-right date-summary-right">
          {ambiguityBanners.length > 0 ? (
            <span className="ambiguous-summary-tag">
              ⚠️ {ambiguityBanners.length} order choice needed
            </span>
          ) : needsAttentionCount > 0 ? (
            <span className="ambiguous-summary-tag">
              {needsAttentionCount.toLocaleString()} need attention
            </span>
          ) : (
            <span className="clean-summary-tag">✓ Auto-converted</span>
          )}
        </span>
      </summary>

      <div className="review-accordion-body" style={{ display: "flex", flexDirection: "column", gap: 14 }}>
        {/* Block 1: Formats found */}
        {formatGroups.length > 0 && (
          <div>
            <div style={{ fontSize: 12, fontWeight: 700, color: "#3f3f46", textTransform: "uppercase", letterSpacing: "0.04em", marginBottom: 6 }}>
              Formats found
            </div>
            <div style={{ border: "1px solid #e4e4e7", borderRadius: 8, overflowX: "auto", background: "#ffffff" }}>
              <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
                <thead>
                  <tr style={{ background: "#f8fafc", borderBottom: "1px solid #e4e4e7", textAlign: "left" }}>
                    <th style={{ padding: "7px 10px" }}>Pattern</th>
                    <th style={{ padding: "7px 10px" }}>Count</th>
                    <th style={{ padding: "7px 10px" }}>3 Example Values</th>
                    <th style={{ padding: "7px 10px" }}>Becomes ({selectedStyle})</th>
                  </tr>
                </thead>
                <tbody>
                  {formatGroups.map((grp, idx) => {
                    const outEx =
                      grp.example_outputs_by_format?.[selectedStyle] || grp.example_output || "—";
                    return (
                      <tr key={idx} style={{ borderBottom: "1px solid #f4f4f5" }}>
                        <td style={{ padding: "7px 10px", fontWeight: 600 }}>
                          {grp.pattern}
                          {grp.ambiguity === "resolved_day_first" && (
                            <span style={{ marginLeft: 6, fontSize: 10, color: "#059669" }}>(day-first)</span>
                          )}
                          {grp.ambiguity === "resolved_month_first" && (
                            <span style={{ marginLeft: 6, fontSize: 10, color: "#059669" }}>(month-first)</span>
                          )}
                        </td>
                        <td style={{ padding: "7px 10px" }}>{grp.count.toLocaleString()}</td>
                        <td style={{ padding: "7px 10px", fontFamily: "monospace", color: "#52525b" }}>
                          {(grp.examples || []).slice(0, 3).join(", ")}
                        </td>
                        <td style={{ padding: "7px 10px", fontFamily: "monospace", fontWeight: 600 }}>
                          {grp.ambiguity === "unresolved" || grp.ambiguity === "conflict" ? (
                            <span style={{ color: "#b45309", fontFamily: "inherit" }}>Needs order confirmation</span>
                          ) : (
                            outEx
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {/* Block 2: Output format selector + live 5-sample strip */}
        <div
          style={{
            padding: "10px 12px",
            borderRadius: 8,
            background: "#f8fafc",
            border: "1px solid #e4e4e7",
            display: "flex",
            flexDirection: "column",
            gap: 8,
          }}
        >
          <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 12 }}>
            <label style={{ fontSize: 12, fontWeight: 700, color: "#3f3f46" }}>
              Output format:
              <select
                aria-label={`${column} output format`}
                value={selectedStyle}
                onChange={(e) => onStyleChange && onStyleChange(column, e.target.value)}
                style={{
                  marginLeft: 8,
                  padding: "6px 10px",
                  fontSize: 12,
                  borderRadius: 6,
                  border: "1px solid #d4d4d8",
                  background: "#ffffff",
                  color: "#18181b",
                  fontWeight: 600,
                }}
              >
                {DATE_STYLE_OPTIONS.map((opt) => (
                  <option key={opt.key} value={opt.key}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </label>

            <label style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12, color: "#3f3f46", cursor: "pointer" }}>
              <input
                type="checkbox"
                checked={Boolean(applyFormatToAll)}
                onChange={(e) =>
                  onToggleApplyFormatToAll && onToggleApplyFormatToAll(e.target.checked, selectedStyle)
                }
              />
              <span>Use this format for ALL date columns</span>
            </label>
          </div>

          {samplePreviews.length > 0 && (
            <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center", fontSize: 12 }}>
              <span style={{ color: "#52525b", fontWeight: 600 }}>Before → After sample:</span>
              {samplePreviews.map((sp, i) => (
                <span
                  key={i}
                  style={{
                    padding: "2px 8px",
                    borderRadius: 6,
                    background: "#ffffff",
                    border: "1px solid #e4e4e7",
                    fontFamily: "monospace",
                  }}
                >
                  {sp.before} → <strong>{sp.after_by_format?.[selectedStyle] || sp.after}</strong>
                </span>
              ))}
            </div>
          )}
        </div>

        {/* Block 3: Unresolved or Conflict Ambiguity Banner */}
        {ambiguityBanners.map((banner) => (
          <div
            key={banner.pattern_key}
            style={{
              padding: "10px 12px",
              borderRadius: 8,
              background: "#fffbeb",
              border: "1px solid #fcd34d",
              display: "flex",
              flexWrap: "wrap",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 10,
            }}
          >
            <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <div style={{ fontSize: 13, fontWeight: 700, color: "#92400e" }}>
                Day first or Month first? ({banner.pattern_key} — {banner.count.toLocaleString()} row{banner.count === 1 ? "" : "s"})
              </div>
              <div style={{ fontSize: 12, color: "#78350f" }}>
                Examples: <span style={{ fontFamily: "monospace" }}>{(banner.examples || []).join(", ")}</span>
              </div>
              <div style={{ fontSize: 11, color: "#92400e" }}>
                Day-first: {(banner.dayfirst_examples || []).join(" · ")} | Month-first: {(banner.monthfirst_examples || []).join(" · ")}
              </div>
            </div>
            <div style={{ display: "flex", gap: 8 }}>
              <button
                type="button"
                onClick={() => onResolveAmbiguityGroup && onResolveAmbiguityGroup(column, banner.pattern_key, "day_first")}
                style={{
                  padding: "6px 12px",
                  borderRadius: 6,
                  border: "1px solid #d97706",
                  background: "#ffffff",
                  color: "#92400e",
                  fontWeight: 600,
                  fontSize: 12,
                  cursor: "pointer",
                }}
              >
                Day first ({banner.dayfirst_label})
              </button>
              <button
                type="button"
                onClick={() => onResolveAmbiguityGroup && onResolveAmbiguityGroup(column, banner.pattern_key, "month_first")}
                style={{
                  padding: "6px 12px",
                  borderRadius: 6,
                  border: "1px solid #d97706",
                  background: "#ffffff",
                  color: "#92400e",
                  fontWeight: 600,
                  fontSize: 12,
                  cursor: "pointer",
                }}
              >
                Month first ({banner.monthfirst_label})
              </button>
            </div>
          </div>
        ))}

        {/* Manual ambiguity choice indicator with quick switch if user resolved one */}
        {Object.entries(ambiguityChoices || {}).length > 0 && ambiguityBanners.length === 0 && (
          <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center", fontSize: 12, color: "#065f46", background: "#ecfdf5", padding: "6px 10px", borderRadius: 6 }}>
            {Object.entries(ambiguityChoices).map(([pkey, ch]) => (
              <span key={pkey}>
                ✓ {pkey} set to <strong>{ch === "day_first" ? "Day first" : "Month first"}</strong>
                <button
                  type="button"
                  onClick={() => onResolveAmbiguityGroup && onResolveAmbiguityGroup(column, pkey, null)}
                  style={{ marginLeft: 6, fontSize: 11, textDecoration: "underline", background: "none", border: "none", color: "#065f46", cursor: "pointer" }}
                >
                  Reset
                </button>
              </span>
            ))}
          </div>
        )}

        {/* Block 4: Needs attention (grouped & paginated 20/page, NEVER lists valid rows) */}
        <DateAttentionSection
          datasetId={datasetId}
          column={column}
          outputFormat={selectedStyle}
          ambiguityChoices={ambiguityChoices}
          initialSummary={summary}
          overrides={dateOverrides}
          resolveRemainingBlank={resolveRemainingBlank}
          onSetOverride={onSetDateOverride}
          onResolveAllRemainingBlank={onResolveAllRemainingBlank}
          onSummaryLoaded={(_col, res) => setLiveAnalysis(res)}
        />

        {/* Additional structural options (missing flags/fill) */}
        {extraIssues.filter((i) => i.action !== "flag_invalid_date" && i.action !== "flag_invalid_dob").length > 0 && (
          <div className="card-extra-issues">
            <div className="card-extra-title">Additional Fixes for '{column}'</div>
            <div className="structural-list">
              {extraIssues
                .filter((i) => i.action !== "flag_invalid_date" && i.action !== "flag_invalid_dob")
                .map((s) => {
                  const isChecked = selectedStructuralIds ? selectedStructuralIds.has(s.id) : false;
                  return (
                    <label className={`structural-row${isChecked ? " selected" : ""}`} key={s.id}>
                      <input
                        type="checkbox"
                        checked={isChecked}
                        onChange={() => onToggleStructural && onToggleStructural(s.id)}
                      />
                      <div className="structural-info">
                        <span className="structural-action">{s.action}</span>
                        <span className="structural-desc">{s.description}</span>
                      </div>
                      <span className={`severity-badge ${s.severity}`}>{s.severity}</span>
                    </label>
                  );
                })}
            </div>
          </div>
        )}
      </div>
    </details>
  );
}

function CategoricalReviewCard({
  column,
  distinctValues = {},
  variantConfidences = {},
  groups = [],
  mapping = {},
  totalRows = 0,
  onValueChange,
  casePreference = "keep",
  onCaseChange,
  extraIssues = [],
  selectedStructuralIds,
  onToggleStructural,
  manualOverrides = {},
  onSaveOverride,
  manualDrafts = {},
  onDraftChange,
  applyAllActive = false,
  onApplyAllFlagged,
  datasetId = null,
}) {
  const canonicalTargets = Array.from(
    new Set([
      ...groups.map((g) => g.canonical).filter(Boolean),
      ...Object.values(mapping).filter((v) => v && v !== "(keep as-is)"),
    ])
  );

  const [customInputs, setCustomInputs] = useState({});

  const sortedDistinct = Object.entries(distinctValues).sort((a, b) => b[1] - a[1]);

  /** Apply the active case transform to a canonical target string */
  const applyCase = (str) => {
    if (!str) return str;
    switch (casePreference) {
      case "upper": return str.toUpperCase();
      case "lower": return str.toLowerCase();
      case "title": return str.replace(/\w\S*/g, (t) => t.charAt(0).toUpperCase() + t.slice(1).toLowerCase());
      default: return str;
    }
  };

  /** Get the displayed canonical target for a raw value, respecting case pref */
  const getDisplayTarget = (rawVal) => {
    const mapped = mapping[rawVal] || rawVal;
    if (casePreference === "keep") return mapped;
    return applyCase(mapped);
  };

  const CASE_OPTIONS = [
    { key: "keep", label: "Keep as-is" },
    { key: "upper", label: "UPPER" },
    { key: "title", label: "Title" },
    { key: "lower", label: "lower" },
  ];

  return (
    <details className="review-accordion" open>
      <summary>
        <div className="review-summary-left">
          <span className="review-summary-title">{column}</span>
          <span className="review-summary-badge">{sortedDistinct.length} distinct</span>
        </div>
        <span className="review-summary-right">
          {groups.length > 0
            ? `${groups.length} suggested group${groups.length > 1 ? "s" : ""}`
            : "Review values"}
        </span>
      </summary>

      <div className="review-accordion-body">
        {/* Case / style selector */}
        <div className="case-selector-row">
          <span className="case-selector-label">Style</span>
          <div className="case-btn-group">
            {CASE_OPTIONS.map((opt) => (
              <button
                key={opt.key}
                type="button"
                className={`case-btn${casePreference === opt.key ? " active" : ""}`}
                onClick={() => onCaseChange && onCaseChange(column, opt.key)}
              >
                {opt.label}
              </button>
            ))}
          </div>
        </div>

        {/* Table */}
        <div className="cat-review-table">
          <div className="cat-table-header">
            <span>Distinct Raw Value</span>
            <span>Count</span>
            <span>Detection Type</span>
            <span>Assign Canonical Group</span>
          </div>

          {sortedDistinct.map(([rawVal, count]) => {
            const conf = variantConfidences[rawVal] || (canonicalTargets.includes(rawVal) ? "canonical" : "none");
            const displayTarget = getDisplayTarget(rawVal);
            const isCustom = customInputs[rawVal] !== undefined;
            const pct = totalRows > 0 ? ((count / totalRows) * 100).toFixed(1) : null;

            const currentVal = mapping[rawVal] || rawVal;
            const isAiSuggestedMerge = displayTarget !== rawVal;
            const otherCanonicals = canonicalTargets.filter(
              (c) => c !== rawVal && c !== displayTarget && c !== currentVal
            );

            return (
              <div className="cat-table-row" key={rawVal}>
                <div className="td-val">
                  <span className="raw-val-chip" title={rawVal}>
                    {rawVal === "" ? "— (empty)" : rawVal}
                  </span>
                </div>

                <div className="td-count">
                  <span className="count-num">{count.toLocaleString()}</span>
                  {pct && <span className="count-pct">({pct}%)</span>}
                </div>

                <div className="td-conf">
                  {canonicalTargets.includes(rawVal) ? (
                    <span className="conf-pill canonical">Canonical</span>
                  ) : conf === "low" ? (
                    <span className="conf-pill low" title="Abbreviation or initial detected — defaults to keep original">
                      Abbreviation (low conf)
                    </span>
                  ) : conf === "high" ? (
                    <span className="conf-pill high">Exact / Typo</span>
                  ) : (
                    <span className="conf-pill neutral">Original</span>
                  )}
                </div>

                <div className="td-target">
                  {isCustom ? (
                    <div className="custom-input-group">
                      <input
                        type="text"
                        className="custom-target-input"
                        placeholder="Enter canonical target..."
                        value={customInputs[rawVal]}
                        onChange={(e) => {
                          const val = e.target.value;
                          setCustomInputs((prev) => ({ ...prev, [rawVal]: val }));
                          onValueChange(column, rawVal, val || rawVal);
                        }}
                      />
                      <button
                        type="button"
                        className="custom-cancel-btn"
                        onClick={() => {
                          setCustomInputs((prev) => {
                            const next = { ...prev };
                            delete next[rawVal];
                            return next;
                          });
                          onValueChange(column, rawVal, rawVal);
                        }}
                        title="Cancel custom target"
                      >
                        ✕
                      </button>
                    </div>
                  ) : (
                    <select
                      className={`cat-target-select${currentVal !== rawVal ? " mapped" : ""}`}
                      value={currentVal}
                      onChange={(e) => {
                        const selected = e.target.value;
                        if (selected === "__custom__") {
                          setCustomInputs((prev) => ({ ...prev, [rawVal]: "" }));
                        } else {
                          onValueChange(column, rawVal, selected);
                        }
                      }}
                    >
                      {/* Suggested Target or Keep Original */}
                      {isAiSuggestedMerge ? (
                        <>
                          <option value={mapping[rawVal] || displayTarget}>
                            Suggested: Merge into "{displayTarget}"
                          </option>
                          <option value={rawVal}>
                            Keep original: "{rawVal}"
                          </option>
                        </>
                      ) : (
                        <option value={rawVal}>
                          Keep original: "{rawVal}"
                        </option>
                      )}

                      {/* If current selection is another group not equal to rawVal or displayTarget, show it */}
                      {currentVal !== rawVal && currentVal !== displayTarget && (
                        <option value={currentVal}>
                          Selected: "{casePreference === "keep" ? currentVal : applyCase(currentVal)}"
                        </option>
                      )}

                      {/* Other canonical groups under separated optgroup below divider */}
                      {otherCanonicals.length > 0 && (
                        <optgroup label="── Reassign to a different group ──">
                          {otherCanonicals.map((c) => {
                            const display = casePreference === "keep" ? c : applyCase(c);
                            return (
                              <option key={c} value={c}>
                                Reassign to: "{display}"
                              </option>
                            );
                          })}
                        </optgroup>
                      )}

                      <option value="__custom__">+ Custom canonical group...</option>
                    </select>
                  )}
                </div>
              </div>
            );
          })}
        </div>

        {extraIssues.length > 0 && (
          <div className="card-extra-issues">
            <div className="card-extra-title">Additional Fixes for '{column}'</div>
            <div className="structural-list">
              {extraIssues.map((s) => {
                const isChecked = selectedStructuralIds ? selectedStructuralIds.has(s.id) : false;
                return (
                  <label className={`structural-row${isChecked ? " selected" : ""}`} key={s.id}>
                    <input
                      type="checkbox"
                      checked={isChecked}
                      onChange={() => onToggleStructural && onToggleStructural(s.id)}
                    />
                    <div className="structural-info">
                      <span className="structural-action">{s.action}</span>
                      <span className="structural-desc">{s.description}</span>
                    </div>
                    <span className={`severity-badge ${s.severity}`}>{s.severity}</span>
                  </label>
                );
              })}
            </div>
            {(() => {
              const extraFlagged = [];
              let extraTotal = 0;
              extraIssues.forEach((s) => {
                if (Array.isArray(s.flagged_values) && s.flagged_values.length > 0) {
                  extraFlagged.push(...s.flagged_values);
                  extraTotal += (s.flagged_total ?? s.flagged_values.length);
                } else if (s.params?.raw_value !== undefined) {
                  extraFlagged.push({
                    row_index: s.params.row_index,
                    raw_value: s.params.raw_value,
                    suggested_value: s.params.suggested_value,
                    reason: s.params.reason || s.description,
                  });
                  extraTotal += 1;
                }
              });
              if (extraFlagged.length > 0) {
                return (
                  <div style={{ marginTop: 10 }}>
                    <FixIndividualValuesSection
                      column={column}
                      flaggedItems={extraFlagged}
                      flaggedTotal={extraTotal}
                      manualOverrides={manualOverrides}
                      onSaveOverride={onSaveOverride}
                      drafts={manualDrafts}
                      onDraftChange={onDraftChange}
                      applyAllActive={applyAllActive}
                      onApplyAllFlagged={onApplyAllFlagged}
                      datasetId={datasetId}
                    />
                  </div>
                );
              }
              return null;
            })()}
          </div>
        )}
      </div>
    </details>
  );
}

function CleanColumnCard({ column, inferredType }) {
  return (
    <div className="review-accordion clean-column-card">
      <div className="clean-card-header">
        <div className="review-summary-left">
          <span className="clean-check-icon">✓</span>
          <span className="review-summary-title">{column}</span>
          {inferredType && <span className="clean-type-badge">{inferredType}</span>}
        </div>
        <div className="review-summary-right">
          <span className="clean-verified-badge">✓ Verified clean — no issues detected</span>
        </div>
      </div>
    </div>
  );
}

function FixIndividualValuesSection({
  column,
  flaggedItems = [],
  flaggedTotal = null,
  manualOverrides = {},
  onSaveOverride,
  drafts: liftedDrafts = null,
  onDraftChange = null,
  applyAllActive = false,
  onApplyAllFlagged = null,
  isDateColumn = false,
  datasetId = null,
  dateOutputFormat = "YYYY-MM-DD",
  dateAmbiguityChoices = {},
  dateResolveRemainingBlank = false,
  onSetDateOverride = null,
  onResolveAllRemainingBlank = null,
}) {
  const PAGE_SIZE = 50;
  const [isOpen, setIsOpen] = useState(false);
  const [localDrafts, setLocalDrafts] = useState({});
  const [appliedKeys, setAppliedKeys] = useState(new Set());
  const [page, setPage] = useState(1);
  const [pagedItems, setPagedItems] = useState(flaggedItems.slice(0, PAGE_SIZE));
  const [serverTotal, setServerTotal] = useState(flaggedTotal ?? flaggedItems.length);
  const [pageLoading, setPageLoading] = useState(false);
  const [pageError, setPageError] = useState(null);

  const drafts = liftedDrafts || localDrafts;
  const effectiveTotal = serverTotal ?? flaggedTotal ?? flaggedItems.length;
  const totalPages = Math.max(1, Math.ceil(effectiveTotal / PAGE_SIZE));

  useEffect(() => {
    setPage(1);
    setPagedItems(flaggedItems.slice(0, PAGE_SIZE));
    setServerTotal(flaggedTotal ?? flaggedItems.length);
  }, [column, flaggedItems, flaggedTotal]);

  const loadPage = async (nextPage) => {
    if (nextPage < 1 || nextPage > totalPages) return;
    if (!datasetId) {
      setPage(nextPage);
      const start = (nextPage - 1) * PAGE_SIZE;
      setPagedItems(flaggedItems.slice(start, start + PAGE_SIZE));
      return;
    }
    setPageLoading(true);
    setPageError(null);
    try {
      const resp = await getFlaggedValuesPage(datasetId, column, nextPage, PAGE_SIZE);
      setPage(resp.page || nextPage);
      setPagedItems(resp.items || []);
      if (typeof resp.total === "number") {
        setServerTotal(resp.total);
      }
    } catch (err) {
      setPageError(err?.message || "Failed to load page");
    } finally {
      setPageLoading(false);
    }
  };

  if (isDateColumn && datasetId) {
    return (
      <div className="fix-individual-container">
        <button
          type="button"
          className={`fix-individual-toggle-btn${isOpen ? " open" : ""}`}
          onClick={() => setIsOpen(!isOpen)}
        >
          <span className="fix-toggle-title">
            <svg
              width="14"
              height="14"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
              style={{
                marginRight: 6,
                transform: isOpen ? "rotate(90deg)" : "none",
                transition: "transform 0.2s",
              }}
            >
              <polyline points="9 18 15 12 9 6" />
            </svg>
            Fix flagged dates ({effectiveTotal.toLocaleString()})
          </span>
        </button>
        {isOpen && (
          <div className="fix-individual-body">
            <DateAttentionSection
              datasetId={datasetId}
              column={column}
              outputFormat={dateOutputFormat}
              ambiguityChoices={dateAmbiguityChoices}
              overrides={manualOverrides}
              resolveRemainingBlank={dateResolveRemainingBlank}
              onSetOverride={onSetDateOverride}
              onResolveAllRemainingBlank={onResolveAllRemainingBlank}
            />
          </div>
        )}
      </div>
    );
  }

  if (!flaggedItems || flaggedItems.length === 0) return null;

  const handleDraftChange = (key, val) => {
    if (onDraftChange) {
      onDraftChange(column, key, val);
    } else {
      setLocalDrafts((prev) => ({ ...prev, [key]: val }));
    }
  };

  const handleApplyRow = (key) => {
    const item = pagedItems.find(
      (f) =>
        (f.row_index !== undefined ? String(f.row_index) : String(f.raw_value)) ===
        String(key)
    );
    const val =
      drafts[key] !== undefined
        ? drafts[key]
        : item?.suggested_value !== undefined && item?.suggested_value !== null
          ? String(item.suggested_value)
          : "";
    if (onSaveOverride) {
      onSaveOverride(column, { [key]: val });
    }
    setAppliedKeys((prev) => new Set(prev).add(key));
  };

  const handleApplyAll = () => {
    if (onApplyAllFlagged) {
      onApplyAllFlagged(column, effectiveTotal, drafts, pagedItems);
      setAppliedKeys((prev) => {
        const next = new Set(prev);
        pagedItems.forEach((f) => {
          const key = f.row_index !== undefined ? String(f.row_index) : String(f.raw_value);
          next.add(key);
        });
        return next;
      });
      return;
    }
    const overrides = {};
    pagedItems.forEach((f) => {
      const key =
        f.row_index !== undefined ? String(f.row_index) : String(f.raw_value);
      overrides[key] =
        drafts[key] !== undefined
          ? drafts[key]
          : f.suggested_value !== undefined && f.suggested_value !== null
            ? String(f.suggested_value)
            : "";
    });
    if (onSaveOverride) {
      onSaveOverride(column, overrides);
    }
    setAppliedKeys(new Set(Object.keys(overrides)));
  };

  const appliedCount = applyAllActive ? effectiveTotal : Object.keys(manualOverrides).length;
  const startRow = effectiveTotal === 0 ? 0 : (page - 1) * PAGE_SIZE + 1;
  const endRow = Math.min((page - 1) * PAGE_SIZE + pagedItems.length, effectiveTotal);

  return (
    <div className="fix-individual-container">
      <button
        type="button"
        className={`fix-individual-toggle-btn${isOpen ? " open" : ""}`}
        onClick={() => setIsOpen(!isOpen)}
      >
        <span className="fix-toggle-title">
          <svg
            width="14"
            height="14"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
            style={{
              marginRight: 6,
              transform: isOpen ? "rotate(90deg)" : "none",
              transition: "transform 0.2s",
            }}
          >
            <polyline points="9 18 15 12 9 6" />
          </svg>
          Fix individual values ({effectiveTotal.toLocaleString()})
        </span>
        {appliedCount > 0 && (
          <span className="fix-applied-badge">
            {applyAllActive
              ? `All ${effectiveTotal.toLocaleString()} fixes staged`
              : `${appliedCount.toLocaleString()} fix${appliedCount !== 1 ? "es" : ""} staged`}
          </span>
        )}
      </button>

      {isOpen && (
        <div className="fix-individual-body">
          {pageError && <div className="error-banner" style={{ marginBottom: 8 }}>{pageError}</div>}
          <div className="fix-individual-table">
            <div className="fix-table-header">
              <span>Raw Value</span>
              <span>Issue / Reason</span>
              <span>Confidence</span>
              <span>Suggested / New Value</span>
              <span>Action</span>
            </div>
            {pagedItems.map((item, idx) => {
              const key =
                item.row_index !== undefined
                  ? String(item.row_index)
                  : String(item.raw_value);
              const currentVal =
                drafts[key] !== undefined
                  ? drafts[key]
                  : manualOverrides[key] !== undefined
                    ? manualOverrides[key]
                    : item.suggested_value !== undefined && item.suggested_value !== null
                      ? String(item.suggested_value)
                      : String(item.raw_value || "");
              const isApplied =
                applyAllActive ||
                manualOverrides[key] !== undefined ||
                appliedKeys.has(key);

              return (
                <div className="fix-table-row" key={key + "_" + idx}>
                  <div className="fix-td-raw">
                    <span className="fix-raw-chip" title={String(item.raw_value)}>
                      {String(item.raw_value)}
                    </span>
                    {item.row_index !== undefined && (
                      <span className="fix-row-idx">Row #{item.row_index + 1}</span>
                    )}
                  </div>
                  <div className="fix-td-reason">
                    <span className="fix-reason-text">
                      {item.reason || "Flagged quality issue"}
                    </span>
                  </div>
                  <div className="fix-td-confidence">
                    {item.confidence != null ? (
                      <span className={`confidence-badge ${item.confidence >= 90 ? 'conf-high' :
                        item.confidence >= 70 ? 'conf-medium' : 'conf-low'
                        }`}>
                        {item.confidence}%
                      </span>
                    ) : (
                      <span className="confidence-badge conf-na">—</span>
                    )}
                  </div>
                  <div className="fix-td-input">
                    <input
                      type="text"
                      className="fix-input-field"
                      value={currentVal}
                      onChange={(e) => handleDraftChange(key, e.target.value)}
                      placeholder="Enter correction..."
                    />
                  </div>
                  <div className="fix-td-action">
                    <button
                      type="button"
                      className={`fix-apply-btn${isApplied ? " applied" : ""}`}
                      onClick={() => handleApplyRow(key)}
                    >
                      {isApplied ? "✓ Applied" : "Apply Fix"}
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
          {totalPages > 1 && (
            <div className="server-pagination-bar" data-testid={`flagged-pagination-${column}`}>
              <span>
                Showing {startRow.toLocaleString()}–{endRow.toLocaleString()} of {effectiveTotal.toLocaleString()}
              </span>
              <div className="server-pagination-controls">
                <button
                  type="button"
                  className="server-pagination-btn"
                  disabled={page <= 1 || pageLoading}
                  onClick={() => loadPage(page - 1)}
                >
                  Prev
                </button>
                <span className="server-pagination-page-label">
                  Page {page} / {totalPages}
                </span>
                <button
                  type="button"
                  className="server-pagination-btn"
                  disabled={page >= totalPages || pageLoading}
                  onClick={() => loadPage(page + 1)}
                >
                  Next
                </button>
              </div>
            </div>
          )}
          {effectiveTotal > 1 && (
            <div className="fix-individual-footer">
              <button
                type="button"
                className="fix-apply-all-btn"
                onClick={handleApplyAll}
              >
                {applyAllActive
                  ? `✓ Applied All ${effectiveTotal.toLocaleString()} Fixes`
                  : `Apply All ${effectiveTotal.toLocaleString()} Fixes`}
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function ColumnStructuralCard({
  column,
  inferredType,
  issues = [],
  selectedIds,
  onToggle,
  manualOverrides = {},
  onSaveOverride,
  manualDrafts = {},
  onDraftChange,
  applyAllActive = false,
  onApplyAllFlagged,
  datasetId = null,
}) {
  const flaggedItems = [];
  let flaggedTotal = 0;
  issues.forEach((s) => {
    if (Array.isArray(s.flagged_values) && s.flagged_values.length > 0) {
      flaggedItems.push(...s.flagged_values);
      flaggedTotal += (s.flagged_total ?? s.flagged_values.length);
    } else if (s.params?.raw_value !== undefined) {
      flaggedItems.push({
        row_index: s.params.row_index,
        raw_value: s.params.raw_value,
        suggested_value: s.params.suggested_value,
        reason: s.params.reason || s.description,
      });
      flaggedTotal += 1;
    }
  });

  return (
    <details className="review-accordion structural-accordion" open>
      <summary>
        <div className="review-summary-left">
          <span className="review-summary-title">{column}</span>
          <span className="review-summary-badge structural-badge">
            {issues.length} fix{issues.length > 1 ? "es" : ""}
          </span>
          {inferredType && <span className="clean-type-badge">{inferredType}</span>}
        </div>
        <span className="review-summary-right">
          {issues.map((i) => i.action).join(" · ")}
        </span>
      </summary>

      <div className="review-accordion-body structural-card-body">
        <div className="structural-list" style={{ padding: "10px 14px" }}>
          {issues.map((s) => {
            const isChecked = selectedIds ? selectedIds.has(s.id) : false;
            return (
              <label className={`structural-row${isChecked ? " selected" : ""}`} key={s.id}>
                <input
                  type="checkbox"
                  checked={isChecked}
                  onChange={() => onToggle && onToggle(s.id)}
                />
                <div className="structural-info">
                  <span className="structural-action">{s.action}</span>
                  <span className="structural-desc">{s.description}</span>
                </div>
                <span className={`severity-badge ${s.severity}`}>{s.severity}</span>
              </label>
            );
          })}
        </div>

        {flaggedItems.length > 0 && (
          <div style={{ padding: "0 14px 12px 14px" }}>
            <FixIndividualValuesSection
              column={column}
              flaggedItems={flaggedItems}
              flaggedTotal={flaggedTotal}
              manualOverrides={manualOverrides}
              onSaveOverride={onSaveOverride}
              drafts={manualDrafts}
              onDraftChange={onDraftChange}
              applyAllActive={applyAllActive}
              onApplyAllFlagged={onApplyAllFlagged}
              isDateColumn={["date", "datetime", "dob"].includes(String(inferredType || "").toLowerCase())}
              datasetId={datasetId}
            />
          </div>
        )}
      </div>
    </details>
  );
}

function DatasetIssuesCard({ issues = [], selectedIds, onToggle }) {
  if (!issues || issues.length === 0) return null;
  return (
    <div className="review-accordion dataset-issues-card">
      <div className="dataset-issues-header">
        <div className="review-summary-left">
          <span className="review-summary-title">Dataset-Level Operations</span>
          <span className="review-summary-badge">{issues.length} fix{issues.length > 1 ? "es" : ""}</span>
        </div>
      </div>
      <div className="structural-list" style={{ padding: "10px 14px" }}>
        {issues.map((s) => {
          const isChecked = selectedIds ? selectedIds.has(s.id) : false;
          return (
            <label className={`structural-row${isChecked ? " selected" : ""}`} key={s.id}>
              <input
                type="checkbox"
                checked={isChecked}
                onChange={() => onToggle && onToggle(s.id)}
              />
              <div className="structural-info">
                <span className="structural-action">{s.action}</span>
                <span className="structural-desc">{s.description}</span>
              </div>
              <span className={`severity-badge ${s.severity}`}>{s.severity}</span>
            </label>
          );
        })}
      </div>
    </div>
  );
}

export default function App() {
  // --- Auth State ---
  const [session, setSession] = useState(null);
  const [authLoading, setAuthLoading] = useState(true);

  // --- Past datasets list ---
  const [pastDatasets, setPastDatasets] = useState([]);
  const [pastDatasetsLoading, setPastDatasetsLoading] = useState(false);

  // --- Dataset and report state ---
  const [report, setReport] = useState(null);
  const [loading, setLoading] = useState(false);
  const [uploadMeta, setUploadMeta] = useState(null);
  const [error, setError] = useState(null);

  // Suggestions & cleaning pipeline state
  const [suggestions, setSuggestions] = useState([]);
  const [columnResults, setColumnResults] = useState([]);
  const [datasetIssues, setDatasetIssues] = useState([]);
  const [suggestionsLoading, setSuggestionsLoading] = useState(false);
  const [manualMappings, setManualMappings] = useState({});
  const [selectedStructuralIds, setSelectedStructuralIds] = useState(new Set());
  const [cleaningLoading, setCleaningLoading] = useState(false);
  const [cleaningError, setCleaningError] = useState(null);
  const [cleaningResult, setCleaningResult] = useState(null);
  const [downloadingFormat, setDownloadingFormat] = useState(null);

  // Preview-before-apply state
  const [previewData, setPreviewData] = useState(null);
  const [previewLoading, setPreviewLoading] = useState(false);

  // Last chart generated — passed to ChatBot for visualization-aware replies
  const [lastChartData, setLastChartData] = useState(null);

  // Tab state — "clean" or "visualize"
  const [activeTab, setActiveTab] = useState("clean");
  // Report builder state — lifted here so it survives tab switches
  const [vizReportState, setVizReportState] = useState(makeInitialReportState);


  // Steps override — set when chat proposes an action that we want to apply.
  const [chatPendingSteps, setChatPendingSteps] = useState(null);

  // Mobile responsive: hamburger menu state
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);

  // Per-column case preference: { [columnName]: "keep" | "upper" | "title" | "lower" }
  const [casePreferences, setCasePreferences] = useState({});

  // Per-column date format preference: { [columnName]: "YYYY-MM-DD" | "DD-MM-YYYY" | ... }
  const [dateFormatPreferences, setDateFormatPreferences] = useState({});
  const [applyDateFormatToAll, setApplyDateFormatToAll] = useState(false);

  // Per-column pattern-group ambiguity choices: { [columnName]: { [patternKey]: "day_first" | "month_first" } }
  const [confirmedAmbiguousDates, setConfirmedAmbiguousDates] = useState({});

  // Per-column grouped date overrides: { [columnName]: { [rawValue]: "__blank__" | "__keep__" | customDate } }
  const [dateValueOverrides, setDateValueOverrides] = useState({});

  // Per-column bulk resolve-remaining flag: { [columnName]: boolean }
  const [dateResolveRemainingBlank, setDateResolveRemainingBlank] = useState({});

  // Per-column manual value overrides: { [columnName]: { [rowIndexOrRaw]: newValue } }
  const [manualValueOverrides, setManualValueOverrides] = useState({});
  const [manualOverrideDrafts, setManualOverrideDrafts] = useState({});
  const [applyAllFlaggedColumns, setApplyAllFlaggedColumns] = useState({});
  const [previewSteps, setPreviewSteps] = useState([]);

  // Check for existing session on mount and listen for auth changes
  useEffect(() => {
    supabase.auth.getSession().then(({ data: { session: s } }) => {
      setSession(s);
      setAuthLoading(false);
    });
    const { data: { subscription } } = supabase.auth.onAuthStateChange((_event, s) => {
      setSession(s);
    });
    return () => subscription.unsubscribe();
  }, []);

  const handleLogout = async () => {
    await supabase.auth.signOut();
    setSession(null);
    resetAll();
    setPastDatasets([]);
  };

  const fetchPastDatasets = useCallback(async () => {
    setPastDatasetsLoading(true);
    try {
      const ds = await listDatasets();
      setPastDatasets(ds);
    } catch {
      // Silently ignore — not critical
    } finally {
      setPastDatasetsLoading(false);
    }
  }, []);

  // Fetch past datasets when session is established and no report is open
  useEffect(() => {
    if (session && !report) {
      fetchPastDatasets();
    }
  }, [session, report, fetchPastDatasets]);

  const handleOpenPastDataset = async (ds) => {
    if (loading) return;
    setLoading(true);
    setUploadMeta({
      rows: ds.row_count || 1000,
      cols: ds.column_count || 10,
      filename: ds.filename || "",
    });
    setError(null);
    try {
      // Fetch the profile from the backend to populate the report
      const headers = {};
      const { data: sessionData } = await supabase.auth.getSession();
      if (sessionData?.session?.access_token) {
        headers["Authorization"] = `Bearer ${sessionData.session.access_token}`;
      }
      const profileRes = await fetch(`http://localhost:8000/datasets/${ds.id}/profile`, { headers });
      if (!profileRes.ok) throw new Error("Failed to load dataset profile");
      const profile = await profileRes.json();
      setReport({ dataset_id: ds.id, filename: ds.filename, ...profile });
      fetchSuggestions(ds.id);
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  const handleFile = async (file) => {
    setLoading(true);
    setError(null);
    setCleaningResult(null);
    setCleaningError(null);
    setSuggestions([]);
    setColumnResults([]);
    setDatasetIssues([]);
    setManualMappings({});
    setManualValueOverrides({});
    setManualOverrideDrafts({});
    setApplyAllFlaggedColumns({});
    setPreviewSteps([]);
    setCasePreferences({});
    setDateFormatPreferences({});
    setApplyDateFormatToAll(false);
    setConfirmedAmbiguousDates({});
    setDateValueOverrides({});
    setDateResolveRemainingBlank({});
    setSelectedStructuralIds(new Set());

    try {
      const estShape = await estimateShapeFromFile(file);
      setUploadMeta({ ...estShape, filename: file.name || "" });
      const data = await uploadDataset(file);
      setReport(data);

      if (data.dataset_id) {
        fetchSuggestions(data.dataset_id);
      }
    } catch (err) {
      setError(err?.message || "Upload failed. Please check the file and try again.");
    } finally {
      setLoading(false);
      setUploadMeta(null);
    }
  };

  const fetchSuggestions = async (datasetId) => {
    setSuggestionsLoading(true);
    try {
      const resp = await getSuggestions(datasetId);
      const colResults = Array.isArray(resp) ? [] : (resp.column_results || []);
      const dsIssues = Array.isArray(resp) ? [] : (resp.dataset_issues || []);
      const flatList = Array.isArray(resp) ? resp : (resp.suggestions || []);

      setSuggestions(flatList);
      setColumnResults(colResults);
      setDatasetIssues(dsIssues);

      // Initialize manualMappings for categorical columns and date prefs
      const initMappings = {};
      const initDatePrefs = {};
      const structDefaults = new Set();

      colResults.forEach((col) => {
        if (col.categorical_analysis) {
          const ca = col.categorical_analysis;
          const dv = ca.distinct_values || {};
          const aiMapping = ca.mapping || {};
          const confidences = ca.variant_confidences || {};
          initMappings[col.name] = {};
          Object.keys(dv).forEach((val) => {
            if (confidences[val] === "high" && aiMapping[val]) {
              initMappings[col.name][val] = aiMapping[val];
            } else {
              initMappings[col.name][val] = val;
            }
          });
        }

        if (col.date_analysis) {
          initDatePrefs[col.name] = col.date_analysis.default_target_format || "YYYY-MM-DD";
        }

        (col.issues || []).forEach((issue) => {
          if (issue.action !== "standardize_category" && issue.action !== "standardize_date_format") {
            if (issue.severity === "high" || issue.severity === "medium") {
              structDefaults.add(issue.id);
            }
          }
        });
      });

      dsIssues.forEach((issue) => {
        if (issue.severity === "high" || issue.severity === "medium") {
          structDefaults.add(issue.id);
        }
      });

      // Fallback if colResults was empty (e.g. mock response)
      if (colResults.length === 0) {
        flatList.forEach((s) => {
          if (s.action === "standardize_category") {
            const col = s.params?.column;
            const dv = s.params?.distinct_values || {};
            const aiMapping = s.params?.mapping || {};
            const confidences = s.params?.variant_confidences || {};
            if (col) {
              initMappings[col] = {};
              Object.keys(dv).forEach((val) => {
                if (confidences[val] === "high" && aiMapping[val]) {
                  initMappings[col][val] = aiMapping[val];
                } else {
                  initMappings[col][val] = val;
                }
              });
            }
          } else if (s.action === "standardize_date_format") {
            const col = s.params?.column;
            if (col) {
              initDatePrefs[col] = s.params?.default_target_format || "YYYY-MM-DD";
            }
          } else if (s.severity === "high" || s.severity === "medium") {
            structDefaults.add(s.id);
          }
        });
      }

      setManualMappings(initMappings);
      setDateFormatPreferences(initDatePrefs);
      setApplyDateFormatToAll(false);
      setConfirmedAmbiguousDates({});
      setDateValueOverrides({});
      setDateResolveRemainingBlank({});
      setManualValueOverrides({});
      setManualOverrideDrafts({});
      setApplyAllFlaggedColumns({});
      setSelectedStructuralIds(structDefaults);
    } catch (err) {
      setCleaningError(`Could not load suggestions: ${err.message}`);
    } finally {
      setSuggestionsLoading(false);
    }
  };

  const handleMappingChange = (column, rawVal, targetVal) => {
    setManualMappings((prev) => ({
      ...prev,
      [column]: {
        ...(prev[column] || {}),
        [rawVal]: targetVal,
      },
    }));
  };

  /** When the user picks a case style for a column, update all mapping targets */
  const handleCaseChange = (column, caseKey) => {
    setCasePreferences((prev) => ({ ...prev, [column]: caseKey }));

    // If switching away from "keep", apply the case transform to all
    // non-identity mapping targets so the pipeline step uses cased targets
    if (caseKey !== "keep") {
      setManualMappings((prev) => {
        const colMap = { ...(prev[column] || {}) };
        const toCase = (s) => {
          if (!s) return s;
          switch (caseKey) {
            case "upper": return s.toUpperCase();
            case "lower": return s.toLowerCase();
            case "title": return s.replace(/\w\S*/g, (t) => t.charAt(0).toUpperCase() + t.slice(1).toLowerCase());
            default: return s;
          }
        };
        Object.keys(colMap).forEach((rawVal) => {
          const target = colMap[rawVal];
          // Only transform if the target isn't the raw value itself (i.e. it's a merge)
          if (target && target !== rawVal) {
            colMap[rawVal] = toCase(target);
          }
        });
        return { ...prev, [column]: colMap };
      });
    }
  };

  const handleDateFormatChange = (column, formatKey) => {
    if (applyDateFormatToAll) {
      setDateFormatPreferences((prev) => {
        const next = { ...prev, [column]: formatKey };
        columnResults.forEach((c) => {
          if (c.card_type === "date" || c.date_analysis) {
            next[c.name] = formatKey;
          }
        });
        return next;
      });
    } else {
      setDateFormatPreferences((prev) => ({ ...prev, [column]: formatKey }));
    }
  };

  const handleToggleApplyFormatToAll = (checked, sourceFormat) => {
    setApplyDateFormatToAll(checked);
    if (checked && sourceFormat) {
      setDateFormatPreferences((prev) => {
        const next = { ...prev };
        columnResults.forEach((c) => {
          if (c.card_type === "date" || c.date_analysis) {
            next[c.name] = sourceFormat;
          }
        });
        return next;
      });
    }
  };

  const handleResolveAmbiguityGroup = (column, patternKey, choice) => {
    setConfirmedAmbiguousDates((prev) => {
      const colMap = { ...(prev[column] || {}) };
      if (!choice) {
        delete colMap[patternKey];
      } else {
        colMap[patternKey] = choice;
      }
      return { ...prev, [column]: colMap };
    });
  };

  const handleSetDateOverride = (column, rawVal, actionOrDate) => {
    setDateValueOverrides((prev) => {
      const colMap = { ...(prev[column] || {}) };
      if (actionOrDate === null || actionOrDate === undefined || actionOrDate === "") {
        delete colMap[rawVal];
      } else {
        colMap[rawVal] = actionOrDate;
      }
      return { ...prev, [column]: colMap };
    });
  };

  const handleResolveAllRemainingBlank = (column, visibleRawValues = []) => {
    setDateResolveRemainingBlank((prev) => ({ ...prev, [column]: true }));
    if (Array.isArray(visibleRawValues) && visibleRawValues.length > 0) {
      setDateValueOverrides((prev) => {
        const colMap = { ...(prev[column] || {}) };
        visibleRawValues.forEach((rv) => {
          if (colMap[rv] === undefined) {
            colMap[rv] = "__blank__";
          }
        });
        return { ...prev, [column]: colMap };
      });
    }
  };

  const handleSaveOverride = (column, overridesForCol) => {
    setManualValueOverrides((prev) => ({
      ...prev,
      [column]: {
        ...(prev[column] || {}),
        ...overridesForCol,
      },
    }));
  };

  const handleDraftChange = (column, key, val) => {
    setManualOverrideDrafts((prev) => ({
      ...prev,
      [column]: {
        ...(prev[column] || {}),
        [key]: val,
      },
    }));
  };

  const handleApplyAllFlagged = (column, totalCount, draftsForCol = {}) => {
    const cleanDrafts = {};
    Object.entries(draftsForCol || {}).forEach(([k, v]) => {
      if (v !== undefined) cleanDrafts[k] = v;
    });
    if (Object.keys(cleanDrafts).length > 0) {
      setManualValueOverrides((prev) => ({
        ...prev,
        [column]: {
          ...(prev[column] || {}),
          ...cleanDrafts,
        },
      }));
    }
    setApplyAllFlaggedColumns((prev) => ({
      ...prev,
      [column]: totalCount || true,
    }));
  };

  const toggleStructuralSuggestion = (id) => {
    setSelectedStructuralIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });
  };

  const _buildApprovedSteps = () => {
    const steps = [];

    // 1a. Per-column normalize_case steps (must run BEFORE standardize_category)
    Object.entries(casePreferences).forEach(([col, casePref]) => {
      if (casePref && casePref !== "keep") {
        steps.push({
          action: "normalize_case",
          params: { column: col, case: casePref },
          description: `Normalize '${col}' to ${casePref === "upper" ? "UPPERCASE" : casePref === "title" ? "Title Case" : "lowercase"}`,
          severity: "low",
        });
      }
    });

    // 1b. Categorical standardize steps from user manual mappings
    Object.entries(manualMappings).forEach(([col, valMap]) => {
      const mapping = {};
      Object.entries(valMap).forEach(([rawVal, target]) => {
        if (target && target !== rawVal && target !== "(keep as-is)") {
          mapping[rawVal] = target;
        }
      });
      if (Object.keys(mapping).length > 0) {
        steps.push({
          action: "standardize_category",
          params: { column: col, mapping },
          description: `Standardize ${Object.keys(mapping).length} value(s) in '${col}'`,
          severity: "medium",
        });
      }
    });

    // 1c. Smart bulk date format standardization steps
    const dateHandledCols = new Set();
    if (columnResults.length > 0) {
      columnResults.forEach((col) => {
        if (col.date_analysis) {
          const colName = col.name;
          const targetFormat =
            dateFormatPreferences[colName] ||
            col.date_analysis.default_target_format ||
            col.date_analysis.default_style ||
            "YYYY-MM-DD";
          dateHandledCols.add(colName);
          steps.push({
            action: "standardize_date_format",
            params: {
              column: colName,
              output_format: targetFormat,
              target_format: targetFormat,
              ambiguity_choices: confirmedAmbiguousDates[colName] || {},
              overrides: dateValueOverrides[colName] || {},
              resolve_remaining_blank: Boolean(dateResolveRemainingBlank[colName]),
              apply_to_all_date_columns: Boolean(applyDateFormatToAll),
            },
            description: `Standardize date formats in '${colName}' to ${targetFormat}`,
            severity: "medium",
          });
        }
      });
    } else {
      suggestions
        .filter((s) => s.action === "standardize_date_format")
        .forEach((s) => {
          const col = s.params?.column;
          if (!col) return;
          const targetFormat =
            dateFormatPreferences[col] || s.params?.output_format || s.params?.default_target_format || "YYYY-MM-DD";
          dateHandledCols.add(col);
          steps.push({
            action: "standardize_date_format",
            params: {
              column: col,
              output_format: targetFormat,
              target_format: targetFormat,
              ambiguity_choices: confirmedAmbiguousDates[col] || {},
              overrides: dateValueOverrides[col] || {},
              resolve_remaining_blank: Boolean(dateResolveRemainingBlank[col]),
              apply_to_all_date_columns: Boolean(applyDateFormatToAll),
            },
            description: `Standardize date formats in '${col}' to ${targetFormat}`,
            severity: "medium",
          });
        });
    }

    // 2. Structural steps from column issues and dataset issues
    const allStructuralIssues = [
      ...datasetIssues,
      ...columnResults.flatMap((c) => c.issues || []),
    ];
    const sourceIssues = allStructuralIssues.length > 0
      ? allStructuralIssues
      : suggestions.filter((s) => s.action !== "standardize_category" && s.action !== "standardize_date_format");

    sourceIssues.forEach((s) => {
      const colParam = s.params?.column;
      if (
        dateHandledCols.has(colParam) &&
        (s.action === "flag_invalid_date" || s.action === "flag_invalid_dob")
      ) {
        return;
      }
      if (
        s.action !== "standardize_category" &&
        s.action !== "standardize_date_format" &&
        selectedStructuralIds.has(s.id)
      ) {
        if (!steps.some((existing) => existing.action === s.action && JSON.stringify(existing.params) === JSON.stringify(s.params))) {
          steps.push({
            action: s.action,
            params: s.params,
            description: s.description,
            severity: s.severity,
          });
        }
      }
    });

    // 3. Manual value overrides (Phase 6, including Apply All over unloaded rows)
    const manualCols = new Set([
      ...Object.keys(manualValueOverrides),
      ...Object.keys(applyAllFlaggedColumns).filter((c) => Boolean(applyAllFlaggedColumns[c])),
    ]);
    manualCols.forEach((col) => {
      const overrides = manualValueOverrides[col] || {};
      const applyAllCount = applyAllFlaggedColumns[col];
      const cleanOverrides = {};
      Object.entries(overrides).forEach(([k, v]) => {
        if (v !== undefined && v !== null && String(v).trim() !== "") {
          cleanOverrides[k] = v;
        }
      });
      if (Object.keys(cleanOverrides).length > 0 || applyAllCount) {
        const countLabel = applyAllCount
          ? `${applyAllCount} value(s)`
          : `${Object.keys(cleanOverrides).length} value(s)`;
        steps.push({
          action: "manual_value_override",
          params: {
            column: col,
            overrides: cleanOverrides,
            ...(applyAllCount ? { apply_all_suggested: true } : {}),
          },
          description: `Manual value override on '${col}' (${countLabel})`,
          severity: "medium",
        });
      }
    });

    return steps;
  };

  const handlePreview = async () => {
    if (!report?.dataset_id) return;
    setPreviewLoading(true);
    setCleaningError(null);
    setPreviewData(null);
    setChatPendingSteps(null);

    try {
      const steps = _buildApprovedSteps();
      if (steps.length === 0) {
        setCleaningError("No modifications or fixes are currently selected to preview.");
        return;
      }
      setPreviewSteps(steps);
      const preview = await previewPipeline(report.dataset_id, steps, { page: 1, pageSize: 50 });
      setPreviewData(preview);
    } catch (err) {
      const msg = err?.message || "Unexpected error";
      setCleaningError(msg.startsWith("Preview failed") ? msg : `Preview failed: ${msg}`);
    } finally {
      setPreviewLoading(false);
    }
  };

  const handlePageColumnDiff = async (column, nextPage) => {
    if (!report?.dataset_id || !previewSteps || previewSteps.length === 0) return;
    const paged = await previewPipeline(report.dataset_id, previewSteps, {
      page: nextPage,
      pageSize: 50,
      column,
    });
    const updatedDiff = (paged.column_diffs || []).find((d) => d.column === column);
    if (!updatedDiff) return;
    setPreviewData((prev) => {
      if (!prev) return prev;
      return {
        ...prev,
        column_diffs: (prev.column_diffs || []).map((d) =>
          d.column === column ? updatedDiff : d
        ),
      };
    });
  };

  const handleChatPreviewAction = (previewResult, steps) => {
    setChatPendingSteps(steps);
    setPreviewSteps(steps);
    setPreviewData(previewResult);
    setCleaningError(null);
  };

  const handleConfirmApply = async () => {
    if (!report?.dataset_id) return;
    setCleaningLoading(true);
    setCleaningError(null);

    const stepsToApply = chatPendingSteps !== null ? chatPendingSteps : _buildApprovedSteps();

    try {
      await savePipeline(report.dataset_id, stepsToApply);
      const res = await applyPipeline(report.dataset_id);
      setCleaningResult(res);
      setPreviewData(null);
      setChatPendingSteps(null);
      if (res.cleaned_profile) {
        setReport((prev) => ({
          ...prev,
          ...res.cleaned_profile,
        }));
      }
    } catch (err) {
      const msg = err?.message || "Unexpected error";
      setCleaningError(msg.startsWith("Apply failed") ? msg : `Apply failed: ${msg}`);
    } finally {
      setCleaningLoading(false);
    }
  };

  const handleDownload = async (format) => {
    if (!report?.dataset_id) return;
    setDownloadingFormat(format);
    try {
      const stem = report.filename ? report.filename.replace(/\.[^/.]+$/, "") : "dataset";
      await downloadCleanedFile(report.dataset_id, format, `${stem}_cleaned`);
    } catch (err) {
      setCleaningError(`Download failed: ${err.message}`);
    } finally {
      setDownloadingFormat(null);
    }
  };

  const resetAll = () => {
    setReport(null);
    setSuggestions([]);
    setColumnResults([]);
    setDatasetIssues([]);
    setManualMappings({});
    setManualValueOverrides({});
    setManualOverrideDrafts({});
    setApplyAllFlaggedColumns({});
    setPreviewSteps([]);
    setCasePreferences({});
    setDateFormatPreferences({});
    setApplyDateFormatToAll(false);
    setConfirmedAmbiguousDates({});
    setDateValueOverrides({});
    setDateResolveRemainingBlank({});
    setSelectedStructuralIds(new Set());
    setCleaningResult(null);
    setCleaningError(null);
    setPreviewData(null);
    setChatPendingSteps(null);
    setLastChartData(null);
    setError(null);
    setVizReportState(makeInitialReportState());
  };

  const displayReport = report;

  // Calculate count of remapped values
  const totalRemappedValues = Object.values(manualMappings).reduce((acc, valMap) => {
    return (
      acc +
      Object.entries(valMap).filter(([k, v]) => v && v !== k && v !== "(keep as-is)").length
    );
  }, 0);

  const totalManualOverrides = (() => {
    const cols = new Set([
      ...Object.keys(manualValueOverrides),
      ...Object.keys(applyAllFlaggedColumns).filter((c) => Boolean(applyAllFlaggedColumns[c])),
    ]);
    let sum = 0;
    cols.forEach((c) => {
      if (typeof applyAllFlaggedColumns[c] === "number") {
        sum += applyAllFlaggedColumns[c];
      } else {
        sum += Object.keys(manualValueOverrides[c] || {}).length;
      }
    });
    return sum;
  })();

  const totalCaseChanges = Object.values(casePreferences).filter((v) => v && v !== "keep").length;

  const totalDateTransforms = columnResults.reduce((acc, col) => {
    if (!col.date_analysis) return acc;
    const da = col.date_analysis;
    const colName = col.name;
    const pref = dateFormatPreferences[colName] || da.default_target_format || "YYYY-MM-DD";
    const def = da.default_target_format || "YYYY-MM-DD";
    const hasChoices = Object.keys(confirmedAmbiguousDates[colName] || {}).length > 0;
    const hasOvr = Object.keys(dateValueOverrides[colName] || {}).length > 0 || Boolean(dateResolveRemainingBlank[colName]);
    const bulkCount = (da.auto_fixable || 0) + (da.needs_attention_count || 0);
    if (pref !== def || hasChoices || hasOvr) {
      return acc + Math.max(1, bulkCount + (da.valid || 0));
    }
    return acc + bulkCount;
  }, 0);

  const cleanColumnCount = columnResults.filter((c) => c.status === "clean").length;
  const issueColumnCount = columnResults.filter((c) => c.status === "has_issues").length;

  // --- Auth gate ---
  if (authLoading) {
    return (
      <div style={{ minHeight: "100vh", display: "flex", alignItems: "center", justifyContent: "center", background: "var(--paper)" }}>
        <div style={{ color: "var(--ink-soft)", fontSize: 14 }}>Loading…</div>
      </div>
    );
  }

  if (!session) {
    return <AuthScreen onAuth={(s) => setSession(s)} />;
  }

  return (
    <div className={`page${activeTab === "visualize" ? " viz-active" : ""}${displayReport ? " has-report-bg" : ""}`}>
      {/* Subtle ambient background for the report page (scan lines + particles only) */}
      {displayReport && <DataStreamBackground variant="subtle" className="datastream-report" />}
      {/* --- Top Navbar --- */}
      <nav className="app-navbar">
        <div className="app-navbar-logo">
          <img src="/datalyst-icon.svg" alt="Datalyst" className="navbar-brand-icon" />
          <span className="navbar-brand-text">Datalyst</span>
        </div>
        {displayReport && (
          <span className="active-file-pill">{displayReport.filename}</span>
        )}
        <div className="navbar-spacer" />
        {/* Hamburger toggle — visible only on mobile via CSS */}
        <button
          className="navbar-hamburger"
          onClick={() => setMobileMenuOpen((v) => !v)}
          aria-label="Toggle menu"
        >
          {mobileMenuOpen ? (
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><line x1="18" y1="6" x2="6" y2="18" /><line x1="6" y1="6" x2="18" y2="18" /></svg>
          ) : (
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><line x1="3" y1="12" x2="21" y2="12" /><line x1="3" y1="6" x2="21" y2="6" /><line x1="3" y1="18" x2="21" y2="18" /></svg>
          )}
        </button>
        <div className={`navbar-collapsible${mobileMenuOpen ? " open" : ""}`}>
          <span className="navbar-user-email">{session?.user?.email}</span>
          {displayReport && (
            <>
              <button className="navbar-btn" onClick={() => { resetAll(); setMobileMenuOpen(false); }}>
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" /><polyline points="17 8 12 3 7 8" /><line x1="12" y1="3" x2="12" y2="15" /></svg>
                Upload New File
              </button>
            </>
          )}
          <button className="navbar-btn logout" onClick={() => { handleLogout(); setMobileMenuOpen(false); }}>
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" /><polyline points="16 17 21 12 16 7" /><line x1="21" y1="12" x2="9" y2="12" /></svg>
            Log out
          </button>
        </div>
      </nav>

      {!displayReport ? (
        <div className="landing-hero-container">
          <DataStreamBackground variant="full" className="datastream-landing" />
          <div className="landing-bg-glow-violet" />
          <div className="landing-bg-glow-emerald" />
          <div className="landing-bg-grid" />

          <div className="landing-hero-content">
            <div className="landing-hero-badge">
              <img src="/datalyst-icon.svg" alt="Datalyst" className="landing-hero-icon" />
              <span className="landing-hero-tag">DATA INTELLIGENCE PLATFORM</span>
            </div>

            <h1 className="landing-headline">
              Clean, analyze, and <span className="headline-gradient">understand your data</span>
            </h1>
            <p className="landing-lead">
              Upload raw datasets → detect anomalies & clean rules → visualize distributions → ask questions with AI.
            </p>

            <div className="landing-feature-strip">
              <div className="landing-feature-card">
                <div className="landing-feature-icon-wrap violet">
                  <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><circle cx="11" cy="11" r="8" /><line x1="21" y1="21" x2="16.65" y2="16.65" /><path d="m11 8 2 3-3 2" /></svg>
                </div>
                <div className="landing-feature-info">
                  <span className="landing-feature-title">Detect Issues</span>
                  <span className="landing-feature-desc">Types, missing & outliers</span>
                </div>
              </div>

              <div className="landing-feature-card">
                <div className="landing-feature-icon-wrap emerald">
                  <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="m12 3-1.9 5.8a2 2 0 0 1-1.3 1.3L3 12l5.8 1.9a2 2 0 0 1 1.3 1.3L12 21l1.9-5.8a2 2 0 0 1 1.3-1.3L21 12l-5.8-1.9a2 2 0 0 1-1.3-1.3Z" /></svg>
                </div>
                <div className="landing-feature-info">
                  <span className="landing-feature-title">AI Suggestions</span>
                  <span className="landing-feature-desc">1-click smart cleaning</span>
                </div>
              </div>

              <div className="landing-feature-card">
                <div className="landing-feature-icon-wrap cyan">
                  <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><line x1="18" y1="20" x2="18" y2="10" /><line x1="12" y1="20" x2="12" y2="4" /><line x1="6" y1="20" x2="6" y2="14" /></svg>
                </div>
                <div className="landing-feature-info">
                  <span className="landing-feature-title">Visualize Fast</span>
                  <span className="landing-feature-desc">Charts & distributions</span>
                </div>
              </div>

              <div className="landing-feature-card">
                <div className="landing-feature-icon-wrap amber">
                  <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" /><polyline points="7 10 12 15 17 10" /><line x1="12" y1="15" x2="12" y2="3" /></svg>
                </div>
                <div className="landing-feature-info">
                  <span className="landing-feature-title">Export Clean Data</span>
                  <span className="landing-feature-desc">CSV, Excel & rules</span>
                </div>
              </div>
            </div>
          </div>
        </div>
      ) : (
        <div className="masthead has-report">
          <p className="eyebrow">Datalyst · profile & clean</p>
          <h1>What's actually in your data</h1>
          <p>
            Upload a raw file to get an automatic audit: types, missing values,
            duplicates, and outliers, before review and rule-based cleaning.
          </p>
        </div>
      )}

      {!report && (
        <div className="landing-dropzone-container">
          <Dropzone onFile={handleFile} disabled={loading} uploadMeta={uploadMeta} />

          {/* --- Past Datasets --- */}
          {pastDatasets.length > 0 && (
            <div className="dataset-list-section">
              <div className="ledger-header">Your previous datasets</div>
              <div className="dataset-list">
                {pastDatasets.map((ds) => (
                  <div
                    key={ds.id}
                    className="dataset-list-item"
                    onClick={() => handleOpenPastDataset(ds)}
                  >
                    <div className="dataset-list-item-icon">📄</div>
                    <div className="dataset-list-item-info">
                      <div className="dataset-list-item-name">{ds.filename}</div>
                      <div className="dataset-list-item-meta">
                        {ds.row_count != null && <span>{ds.row_count.toLocaleString()} rows</span>}
                        {ds.column_count != null && <span>{ds.column_count} cols</span>}
                        {ds.created_at && (
                          <span>
                            {new Date(ds.created_at).toLocaleDateString(undefined, {
                              month: "short",
                              day: "numeric",
                              year: "numeric",
                            })}
                          </span>
                        )}
                        {ds.has_cleaned && <span className="cleaned-badge">✓ Cleaned</span>}
                      </div>
                    </div>
                    <span className="dataset-list-item-arrow">→</span>
                  </div>
                ))}
              </div>
            </div>
          )}
          {pastDatasetsLoading && (
            <div className="dataset-list-empty">Loading your datasets…</div>
          )}
        </div>
      )}
      {error && <div className="error-banner">{error}</div>}

      {displayReport && (
        <div className="report-wrapper fadeInUp">
          <div className="filename">{displayReport.filename}</div>
          <div className="stat-strip">
            <div className="stat">
              <span className="value">{displayReport.row_count?.toLocaleString()}</span>
              <span className="label">rows</span>
            </div>
            <div className="stat">
              <span className="value">{displayReport.column_count}</span>
              <span className="label">columns</span>
            </div>
            <div className={`stat${displayReport.duplicate_row_count > 0 ? " stat-duplicates" : ""}`}>
              <span className={`value${displayReport.duplicate_row_count > 0 ? " flagged" : ""}`}>
                {displayReport.duplicate_row_count?.toLocaleString()}
              </span>
              <span className="label">duplicate rows</span>
            </div>
          </div>

          {/* --- Tab Switcher --- */}
          <div className="tab-switcher">
            <button
              className={`tab-btn${activeTab === "clean" ? " active" : ""}`}
              onClick={() => setActiveTab("clean")}
            >
              <span className="tab-icon">🧹</span>Clean & Review
            </button>
            <button
              className={`tab-btn${activeTab === "visualize" ? " active" : ""}`}
              onClick={() => setActiveTab("visualize")}
            >
              <span className="tab-icon">📊</span>Visualize
            </button>
          </div>

          {/* ========== CLEAN TAB ========== */}
          <div style={{ display: activeTab === "clean" ? "block" : "none" }}>

            <div className="ledger-header">Columns</div>
            <div className="column-ledger-scroll">
              <div className="column-table-header">
                <span>Column Name</span>
                <span>Type</span>
                <span>Missing / Unique</span>
                <span>Sample Values</span>
              </div>
              {displayReport.columns?.map((col, idx) => (
                <ColumnRow column={col} index={idx} key={col.name} />
              ))}
            </div>

            {/* --- Cleaning suggestions / manual per-column review section --- */}
            <div className="cleaning-section">
              <div className="ledger-header">Review & Standardize Values</div>
              {suggestionsLoading ? (
                <LoadingIndicator
                  active={true}
                  operation="suggestions"
                  title="Analyzing cleaning rules & category groupings…"
                  hint="Scanning column semantics, date patterns & anomalies"
                  rows={displayReport?.row_count}
                  cols={displayReport?.column_count}
                  filename={displayReport?.filename || ""}
                  testId="suggestions-loading-indicator"
                />
              ) : columnResults.length === 0 && suggestions.length === 0 ? (
                <div className="clean-note">No automated cleaning issues detected. Your data looks good!</div>
              ) : (
                <div className="review-section-scroll">
                  {/* Dataset-level operations (e.g. drop duplicates) */}
                  {datasetIssues.length > 0 && (
                    <DatasetIssuesCard
                      issues={datasetIssues}
                      selectedIds={selectedStructuralIds}
                      onToggle={toggleStructuralSuggestion}
                    />
                  )}

                  {/* Exactly N column cards in original file order */}
                  {columnResults.map((col) => {
                    if (col.status === "clean" || col.card_type === "clean") {
                      return (
                        <CleanColumnCard
                          key={col.name}
                          column={col.name}
                          inferredType={col.inferred_type}
                        />
                      );
                    }

                  if (col.card_type === "date" && col.date_analysis) {
                    const extraIssues = (col.issues || []).filter(
                      (i) => i.action !== "standardize_date_format"
                    );
                    return (
                      <DateReviewCard
                        key={col.name}
                        datasetId={displayReport.dataset_id}
                        column={col.name}
                        dateAnalysis={col.date_analysis}
                        selectedStyle={
                          dateFormatPreferences[col.name] ||
                          col.date_analysis.default_target_format ||
                          "YYYY-MM-DD"
                        }
                        onStyleChange={handleDateFormatChange}
                        applyFormatToAll={applyDateFormatToAll}
                        onToggleApplyFormatToAll={handleToggleApplyFormatToAll}
                        ambiguityChoices={confirmedAmbiguousDates[col.name] || {}}
                        onResolveAmbiguityGroup={handleResolveAmbiguityGroup}
                        dateOverrides={dateValueOverrides[col.name] || {}}
                        resolveRemainingBlank={Boolean(dateResolveRemainingBlank[col.name])}
                        onSetDateOverride={handleSetDateOverride}
                        onResolveAllRemainingBlank={handleResolveAllRemainingBlank}
                        extraIssues={extraIssues}
                        selectedStructuralIds={selectedStructuralIds}
                        onToggleStructural={toggleStructuralSuggestion}
                      />
                    );
                  }

                    if (col.card_type === "categorical" && col.categorical_analysis) {
                      const extraIssues = (col.issues || []).filter(
                        (i) => i.action !== "standardize_category"
                      );
                      return (
                        <CategoricalReviewCard
                          key={col.name}
                          column={col.name}
                          distinctValues={col.categorical_analysis.distinct_values || {}}
                          variantConfidences={col.categorical_analysis.variant_confidences || {}}
                          groups={col.categorical_analysis.groups || []}
                          mapping={manualMappings[col.name] || {}}
                          totalRows={displayReport.row_count || 0}
                          onValueChange={handleMappingChange}
                          casePreference={casePreferences[col.name] || "keep"}
                          onCaseChange={handleCaseChange}
                          extraIssues={extraIssues}
                          selectedStructuralIds={selectedStructuralIds}
                          onToggleStructural={toggleStructuralSuggestion}
                          manualOverrides={manualValueOverrides[col.name] || {}}
                          onSaveOverride={handleSaveOverride}
                          manualDrafts={manualOverrideDrafts[col.name] || {}}
                          onDraftChange={handleDraftChange}
                          applyAllActive={Boolean(applyAllFlaggedColumns[col.name])}
                          onApplyAllFlagged={handleApplyAllFlagged}
                          datasetId={displayReport.dataset_id}
                        />
                      );
                    }

                    // Structural / Numeric column issues
                    return (
                      <ColumnStructuralCard
                        key={col.name}
                        column={col.name}
                        inferredType={col.inferred_type}
                        issues={col.issues || []}
                        selectedIds={selectedStructuralIds}
                        onToggle={toggleStructuralSuggestion}
                        manualOverrides={manualValueOverrides[col.name] || {}}
                        onSaveOverride={handleSaveOverride}
                        manualDrafts={manualOverrideDrafts[col.name] || {}}
                        onDraftChange={handleDraftChange}
                        applyAllActive={Boolean(applyAllFlaggedColumns[col.name])}
                        onApplyAllFlagged={handleApplyAllFlagged}
                        datasetId={displayReport.dataset_id}
                      />
                    );
                  })}

                  {/* Footer — normal document flow */}
                  <div className="review-footer">
                    <div className="review-footer-summary">
                      <span>
                        {columnResults.length} columns scanned
                        {issueColumnCount > 0 ? ` · ${issueColumnCount} with issues` : ""}
                        {cleanColumnCount > 0 ? ` · ${cleanColumnCount} verified clean` : ""}
                      </span>
                      {totalDateTransforms > 0 && (
                        <span> · {totalDateTransforms} date{totalDateTransforms !== 1 ? "s" : ""} standardized</span>
                      )}
                      {totalRemappedValues > 0 && (
                        <span> · {totalRemappedValues} value{totalRemappedValues !== 1 ? "s" : ""} remapped</span>
                      )}
                      {totalCaseChanges > 0 && (
                        <span> · {totalCaseChanges} case styled</span>
                      )}
                      {selectedStructuralIds.size > 0 && (
                        <span> · {selectedStructuralIds.size} structural fix{selectedStructuralIds.size !== 1 ? "es" : ""} selected</span>
                      )}
                      {totalManualOverrides > 0 && (
                        <span> · {totalManualOverrides} manual override{totalManualOverrides !== 1 ? "s" : ""} staged</span>
                      )}
                    </div>

                    <button
                      id="apply-all-changes-btn"
                      className="apply-button"
                      onClick={handlePreview}
                      disabled={
                        previewLoading ||
                        cleaningLoading ||
                        (totalRemappedValues === 0 &&
                          selectedStructuralIds.size === 0 &&
                          totalCaseChanges === 0 &&
                          totalDateTransforms === 0 &&
                          totalManualOverrides === 0)
                      }
                    >
                      {previewLoading ? "Generating preview…" : "Apply all changes"}
                    </button>
                  </div>
                </div>
              )}

              <LoadingIndicator
                active={previewLoading}
                operation="preview"
                title="Generating cleaning preview…"
                hint="Simulating selected rules in memory without modifying saved data"
                rows={displayReport?.row_count}
                cols={displayReport?.column_count}
                filename={displayReport?.filename || ""}
                testId="preview-loading-indicator"
              />

              {cleaningError && <div className="error-banner">{cleaningError}</div>}

              {previewData && !cleaningResult && (
                <PreviewPanel
                  previewData={previewData}
                  onConfirm={handleConfirmApply}
                  onCancel={() => { setPreviewData(null); setChatPendingSteps(null); }}
                  loading={cleaningLoading}
                  onPageColumnDiff={handlePageColumnDiff}
                  reportMeta={{
                    rows: displayReport?.row_count,
                    cols: displayReport?.column_count,
                    filename: displayReport?.filename || "",
                  }}
                />
              )}

              <LoadingIndicator
                active={cleaningLoading && !previewData}
                operation="apply"
                title="Applying cleaning pipeline…"
                hint="Cleaning cells, profiling result & writing outputs"
                rows={displayReport?.row_count}
                cols={displayReport?.column_count}
                filename={displayReport?.filename || ""}
                testId="apply-loading-indicator"
              />
            </div>

            {/* --- Cleaning results & Download section --- */}
            {cleaningResult && (
              <div className="result-section smooth-expand">
                <div className="ledger-header">Cleaning execution summary</div>
                <div className="row-change-banner">
                  <div className="row-change-stat">
                    <span className="label">Original rows</span>
                    <span className="mono-val">{cleaningResult.original_row_count}</span>
                  </div>
                  <div className="row-change-arrow">→</div>
                  <div className="row-change-stat">
                    <span className="label">Cleaned rows</span>
                    <span className="mono-val good">{cleaningResult.cleaned_row_count}</span>
                  </div>
                </div>

                <div className="ledger-header">Transformation Log</div>
                <div className="log-list">
                  {cleaningResult.log.map((item, idx) => (
                    <div className="log-row" key={idx}>
                      <span className="log-action">{item.action}</span>
                      <span className="log-desc">{item.description}</span>
                      <span className="log-count">
                        {item.rows_affected > 0 ? `-${item.rows_affected} rows` : "0 affected"}
                      </span>
                    </div>
                  ))}
                </div>

                <div className="download-strip">
                  <button
                    className="download-button"
                    onClick={() => handleDownload("csv")}
                    disabled={downloadingFormat !== null}
                  >
                    {downloadingFormat === "csv" ? "Downloading…" : "Download cleaned CSV"}
                  </button>
                  <button
                    className="download-button secondary"
                    onClick={() => handleDownload("xlsx")}
                    disabled={downloadingFormat !== null}
                    style={{ marginLeft: "12px" }}
                  >
                    {downloadingFormat === "xlsx" ? "Downloading…" : "Download Excel (.xlsx)"}
                  </button>
                </div>
              </div>
            )}

            {/* --- Chart Builder section --- */}
            <ChartBuilder
              datasetId={displayReport.dataset_id}
              columns={displayReport.columns || []}
              onChartDataFetched={setLastChartData}
            />

            <button className="reset-link" onClick={resetAll}>
              ← Profile another file
            </button>

          </div>

          {/* ========== VISUALIZE TAB ========== */}
          {activeTab === "visualize" && (
            <div className="viz-tab-container" style={{ display: "flex", flex: "1 1 0%", minHeight: 0, flexDirection: "column" }}>
              <VisualizeTab
                reportState={vizReportState}
                setReportState={setVizReportState}
                datasetId={displayReport.dataset_id}
                columns={displayReport.columns || []}
                datasetFilename={displayReport.filename}
                userId={session?.user?.id || "default"}
              />
            </div>
          )}
        </div>
      )}

      <ChatBot
        datasetId={displayReport?.dataset_id}
        onPreviewChatAction={handleChatPreviewAction}
        chartContext={lastChartData}
      />
    </div>
  );
}

