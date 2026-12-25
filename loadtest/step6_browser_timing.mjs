/**
 * Step 6: Browser load timings for Review and Visualize tabs at 10k and 100k rows.
 *
 * Uses frontend/node_modules/puppeteer + system Chrome against local Vite preview (:5173)
 * and isolated backend server_harness (:8000).
 */

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(import.meta.url);
const puppeteer = require(path.join(__dirname, "..", "frontend", "node_modules", "puppeteer", "lib", "puppeteer", "puppeteer.js"));

const CHROME_PATH = "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
const FRONTEND_URL = process.env.LOADTEST_FRONTEND_URL || "http://127.0.0.1:5173";
const TOKENS_FILE = path.join(__dirname, "runtime", "tokens.json");
const OUT_FILE = path.join(__dirname, "step6_results.json");

const FILES_TO_TEST = [
  { label: "10k", rows: 10000, filePath: path.join(__dirname, "data", "messy_10k.csv") },
  { label: "80k", rows: 80000, filePath: path.join(__dirname, "data", "messy_80k.csv") },
  { label: "90k", rows: 90000, filePath: path.join(__dirname, "data", "messy_90k.csv") },
  { label: "100k", rows: 100000, filePath: path.join(__dirname, "data", "messy_100k.csv") },
];

async function runOneSize(browser, creds, item) {
  const context = await browser.createBrowserContext();
  const page = await context.newPage();
  await page.setViewport({ width: 1440, height: 900 });

  const consoleErrors = [];
  const pageErrors = [];
  const apiTimings = [];
  const reqStarts = new Map();
  let inFlightBackend = 0;

  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });
  page.on("pageerror", (err) => {
    pageErrors.push(err.message || String(err));
  });
  page.on("request", (req) => {
    const u = req.url();
    if (u.includes(":8000")) {
      inFlightBackend++;
      reqStarts.set(req, { url: u.replace("http://127.0.0.1:8000", "").replace("http://localhost:8000", ""), method: req.method(), t0: performance.now() });
    }
  });
  page.on("requestfailed", (req) => {
    if (reqStarts.has(req)) {
      inFlightBackend = Math.max(0, inFlightBackend - 1);
      const meta = reqStarts.get(req);
      apiTimings.push({ method: meta.method, path: meta.url.split("?")[0], status: 0, ms: Math.round((performance.now() - meta.t0) * 100) / 100, bytes: 0, error: req.failure()?.errorText || "failed" });
    }
  });
  page.on("response", async (res) => {
    const meta = reqStarts.get(res.request());
    if (meta) {
      inFlightBackend = Math.max(0, inFlightBackend - 1);
      const dt = Math.round((performance.now() - meta.t0) * 100) / 100;
      let bytes = 0;
      try {
        const hdrLen = res.headers()["content-length"];
        bytes = hdrLen ? Number(hdrLen) : 0;
      } catch {}
      apiTimings.push({ method: meta.method, path: meta.url.split("?")[0], status: res.status(), ms: dt, bytes });
    }
  });

  const result = {
    label: item.label,
    rows: item.rows,
    file: path.basename(item.filePath),
    review: {},
    visualize: {},
    console_errors: consoleErrors,
    page_errors: pageErrors,
    api_timings: apiTimings,
  };

  try {
    await page.goto(FRONTEND_URL, { waitUntil: "networkidle2", timeout: 60000 });

    // Sign in via AuthScreen
    await page.waitForSelector("#auth-email", { timeout: 20000 });
    await page.type("#auth-email", creds.email, { delay: 5 });
    await page.type("#auth-password", creds.password, { delay: 5 });
    await Promise.all([
      page.waitForSelector(".dropzone input[type='file']", { timeout: 30000 }),
      page.click("button.auth-submit"),
    ]);

    // Upload CSV and time Review tab
    const fileInput = await page.$(".dropzone input[type='file']");
    const tUploadStart = performance.now();
    await fileInput.uploadFile(item.filePath);

    await page.waitForSelector(".stat-strip .stat", { timeout: 120000 });
    const uploadLedgerMs = Math.round((performance.now() - tUploadStart) * 100) / 100;

    // Wait for Review tab suggestions + date-analysis cards to finish loading
    await page.waitForFunction(
      () => {
        const footer = document.querySelector(".review-footer");
        const loadingNote = document.querySelector(".loading-note");
        const loadingCard = document.querySelector("[data-testid='suggestions-loading-indicator']");
        const bodyTxt = document.body.innerText || "";
        const loadingGroups = bodyTxt.includes("Loading attention groups");
        return Boolean(footer) && !loadingNote && !loadingCard && !loadingGroups;
      },
      { timeout: 180000 }
    );
    // Also wait briefly if date-analysis requests are finishing
    const waitIdle = async (timeoutMs = 15000) => {
      const end = Date.now() + timeoutMs;
      while (inFlightBackend > 0 && Date.now() < end) {
        await new Promise((r) => setTimeout(r, 50));
      }
    };
    await waitIdle(30000);
    const totalReviewMs = Math.round((performance.now() - tUploadStart) * 100) / 100;
    const reviewAfterUploadMs = Math.round((totalReviewMs - uploadLedgerMs) * 100) / 100;

    const reviewMetrics = await page.evaluate(() => {
      const domNodes = document.querySelectorAll("*").length;
      const cards = document.querySelectorAll(".review-accordion").length;
      const fixBtns = Array.from(document.querySelectorAll(".fix-individual-toggle-btn")).map((b) => b.textContent?.trim() || "");
      const heapMb = performance.memory ? Math.round((performance.memory.usedJSHeapSize / (1024 * 1024)) * 100) / 100 : null;
      return { domNodes, cards, fixBtns, heapMb };
    });

    // Measure expanding the first "Fix individual values" unpaginated table (if present)
    let fixExpandMs = null;
    let fixRowsRendered = 0;
    let fixExpandError = null;
    const hasFixBtn = await page.$(".fix-individual-toggle-btn");
    if (hasFixBtn) {
      try {
        const tFix0 = performance.now();
        await page.click(".fix-individual-toggle-btn");
        await page.waitForSelector(".fix-individual-body", { timeout: 45000 });
        fixExpandMs = Math.round((performance.now() - tFix0) * 100) / 100;
        fixRowsRendered = await page.evaluate(() => document.querySelectorAll(".fix-table-row").length);
        // Collapse back so DOM stays light before Visualize
        await page.click(".fix-individual-toggle-btn");
      } catch (e) {
        fixExpandError = e?.message || String(e);
      }
    }

    result.review = {
      upload_plus_ledger_ms: uploadLedgerMs,
      suggestions_plus_review_render_ms: reviewAfterUploadMs,
      total_review_load_ms: totalReviewMs,
      dom_nodes: reviewMetrics.domNodes,
      review_cards: reviewMetrics.cards,
      fix_individual_buttons: reviewMetrics.fixBtns,
      fix_individual_expand_ms: fixExpandMs,
      fix_individual_rows_rendered: fixRowsRendered,
      fix_individual_expand_error: fixExpandError,
      js_heap_mb: reviewMetrics.heapMb,
    };

    // Switch to Visualize tab
    const tVizSwitch = performance.now();
    await page.evaluate(() => {
      const btns = Array.from(document.querySelectorAll(".tab-switcher .tab-btn"));
      const vizBtn = btns.find((b) => (b.textContent || "").includes("Visualize"));
      if (!vizBtn) throw new Error("Visualize tab button not found");
      vizBtn.click();
    });

    await page.waitForSelector(".rpt-dashboard-root .rpt-canvas-wrapper", { timeout: 60000 });
    const vizShellMs = Math.round((performance.now() - tVizSwitch) * 100) / 100;

    // Click Generate Dashboard and time full chart loading + rendering
    const tGenStart = performance.now();
    await page.waitForSelector('button[title="Generate Dashboard"]', { timeout: 15000 });
    await page.click('button[title="Generate Dashboard"]');

    await page.waitForSelector(".rpt-tile", { timeout: 30000 });
    // Let React mount effects and start chart-data fetches
    await new Promise((r) => setTimeout(r, 150));
    await page.waitForFunction(
      () => {
        const tiles = document.querySelectorAll(".rpt-tile");
        if (tiles.length === 0) return false;
        const bodyTxt = document.body.innerText || "";
        if (bodyTxt.includes("Loading visual...")) return false;
        if (bodyTxt.includes("Configure visual in DATA panel")) return false;
        return true;
      },
      { timeout: 180000 }
    );
    await waitIdle(30000);
    const vizGenerateMs = Math.round((performance.now() - tGenStart) * 100) / 100;

    const vizMetrics = await page.evaluate(() => {
      const domNodes = document.querySelectorAll("*").length;
      const tiles = document.querySelectorAll(".rpt-tile").length;
      const svgs = document.querySelectorAll(".rpt-tile svg.recharts-surface").length;
      const tileDetails = Array.from(document.querySelectorAll(".rpt-tile")).map((el) => ({
        title: el.querySelector(".rpt-tile-title")?.textContent?.trim() || "",
        hasSvg: Boolean(el.querySelector("svg.recharts-surface")),
        textPreview: (el.innerText || "").replace(/\s+/g, " ").trim().slice(0, 100),
      }));
      const heapMb = performance.memory ? Math.round((performance.memory.usedJSHeapSize / (1024 * 1024)) * 100) / 100 : null;
      return { domNodes, tiles, svgs, tileDetails, heapMb };
    });

    result.visualize = {
      tab_mount_ms: vizShellMs,
      generate_dashboard_ms: vizGenerateMs,
      total_visualize_load_ms: Math.round((vizShellMs + vizGenerateMs) * 100) / 100,
      tile_count: vizMetrics.tiles,
      recharts_svg_count: vizMetrics.svgs,
      tile_details: vizMetrics.tileDetails,
      dom_nodes: vizMetrics.domNodes,
      js_heap_mb: vizMetrics.heapMb,
    };
  } catch (err) {
    result.error = err?.stack || err?.message || String(err);
  } finally {
    await page.close();
    await context.close();
  }

  return result;
}

async function main() {
  const tokens = JSON.parse(fs.readFileSync(TOKENS_FILE, "utf-8"));
  const creds = {
    email: tokens.account_a.email,
    password: tokens.account_a.password,
  };

  const browser = await puppeteer.launch({
    executablePath: CHROME_PATH,
    headless: true,
    args: ["--no-sandbox", "--disable-dev-shm-usage", "--window-size=1440,900"],
  });

  const results = [];
  try {
    for (const item of FILES_TO_TEST) {
      console.log(`[step6] Timing browser Review + Visualize for ${item.label} (${item.rows} rows)...`);
      const res = await runOneSize(browser, creds, item);
      results.push(res);
      console.log(JSON.stringify({
        label: res.label,
        review: res.review,
        visualize: res.visualize,
        error: res.error || null,
        console_errors_count: res.console_errors.length,
        page_errors_count: res.page_errors.length,
      }, null, 2));
    }
  } finally {
    await browser.close();
  }

  fs.writeFileSync(OUT_FILE, JSON.stringify(results, null, 2), "utf-8");
  console.log(`[step6] Saved browser timing results to ${OUT_FILE}`);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
