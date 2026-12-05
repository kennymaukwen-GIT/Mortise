// End-to-end on a phone (iPhone 13 emulated in Chromium) and on a desktop, against the real backend serving web/dist:
//   take a photo (the camera input, fed a synthetic photo) → convert to PDF → yellow "please check" bar → drag the
//   corners → apply → switch to Word and CONVERT again → the same job gets the Word file (no new upload, the corners
//   stay the user's) → both files download.
// Also: a 48-megapixel photo (stored sideways with EXIF Orientation 6) is made smaller and upright in the browser
// before it is uploaded; and the account menu shows the "open on your phone" QR code.
// Photos are synthetic (web/e2e/make_photo.py, web/e2e/make_big_photo.py: the fictional tests/fixtures page).
//
//   python -m mortise serve --lan --port 8765 &          (npm run build first)
//   E2E_BASE=http://127.0.0.1:8765 node e2e/mobile.mjs
//   MORTISE_SHOTS=/some/dir …        where screenshots go (default test-results/mobile-shots)
//   E2E_ONLY=desktop …               run only tests whose name contains "desktop"
//
// Note: Playwright's "iPhone 13" normally runs in WebKit; only Chromium is installed here, so this is Chromium with
// the iPhone's screen size, pixel ratio, touch and user agent. It does not prove what real iOS Safari does.
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium, devices } from "./pw.mjs";

const here = dirname(fileURLToPath(import.meta.url));
const webRoot = resolve(here, "..");
const repo = resolve(webRoot, "..");
const BASE = process.env.E2E_BASE || "http://127.0.0.1:8000";
const SHOTS = resolve(process.env.MORTISE_SHOTS || resolve(webRoot, "test-results/mobile-shots"));
const WORK = resolve(process.env.E2E_WORK || resolve(webRoot, "test-results/mobile-work"));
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

// A phone photo whose paper is cut off at the bottom (step ② asks for the corners → the yellow bar).
const PHOTO = resolve(WORK, "phone-photo.jpg");
const TRUTH = JSON.parse(execFileSync("python3", [resolve(here, "make_photo.py"), PHOTO, "cut", "7"], { cwd: repo }).toString().trim().split("\n").pop());
console.log(`photo ${TRUTH.size.join("×")} px, true corners ${JSON.stringify(TRUTH.corners)}`);

const IPHONE = (() => {
  const { defaultBrowserType: _ignored, ...d } = devices["iPhone 13"];
  return d;
})();

let browser;

async function newPage(device, lang = "zh-Hant") {
  const ctx = await browser.newContext({ ...device, acceptDownloads: true, locale: lang === "en" ? "en-US" : "zh-TW" });
  await ctx.addInitScript((l) => {
    if (!localStorage.getItem("mortise.lang")) localStorage.setItem("mortise.lang", l);
    // Keep the file that is put into the upload form (the browser does not show file bodies to the test).
    const append = FormData.prototype.append;
    window.__sent = [];
    FormData.prototype.append = function (name, value, ...rest) {
      if (value instanceof Blob) window.__sent.push(value);
      return append.call(this, name, value, ...rest);
    };
  }, lang);
  const page = await ctx.newPage();
  page.errors = [];
  page.on("pageerror", (e) => page.errors.push(e.message));
  // Every request that would send the file again, and every "add a format".
  page.uploads = [];
  page.adds = [];
  page.on("request", (r) => {
    if (r.method() !== "POST") return;
    const path = new URL(r.url()).pathname;
    if (path === "/api/jobs") page.uploads.push(r.url());
    if (/^\/api\/jobs\/[^/]+\/outputs$/.test(path)) page.adds.push(JSON.parse(r.postData() || "{}"));
  });
  await page.goto(BASE, { waitUntil: "networkidle" });
  await page.evaluate(() => document.fonts.ready);
  return page;
}

async function shot(page, name) {
  await page.waitForTimeout(300);
  await page.screenshot({ path: resolve(SHOTS, name + ".png") });
  console.log(`    [shot] ${name}.png`);
}

