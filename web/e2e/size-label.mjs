// 紙張尺寸確認＋快速檢查的端對端測試（真的後端＋建好的前端 web/dist），手機（iPhone 13 模擬）與桌面各跑一次：
//   開一張合成的 A5 文件照片（web/e2e/make_a5_photo.py：標題 18 pt、內文 12 pt，虛構內容）→ 轉 PDF
//   → 結果卡片問「這張紙是哪個尺寸？」（記下預選）→ 點 A5 → 結果更新（記秒數；③辨識用快取，不重跑）
//   → 快速檢查標 10 題（滑 6、按鈕 4，其中 2 題改字）→ 關掉再打開，上方提示「上次改好的 2 筆還沒套用」→ 套用
//   → 再加 Word（版面固定）→ 下載可編輯 PDF 與 Word：頁面是 148 × 210 mm、改過的字在檔案裡。
// 照片是合成的（虛構文件），不用任何真實照片。
//
//   npm run build && python -m mortise serve --port 8765 &
//   E2E_BASE=http://127.0.0.1:8765 node e2e/size-label.mjs
//   MORTISE_SHOTS=/some/dir …   截圖放哪裡（預設 test-results/size-label-shots）
//   E2E_ONLY=desktop …          只跑名稱含 desktop 的
//   E2E_RESULTS=/some/file.json 每一步的結果寫成 JSON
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
const SHOTS = resolve(process.env.MORTISE_SHOTS || resolve(webRoot, "test-results/size-label-shots"));
const WORK = resolve(process.env.E2E_WORK || resolve(webRoot, "test-results/size-label-work"));
const ONLY = process.env.E2E_ONLY || "";
const CONVERT_TIMEOUT = Number(process.env.E2E_CONVERT_TIMEOUT || 400000);
const A5 = { w_mm: 148, h_mm: 210 };
mkdirSync(SHOTS, { recursive: true });
mkdirSync(WORK, { recursive: true });

function assert(cond, msg) {
  if (!cond) throw new Error("assertion failed: " + msg);
}
const tests = [];
const test = (name, fn) => tests.push({ name, fn });
const results = {};

const PHOTO = resolve(WORK, "a5-photo.jpg");
const TRUTH = JSON.parse(execFileSync("python3", [resolve(here, "make_a5_photo.py"), PHOTO, "7"], { cwd: repo }).toString());

