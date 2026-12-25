import { useEffect, useState } from "react";
import "./LoadingIndicator.css";

/**
 * Calibrated from measured 10k (230k cells) & 50k (1.15M cells) timings:
 *   CSV:  upload ~2.5s/1M cells, suggestions ~4.0s/1M cells, preview ~3.7s/1M cells, apply ~5.6s/1M cells
 *   XLSX: upload ~14.0s/1M cells, apply ~16.5s/1M cells
 */
export function estimateOperationSeconds(operation, rows, cols, filename = "") {
  const safeRows = Math.max(1, Number(rows) || 1);
  const safeCols = Math.max(1, Number(cols) || 1);
  const millions = (safeRows * safeCols) / 1_000_000;
  const isExcel = /\.(xlsx|xls)$/i.test(filename || "");

  switch (operation) {
    case "upload":
      return Math.max(1, Math.round(isExcel ? 0.5 + 14.0 * millions : 0.3 + 2.5 * millions));
    case "suggestions":
      return Math.max(1, Math.round(0.5 + 4.0 * millions));
    case "preview":
      return Math.max(1, Math.round(0.3 + 3.7 * millions));
    case "apply":
      return Math.max(1, Math.round(isExcel ? 0.5 + 16.5 * millions : 0.4 + 5.6 * millions));
    default:
      return Math.max(1, Math.round(0.5 + 4.0 * millions));
  }
}

/**
 * Estimate rows x cols from a File before upload using a fast 64 KB header/row sample for CSV,
 * or compressed byte ratio for XLSX.
 */
export async function estimateShapeFromFile(file) {
  if (!file) return { rows: 1000, cols: 10 };
  const isExcel = /\.(xlsx|xls)$/i.test(file.name || "");
  if (isExcel) {
    // Measured: 10k x 23 XLSX = 1.09 MB (~4.7 bytes/cell)
    const estCells = Math.max(100, Math.round(file.size / 5));
    const estCols = 23;
    return { rows: Math.max(1, Math.round(estCells / estCols)), cols: estCols };
  }

  try {
    const sampleText = await file.slice(0, 65536).text();
    const lines = sampleText.split(/\r?\n/).filter((l) => l.length > 0);
    if (lines.length === 0) return { rows: 100, cols: 10 };
    const headerCols = Math.max(1, lines[0].split(",").length);
    const dataLines = lines.slice(1);
    const avgBytesPerRow =
      dataLines.length > 0
        ? Math.max(4, dataLines.reduce((acc, l) => acc + l.length + 1, 0) / dataLines.length)
        : Math.max(4, lines[0].length + 1);
    const estRows = Math.max(1, Math.round(file.size / avgBytesPerRow));
    return { rows: estRows, cols: headerCols };
  } catch {
    return { rows: Math.max(1, Math.round(file.size / 180)), cols: 23 };
  }
}

export function formatWaitSeconds(sec) {
  const s = Math.max(0, Math.round(sec));
  if (s < 60) return `${s} s`;
  const mins = Math.floor(s / 60);
  const rem = s % 60;
  return rem > 0 ? `${mins} min ${rem} s` : `${mins} min`;
}

export default function LoadingIndicator({
  active,
  operation,
  title,
  hint = "",
  rows = null,
  cols = null,
  estimatedSeconds = null,
  filename = "",
  testId = "loading-indicator",
}) {
  const [elapsedSec, setElapsedSec] = useState(0);

  useEffect(() => {
    if (!active) {
      setElapsedSec(0);
      return;
    }
    const startedAt = Date.now();
    setElapsedSec(0);
    const timer = setInterval(() => {
      setElapsedSec((Date.now() - startedAt) / 1000);
    }, 250);
    return () => clearInterval(timer);
  }, [active, operation, title]);

  if (!active) return null;

  const totalEst =
    estimatedSeconds != null && estimatedSeconds > 0
      ? estimatedSeconds
      : estimateOperationSeconds(operation, rows, cols, filename);

  const isOverEstimate = elapsedSec > totalEst;
  const remainingSec = Math.max(1, Math.ceil(totalEst - elapsedSec));

  return (
    <div className="datalyst-loading-card" role="status" aria-live="polite" data-testid={testId}>
      <div className="datalyst-spinner" aria-hidden="true" />
      <div className="datalyst-loading-content">
        <div className="datalyst-loading-title">{title}</div>
        <div className="datalyst-loading-metrics">
          <span className="datalyst-elapsed">
            Elapsed: {formatWaitSeconds(Math.floor(elapsedSec))}
          </span>
          <span className="datalyst-sep">·</span>
          {isOverEstimate ? (
            <span className="datalyst-estimate over">
              Taking longer than expected (approximate estimate exceeded)
            </span>
          ) : (
            <span className="datalyst-estimate">
              About {formatWaitSeconds(remainingSec)} left (approximate)
            </span>
          )}
        </div>
        {(hint || (rows && cols)) && (
          <div className="datalyst-loading-hint">
            {hint}
            {hint && rows && cols ? " · " : ""}
            {rows && cols ? `Based on ~${Number(rows).toLocaleString()} × ${cols} cells` : ""}
          </div>
        )}
      </div>
    </div>
  );
}