async function api(path, init) {
  const r = await fetch(BASE + path, init);
  if (!r.ok) throw new Error(`${path}: HTTP ${r.status} ${await r.text()}`);
  return r.headers.get("content-type")?.includes("json") ? r.json() : r.arrayBuffer();
}

async function waitStill(page) {
  await page.waitForFunction(() => !document.querySelector(".viewer .spinner"), null, { timeout: 30000 });
}

async function jobIdOf(page) {
  const list = JSON.parse((await page.evaluate(() => localStorage.getItem("mortise.recentJobs"))) || "[]");
  return list[0]?.jobId;
}

/** The files the page put into upload forms so far (bytes). */
async function sentFiles(page) {
  const b64 = await page.evaluate(async () =>
    Promise.all(
      window.__sent.map(async (blob) => {
        const bytes = new Uint8Array(await blob.arrayBuffer());
        let s = "";
        for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
        return btoa(s);
      }),
    ),
  );
  return b64.map((x) => Buffer.from(x, "base64"));
}

/** Press CONVERT and wait until the frame says done. */
async function convertAndWait(page) {
  const t0 = Date.now();
  await page.click("button.convert-btn");
  await page.waitForSelector('[data-testid="progress"]', { timeout: 15000 });
  await page.waitForSelector('.stage[data-phase="done"], [data-testid="job-error"]', { timeout: CONVERT_TIMEOUT });
  assert(!(await page.locator('[data-testid="job-error"]').count()), "conversion failed");
  return (Date.now() - t0) / 1000;
}

async function sourceToScreen(page, p) {
  return page.evaluate(([x, y]) => {
    const box = document.querySelector(".quad-box");
    const [fx, fy, fw, fh] = box.dataset.frame.split(" ").map(Number);
    const r = box.getBoundingClientRect();
    return [r.left + ((x - fx) / fw) * r.width, r.top + ((y - fy) / fh) * r.height];
  }, p);
}

function cornerFromLabel(label) {
  const m = /x (-?\d+)[^\d-]+y (-?\d+)/.exec(label);
  assert(m, "corner label has coordinates: " + label);
  return [Number(m[1]), Number(m[2])];
}

/** Drag a corner handle to a source point with the mouse or real touch events (several drags when it is far out). */
async function dragCornerTo(page, corner, target, input) {
  const handle = page.locator(`.quad-handle[data-corner="${corner}"]`);
  const stage = await page.locator(".quad-editor .viewer__stage").boundingBox();
  const cdp = input === "touch" ? await page.context().newCDPSession(page) : null;
  let tries = 0;
  for (; tries < 6; tries++) {
    const bb = await handle.boundingBox();
    const from = [bb.x + bb.width / 2, bb.y + bb.height / 2];
    const want = await sourceToScreen(page, target);
    const to = [Math.min(stage.x + stage.width - 3, Math.max(stage.x + 3, want[0])), Math.min(stage.y + stage.height - 3, Math.max(stage.y + 3, want[1]))];
    const steps = 10;
    if (cdp) {
      await cdp.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ x: from[0], y: from[1] }] });
      for (let i = 1; i <= steps; i++) await cdp.send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: [{ x: from[0] + ((to[0] - from[0]) * i) / steps, y: from[1] + ((to[1] - from[1]) * i) / steps }] });
      await cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
    } else {
      await page.mouse.move(from[0], from[1]);
      await page.mouse.down();
      for (let i = 1; i <= steps; i++) await page.mouse.move(from[0] + ((to[0] - from[0]) * i) / steps, from[1] + ((to[1] - from[1]) * i) / steps);
      await page.mouse.up();
    }
    await page.waitForTimeout(150);
    if (Math.abs(to[0] - want[0]) < 0.5 && Math.abs(to[1] - want[1]) < 0.5) break;
  }
  if (cdp) await cdp.detach();
  return cornerFromLabel(await handle.getAttribute("aria-label"));
}

