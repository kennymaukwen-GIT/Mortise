// 快速檢查的端對端測試（真的後端＋建好的前端 web/dist），手機（iPhone 13 模擬）與桌面各跑一次：
//   開一份合成的手機照片 → 轉 PDF → 結果畫面的「快速檢查」→ 滑 6 題（右、左、上都有）→ 按鈕答 4 題（其中 2 題改字）
//   → 復原一次 → 答完這一輪 → 套用修正（從第 3 步重跑）→ 下載的 PDF 裡有改過的那 2 行。
// 第 5 個滑動是「先按住 150 毫秒、再快速甩卡寬的 25%」（不到 30%，只靠放手時的速度算數；審查 2026-12-06）。
// 另一個桌面測試（edges）驗審查修正：滑鼠按「對」後空白鍵是跳過、回應在路上斷掉後復原會拿掉伺服器上那一筆、
// 斷線時答的（含改字）存在瀏覽器、關掉再打開時補送，上方提示「上次改好的 1 筆還沒套用」並可以直接套用、下載的 PDF 有那個字。
// 另外量：答一題到下一題出現（含圖）的時間、裁切圖的大小與回應時間。
// 照片是合成的（web/e2e/make_photo.py：虛構的 tests/fixtures 文件），不用任何真實照片。
//
//   npm run build && python -m mortise serve --port 8765 &
//   E2E_BASE=http://127.0.0.1:8765 node e2e/quick-label.mjs
//   MORTISE_SHOTS=/some/dir …   截圖放哪裡（預設 test-results/label-shots）
//   E2E_ONLY=desktop …          只跑名稱含 desktop 的
//
// 注意：Playwright 的 "iPhone 13" 本來跑在 WebKit；這裡只裝了 Chromium，所以是「iPhone 的螢幕大小、像素倍率、觸控與 UA」的
// Chromium，不能證明真正的 iOS Safari 的行為。
import { execFileSync } from "node:child_process";
import { mkdirSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium, devices } from "./pw.mjs";

const here = dirname(fileURLToPath(import.meta.url));
const webRoot = resolve(here, "..");
const repo = resolve(webRoot, "..");
const BASE = process.env.E2E_BASE || "http://127.0.0.1:8000";
const SHOTS = resolve(process.env.MORTISE_SHOTS || resolve(webRoot, "test-results/label-shots"));
const WORK = resolve(process.env.E2E_WORK || resolve(webRoot, "test-results/label-work"));
const ONLY = process.env.E2E_ONLY || "";
const CONVERT_TIMEOUT = Number(process.env.E2E_CONVERT_TIMEOUT || 400000);
mkdirSync(SHOTS, { recursive: true });
mkdirSync(WORK, { recursive: true });

function assert(cond, msg) {
  if (!cond) throw new Error("assertion failed: " + msg);
}
const tests = [];
const test = (name, fn) => tests.push({ name, fn });
const results = {};

// 整張紙都在畫面裡的合成手機照片（不必先確認四角）
const PHOTO = resolve(WORK, "phone-photo-flat.jpg");
execFileSync("python3", [resolve(here, "make_photo.py"), PHOTO, "flat", "7"], { cwd: repo });

const IPHONE = (() => {
  const { defaultBrowserType: _ignored, ...d } = devices["iPhone 13"];
  return d;
})();
const DESKTOP = { viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 };

let browser;

