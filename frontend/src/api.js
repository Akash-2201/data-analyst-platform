import { supabase } from "./supabaseClient";

const API_BASE =
  typeof window !== "undefined" && window.location.hostname === "127.0.0.1"
    ? "http://127.0.0.1:8000"
    : "http://localhost:8000";

/**
 * Get the current session's access token for Authorization headers.
 * Returns null if not authenticated.
 */
async function getAuthToken() {
  const { data } = await supabase.auth.getSession();
  return data?.session?.access_token || null;
}

/**
 * Build headers object with Authorization bearer token (if available)
 * merged with any extra headers.
 */
async function authHeaders(extra = {}) {
  const token = await getAuthToken();
  const headers = { ...extra };
  if (token) {
    headers["Authorization"] = `Bearer ${token}`;
  }
  return headers;
}

export async function uploadDataset(file) {
  const formData = new FormData();
  formData.append("file", file);

  const headers = await authHeaders();

  let res;
  try {
    res = await fetch(`${API_BASE}/upload`, {
      method: "POST",
      headers,
      body: formData,
    });
  } catch {
    throw new Error("Could not reach the server during upload. Please check your connection and try again.");
  }

  if (!res.ok) {
    throw new Error(await _extractErrorMessage(res, `Upload failed (${res.status})`));
  }

  return res.json();
}

export async function listDatasets() {
  const headers = await authHeaders();
  const res = await fetch(`${API_BASE}/datasets`, { headers });

  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || `Failed to list datasets (${res.status})`);
  }

  return res.json();
}

export async function getSuggestions(datasetId, page = 1, pageSize = 50) {
  const headers = await authHeaders();
  const params = new URLSearchParams({
    page: String(page),
    page_size: String(pageSize),
  });
  let res;
  try {
    res = await fetch(`${API_BASE}/datasets/${datasetId}/suggestions?${params}`, { headers });
  } catch {
    throw new Error("Could not reach the server while analyzing suggestions. Please try again.");
  }

  if (!res.ok) {
    throw new Error(await _extractErrorMessage(res, `Failed to fetch suggestions (${res.status})`));
  }

  return res.json();
}

export async function getFlaggedValuesPage(datasetId, column, page = 1, pageSize = 50) {
  const headers = await authHeaders();
  const params = new URLSearchParams({
    page: String(page),
    page_size: String(pageSize),
  });
  if (column !== undefined && column !== null) {
    params.set("column", String(column));
  }
  const res = await fetch(`${API_BASE}/datasets/${datasetId}/flagged-values?${params}`, { headers });

  if (!res.ok) {
    throw new Error(await _extractErrorMessage(res, `Failed to load flagged values (${res.status})`));
  }

  return res.json();
}

export async function savePipeline(datasetId, steps) {
  const headers = await authHeaders({ "Content-Type": "application/json" });
  const res = await fetch(`${API_BASE}/datasets/${datasetId}/pipeline`, {
    method: "POST",
    headers,
    body: JSON.stringify(steps),
  });

  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || `Failed to save pipeline (${res.status})`);
  }

  return res.json();
}

async function _extractErrorMessage(res, fallback) {
  const rawText = await res.text().catch(() => "");
  if (rawText) {
    try {
      const body = JSON.parse(rawText);
      if (typeof body?.detail === "string" && body.detail.trim()) {
        return body.detail;
      }
      if (body?.detail !== undefined && body.detail !== null) {
        return typeof body.detail === "object"
          ? JSON.stringify(body.detail)
          : String(body.detail);
      }
    } catch {
      const trimmed = rawText.trim();
      if (trimmed && !trimmed.startsWith("<")) {
        return trimmed;
      }
    }
  }
  return fallback;
}

export async function applyPipeline(datasetId) {
  const headers = await authHeaders();
  let res;
  try {
    res = await fetch(`${API_BASE}/datasets/${datasetId}/apply`, {
      method: "POST",
      headers,
    });
  } catch {
    throw new Error("Could not reach the server while applying cleaning steps. Please try again.");
  }

  if (!res.ok) {
    throw new Error(await _extractErrorMessage(res, `Failed to apply pipeline (${res.status})`));
  }

  return res.json();
}