/** Download through a button and check the file's first bytes. */
async function download(page, testid, magic) {
  const [dl] = await Promise.all([page.waitForEvent("download", { timeout: 60000 }), page.getByTestId(testid).click()]);
  const path = resolve(WORK, dl.suggestedFilename());
  await dl.saveAs(path);
  const head = readFileSync(path).subarray(0, magic.length).toString("latin1");
  assert(head === magic, `${testid}: file starts with ${JSON.stringify(head)}`);
  return { name: dl.suggestedFilename(), bytes: statSync(path).size };
}

/**
 * The whole story on one device. `input`: how the photo is chosen ("camera" on the phone) and how corners are dragged.
 */
async function story(page, { tag, input, pick }) {
  // 1. Choose the photo (the phone's camera input / the desktop file picker).
  await pick(page);
  await page.waitForSelector(".viewer .layer-img", { timeout: 30000 });
  await page.locator(".card select").first().selectOption("pdf");
  await shot(page, `${tag}-02-photo-open`);
  const firstSeconds = await convertAndWait(page);
  const jobId = await jobIdOf(page);
  assert(page.uploads.length === 1, "one upload so far: " + page.uploads.length);
  const uploadBytes = (await sentFiles(page))[0].length;
  console.log(`    PDF in ${firstSeconds.toFixed(1)} s (job ${jobId}, upload ${(uploadBytes / 1024).toFixed(0)} KB)`);

  // 2. The yellow bar asks to check the corners.
  const bar = page.getByTestId("review-bar");
  await bar.waitFor({ timeout: 15000 });
  await waitStill(page);
  await shot(page, `${tag}-03-yellow-bar`);

  // 3. Drag the two bottom corners to where the paper really ends (below the photo), then apply.
  await bar.click();
  await page.waitForSelector(".quad-photo", { timeout: 30000 });
  const br = await dragCornerTo(page, "br", TRUTH.corners[2], input);
  const bl = await dragCornerTo(page, "bl", TRUTH.corners[3], input);
  console.log(`    corners dragged: br ${br} (true ${TRUTH.corners[2]}), bl ${bl} (true ${TRUTH.corners[3]})`);
  await shot(page, `${tag}-04-corners-dragged`);
  const t0 = Date.now();
  await page.getByTestId("adjust-apply").click();
  await page.waitForSelector('[data-testid="progress"]', { timeout: 15000 });
  await page.waitForSelector('[data-testid="progress"]', { state: "detached", timeout: CONVERT_TIMEOUT });
  await page.waitForSelector('.stage[data-phase="done"]');
  const applySeconds = (Date.now() - t0) / 1000;
  await waitStill(page);
  const g1 = await api(`/api/jobs/${jobId}/pages/1/geometry`);
  assert(g1.user_set === true && g1.status === "user", "the corners are the user's: " + g1.status);
  console.log(`    corners applied, re-run ${applySeconds.toFixed(1)} s`);
  await shot(page, `${tag}-05-after-apply`);

  // 4. Same photo, same sizes, only the format changes: CONVERT adds Word to the same job.
  await page.locator(".card select").first().selectOption("docx_fixed");
  await page.getByTestId("add-format-hint").waitFor();
  await page.getByTestId("add-format-hint").scrollIntoViewIfNeeded();
  await shot(page, `${tag}-06-word-hint`);
  const t1 = Date.now();
  await page.click("button.convert-btn");
  await page.getByTestId("progress-adding").waitFor({ timeout: 15000 });
  await shot(page, `${tag}-07-adding-progress`);
  await page.waitForSelector('[data-testid="progress"]', { state: "detached", timeout: CONVERT_TIMEOUT });
  await page.waitForSelector('.stage[data-phase="done"]');
  const addSeconds = (Date.now() - t1) / 1000;
  assert(page.uploads.length === 1, "nothing was uploaded again: " + page.uploads.length + " uploads");
  assert(page.adds.length === 1 && page.adds[0].format === "docx_fixed", "one 'add a format' request: " + JSON.stringify(page.adds));
  assert((await jobIdOf(page)) === jobId, "same job");
  const g2 = await api(`/api/jobs/${jobId}/pages/1/geometry`);
  const moved = Math.max(...g2.corners.map((p, i) => Math.hypot(p[0] - g1.corners[i][0], p[1] - g1.corners[i][1])));
  assert(g2.user_set === true && moved < 0.01, "the corners are still the user's: moved " + moved);
  const st = await api(`/api/jobs/${jobId}`);
  assert(JSON.stringify(st.outputs) === JSON.stringify(["pdf", "docx_fixed"]), "the job has both formats: " + JSON.stringify(st.outputs));
  const stages = new Set();
  // Which steps ran for the added format (the server only streams the latest run).
  const ev = await fetch(`${BASE}/api/jobs/${jobId}/events`).then((r) => r.text());
  for (const m of ev.matchAll(/"stage":\s*(\d)[^}]*"status":\s*"(start|done)"/g)) stages.add(Number(m[1]));
  console.log(`    Word added in ${addSeconds.toFixed(1)} s, steps run: ${[...stages].sort().join(",") || "(none streamed)"}`);
  assert([...stages].every((s) => s >= 6), "only export and verify ran: " + [...stages].join(","));
  // The card shows Word's own score; the overall score (weakest format) is shown apart and does not replace it.
  const rep = await api(`/api/jobs/${jobId}/report`);
  const own = Object.fromEntries(rep.outputs.map((o) => [o.format, o.score]));
  const shownScore = (await page.getByTestId("score").textContent()).trim();
  const overallText = (await page.getByTestId("score-overall").textContent()).trim();
  console.log(`    scores: pdf ${own.pdf}, Word ${own.docx_fixed}, overall ${rep.overall_score}; card "${shownScore}" / "${overallText}"`);
  assert(shownScore === `${Math.round(own.docx_fixed * 100)}%`, "the card shows Word's own score: " + shownScore);
  assert(overallText.includes(`${Math.round(rep.overall_score * 100)}%`), "the overall score is shown apart: " + overallText);

  // 5. Both formats download.
  await page.getByTestId("download-docx_fixed").scrollIntoViewIfNeeded();
  await shot(page, `${tag}-08-two-downloads`);
  const word = await download(page, "download-docx_fixed", "PK");
  const pdf = await download(page, "download-pdf", "%PDF");
  console.log(`    downloaded ${word.name} (${word.bytes} bytes) and ${pdf.name} (${pdf.bytes} bytes)`);
  results[tag] = { jobId, firstSeconds, applySeconds, addSeconds, uploads: page.uploads.length, uploadBytes, word, pdf, stages: [...stages] };
  return jobId;
}