async function newPage(device) {
  const ctx = await browser.newContext({ ...device, acceptDownloads: true, locale: "zh-TW" });
  await ctx.addInitScript(() => {
    if (!localStorage.getItem("mortise.lang")) localStorage.setItem("mortise.lang", "zh-Hant");
  });
  const page = await ctx.newPage();
  page.errors = [];
  page.on("pageerror", (e) => page.errors.push(e.message));
  // 裁切圖：大小（位元組）、像素、回應時間
  page.crops = [];
  page.on("requestfinished", async (req) => {
    if (!/\/pages\/\d+\/crop\?/.test(req.url())) return;
    try {
      const res = await req.response();
      const body = await res.body();
      const tm = req.timing();
      page.crops.push({ bytes: body.length, px: res.headers()["x-mortise-crop"], ms: tm.responseEnd > 0 ? tm.responseEnd - tm.requestStart : null, status: res.status() });
    } catch {
      /* 頁面關掉了 */
    }
  });
  page.posts = [];
  page.on("request", (r) => {
    if (r.method() === "POST") page.posts.push(new URL(r.url()).pathname);
  });
  await page.goto(BASE, { waitUntil: "networkidle" });
  await page.evaluate(() => document.fonts.ready);
  return page;
}

async function shot(page, name) {
  await page.waitForTimeout(250);
  await page.screenshot({ path: resolve(SHOTS, name + ".png") });
  console.log(`    [shot] ${name}.png`);
}

async function jobIdOf(page) {
  const list = JSON.parse((await page.evaluate(() => localStorage.getItem("mortise.recentJobs"))) || "[]");
  return list[0]?.jobId;
}

async function convertAndWait(page) {
  const t0 = Date.now();
  await page.click("button.convert-btn");
  await page.waitForSelector('[data-testid="progress"]', { timeout: 15000 });
  await page.waitForSelector('.stage[data-phase="done"], [data-testid="job-error"]', { timeout: CONVERT_TIMEOUT });
  assert(!(await page.locator('[data-testid="job-error"]').count()), "conversion failed");
  return (Date.now() - t0) / 1000;
}

/** 目前這一題（題目編號、系統的字、欄位）。 */
async function current(page) {
  await page.waitForSelector('[data-testid="ql-card"]', { timeout: 15000 });
  return page.evaluate(() => {
    const c = document.querySelector('[data-testid="ql-card"]');
    return { id: c.dataset.question, text: document.querySelector('[data-testid="ql-system"]').textContent, kind: c.getAttribute("aria-label") };
  });
}

/** 等下一題出現（題目編號變了、圖載好了），回傳花的毫秒數（從 t0 起算，瀏覽器裡的 performance.now）。 */
async function waitNext(page, before, t0) {
  const ms = await page.evaluate(
    async ([prev, start]) =>
      new Promise((done) => {
        const check = () => {
          const c = document.querySelector('[data-testid="ql-card"]');
          const img = document.querySelector('[data-testid="ql-img"]');
          const end = document.querySelector('[data-testid="ql-end"]');
          if (end) return done(performance.now() - start);
          if (c && c.dataset.question !== prev && img && img.complete && img.naturalWidth > 0) return done(performance.now() - start);
          if (performance.now() - start > 15000) return done(-1); // 等太久：答案沒被收下（不要卡到整個測試逾時）
          requestAnimationFrame(check);
        };
        check();
      }),
    [before, t0],
  );
  assert(ms >= 0, "next question did not appear within 15 s after " + before);
  return ms;
}

/** 按一個按鈕作答，量從按下到下一題（含圖）出現的時間。 */
async function clickAnswer(page, testid) {
  const before = (await current(page)).id;
  const t0 = await page.evaluate(() => performance.now());
  await page.getByTestId(testid).click();
  return waitNext(page, before, t0);
}

/** 在卡片上滑：dir = right / left / up。手機用真的觸控事件（CDP），桌面用滑鼠拖。
 *  style = "fling"：先按住 150 毫秒不動，再用 3 步快速移動卡寬的 25%（不到 30% 的距離門檻，只靠放手時的速度算數）。 */
