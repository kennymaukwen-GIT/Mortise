import type { PageSizePreset } from "../api/types";
import { FALLBACK_PAGE_SIZES } from "../lib/catalog";
import type { LocalDoc } from "../lib/localDoc";
import { canAddFormat, detectedSizeMm, effectiveOrientation, pageGeometry, resolveOrigin, resolveTarget, sameSpec, scoresFor, settingsFromIntent, sizeGuess, sizeNameFor, sourceOrientation, specFromIntent, specOf } from "./derive";
import { initialSettings, initialState, type Settings, type State } from "./store";

const presets: PageSizePreset[] = FALLBACK_PAGE_SIZES;
const s = (patch: Partial<Settings>): Settings => ({ ...initialSettings, ...patch });
const doc = (w: number, h: number): LocalDoc => ({ id: 1, kind: "pdf", pageCount: 1, sizes: [{ width: w, height: h, unit: "pt" }], render: async () => "", destroy: () => {} });

describe("output size", () => {
  it("is not sent for Original size", () => {
    expect(resolveTarget(s({ sizeMode: "original" }), presets, "landscape")).toEqual({ kind: "none" });
  });

  it("follows the source orientation for paper presets", () => {
    expect(resolveTarget(s({ sizeMode: "preset", presetId: "A3" }), presets, "landscape")).toEqual({ kind: "ok", width: 420, height: 297 });
    expect(resolveTarget(s({ sizeMode: "preset", presetId: "A3" }), presets, "portrait")).toEqual({ kind: "ok", width: 297, height: 420 });
  });

  it("lets the user override the orientation", () => {
    expect(resolveTarget(s({ sizeMode: "preset", presetId: "A4", orientation: "portrait" }), presets, "landscape")).toEqual({ kind: "ok", width: 210, height: 297 });
  });

  it("keeps slides landscape unless asked otherwise", () => {
    const slide = presets.find((p) => p.id === "Slide 16:9")!;
    expect(effectiveOrientation(s({}), slide, "portrait")).toBe("landscape");
    expect(resolveTarget(s({ sizeMode: "preset", presetId: "Slide 16:9" }), presets, "portrait")).toEqual({ kind: "ok", width: 338.67, height: 190.5 });
    expect(resolveTarget(s({ sizeMode: "preset", presetId: "Slide 16:9", orientation: "portrait" }), presets, null)).toEqual({ kind: "ok", width: 190.5, height: 338.67 });
  });

  it("validates custom sizes", () => {
    expect(resolveTarget(s({ sizeMode: "custom", targetW: "100", targetH: "" }), presets, null)).toEqual({ kind: "incomplete" });
    expect(resolveTarget(s({ sizeMode: "custom", targetW: "100", targetH: "-1" }), presets, null)).toEqual({ kind: "invalid" });
    expect(resolveTarget(s({ sizeMode: "custom", targetW: "100", targetH: "50" }), presets, null)).toEqual({ kind: "ok", width: 100, height: 50 });
  });

  it("validates the origin size", () => {
    expect(resolveOrigin(s({})).kind).toBe("empty");
    expect(resolveOrigin(s({ originW: "210" })).kind).toBe("incomplete");
    expect(resolveOrigin(s({ originW: "210", originH: "297" }))).toEqual({ kind: "ok", width: 210, height: 297 });
  });

  it("rejects sizes the server would refuse (12.7 to 5080 mm) before uploading", () => {
    // 100000 × 50000 mm once made the server try to allocate 348 GB and crash.
    expect(resolveOrigin(s({ originW: "100000", originH: "50000" })).kind).toBe("range");
    expect(resolveOrigin(s({ originW: "1", originH: "1" })).kind).toBe("range");
    expect(resolveOrigin(s({ originW: "12.7", originH: "5080" })).kind).toBe("ok");
    expect(resolveTarget(s({ sizeMode: "custom", targetW: "5", targetH: "5" }), presets, null)).toEqual({ kind: "range" });
    expect(resolveTarget(s({ sizeMode: "custom", targetW: "6000", targetH: "6000" }), presets, null)).toEqual({ kind: "range" });
  });

  it("fills the card back in from a job's intent", () => {
    expect(settingsFromIntent({ outputs: ["pptx"], target_size: { width: 297, height: 210, unit: "mm" } }, presets)).toMatchObject({
      format: "pptx", sizeMode: "preset", presetId: "A4", orientation: "landscape", originW: "",
    });
    expect(settingsFromIntent({ outputs: ["svg"], known_size: { width: 21, height: 29.7, unit: "cm" }, target_size: { width: 100, height: 50, unit: "mm" } }, presets)).toMatchObject({
      originW: "210", originH: "297", sizeMode: "custom", targetW: "100", targetH: "50",
    });
    expect(settingsFromIntent({ outputs: ["svg"] }, presets)).toMatchObject({ sizeMode: "original", presetId: null });
  });
});