/* ---------------------------------------------------------------- tests */

test("iphone: camera → PDF → yellow bar → corners → Word added to the same job → both download", async () => {
  const page = await newPage(IPHONE);
  // The two buttons on a phone: "拍照" opens the camera (capture), "選擇檔案" the picker (JPEG first, no HEIC).
  const take = page.getByTestId("take-photo");
  assert(await take.isVisible(), "the Take a photo button shows on a touch screen");
  const cam = page.getByTestId("camera-input");
  assert((await cam.getAttribute("capture")) === "environment" && (await cam.getAttribute("accept")) === "image/jpeg,image/png", "camera input attributes");
  const accept = await page.getByTestId("file-input").getAttribute("accept");
  assert(accept.startsWith("image/jpeg") && !/heic|heif/i.test(accept), "file picker accept: " + accept);
  await shot(page, "iphone-01-empty");
  const jobId = await story(page, {
    tag: "iphone",
    input: "touch",
    pick: async (p) => {
      const [chooser] = await Promise.all([p.waitForEvent("filechooser"), p.getByTestId("take-photo").click()]);
      assert(chooser.element && (await chooser.element().getAttribute("data-testid")) === "camera-input", "the camera input opened");
      await chooser.setFiles(PHOTO);
    },
  });

  // The account menu: "open on your phone" with the QR code of this server's Wi-Fi address.
  await page.locator(".account-button").click();
  await page.getByTestId("phone-open").scrollIntoViewIfNeeded();
  await page.waitForSelector('[data-testid="phone-qr"], [data-testid="phone-open"] code', { timeout: 10000 });
  await shot(page, "iphone-09-account-phone");
  await page.keyboard.press("Escape");
  await fetch(`${BASE}/api/jobs/${jobId}`, { method: "DELETE" });
  assert(page.errors.length === 0, "no page errors: " + page.errors.join("; "));
  await page.context().close();
});