async function swipe(page, dir, input, style = "drag") {
  const card = page.getByTestId("ql-card");
  // 等卡片的進場動畫跑完再量位置（自動化的手比人快：上一題一答完就開始滑下一題）
  await card.evaluate((el) => Promise.all(el.getAnimations().map((a) => a.finished.catch(() => undefined))));
  const bb = await card.boundingBox();
  const from = [bb.x + bb.width / 2, bb.y + bb.height * 0.6];
  const fling = style === "fling";
  const d = bb.width * (fling ? 0.25 : 0.45);
  const to = dir === "right" ? [from[0] + d, from[1] + 6] : dir === "left" ? [from[0] - d, from[1] + 6] : [from[0] + 4, from[1] - d];
  const steps = fling ? 3 : 8;
  if (input === "touch") {
    const cdp = await page.context().newCDPSession(page);
    await cdp.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ x: from[0], y: from[1] }] });
    if (fling) await page.waitForTimeout(150);
    for (let i = 1; i <= steps; i++)
      await cdp.send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: [{ x: from[0] + ((to[0] - from[0]) * i) / steps, y: from[1] + ((to[1] - from[1]) * i) / steps }] });
    return { cdp, to };
  }
  await page.mouse.move(from[0], from[1]);
  await page.mouse.down();
  if (fling) await page.waitForTimeout(150);
  for (let i = 1; i <= steps; i++) await page.mouse.move(from[0] + ((to[0] - from[0]) * i) / steps, from[1] + ((to[1] - from[1]) * i) / steps);
  return { cdp: null, to };
}
async function release(page, held) {
  if (held.cdp) {
    await held.cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
    await held.cdp.detach();
  } else await page.mouse.up();
}

/** 下載的 PDF 裡所有的字（pypdfium2）。 */
function pdfText(path) {
  const code = "import sys, pypdfium2 as p\nd = p.PdfDocument(sys.argv[1])\nprint('\\n'.join(d[i].get_textpage().get_text_range() for i in range(len(d))))";
  return execFileSync("python3", ["-c", code, path], { cwd: repo }).toString();
}

