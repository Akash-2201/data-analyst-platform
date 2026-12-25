/**
 * STEP 4 Frontend UI Test:
 *   1. Verifies FixIndividualValuesSection shows full total (> 50) while rendering 50 rows per page.
 *   2. Verifies user edits on page 1 survive switching to page 2 and back to page 1.
 *   3. Verifies clicking "Apply All" covers unloaded rows on page 2+ when Preview & Apply run.
 *
 * Self-contained: spawns local backend (mocked auth + mocked Gemini + isolated temp DB/storage)
 * and Vite preview, intercepts Supabase network calls in Puppeteer, and cleans up all child procs.
 */

import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import { spawn, spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PROJECT_ROOT = path.resolve(__dirname, "..");
const FRONTEND_DIR = path.join(PROJECT_ROOT, "frontend");
const BACKEND_DIR = path.join(PROJECT_ROOT, "backend");
const PYTHON_EXE = path.join(BACKEND_DIR, "venv", "Scripts", "python.exe");
const CHROME_PATH = "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";

const require = createRequire(import.meta.url);
const puppeteer = require(path.join(FRONTEND_DIR, "node_modules", "puppeteer", "lib", "puppeteer", "puppeteer.js"));

const BACKEND_PORT = 8018;
const FRONTEND_PORT = 4178;

function makeCsv125() {
  const lines = ["Record_ID,Customer_Name,Email"];
  for (let i = 0; i < 125; i++) {
    lines.push(`REC-${1000 + i},Alice${i} Smith,user${i}@gmial.com`);
  }
  return lines.join("\n") + "\n";
}

async function waitHttp(url, timeoutMs = 30000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const res = await fetch(url);
      if (res.ok) return;
    } catch {}
    await new Promise((r) => setTimeout(r, 250));
  }
  throw new Error(`Timed out waiting for ${url}`);
}

function killTree(pid) {
  if (!pid) return;
  try {
    spawnSync("taskkill", ["/F", "/T", "/PID", String(pid)], { stdio: "ignore" });
  } catch {}
}