test("desktop: file picker → PDF → yellow bar → corners → Word added to the same job → both download; QR in the menu", async () => {
  const page = await newPage({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 });
  assert(!(await page.getByTestId("take-photo").isVisible()), "no Take a photo button on a desktop");
  await shot(page, "desktop-01-empty");
  const jobId = await story(page, { tag: "desktop", input: "mouse", pick: (p) => p.setInputFiles('[data-testid="file-input"]', PHOTO) });
  await page.locator(".account-button").click();
  await page.getByTestId("phone-open").scrollIntoViewIfNeeded();
  const qr = page.getByTestId("phone-qr");
  if (await qr.count()) {
    const url = await page.getByTestId("phone-url").textContent();
    console.log(`    phone address shown: ${url}`);
    results.lanUrl = url;
  } else console.log("    server not started with --lan: the menu shows the command instead");
  await shot(page, "desktop-09-account-phone");
  await page.keyboard.press("Escape");
  await fetch(`${BASE}/api/jobs/${jobId}`, { method: "DELETE" });
  assert(page.errors.length === 0, "no page errors: " + page.errors.join("; "));
  await page.context().close();
});


test("iphone: HEIC this browser cannot read gets a plain explanation; a JPEG still named .HEIC opens", async () => {
  const page = await newPage(IPHONE);
  // An HEIC file head (ISO BMFF "ftyp" box, brand heic) with nothing decodable after it: Chromium cannot show HEIC.
  const ftyp = Buffer.concat([Buffer.from([0, 0, 0, 0x18]), Buffer.from("ftypheic"), Buffer.alloc(4), Buffer.from("mif1heic"), Buffer.alloc(200)]);
  await page.setInputFiles('[data-testid="file-input"]', { name: "IMG_0001.HEIC", mimeType: "image/heic", buffer: ftyp });
  const alert = page.locator(".empty__error");
  await alert.waitFor({ timeout: 15000 });
  const text = await alert.textContent();
  console.log(`    message: ${text}`);
  assert(/HEIC/.test(text) && /最相容/.test(text) && /拍照/.test(text), "explains HEIC, the iPhone setting and the camera button: " + text);
  await shot(page, "iphone-10-heic-message");
  // iOS may hand over a JPEG that still has the HEIC name: it is opened (and uploaded) as .jpg.
  await page.setInputFiles('[data-testid="file-input"]', { name: "IMG_0002.HEIC", mimeType: "image/heic", buffer: readFileSync(PHOTO) });
  await page.waitForSelector(".viewer .layer-img", { timeout: 30000 });
  const name = await page.locator(".file-button").textContent();
  assert(/IMG_0002\.jpg/.test(name), "shown as a JPEG: " + name);
  assert(page.errors.length === 0, "no page errors: " + page.errors.join("; "));
  await page.context().close();
});