async function story(page, tag, input) {
  const out = { tag };
  await page.setInputFiles('[data-testid="file-input"]', PHOTO);
  await page.waitForSelector(".viewer .layer-img", { timeout: 30000 });
  await page.locator(".card select").first().selectOption("pdf");
  out.convert_s = await convertAndWait(page);
  const jobId = await jobIdOf(page);
  out.job = jobId;

  // 1. 結果畫面上的入口
  const entry = page.getByTestId("ql-entry");
  await entry.waitFor({ timeout: 20000 });
  await page.waitForFunction(() => !document.querySelector(".viewer .spinner"), null, { timeout: 30000 });
  // 手機上轉完時畫面停在「轉換」按鈕那裡，入口在上面的預覽區：捲回去再截圖（使用者也是往上捲回去看結果）
  await entry.evaluate((el) => el.scrollIntoView({ block: "center" }));
  await shot(page, `${tag}-01-entry`);
  const tOpen = Date.now();
  await entry.click();
  await page.waitForSelector('[data-testid="ql-img"]', { timeout: 20000 });
  await page.waitForFunction(() => {
    const i = document.querySelector('[data-testid="ql-img"]');
    return i && i.complete && i.naturalWidth > 0;
  });
  out.open_ms = Date.now() - tOpen;
  const total = Number((await page.getByTestId("ql-progress").textContent()).split("/")[1]);
  assert(total >= 12, "at least 12 questions: " + total);
  await shot(page, `${tag}-02-first-card`);

  // 2. 滑 6 題：右、右、左（不改字）、上、右（先按住再快速一甩，只滑 25%）、左（不改字）
  const plan = ["right", "right", "left", "up", "right", "left"];
  const answered = [];
  const swipeMs = [];
  for (let k = 0; k < plan.length; k++) {
    const q = await current(page);
    const held = await swipe(page, plan[k], input, k === 4 ? "fling" : "drag");
    if (k === 0 || k === 2) await shot(page, `${tag}-03-swipe-${plan[k]}`); // 卡片跟著手指、變色
    const t0 = await page.evaluate(() => performance.now());
    await release(page, held);
    if (plan[k] === "left") {
      // 文字題：出現輸入框，按「不改，下一題」；段落種類的題目：出現幾個種類的按鈕，按「不確定」
      const keep = page.getByRole("button", { name: /^(不改，下一題|不確定)$/ });
      await keep.waitFor({ timeout: 5000 });
      if (/文字行|表格/.test(q.kind)) assert((await page.getByTestId("ql-fix").inputValue()) === q.text, "swipe left on text: input prefilled");
      await keep.click();
    }
    const ms = await waitNext(page, q.id, t0);
    if (plan[k] !== "left") swipeMs.push(ms); // 放開手指到下一題（含圖）出現；含卡片飛出去的 160 毫秒
    answered.push({ ...q, via: "swipe-" + plan[k] });
  }
  out.swipe_release_to_next_ms = { n: swipeMs.length, median: median(swipeMs), max: Math.round(Math.max(...swipeMs)) };
  let prog = await page.getByTestId("ql-progress").textContent();
  assert(prog.startsWith("7 /"), "after 6 swipes: " + prog);

  // 3. 按鈕 4 題：錯（改字）、錯（改字）、跳過、對
  const edits = [];
  for (let k = 0; k < 2; k++) {
    let q = await current(page);
    // 改字要改文字題（角色題沒有輸入框）：遇到角色題就先跳過
    while (!/文字行|表格/.test(q.kind)) {
      await clickAnswer(page, "ql-skip");
      q = await current(page);
    }
    await page.getByTestId("ql-wrong").click();
    const input = page.getByTestId("ql-fix");
    await input.waitFor();
    assert((await input.inputValue()) === q.text, "prefilled with the system text");
    const value = `QL edit ${tag} ${k + 1}`;
    await input.fill(value);
    if (k === 0) await shot(page, `${tag}-04-fix`);
    const t0 = await page.evaluate(() => performance.now());
    await page.getByTestId("ql-fix").press("Enter");
    await waitNext(page, q.id, t0);
    edits.push({ id: q.id, from: q.text, to: value });
  }
  const lat = [];
  lat.push(await clickAnswer(page, "ql-skip"));
  const lastQ = await current(page);
  lat.push(await clickAnswer(page, "ql-right"));

  // 4. 復原一次（手機按「復原」，桌面按 Z）：回到剛剛按「對」的那一題
  if (input === "touch") await page.getByRole("button", { name: "復原" }).click();
  else await page.keyboard.press("z");
  await page.waitForFunction((id) => document.querySelector('[data-testid="ql-card"]')?.dataset.question === id, lastQ.id, { timeout: 5000 });
  await shot(page, `${tag}-05-undone`);

  // 5. 答完這一輪（桌面用鍵盤 →，手機按「對」），順便量答題到下一題的時間
  for (;;) {
    if (await page.getByTestId("ql-end").count()) break;
    if (input === "touch") lat.push(await clickAnswer(page, "ql-right"));
    else {
      const before = (await current(page)).id;
      const t0 = await page.evaluate(() => performance.now());
      await page.keyboard.press("ArrowRight");
      lat.push(await waitNext(page, before, t0));
    }
  }
  out.answer_to_next_ms = { n: lat.length, median: median(lat), max: Math.round(Math.max(...lat)) };
  const counts = await page.getByTestId("ql-counts").textContent();
  out.counts = counts;
  const apply = page.getByTestId("ql-apply");
  await apply.waitFor({ timeout: 10000 });
  assert((await apply.textContent()).includes("套用 2 筆修正"), "apply 2: " + (await apply.textContent()));
  await shot(page, `${tag}-06-end`);

  // 6. 套用：從第 3 步重跑，完成後下載 PDF，裡面有改過的 2 行
  const tApply = Date.now();
  await apply.click();
  await page.waitForSelector('[data-testid="quick-label"]', { state: "detached", timeout: 10000 });
  await page.waitForFunction(() => document.querySelector(".stage")?.dataset.phase === "done" && !document.querySelector(".chip--busy"), null, { timeout: CONVERT_TIMEOUT });
  out.apply_s = (Date.now() - tApply) / 1000;
  await page.waitForFunction(() => !document.querySelector(".viewer .spinner"), null, { timeout: 30000 });
  await shot(page, `${tag}-07-after-apply`);
  const dlBtn = page.getByTestId("download-pdf");
  await dlBtn.scrollIntoViewIfNeeded();
  const [dl] = await Promise.all([page.waitForEvent("download", { timeout: 60000 }), dlBtn.click()]);
  const pdfPath = resolve(WORK, `${tag}-${dl.suggestedFilename()}`);
  await dl.saveAs(pdfPath);
  const text = pdfText(pdfPath);
  for (const e of edits) assert(text.includes(e.to), `downloaded PDF has "${e.to}"`);
  out.edits = edits.map((e) => e.to);

  // 7. 伺服器上的紀錄：套用後鎖定，回答數對得上
  const s = await (await fetch(`${BASE}/api/jobs/${jobId}/labels`)).json();
  assert(s.applied === 2 && s.pending.length === 0, "applied 2, none pending: " + JSON.stringify({ applied: s.applied, pending: s.pending.length }));
  out.server = { answered: s.answered, right: s.right, wrong: s.wrong, fixed: s.fixed, skipped: s.skipped, applied: s.applied };
  out.crops = cropStats(page.crops);
  assert(page.errors.length === 0, "no page errors: " + page.errors.join(" | "));
  results[tag] = out;
  console.log("    " + JSON.stringify(out));
}