export async function previewPipeline(datasetId, steps, options = {}) {
  const headers = await authHeaders({ "Content-Type": "application/json" });
  const params = new URLSearchParams();
  if (options.page !== undefined) params.set("page", String(options.page));
  if (options.pageSize !== undefined) params.set("page_size", String(options.pageSize));
  if (options.column !== undefined && options.column !== null) params.set("column", String(options.column));
  const qs = params.toString();
  const url = `${API_BASE}/datasets/${datasetId}/preview${qs ? `?${qs}` : ""}`;
  let res;
  try {
    res = await fetch(url, {
      method: "POST",
      headers,
      body: JSON.stringify(steps),
    });
  } catch {
    throw new Error("Could not reach the server while generating preview. Please try again.");
  }

  if (!res.ok) {
    throw new Error(await _extractErrorMessage(res, `Failed to preview pipeline (${res.status})`));
  }

  return res.json();
}

export async function getPipeline(datasetId) {
  const headers = await authHeaders();
  const res = await fetch(`${API_BASE}/datasets/${datasetId}/pipeline`, { headers });

  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || `Failed to fetch pipeline (${res.status})`);
  }

  return res.json();
}

export function getDownloadUrl(datasetId, format = "csv") {
  return `${API_BASE}/datasets/${datasetId}/download-cleaned?format=${format}`;
}

export async function downloadCleanedFile(datasetId, format = "csv", fallbackFilename = "cleaned_dataset") {
  const headers = await authHeaders();
  const url = getDownloadUrl(datasetId, format);
  const res = await fetch(url, { headers });

  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || `Download failed (${res.status})`);
  }

  // Extract filename from Content-Disposition header if present
  let filename = `${fallbackFilename}.${format}`;
  const disposition = res.headers.get("Content-Disposition");
  if (disposition && disposition.includes("filename=")) {
    const matches = /filename[^;=\n]*=((['"]).*?\2|[^;\n]*)/.exec(disposition);
    if (matches && matches[1]) {
      filename = matches[1].replace(/['"]/g, "");
    }
  }

  const blob = await res.blob();
  const blobUrl = window.URL.createObjectURL(blob);

  const a = document.createElement("a");
  a.style.display = "none";
  a.href = blobUrl;
  a.download = filename;
  document.body.appendChild(a);
  a.click();

  setTimeout(() => {
    document.body.removeChild(a);
    window.URL.revokeObjectURL(blobUrl);
  }, 200);
}

export async function sendChatMessage(message, datasetId = null, chartContext = null) {
  const body = { message, dataset_id: datasetId };
  if (chartContext) body.chart_context = chartContext;

  const headers = await authHeaders({ "Content-Type": "application/json" });
  const res = await fetch(`${API_BASE}/chat`, {
    method: "POST",
    headers,
    body: JSON.stringify(body),
  });

  if (!res.ok) {
    const body2 = await res.json().catch(() => ({}));
    throw new Error(body2.detail || `Failed to send chat message (${res.status})`);
  }

  return res.json();
}

export async function getChartData(datasetId, { chartType, x, y, agg, useCleaned }) {
  const params = new URLSearchParams({ chart_type: chartType });
  if (x) params.append("x", x);
  if (agg) params.append("agg", agg);
  if (y) params.append("y", y);
  if (useCleaned !== undefined) params.append("use_cleaned", String(useCleaned));

  const headers = await authHeaders();
  const res = await fetch(`${API_BASE}/datasets/${datasetId}/chart-data?${params}`, { headers });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || `Chart data failed (${res.status})`);
  }
  return res.json();
}

export async function getDateColumnAnalysis(
  datasetId,
  column,
  { page = 1, pageSize = 20, q = "", reason = "", outputFormat = "YYYY-MM-DD", ambiguityChoices = null } = {}
) {
  const params = new URLSearchParams({
    page: String(page),
    page_size: String(pageSize),
    q: q || "",
    reason: reason || "",
    output_format: outputFormat || "YYYY-MM-DD",
  });
  if (ambiguityChoices && Object.keys(ambiguityChoices).length > 0) {
    params.append("ambiguity_choices", JSON.stringify(ambiguityChoices));
  }

  const headers = await authHeaders();
  const res = await fetch(
    `${API_BASE}/datasets/${datasetId}/columns/${encodeURIComponent(column)}/date-analysis?${params}`,
    { headers }
  );
  if (!res.ok) {
    throw new Error(await _extractErrorMessage(res, `Failed to load date analysis (${res.status})`));
  }
  return res.json();
}