describe("geometry", () => {
  it("reads the orientation from the local file first", () => {
    expect(sourceOrientation(doc(960, 540), null)).toBe("landscape");
    expect(sourceOrientation(null, [{ page: 1, width_pt: 595, height_pt: 842, images: { original: "", result: "", overlay: "" }, elements: "" }])).toBe("portrait");
    expect(sourceOrientation(null, null)).toBeNull();
  });

  it("places the original inside the output page when scaled", () => {
    const page = { page: 1, width_pt: 1190, height_pt: 842, placement: { x: 95, y: 0, w: 1000, h: 842 }, images: { original: "", result: "", overlay: "" }, elements: "" };
    const g = pageGeometry(page, null, 0);
    expect(g.resultAspect).toBeCloseTo(1190 / 842);
    expect(g.origAspect).toBeCloseTo(1000 / 842);
    expect(detectedSizeMm(page)).toBeNull();
  });

  it("reports the detected size in millimetres", () => {
    const d = detectedSizeMm({ page: 1, width_pt: 595.28, height_pt: 841.89, images: { original: "", result: "", overlay: "" }, elements: "" });
    expect(d!.w).toBeCloseTo(210, 0);
    expect(d!.h).toBeCloseTo(297, 0);
  });
});

describe("photo size guess", () => {
  const photo = (patch: object) => ({ page: 1, width_pt: 595.28, height_pt: 841.89, source_width_pt: 595.28, source_height_pt: 841.89, images: { original: "", result: "", overlay: "" }, elements: "", ...patch });
  const cands = [
    { name: "A4 直", width_pt: 595.28, height_pt: 841.89, confidence: 0.39, verdict: "snapped" },
    { name: "A5 直", width_pt: 419.53, height_pt: 595.28, confidence: 0.2 },
    { name: "A3 直", width_pt: 841.89, height_pt: 1190.55, confidence: 0.1 },
  ];

  it("is null for PDFs and screenshots (no size_basis)", () => {
    expect(sizeGuess(photo({}))).toBeNull();
  });

  it("names the snapped size, asks to confirm below the auto-accept level and offers the other sizes", () => {
    const g = sizeGuess(photo({ size_basis: "standard", size_name: "A4 直", size_inferred: true, size_confidence: 0.39, size_auto_accept: 0.6, size_candidates: cands }))!;
    expect(g.name).toBe("A4 直");
    expect(g.w).toBeCloseTo(210, 0);
    expect(g.confirm).toBe(true);
    expect(g.candidates.map((c) => c.name)).toEqual(["A5 直", "A3 直"]);
    expect(g.candidates[0].w).toBeCloseTo(148, 0);
  });

  it("does not ask when sure, and offers nothing for a size the user gave", () => {
    const sure = sizeGuess(photo({ size_basis: "standard", size_name: "A4 直", size_inferred: true, size_confidence: 0.9, size_candidates: cands }))!;
    expect(sure.confirm).toBe(false);
    const mine = sizeGuess(photo({ size_basis: "user", size_inferred: false, size_confidence: 1, size_candidates: cands }))!;
    expect(mine.user).toBe(true);
    expect(mine.confirm).toBe(false);
    expect(mine.candidates).toEqual([]);
  });

  it("tells a size close to a standard one (not applied) from a snapped one", () => {
    const near = sizeGuess(photo({ size_basis: "measured", size_name: "", size_inferred: true, size_confidence: 0.22, width_pt: 593.9, source_width_pt: 593.9,
      size_candidates: [{ name: "A4 直", width_pt: 595.28, height_pt: 841.89, confidence: 0.22, verdict: "near" }] }))!;
    expect(near.verdict).toBe("near");
    expect(near.nearName).toBe("A4 直");
    expect(near.candidates.map((c) => c.name)).toEqual(["A4 直"]); // one click applies it
  });

  it("translates size names for the English UI only", () => {
    expect(sizeNameFor("A4 直", "en")).toBe("A4 portrait");
    expect(sizeNameFor("B5 直（JIS）", "en")).toBe("B5 portrait (JIS)");
    expect(sizeNameFor("16:9 簡報 橫", "en")).toBe("16:9 slide landscape");
    expect(sizeNameFor("A4 直", "zh-Hant")).toBe("A4 直");
  });
});