/** 等目前的題目換掉（不等圖：斷線時下一張圖可能載不到）。 */
async function waitQuestionChange(page, before) {
  await page.waitForFunction(
    (prev) => !!document.querySelector('[data-testid="ql-end"]') || (document.querySelector('[data-testid="ql-card"]')?.dataset.question ?? prev) !== prev,
    before,
    { timeout: 10000 },
  );
}

async function labelsOf(jobId) {
  return (await fetch(`${BASE}/api/jobs/${jobId}/labels?calibration=false`)).json();
}

/** 跳過段落種類的題目，直到目前是文字題（改字要文字題）。 */
async function toTextQuestion(page) {
  let q = await current(page);
  while (!/文字行|表格/.test(q.kind)) {
    await page.getByTestId("ql-skip").click();
    await waitQuestionChange(page, q.id);
    q = await current(page);
  }
  return q;
}

async function answerWrongWithFix(page, value) {
  const q = await toTextQuestion(page);
  await page.getByTestId("ql-wrong").click();
  const input = page.getByTestId("ql-fix");
  await input.waitFor();
  await input.fill(value);
  await input.press("Enter");
  await waitQuestionChange(page, q.id);
  return q;
}

/** 審查 2026-12-06 的修正（桌面）：空白鍵、回應遺失後復原、斷線→關掉→再打開補送→上次改好的字直接套用。 */
async function edges(page, tag) {
  const out = { tag };
  await page.setInputFiles('[data-testid="file-input"]', PHOTO);
  await page.waitForSelector(".viewer .layer-img", { timeout: 30000 });
  await page.locator(".card select").first().selectOption("pdf");
  out.convert_s = await convertAndWait(page);
  const jobId = await jobIdOf(page);
  out.job = jobId;
  const entry = page.getByTestId("ql-entry");
  await entry.waitFor({ timeout: 20000 });
  await entry.click();
  await page.waitForSelector('[data-testid="ql-img"]', { timeout: 20000 });

  // (a) 用滑鼠按「對」，再按空白鍵：記成「跳過」，不是又一個「對」
  const q1 = await current(page);
  await page.getByTestId("ql-right").click();
  await waitQuestionChange(page, q1.id);
  const focusOnButton = await page.evaluate(() => document.activeElement?.tagName === "BUTTON");
  const q2 = await current(page);
  await page.keyboard.press(" ");
  await waitQuestionChange(page, q2.id);
  await page.waitForFunction(async (id) => {
    const s = await (await fetch(`/api/jobs/${id}/labels?calibration=false`)).json();
    return s.right + s.skipped >= 2;
  }, jobId, { timeout: 5000 });
  let s = await labelsOf(jobId);
  assert(s.right === 1 && s.skipped === 1, "mouse 對 then space = skip: " + JSON.stringify({ right: s.right, skipped: s.skipped }));
  out.space_after_click = { focus_on_button: focusOnButton, right: s.right, skipped: s.skipped };

  // (b) 送出後回應在路上斷掉（伺服器存下了），再按 Z：伺服器上那一筆（含改好的字）也被拿掉
  let lose = true;
  const lossy = async (route) => {
    if (route.request().method() !== "POST" || !lose) return route.continue();
    lose = false;
    await route.fetch(); // 伺服器收到、存下了
    await route.abort("connectionreset"); // 回應沒有回到瀏覽器
  };
  await page.route("**/api/jobs/*/labels", lossy);
  await answerWrongWithFix(page, "LOST RESPONSE FIX");
  await page.getByTestId("ql-unsent").waitFor({ timeout: 5000 });
  s = await labelsOf(jobId);
  assert(s.pending.some((p) => p.value === "LOST RESPONSE FIX"), "server stored the answer whose response was lost");
  await page.unroute("**/api/jobs/*/labels", lossy);
  await page.keyboard.press("z");
  const tUndo = Date.now();
  for (;;) {
    s = await labelsOf(jobId);
    if (!s.pending.some((p) => p.value === "LOST RESPONSE FIX")) break;
    assert(Date.now() - tUndo < 8000, "undo removed the lost-response answer on the server");
    await page.waitForTimeout(100);
  }
  await page.getByTestId("ql-unsent").waitFor({ state: "detached", timeout: 5000 });
  out.lost_response_undo = { removed_ms: Date.now() - tUndo, pending_after: s.pending.length };

  // (c) 斷線時答 2 題（其中 1 題改字）→ 關掉 → 恢復連線 → 再打開：補送，上方提示上次改好的字，直接套用
  await page.context().setOffline(true);
  await answerWrongWithFix(page, "OFFLINE FIX");
  const q3 = await current(page);
  await page.getByTestId("ql-right").click();
  await waitQuestionChange(page, q3.id);
  const warn = await page.getByTestId("ql-unsent").textContent();
  assert(/還有 \d+ 個答案沒送出/.test(warn), "offline warning: " + warn);
  await shot(page, `${tag}-08-offline`);
  await page.getByRole("button", { name: "關閉快速檢查" }).click();
  const stored = await page.evaluate((id) => JSON.parse(localStorage.getItem("mortise.quickLabel.unsent." + id) || "null"), jobId);
  assert(stored && stored.answers.some((a) => a.value === "OFFLINE FIX"), "unsent answers kept in this browser");
  out.offline_stored = stored.answers.length;
  await page.context().setOffline(false);
  await entry.click();
  const banner = page.getByTestId("ql-before");
  await banner.waitFor({ timeout: 15000 });
  const bannerText = await banner.textContent();
  assert(bannerText.includes("上次改好的 1 筆還沒套用"), "banner: " + bannerText);
  await shot(page, `${tag}-09-before-banner`);
  s = await labelsOf(jobId);
  assert(s.pending.length === 1 && s.pending[0].value === "OFFLINE FIX", "stored answers were sent on reopen: " + JSON.stringify(s.pending));
  const leftover = await page.evaluate((id) => localStorage.getItem("mortise.quickLabel.unsent." + id), jobId);
  assert(leftover === null, "nothing left unsent in the browser");
  const tApply = Date.now();
  await page.getByTestId("ql-apply-before").click();
  await page.waitForSelector('[data-testid="quick-label"]', { state: "detached", timeout: 10000 });
  await page.waitForFunction(() => document.querySelector(".stage")?.dataset.phase === "done" && !document.querySelector(".chip--busy"), null, { timeout: CONVERT_TIMEOUT });
  out.apply_s = (Date.now() - tApply) / 1000;
  const dlBtn = page.getByTestId("download-pdf");
  await dlBtn.scrollIntoViewIfNeeded();
  const [dl] = await Promise.all([page.waitForEvent("download", { timeout: 60000 }), dlBtn.click()]);
  const pdfPath = resolve(WORK, `${tag}-${dl.suggestedFilename()}`);
  await dl.saveAs(pdfPath);
  // 改的可能是很窄的表格格子：PDF 裡會被換行（例如「OFFLIN」「E FIX」），所以去掉空白與換行再比對
  assert(pdfText(pdfPath).replace(/\s+/g, "").includes("OFFLINEFIX"), "downloaded PDF has the fix answered while offline");
  s = await (await fetch(`${BASE}/api/jobs/${jobId}/labels`)).json();
  assert(s.applied === 1 && s.pending.length === 0, "applied once: " + JSON.stringify({ applied: s.applied, pending: s.pending.length }));
  assert(!page.posts.some((p) => p.endsWith("/corrections")), "quick check applies through /labels/apply, not /corrections");
  out.server = { answered: s.answered, right: s.right, wrong: s.wrong, fixed: s.fixed, skipped: s.skipped, applied: s.applied };
  assert(page.errors.length === 0, "no page errors: " + page.errors.join(" | "));
  results[tag] = out;
  console.log("    " + JSON.stringify(out));
}