async function main() {
  const runtimeRoot = path.join(__dirname, "runtime");
  fs.mkdirSync(runtimeRoot, { recursive: true });
  const tmpDir = fs.mkdtempSync(path.join(runtimeRoot, "fe_pag_"));
  const csvPath = path.join(tmpDir, "pag_125.csv");
  fs.writeFileSync(csvPath, makeCsv125(), "utf-8");

  const backendCode = `
import json, os, sys
from types import SimpleNamespace
sys.path.insert(0, ${JSON.stringify(BACKEND_DIR)})
os.environ["DATABASE_URL"] = "sqlite:///" + ${JSON.stringify(path.join(tmpDir, "test.db").replace(/\\/g, "/"))}
os.environ["GEMINI_API_KEY"] = "mock-key"
os.environ["ALLOWED_ORIGINS"] = "http://127.0.0.1:${FRONTEND_PORT},http://localhost:${FRONTEND_PORT}"

import google.genai as genai_mod
class _M:
    def generate_content(self, *a, **kw):
        t = json.dumps({"suggestions": [], "general_notes": ["mock"]})
        c = SimpleNamespace(content=SimpleNamespace(parts=[SimpleNamespace(text=t)]))
        return SimpleNamespace(text=t, candidates=[c])
class _C:
    def __init__(self, *a, **kw): self.models = _M()
genai_mod.Client = _C

import app.storage as storage_mod
storage_mod._storage_instance = storage_mod.LocalStorage(${JSON.stringify(path.join(tmpDir, "storage"))})
import app.main as main_mod
from app.auth import AuthenticatedUser, get_current_user
main_mod.genai.Client = _C
main_mod.app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser("ui-test-user", "ui@example.com")
import uvicorn
uvicorn.run(main_mod.app, host="127.0.0.1", port=${BACKEND_PORT}, log_level="warning", access_log=False)
`;

  const beProc = spawn(PYTHON_EXE, ["-B", "-u", "-c", backendCode], { stdio: "pipe" });
  const feProc = spawn(
    "npx",
    ["vite", "preview", "--host", "127.0.0.1", "--port", String(FRONTEND_PORT), "--strictPort"],
    { cwd: FRONTEND_DIR, shell: true, stdio: "pipe" }
  );

  let browser;
  try {
    await waitHttp(`http://127.0.0.1:${BACKEND_PORT}/health`);
    await waitHttp(`http://127.0.0.1:${FRONTEND_PORT}/`);

    browser = await puppeteer.launch({
      executablePath: CHROME_PATH,
      headless: true,
      args: ["--no-sandbox", "--disable-gpu", "--window-size=1440,900"],
    });
    const page = await browser.newPage();
    await page.setViewport({ width: 1440, height: 900 });

    // Rewrite API_BASE localhost:8000 / 127.0.0.1:8000 -> BACKEND_PORT and mock Supabase auth
    await page.setRequestInterception(true);
    page.on("request", (req) => {
      const u = req.url();
      if (u.includes("supabase.co")) {
        if (u.includes("/auth/v1/token")) {
          req.respond({
            status: 200,
            contentType: "application/json",
            body: JSON.stringify({
              access_token: "mock-jwt-token",
              token_type: "bearer",
              expires_in: 3600,
              refresh_token: "mock-refresh",
              user: { id: "ui-test-user", email: "ui@example.com", aud: "authenticated", role: "authenticated" },
            }),
          });
          return;
        }
        req.respond({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ id: "ui-test-user", email: "ui@example.com" }),
        });
        return;
      }
      if (u.includes(":8000/")) {
        req.continue({ url: u.replace(":8000/", `:${BACKEND_PORT}/`) });
        return;
      }
      req.continue();
    });

    // Inject valid-format mock Supabase session in localStorage before page scripts run
    const fakeHeader = Buffer.from(JSON.stringify({ alg: "HS256", typ: "JWT" })).toString("base64url");
    const fakePayload = Buffer.from(JSON.stringify({
      sub: "ui-test-user",
      email: "ui@example.com",
      aud: "authenticated",
      role: "authenticated",
      exp: Math.floor(Date.now() / 1000) + 7200,
    })).toString("base64url");
    const fakeJwt = `${fakeHeader}.${fakePayload}.mocksig`;
    await page.evaluateOnNewDocument((jwt) => {
      const session = {
        access_token: jwt,
        token_type: "bearer",
        expires_in: 7200,
        expires_at: Math.floor(Date.now() / 1000) + 7200,
        refresh_token: "mock-refresh",
        user: { id: "ui-test-user", email: "ui@example.com", aud: "authenticated", role: "authenticated" },
      };
      window.localStorage.setItem("sb-mgaehyiijhvfsncbommx-auth-token", JSON.stringify(session));
    }, fakeJwt);

    await page.goto(`http://127.0.0.1:${FRONTEND_PORT}/`, { waitUntil: "networkidle2" });
    await page.waitForSelector(".dropzone input[type='file']", { timeout: 20000 });

    const fileInput = await page.$(".dropzone input[type='file']");
    await fileInput.uploadFile(csvPath);

    await page.waitForSelector(".review-footer", { timeout: 30000 });
    await page.waitForFunction(
      () => !document.querySelector(".loading-note"),
      { timeout: 30000 }
    );

    // Find Email's "Fix individual values (125)" button specifically inside the Email card and open it
    const toggleBtn = await page.waitForFunction(() => {
      const cards = Array.from(document.querySelectorAll(".review-accordion"));
      const emailCard = cards.find((c) => c.querySelector(".review-summary-title")?.textContent?.trim() === "Email");
      if (!emailCard) return null;
      const btn = emailCard.querySelector(".fix-individual-toggle-btn");
      return btn && btn.textContent.includes("Fix individual values (125)") ? btn : null;
    }, { timeout: 15000 });
    await toggleBtn.asElement().click();

    await page.waitForSelector("[data-testid='flagged-pagination-Email']", { timeout: 10000 });
    const rowCountP1 = await page.$$eval(".fix-individual-body .fix-table-row", (els) => els.length);
    if (rowCountP1 !== 50) throw new Error(`Expected 50 rows on page 1, got ${rowCountP1}`);

    // Edit row 0 input on page 1 -> "edited_row0@example.org"
    const firstInput = await page.$(".fix-individual-body .fix-table-row .fix-input-field");
    await firstInput.click();
    await page.keyboard.down("Control");
    await page.keyboard.press("KeyA");
    await page.keyboard.up("Control");
    await page.keyboard.press("Backspace");
    await firstInput.type("edited_row0@example.org");

    // Go to page 2 and verify page 2 renders 50 rows
    const nextBtn = await page.$("[data-testid='flagged-pagination-Email'] button:last-of-type");
    await nextBtn.click();
    await page.waitForFunction(
      () => document.querySelector("[data-testid='flagged-pagination-Email']")?.textContent?.includes("Page 2 / 3"),
      { timeout: 10000 }
    );
    const rowCountP2 = await page.$$eval(".fix-individual-body .fix-table-row", (els) => els.length);
    if (rowCountP2 !== 50) throw new Error(`Expected 50 rows on page 2, got ${rowCountP2}`);

    // Go back to page 1 and verify edit survived!
    const prevBtn = await page.$("[data-testid='flagged-pagination-Email'] button:first-of-type");
    await prevBtn.click();
    await page.waitForFunction(
      () => document.querySelector("[data-testid='flagged-pagination-Email']")?.textContent?.includes("Page 1 / 3"),
      { timeout: 10000 }
    );
    const persistedVal = await page.$eval(".fix-individual-body .fix-table-row .fix-input-field", (el) => el.value);
    if (persistedVal !== "edited_row0@example.org") {
      throw new Error(`User edit did not survive page change! Got: ${persistedVal}`);
    }

    // Click "Apply All 125 Fixes" while on page 1 (rows 50..124 are unloaded!)
    const applyAllBtn = await page.$(".fix-individual-body .fix-apply-all-btn");
    await applyAllBtn.click();

    // Preview & Confirm Apply
    await page.click("#apply-all-changes-btn");
    await page.waitForSelector(".preview-panel .apply-button.confirm", { timeout: 30000 });
    // Verify preview pagination bar rendered (Email/Customer_Name have > 50 distinct values)
    await page.waitForSelector("[data-testid='preview-pagination-Email']", { timeout: 10000 });
    await page.click(".preview-panel .apply-button.confirm");
    await page.waitForSelector(".result-section", { timeout: 30000 });

    // Fetch dataset list & cleaned CSV from backend to verify unloaded row 120 got fixed AND row 0 kept user edit!
    const dsListRes = await fetch(`http://127.0.0.1:${BACKEND_PORT}/datasets`);
    const dsList = await dsListRes.json();
    const dsId = dsList[0].id;
    const csvRes = await fetch(`http://127.0.0.1:${BACKEND_PORT}/datasets/${dsId}/download-cleaned?format=csv`);
    const cleanedCsv = await csvRes.text();
    const lines = cleanedCsv.trim().split(/\r?\n/);
    if (!lines[1].includes("edited_row0@example.org")) {
      throw new Error(`Row 0 user edit not applied! Line 1: ${lines[1]}`);
    }
    if (!lines[121].includes("user120@gmail.com")) {
      throw new Error(`Unloaded row 120 not fixed by Apply All! Line 121: ${lines[121]}`);
    }

    console.log("PASS: Frontend pagination (50/page), edit persistence across pages, and Apply All on unloaded rows verified.");
  } finally {
    if (browser) await browser.close().catch(() => {});
    killTree(beProc.pid);
    killTree(feProc.pid);
    try { fs.rmSync(tmpDir, { recursive: true, force: true }); } catch {}
  }
}

main().catch((err) => {
  console.error("FAIL:", err);
  process.exit(1);
});