describe("adding a format to the same job", () => {
  const file = new File(["%PDF-1.7"], "a.pdf", { type: "application/pdf" });
  const base = (patch: Partial<State> = {}): State => ({
    ...initialState,
    phase: "done",
    file,
    doc: doc(595, 842),
    jobId: "j1",
    jobFormat: "pdf",
    jobOutputs: ["pdf"],
    jobSpec: { origin: null, target: null },
    ...patch,
  });

  it("describes a job by its original and output sizes, in mm", () => {
    expect(specOf(s({}), presets, "portrait")).toEqual({ origin: null, target: null });
    expect(specOf(s({ originW: "210", originH: "297" }), presets, "portrait")).toEqual({ origin: [210, 297], target: null });
    expect(specOf(s({ sizeMode: "preset", presetId: "A4" }), presets, "landscape")).toEqual({ origin: null, target: [297, 210] });
    expect(specOf(s({ originW: "210", originH: "" }), presets, "portrait")).toBeNull(); // half-typed: not a spec
    expect(specFromIntent({ known_size: { width: 8.5, height: 11, unit: "in" }, target_size: null })).toEqual({ origin: [215.9, 279.4], target: null });
    expect(specFromIntent(null)).toEqual({ origin: null, target: null });
    expect(sameSpec({ origin: [210, 297], target: null }, { origin: [210.01, 296.99], target: null })).toBe(true);
    expect(sameSpec({ origin: [210, 297], target: null }, { origin: null, target: null })).toBe(false);
  });

  it("is allowed when only the format changed", () => {
    expect(canAddFormat(base({ settings: { ...initialSettings, format: "docx_fixed" } }), presets)).toBe(true);
    expect(canAddFormat(base({ phase: "loaded", settings: { ...initialSettings, format: "docx_fixed" } }), presets)).toBe(true); // after "Convert again"
  });

  it("is not allowed when a size changed, without a job, or while working", () => {
    const fmt = { ...initialSettings, format: "docx_fixed" };
    expect(canAddFormat(base({ settings: { ...fmt, originW: "210", originH: "297" } }), presets)).toBe(false);
    expect(canAddFormat(base({ settings: { ...fmt, sizeMode: "preset", presetId: "A4" } }), presets)).toBe(false);
    expect(canAddFormat(base({ jobId: null, settings: fmt }), presets)).toBe(false);
    expect(canAddFormat(base({ jobSpec: null, settings: fmt }), presets)).toBe(false);
    expect(canAddFormat(base({ phase: "converting", settings: fmt }), presets)).toBe(false);
    expect(canAddFormat(base({ phase: "failed", settings: fmt }), presets)).toBe(false);
  });
});

describe("scores of a finished job", () => {
  const out = (format: string, score: number | null | undefined) => ({ format, filename: "x", selfcheck_ok: true, notes: [], score });

  it("shows the format on screen with its own score when the job has several formats", () => {
    // Adding PowerPoint pulls the overall score down to the weakest format; the PDF on screen keeps its own score.
    const report = { overall_score: 0.382, pages: [], outputs: [out("pdf", 0.702), out("docx_fixed", 0.808), out("pptx", 0.355)] };
    expect(scoresFor(report, "pdf")).toEqual({ score: 0.702, overall: 0.382 });
    expect(scoresFor(report, "pptx")).toEqual({ score: 0.355, overall: 0.382 });
  });

  it("has no separate overall score for a single format, and falls back to the overall score", () => {
    expect(scoresFor({ overall_score: 0.7, pages: [], outputs: [out("pdf", 0.7)] }, "pdf")).toEqual({ score: 0.7, overall: null });
    expect(scoresFor({ overall_score: 0.7, pages: [], outputs: [out("pdf", undefined)] }, "pdf")).toEqual({ score: 0.7, overall: null }); // older server
    expect(scoresFor({ overall_score: 0.4, pages: [], outputs: [out("pdf", null), out("svg", 0.9)] }, "pdf")).toEqual({ score: 0.4, overall: 0.4 });
    expect(scoresFor(null, "pdf")).toEqual({ score: null, overall: null });
  });
});