function median(a) {
  const s = [...a].sort((x, y) => x - y);
  return s.length ? Math.round(s[Math.floor(s.length / 2)]) : null;
}
function cropStats(crops) {
  const ok = crops.filter((c) => c.status === 200);
  const kb = ok.map((c) => c.bytes / 1024);
  const ms = ok.map((c) => c.ms).filter((x) => x != null);
  return {
    n: ok.length,
    kb_median: Number((median(kb.map((x) => x * 10)) / 10).toFixed(1)),
    kb_max: Number(Math.max(...kb).toFixed(1)),
    ms_median: median(ms),
    ms_max: Math.round(Math.max(...ms)),
    px_example: ok[0]?.px,
  };
}

test("iphone: quick check → swipe 6 → buttons 4 (2 edits) → undo → apply → PDF has the edits", async () => {
  const page = await newPage(IPHONE);
  await story(page, "iphone", "touch");
  await page.context().close();
});

test("desktop: quick check → swipe 6 → buttons 4 (2 edits) → undo (Z) → apply → PDF has the edits", async () => {
  const page = await newPage(DESKTOP);
  await story(page, "desktop", "mouse");
  await page.context().close();
});

test("desktop edges: mouse 對 + space = skip; lost response + Z; offline → close → reopen → apply last time's fix", async () => {
  const page = await newPage(DESKTOP);
  await edges(page, "edges");
  await page.context().close();
});

browser = await chromium.launch();
let failed = 0;
for (const t of tests) {
  if (ONLY && !t.name.includes(ONLY)) continue;
  const t0 = Date.now();
  try {
    await t.fn();
    console.log(`ok   ${t.name} (${((Date.now() - t0) / 1000).toFixed(1)} s)`);
  } catch (e) {
    failed++;
    console.log(`FAIL ${t.name}\n     ${e.stack || e}`);
  }
}
await browser.close();
writeFileSync(resolve(WORK, "results.json"), JSON.stringify(results, null, 1));
console.log(failed ? `${failed} failed` : "all passed");
process.exit(failed ? 1 : 0);
