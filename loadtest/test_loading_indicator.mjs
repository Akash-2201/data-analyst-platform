/**
 * STEP 5 UI Test & Screenshot Capture:
 *   - Verifies spinner, elapsed time, approximate estimate ("About X s left (approximate)"),
 *     no fake percentages, button disabled state, "Taking longer than expected" when estimate passes,
 *     and readable error banner on failure across upload, suggestions, preview, and apply.
 *   - Saves screenshots to loadtest/runtime/screenshots/.
 */

import fs from "node:fs";
import path from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PROJECT_ROOT = path.resolve(__dirname, "..");
const FRONTEND_DIR = path.join(PROJECT_ROOT, "frontend");
const BACKEND_DIR = path.join(PROJECT_ROOT, "backend");
const PYTHON_EXE = path.join(BACKEND_DIR, "venv", "Scripts", "python.exe");
const CHROME_PATH = "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
const SCREENSHOT_DIR = path.join(__dirname, "runtime", "screenshots");

const require = createRequire(import.meta.url);
const puppeteer = require(path.join(FRONTEND_DIR, "node_modules", "puppeteer", "lib", "puppeteer", "puppeteer.js"));

const BACKEND_PORT = 8019;
const FRONTEND_PORT = 4179;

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

function assertIndicatorValid(text, label) {
  if (!text.includes("Elapsed:")) {
    throw new Error(`[${label}] Missing Elapsed time in: ${text}`);
  }
  const hasApprox = text.includes("About ") && text.includes("left (approximate)");
  const hasOver = text.includes("Taking longer than expected");
  if (!hasApprox && !hasOver) {
    throw new Error(`[${label}] Missing approximate estimate or over-estimate text in: ${text}`);
  }
  if (/\d+\s*%/.test(text)) {
    throw new Error(`[${label}] Fake percentage found in loading indicator: ${text}`);
  }
}

