import type { PageSizePreset } from "../api/types";
import { FALLBACK_PAGE_SIZES } from "../lib/catalog";
import type { LocalDoc } from "../lib/localDoc";
import { canAddFormat, detectedSizeMm, effectiveOrientation, pageGeometry, resolveOrigin, resolveTarget, sameSpec, settingsFromIntent, sourceOrientation, specFromIntent, specOf } from "./derive";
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