const IPHONE = (() => {
  const { defaultBrowserType: _ignored, ...d } = devices["iPhone 13"];
  return d; // 裝置預設倍率（3）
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
  page.posts = [];
  page.on("request", (r) => {
    if (r.method() === "POST") page.posts.push(new URL(r.url()).pathname);
  });
  await page.goto(BASE, { waitUntil: "networkidle" });
  await page.evaluate(() => document.fonts.ready);
  return page;
}

async function shot(page, name, opts = {}) {
  await page.waitForTimeout(250);
  await page.screenshot({ path: resolve(SHOTS, name + ".png"), ...opts });
  console.log(`    [shot] ${name}.png`);
}

async function api(path) {
  const r = await fetch(BASE + path);
  assert(r.ok, `${path}: HTTP ${r.status}`);
  return r.json();
}

async function jobIdOf(page) {
  const list = JSON.parse((await page.evaluate(() => localStorage.getItem("mortise.recentJobs"))) || "[]");
  return list[0]?.jobId;
}

async function waitDone(page) {
  await page.waitForFunction(() => document.querySelector(".stage")?.dataset.phase === "done" && !document.querySelector(".chip--busy"), null, { timeout: CONVERT_TIMEOUT });
  await page.waitForFunction(() => !document.querySelector(".viewer .spinner"), null, { timeout: 30000 });
}

/** 這一次執行（最近一次重跑）每個階段的狀態：{2: ["start","done"], 3: ["cached"], …} */
async function lastRunStages(jobId) {
  const ev = await fetch(`${BASE}/api/jobs/${jobId}/events`).then((r) => r.text());
  const out = {};
  for (const line of ev.split("\n")) {
    if (!line.startsWith("data: ")) continue;
    const e = JSON.parse(line.slice(6));
    if (e.stage == null || !e.status) continue;
    (out[e.stage] ||= []).push(e.status);
  }
  return out;
}

async function current(page) {
  await page.waitForSelector('[data-testid="ql-card"]', { timeout: 15000 });
  return page.evaluate(() => {
    const c = document.querySelector('[data-testid="ql-card"]');
    return { id: c.dataset.question, text: document.querySelector('[data-testid="ql-system"]').textContent, kind: c.getAttribute("aria-label") };
  });
}

/** 等下一題出現（或結束畫面），回傳毫秒。 */
async function waitNext(page, before, t0) {
  const ms = await page.evaluate(
    async ([prev, start]) =>
      new Promise((done) => {
        const check = () => {
          const c = document.querySelector('[data-testid="ql-card"]');
          const img = document.querySelector('[data-testid="ql-img"]');
          if (document.querySelector('[data-testid="ql-end"]')) return done(performance.now() - start);
          if (c && c.dataset.question !== prev && img && img.complete && img.naturalWidth > 0) return done(performance.now() - start);
          if (performance.now() - start > 15000) return done(-1);
          requestAnimationFrame(check);
        };
        check();
      }),
    [before, t0],
  );
  assert(ms >= 0, "next question did not appear within 15 s after " + before);
  return ms;
}

async function clickAnswer(page, testid) {
  const before = (await current(page)).id;
  const t0 = await page.evaluate(() => performance.now());
  await page.getByTestId(testid).click();
  return waitNext(page, before, t0);
}

/** 在卡片上滑：dir = right / left / up。手機用真的觸控事件（CDP），桌面用滑鼠拖。 */
async function swipe(page, dir, input) {
  const card = page.getByTestId("ql-card");
  await card.evaluate((el) => Promise.all(el.getAnimations().map((a) => a.finished.catch(() => undefined))));
  const bb = await card.boundingBox();
  const from = [bb.x + bb.width / 2, bb.y + bb.height * 0.6];
  const d = bb.width * 0.45;
  const to = dir === "right" ? [from[0] + d, from[1] + 6] : dir === "left" ? [from[0] - d, from[1] + 6] : [from[0] + 4, from[1] - d];
  const steps = 8;
  if (input === "touch") {
    const cdp = await page.context().newCDPSession(page);
    await cdp.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ x: from[0], y: from[1] }] });
    for (let i = 1; i <= steps; i++)
      await cdp.send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: [{ x: from[0] + ((to[0] - from[0]) * i) / steps, y: from[1] + ((to[1] - from[1]) * i) / steps }] });
    return { cdp };
  }
  await page.mouse.move(from[0], from[1]);
  await page.mouse.down();
  for (let i = 1; i <= steps; i++) await page.mouse.move(from[0] + ((to[0] - from[0]) * i) / steps, from[1] + ((to[1] - from[1]) * i) / steps);
  return { cdp: null };
}
async function release(page, held) {
  if (held.cdp) {
    await held.cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
    await held.cdp.detach();
  } else await page.mouse.up();
}

/** 下載的檔案：PDF 的頁面大小（mm）與文字；Word 的頁面大小（sectPr pgSz，mm）與文字（去掉空白後比對）。 */
function inspect(path) {
  const code = String.raw`
import json, re, sys, zipfile
p = sys.argv[1]
MM = 72 / 25.4
if p.endswith(".pdf"):
    import pypdfium2 as pdfium
    d = pdfium.PdfDocument(p)
    sizes = [tuple(round(v / MM, 2) for v in d[i].get_size()) for i in range(len(d))]
    text = "\n".join(d[i].get_textpage().get_text_range() for i in range(len(d)))
else:
    z = zipfile.ZipFile(p)
    xml = z.read("word/document.xml").decode("utf-8")
    sizes = [(round(int(w) / 56.6929, 2), round(int(h) / 56.6929, 2)) for w, h in re.findall(r'<w:pgSz[^>]*w:w="(\d+)"[^>]*w:h="(\d+)"', xml)]
    text = "".join(re.findall(r"<w:t(?: [^>]*)?>([^<]*)</w:t>", xml))
print(json.dumps({"sizes": sizes, "text": text}))
`;
  return JSON.parse(execFileSync("python3", ["-c", code, path], { cwd: repo }).toString());
}

async function download(page, testid, tag) {
  const btn = page.getByTestId(testid);
  await btn.scrollIntoViewIfNeeded();
  const [dl] = await Promise.all([page.waitForEvent("download", { timeout: 60000 }), btn.click()]);
  const path = resolve(WORK, `${tag}-${dl.suggestedFilename()}`);
  await dl.saveAs(path);
  return path;
}