async function main() {
  fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });
  const runtimeRoot = path.join(__dirname, "runtime");
  const tmpDir = fs.mkdtempSync(path.join(runtimeRoot, "fe_load_"));
  const csvPath = path.join(__dirname, "data", "messy_10k.csv");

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
main_mod.app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser("ui-load-user", "uiload@example.com")
import uvicorn
uvicorn.run(main_mod.app, host="127.0.0.1", port=${BACKEND_PORT}, log_level="warning", access_log=False)
`;

  const beProc = spawn(PYTHON_EXE, ["-B", "-u", "-c", backendCode], { stdio: "ignore" });
  const feProc = spawn(
    "npx",
    ["vite", "preview", "--host", "127.0.0.1", "--port", String(FRONTEND_PORT), "--strictPort"],
    { cwd: FRONTEND_DIR, shell: true, stdio: "ignore" }
  );

  let browser;
  let exitCode = 0;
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

    let failPreviewOnce = false;
    let delayMsByPath = {
      "/upload": 1800,
      "/suggestions": 1200,
      "/preview": 1200,
      "/apply": 3200,
    };

    await page.setRequestInterception(true);
    page.on("request", async (req) => {
      const u = req.url();
      if (u.includes("supabase.co")) {
        req.respond({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ id: "ui-load-user", email: "uiload@example.com" }),
        });
        return;
      }
      if (u.includes(":8000/")) {
        if (failPreviewOnce && u.includes("/preview") && req.method() === "POST") {
          failPreviewOnce = false;
          req.respond({
            status: 500,
            contentType: "application/json",
            headers: { "Access-Control-Allow-Origin": `http://127.0.0.1:${FRONTEND_PORT}` },
            body: JSON.stringify({ detail: "Simulated preview failure for readable error check" }),
          });
          return;
        }
        for (const [suffix, ms] of Object.entries(delayMsByPath)) {
          if (u.includes(suffix) && ms > 0) {
            await new Promise((r) => setTimeout(r, ms));
            break;
          }
        }
        req.continue({ url: u.replace(":8000/", `:${BACKEND_PORT}/`) });
        return;
      }
      req.continue();
    });

    const fakeHeader = Buffer.from(JSON.stringify({ alg: "HS256", typ: "JWT" })).toString("base64url");
    const fakePayload = Buffer.from(JSON.stringify({
      sub: "ui-load-user",
      email: "uiload@example.com",
      aud: "authenticated",
      role: "authenticated",
      exp: Math.floor(Date.now() / 1000) + 7200,
    })).toString("base64url");
    const fakeJwt = `${fakeHeader}.${fakePayload}.mocksig`;
    await page.evaluateOnNewDocument((jwt) => {
      window.localStorage.setItem(
        "sb-mgaehyiijhvfsncbommx-auth-token",
        JSON.stringify({
          access_token: jwt,
          token_type: "bearer",
          expires_in: 7200,
          expires_at: Math.floor(Date.now() / 1000) + 7200,
          refresh_token: "mock-refresh",
          user: { id: "ui-load-user", email: "uiload@example.com", aud: "authenticated", role: "authenticated" },
        })
      );
    }, fakeJwt);

    await page.goto(`http://127.0.0.1:${FRONTEND_PORT}/`, { waitUntil: "networkidle2" });
    await page.waitForSelector(".dropzone input[type='file']", { timeout: 20000 });

    // 1. Upload loading indicator + screenshot
    const fileInput = await page.$(".dropzone input[type='file']");
    await fileInput.uploadFile(csvPath);
    await page.waitForSelector("[data-testid='upload-loading-indicator'] .datalyst-spinner", { timeout: 10000 });
    const uploadText = await page.$eval("[data-testid='upload-loading-indicator']", (el) => el.innerText);
    assertIndicatorValid(uploadText, "upload");
    const dropInputDisabled = await page.$eval(".dropzone input[type='file']", (el) => el.disabled);
    if (!dropInputDisabled) throw new Error("Upload input not disabled while uploading");
    await page.screenshot({ path: path.join(SCREENSHOT_DIR, "loading_upload.png") });

    // 2. Suggestions loading indicator + screenshot
    await page.waitForSelector("[data-testid='suggestions-loading-indicator'] .datalyst-spinner", { timeout: 20000 });
    await page.$eval("[data-testid='suggestions-loading-indicator']", (el) => el.scrollIntoView({ block: "center" }));
    const sugText = await page.$eval("[data-testid='suggestions-loading-indicator']", (el) => el.innerText);
    assertIndicatorValid(sugText, "suggestions");
    await page.screenshot({ path: path.join(SCREENSHOT_DIR, "loading_suggestions.png") });

    await page.waitForSelector("#apply-all-changes-btn", { timeout: 30000 });

    // 3. Test readable error on preview failure
    failPreviewOnce = true;
    await page.$eval("#apply-all-changes-btn", (el) => { el.scrollIntoView({ block: "center" }); el.click(); });
    await page.waitForSelector(".error-banner", { timeout: 10000 });
    const errText = await page.$eval(".error-banner", (el) => el.innerText);
    if (!errText.includes("Simulated preview failure")) {
      throw new Error(`Readable error missing expected detail: ${errText}`);
    }

    // 4. Preview loading indicator + button disabled + screenshot
    await page.$eval("#apply-all-changes-btn", (el) => { el.scrollIntoView({ block: "center" }); el.click(); });
    await page.waitForSelector("[data-testid='preview-loading-indicator'] .datalyst-spinner", { timeout: 10000 });
    await page.$eval("[data-testid='preview-loading-indicator']", (el) => el.scrollIntoView({ block: "center" }));
    const prevBtnDisabled = await page.$eval("#apply-all-changes-btn", (el) => el.disabled);
    if (!prevBtnDisabled) throw new Error("Preview action button not disabled while previewing");
    const prevText = await page.$eval("[data-testid='preview-loading-indicator']", (el) => el.innerText);
    assertIndicatorValid(prevText, "preview");
    await page.screenshot({ path: path.join(SCREENSHOT_DIR, "loading_preview.png") });

    await page.waitForSelector(".preview-panel .apply-button.confirm", { timeout: 30000 });

    // 5. Apply loading indicator + button disabled + over-estimate "Taking longer than expected" + screenshot
    await page.$eval(".preview-panel .apply-button.confirm", (el) => { el.scrollIntoView({ block: "center" }); el.click(); });
    await page.waitForSelector("[data-testid='apply-loading-indicator'] .datalyst-spinner", { timeout: 10000 });
    await page.$eval("[data-testid='apply-loading-indicator']", (el) => el.scrollIntoView({ block: "center" }));
    await new Promise((r) => setTimeout(r, 150));
    const confirmDisabled = await page.$eval(".preview-panel .apply-button.confirm", (el) => el.disabled);
    if (!confirmDisabled) throw new Error("Confirm & Apply button not disabled while applying");
    const applyTextInitial = await page.$eval("[data-testid='apply-loading-indicator']", (el) => el.innerText);
    assertIndicatorValid(applyTextInitial, "apply_initial");
    await page.screenshot({ path: path.join(SCREENSHOT_DIR, "loading_apply.png") });

    // Wait past the ~2s 10k estimate (delay is 3.2s + ~1.5s backend = ~4.7s) to verify "Taking longer than expected"
    await page.waitForFunction(
      () => document.querySelector("[data-testid='apply-loading-indicator']")?.innerText?.includes("Taking longer than expected"),
      { timeout: 15000 }
    );
    await page.$eval("[data-testid='apply-loading-indicator']", (el) => el.scrollIntoView({ block: "center" }));
    await new Promise((r) => setTimeout(r, 150));
    await page.screenshot({ path: path.join(SCREENSHOT_DIR, "loading_apply_over_estimate.png") });

    await page.waitForSelector(".result-section", { timeout: 30000 });
    console.log("PASS: All 4 loading indicators (spinner, elapsed, approx estimate, over-estimate, disabled buttons, readable error) verified & screenshots saved.");
  } catch (err) {
    console.error("FAIL:", err);
    exitCode = 1;
  } finally {
    if (browser) await browser.close().catch(() => {});
    killTree(beProc.pid);
    killTree(feProc.pid);
    try { fs.rmSync(tmpDir, { recursive: true, force: true }); } catch {}
    process.exit(exitCode);
  }
}

main();