test("desktop: HEIC this browser cannot read gets the Mac advice (there is no camera button on a desktop)", async () => {
  const page = await newPage({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 });
  const ftyp = Buffer.concat([Buffer.from([0, 0, 0, 0x18]), Buffer.from("ftypheic"), Buffer.alloc(4), Buffer.from("mif1heic"), Buffer.alloc(200)]);
  await page.setInputFiles('[data-testid="file-input"]', { name: "IMG_0003.HEIC", mimeType: "image/heic", buffer: ftyp });
  const alert = page.locator(".empty__error");
  await alert.waitFor({ timeout: 15000 });
  const text = await alert.textContent();
  console.log(`    message: ${text}`);
  assert(/HEIC/.test(text) && /預覽程式/.test(text) && !/拍照/.test(text), "Mac advice, no camera button: " + text);
  await shot(page, "desktop-10-heic-message");
  assert(page.errors.length === 0, "no page errors: " + page.errors.join("; "));
  await page.context().close();
});

for (const mp of ["12", "48"]) {
  test(`iphone: a ${mp}-megapixel photo stored sideways (EXIF 6) is ${mp === "48" ? "made smaller and " : ""}upright before upload`, async () => {
    const big = resolve(WORK, `big-${mp}mp.jpg`);
    // Making a 48 MP photo takes a few minutes: an existing one in the work folder is used again.
    const made = existsSync(big)
      ? JSON.parse(execFileSync("python3", ["-I", "-c", "import json,os,sys;from PIL import Image,ImageOps;im=Image.open(sys.argv[1]);print(json.dumps({'bytes':os.path.getsize(sys.argv[1]),'stored':list(im.size),'upright':list(ImageOps.exif_transpose(im).size)}))", big]).toString())
      : JSON.parse(execFileSync("python3", [resolve(here, "make_big_photo.py"), big, mp, "6"], { cwd: repo, maxBuffer: 1 << 20 }).toString().trim().split("\n").pop());
    console.log(`    photo: stored ${made.stored.join("×")}, upright ${made.upright.join("×")}, ${(made.bytes / 1048576).toFixed(2)} MB`);
    const page = await newPage(IPHONE);
    const tOpen = Date.now();
    await page.setInputFiles('[data-testid="camera-input"]', big);
    await page.waitForSelector(".viewer .layer-img", { timeout: 60000 });
    const openSeconds = (Date.now() - tOpen) / 1000;
    const toast = (await page.locator(".toast").count()) ? await page.locator(".toast").first().textContent() : "";
    console.log(`    opened in ${openSeconds.toFixed(1)} s; note: ${toast || "(none)"}`);
    if (mp === "48") assert(/6048 × 8064/.test(toast) && /3072 × 4096/.test(toast), "says it was made smaller: " + toast);
    else assert(!/縮小/.test(toast), "a 12 MP photo is sent as it is: " + toast);
    await shot(page, `iphone-big${mp}-01-open`);
    await page.locator(".card select").first().selectOption("pdf");
    const seconds = await convertAndWait(page);
    const jobId = await jobIdOf(page);
    const sent = (await sentFiles(page)).pop();
    const sentPath = resolve(WORK, `uploaded-${mp}mp.jpg`);
    writeFileSync(sentPath, sent);
    const g = await api(`/api/jobs/${jobId}/pages/1/geometry`);
    console.log(`    upload ${(sent.length / 1048576).toFixed(2)} MB (file ${(made.bytes / 1048576).toFixed(2)} MB); server sees ${g.source.width}×${g.source.height}, ${g.input_type}; converted in ${seconds.toFixed(1)} s`);
    if (mp === "48") assert(g.source.width === 3072 && g.source.height === 4096, "upright and 4096 px long side on the server");
    else assert(g.source.width === 3024 && g.source.height === 4032, "upright, untouched");
    assert(g.input_type === "photo", "still a photo: " + g.input_type);
    await waitStill(page);
    await shot(page, `iphone-big${mp}-02-result`);
    results[`big${mp}`] = { file: made, uploadBytes: sent.length, sentPath, source: [g.source.width, g.source.height], seconds, openSeconds, inputType: g.input_type };
    await fetch(`${BASE}/api/jobs/${jobId}`, { method: "DELETE" });
    assert(page.errors.length === 0, "no page errors: " + page.errors.join("; "));
    await page.context().close();
  });
}

/* ---------------------------------------------------------------- run */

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