function median(a) {
  const s = [...a].sort((x, y) => x - y);
  return s.length ? Math.round(s[Math.floor(s.length / 2)]) : null;
}

async function story(page, tag, input) {
  const out = { tag, steps: {} };
  const step = (name, ok, data = {}) => {
    out.steps[name] = { ok, ...data };
    console.log(`    ${ok ? "ok  " : "FAIL"} ${name} ${JSON.stringify(data)}`);
    assert(ok, `${tag}: ${name} ${JSON.stringify(data)}`);
  };

  // 1. 開照片、轉 PDF
  await page.setInputFiles('[data-testid="file-input"]', PHOTO);
  await page.waitForSelector(".viewer .layer-img", { timeout: 30000 });
  await page.locator(".card select").first().selectOption("pdf");
  const t0 = Date.now();
  await page.click("button.convert-btn");
  await page.waitForSelector('[data-testid="progress"]', { timeout: 15000 });
  await page.waitForSelector('.stage[data-phase="done"], [data-testid="job-error"]', { timeout: CONVERT_TIMEOUT });
  const failed = await page.locator('[data-testid="job-error"]').count();
  await waitDone(page);
  const jobId = await jobIdOf(page);
  out.job = jobId;
  step("upload_convert_pdf", !failed, { seconds: (Date.now() - t0) / 1000 });
  await shot(page, `${tag}-01-converted`);

  // 2. 結果卡片問「這張紙是哪個尺寸？」：記下預選與按鈕
  const block = page.getByTestId("size-guess");
  await block.waitFor({ timeout: 30000 });
  await block.scrollIntoViewIfNeeded();
  const ask = await page.getByTestId("size-choices").count();
  const askText = ask ? await page.locator(".result-card__size").textContent() : "";
  const names = await page.locator(".size-choice .size-choice__name").allTextContents();
  const heights = [];
  for (const b of await page.locator(".size-choice").all()) heights.push(Math.round((await b.boundingBox()).height));
  const pre = (await page.getByTestId("size-guess-value").textContent()).trim();
  const p0 = (await api(`/api/jobs/${jobId}/pages`))[0];
  step("size_card_asks", ask === 1 && /這張紙是哪個尺寸/.test(askText) && names.some((n) => n.includes("A5")), {
    preselect_shown: pre,
    preselect_server: p0.size_name,
    reason: p0.size_confirm_reason,
    buttons: names,
    min_button_height_px: Math.min(...heights),
    confidence: p0.size_confidence,
  });
  await shot(page, `${tag}-02-size-card`);

  // 3. 點 A5：結果更新，③辨識用快取
  const a5 = page.locator(".size-choice").filter({ hasText: "A5" }).first();
  const t1 = Date.now();
  await a5.click();
  await page.waitForFunction(
    (b) => {
      const el = document.querySelector('[data-testid="size-guess-value"]');
      return el && el.textContent.trim() !== b && !document.querySelector('[data-testid="size-choices"]');
    },
    pre,
    { timeout: CONVERT_TIMEOUT },
  );
  await waitDone(page);
  const repickSeconds = (Date.now() - t1) / 1000;
  const after = (await page.getByTestId("size-guess-value").textContent()).trim();
  const st1 = await lastRunStages(jobId);
  const p1 = (await api(`/api/jobs/${jobId}/pages`))[0];
  const s3 = st1[3] || [];
  step("pick_a5", p1.size_name === "A5 直" && p1.size_basis === "user" && !p1.size_confirm && s3.length > 0 && s3.every((s) => s === "cached"), {
    seconds: repickSeconds,
    shown_after: after,
    width_mm: Number((p1.source_width_pt / (72 / 25.4)).toFixed(1)),
    height_mm: Number((p1.source_height_pt / (72 / 25.4)).toFixed(1)),
    stage2: st1[2],
    stage3: s3,
  });
  await block.scrollIntoViewIfNeeded();
  await shot(page, `${tag}-03-after-a5`);

  // 4. 快速檢查：滑 6 題、按鈕 4 題（2 題改字）
  const entry = page.getByTestId("ql-entry");
  await entry.waitFor({ timeout: 20000 });
  await entry.evaluate((el) => el.scrollIntoView({ block: "center" }));
  await shot(page, `${tag}-04-quick-entry`);
  const tOpen = Date.now();
  await entry.click();
  await page.waitForSelector('[data-testid="ql-img"]', { timeout: 20000 });
  await page.waitForFunction(() => {
    const i = document.querySelector('[data-testid="ql-img"]');
    return i && i.complete && i.naturalWidth > 0;
  });
  const total = Number((await page.getByTestId("ql-progress").textContent()).split("/")[1]);
  step("quick_open", total >= 11, { open_ms: Date.now() - tOpen, questions: total });
  await shot(page, `${tag}-05-first-card`);

  const plan = ["right", "right", "left", "up", "right", "left"];
  const swipeMs = [];
  for (let k = 0; k < plan.length; k++) {
    const q = await current(page);
    const held = await swipe(page, plan[k], input);
    if (k === 0) await shot(page, `${tag}-06-swipe-right`);
    if (k === 2) await shot(page, `${tag}-06-swipe-left`);
    const ts = await page.evaluate(() => performance.now());
    await release(page, held);
    if (plan[k] === "left") {
      const keep = page.getByRole("button", { name: /^(不改，下一題|不確定)$/ });
      await keep.waitFor({ timeout: 5000 });
      await keep.click();
    }
    const ms = await waitNext(page, q.id, ts);
    if (plan[k] !== "left") swipeMs.push(ms);
  }
  let prog = await page.getByTestId("ql-progress").textContent();
  step("swipe_6", prog.startsWith("7 /"), { progress: prog, release_to_next_ms_median: median(swipeMs) });

  const edits = [];
  for (let k = 0; k < 2; k++) {
    let q = await current(page);
    // 改字要文字題：段落種類的題目先跳過（不算在 4 題按鈕裡）
    let skipped = 0;
    while (!/文字行|表格/.test(q.kind)) {
      await clickAnswer(page, "ql-skip");
      skipped++;
      q = await current(page);
    }
    await page.getByTestId("ql-wrong").click();
    const fix = page.getByTestId("ql-fix");
    await fix.waitFor();
    const value = `A5 fix ${tag} ${k + 1}`;
    await fix.fill(value);
    if (k === 0) await shot(page, `${tag}-07-fix`);
    const ts = await page.evaluate(() => performance.now());
    await fix.press("Enter");
    await waitNext(page, q.id, ts);
    edits.push({ from: q.text, to: value, skipped_roles_before: skipped });
  }
  const lat = [await clickAnswer(page, "ql-skip"), await clickAnswer(page, "ql-right")];
  // 答案在背景送出：等伺服器收到全部 10 題（最多 8 秒）
  let s;
  for (const tw = Date.now(); ; await page.waitForTimeout(150)) {
    s = await api(`/api/jobs/${jobId}/labels?calibration=false`);
    if (s.right + s.wrong + s.skipped >= 10 || Date.now() - tw > 8000) break;
  }
  const counted = s.right + s.wrong + s.skipped;
  step("buttons_4_two_edits", s.pending.length === 2 && s.wrong >= 2 && counted >= 10, {
    server: { right: s.right, wrong: s.wrong, skipped: s.skipped, fixed: s.fixed, pending: s.pending.length },
    answer_to_next_ms: lat.map(Math.round),
    edits,
  });

  // 5. 標完 10 題就關掉，再打開：上方提示「上次改好的 2 筆還沒套用」→ 套用（一次從第 3 步重跑）
  await page.getByRole("button", { name: "關閉快速檢查" }).click();
  await page.waitForSelector('[data-testid="quick-label"]', { state: "detached", timeout: 10000 });
  const pendingHint = await page.getByTestId("ql-entry-pending").textContent().catch(() => "");
  await entry.click();
  const banner = page.getByTestId("ql-before");
  await banner.waitFor({ timeout: 15000 });
  const bannerText = await banner.textContent();
  await shot(page, `${tag}-08-pending-banner`);
  const tApply = Date.now();
  await page.getByTestId("ql-apply-before").click();
  await page.waitForSelector('[data-testid="quick-label"]', { state: "detached", timeout: 10000 });
  await waitDone(page);
  const applySeconds = (Date.now() - tApply) / 1000;
  s = await api(`/api/jobs/${jobId}/labels?calibration=false`);
  const st2 = await lastRunStages(jobId);
  step("apply", /上次改好的 2 筆還沒套用/.test(bannerText) && s.applied === 2 && s.pending.length === 0, {
    entry_hint: pendingHint,
    banner: bannerText.trim().slice(0, 60),
    seconds: applySeconds,
    applied: s.applied,
    stages_rerun: Object.keys(st2).filter((k) => (st2[k] || []).includes("start")).map(Number),
    via_labels_apply: page.posts.some((p) => p.endsWith("/labels/apply")),
  });
  await shot(page, `${tag}-09-after-apply`);

  // 6. 下載可編輯 PDF：148 × 210 mm、改過的字在檔案裡
  const pdfPath = await download(page, "download-pdf", tag);
  const pdf = inspect(pdfPath);
  const flat = (t) => t.replace(/\s+/g, "");
  const pdfOk = pdf.sizes.length >= 1 && Math.abs(pdf.sizes[0][0] - A5.w_mm) < 0.6 && Math.abs(pdf.sizes[0][1] - A5.h_mm) < 0.6;
  const pdfHas = edits.map((e) => flat(pdf.text).includes(flat(e.to)));
  step("pdf_download", pdfOk && pdfHas.every(Boolean), { page_mm: pdf.sizes[0], edits_found: pdfHas });

  // 7. 再加 Word（版面固定）：只跑⑥⑦，下載後頁面 148 × 210 mm、改過的字在檔案裡
  await page.locator(".card select").first().selectOption("docx_fixed");
  await page.getByTestId("add-format-hint").waitFor();
  const t2 = Date.now();
  await page.click("button.convert-btn");
  await page.waitForSelector('[data-testid="progress"]', { timeout: 15000 });
  await page.waitForSelector('[data-testid="progress"]', { state: "detached", timeout: CONVERT_TIMEOUT });
  await waitDone(page);
  const addSeconds = (Date.now() - t2) / 1000;
  const st3 = await lastRunStages(jobId);
  await page.getByTestId("download-docx_fixed").scrollIntoViewIfNeeded();
  await shot(page, `${tag}-10-two-downloads`);
  const docxPath = await download(page, "download-docx_fixed", tag);
  const docx = inspect(docxPath);
  const docxOk = docx.sizes.length >= 1 && Math.abs(docx.sizes[0][0] - A5.w_mm) < 0.6 && Math.abs(docx.sizes[0][1] - A5.h_mm) < 0.6;
  const docxHas = edits.map((e) => flat(docx.text).includes(flat(e.to)));
  step("word_download", docxOk && docxHas.every(Boolean), {
    add_seconds: addSeconds,
    stages_run: Object.keys(st3).filter((k) => (st3[k] || []).includes("start")).map(Number),
    page_mm: docx.sizes[0],
    edits_found: docxHas,
  });
  const rep = await api(`/api/jobs/${jobId}/report`);
  out.scores = Object.fromEntries((rep.outputs || []).map((o) => [o.format, o.score]));
  out.overall = rep.overall_score;
  step("no_page_errors", page.errors.length === 0, { errors: page.errors });
  results[tag] = out;
}

test("iphone: A5 photo → size card → A5 → quick check 10 → apply → PDF + Word are A5 with the edits", async () => {
  const page = await newPage(IPHONE);
  await story(page, "iphone", "touch");
  await page.context().close();
});

test("desktop: A5 photo → size card → A5 → quick check 10 → apply → PDF + Word are A5 with the edits", async () => {
  const page = await newPage(DESKTOP);
  await story(page, "desktop", "mouse");
  await page.context().close();
});

browser = await chromium.launch();
let failedTests = 0;
console.log(`photo ${TRUTH.size.join("×")} px (synthetic A5, ${TRUTH.body.length} body lines)`);
for (const t of tests) {
  if (ONLY && !t.name.includes(ONLY)) continue;
  const t0 = Date.now();
  try {
    console.log(`• ${t.name}`);
    await t.fn();
    console.log(`  ok (${((Date.now() - t0) / 1000).toFixed(1)} s)`);
  } catch (e) {
    failedTests++;
    console.log(`  FAILED: ${e.stack || e}`);
  }
}
await browser.close();
if (process.env.E2E_RESULTS) writeFileSync(process.env.E2E_RESULTS, JSON.stringify(results, null, 1));
process.exit(failedTests ? 1 : 0);
