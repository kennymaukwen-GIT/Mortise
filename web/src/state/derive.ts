// Pure helpers that turn settings + documents into what the API needs or the UI shows.
import type { FidelityReportJson, IntentJson, PageInfo, PageSizePreset } from "../api/types";
import type { LocalDoc } from "../lib/localDoc";
import { checkPair, fmtMm, orient, orientationOf, ptToMm, toMm, type Orientation, type PairCheck } from "../lib/units";
import type { Settings, State } from "./store";

export function isSlidePreset(p: PageSizePreset): boolean {
  return p.width_mm > p.height_mm || /slide/i.test(p.id) || /slide/i.test(p.label);
}

/** Orientation of the source: first page of the local file, else the server's first page. */
export function sourceOrientation(doc: LocalDoc | null, pages: PageInfo[] | null): Orientation | null {
  const s = doc?.sizes[0];
  if (s) return orientationOf(s.width, s.height);
  const p = pages?.[0];
  if (p?.width_pt && p.height_pt) {
    const b = p.placement;
    return b ? orientationOf(b.w, b.h) : orientationOf(p.width_pt, p.height_pt);
  }
  return null;
}

/** Orientation actually used for a preset: the user's choice, else slides keep theirs, paper follows the source. */
export function effectiveOrientation(settings: Settings, preset: PageSizePreset | undefined, src: Orientation | null): Orientation {
  if (settings.orientation) return settings.orientation;
  if (preset && isSlidePreset(preset)) return orientationOf(preset.width_mm, preset.height_mm);
  return src ?? "portrait";
}

export type TargetResult = { kind: "none" } | { kind: "ok"; width: number; height: number } | { kind: "incomplete" } | { kind: "invalid" } | { kind: "range" };

/** A W/H check that stops CONVERT (the message is shown on the card instead of uploading). */
export function blocks(r: { kind: string }): boolean {
  return r.kind === "incomplete" || r.kind === "invalid" || r.kind === "range";
}

export function resolveTarget(settings: Settings, presets: PageSizePreset[], src: Orientation | null): TargetResult {
  if (settings.sizeMode === "original") return { kind: "none" };
  if (settings.sizeMode === "preset") {
    const p = presets.find((x) => x.id === settings.presetId);
    if (!p) return { kind: "none" };
    const o = effectiveOrientation(settings, p, src);
    const { width, height } = orient(p.width_mm, p.height_mm, o);
    return { kind: "ok", width: round2(width), height: round2(height) };
  }
  const c: PairCheck = checkPair(settings.targetW, settings.targetH);
  if (c.kind === "empty") return { kind: "incomplete" };
  return c;
}

export function resolveOrigin(settings: Settings): PairCheck {
  return checkPair(settings.originW, settings.originH);
}

function round2(v: number): number {
  return Math.round(v * 100) / 100;
}

/** Size the system detected (mm), shown when the user left Origin Size empty. */
export function detectedSizeMm(page: PageInfo | undefined): { w: number; h: number } | null {
  if (!page) return null;
  const sw = page.source_width_pt;
  const sh = page.source_height_pt;
  if (sw && sh) return { w: ptToMm(sw), h: ptToMm(sh) };
  if (page.placement) return null; // width_pt is the output page here, not the detected size
  if (page.width_pt && page.height_pt) return { w: ptToMm(page.width_pt), h: ptToMm(page.height_pt) };
  return null;
}

export interface SizeGuess {
  /** Size of the page in mm (the snapped standard size, the measured size, or the user's). */
  w: number;
  h: number;
  /** Standard size name from the server ("A4 直"); empty when the size is not a standard one or was typed by the user. */
  name: string;
  confidence: number | null;
  /** The size is a guess: say so, and offer to change it. */
  inferred: boolean;
  /** The user gave this size (on upload or with a size correction). */
  user: boolean;
  /** Confidence below the server's auto-accept level: ask the user to check. */
  confirm: boolean;
  /** How the server decided: snapped, ambiguous, near (closest standard size, not applied), nonstandard, assumed, user. */
  verdict: string;
  /** "near": the standard size the page is close to (not applied). */
  nearName: string;
  /** Other sizes the user can pick with one click (mm), the current one excluded. */
  candidates: { name: string; w: number; h: number; confidence: number }[];
  /** Why the server asks: same_shape (sizes with the paper's shape can't be told apart in a photo), low_confidence, or "". */
  confirmReason: string;
  /** Sizes to offer as buttons when asking (mm, most likely first: the first one is the suggestion); empty when not asking. */
  choices: { name: string; w: number; h: number; confidence: number }[];
}

/**
 * Photos only: the size the server inferred for the paper, how sure it is, and other likely sizes.
 * Null for PDFs and screenshots (their size comes from the file) and before ② has run.
 */
export function sizeGuess(page: PageInfo | undefined): SizeGuess | null {
  if (!page?.size_basis) return null;
  const mm = detectedSizeMm(page);
  if (!mm) return null;
  const conf = page.size_confidence ?? null;
  const inferred = !!page.size_inferred;
  const accept = page.size_auto_accept ?? 0.6;
  const name = page.size_name ?? "";
  const verdict = page.size_candidates?.[0]?.verdict ?? (page.size_basis === "assumed" ? "assumed" : "");
  const nearName = !name && verdict === "near" ? (page.size_candidates?.[0]?.name ?? "") : "";
  const seen = new Set<string>([name]);
  const candidates: SizeGuess["candidates"] = [];
  for (const c of page.size_candidates ?? []) {
    if (!c.name || !(c.width_pt > 0) || !(c.height_pt > 0) || seen.has(c.name)) continue;
    seen.add(c.name);
    candidates.push({ name: c.name, w: round1(ptToMm(c.width_pt)), h: round1(ptToMm(c.height_pt)), confidence: c.confidence });
  }
  // Newer servers decide whether to ask (sizes with the same shape always need asking); older ones leave it to the confidence.
  const confirm = page.size_confirm ?? (inferred && conf != null && conf < accept);
  const choices: SizeGuess["choices"] = [];
  if (confirm && inferred) {
    const named = new Set<string>();
    for (const c of page.size_choices ?? []) {
      if (!c.name || !(c.width_pt > 0) || !(c.height_pt > 0) || named.has(c.name)) continue;
      named.add(c.name);
      choices.push({ name: c.name, w: round1(ptToMm(c.width_pt)), h: round1(ptToMm(c.height_pt)), confidence: c.confidence });
    }
  }
  return {
    w: mm.w,
    h: mm.h,
    name,
    confidence: conf,
    inferred,
    user: page.size_basis === "user",
    verdict,
    nearName,
    confirm: inferred && confirm,
    candidates: inferred ? candidates : [],
    confirmReason: inferred && confirm ? (page.size_confirm_reason ?? (page.size_confirm == null ? "low_confidence" : "")) : "",
    choices: choices.length >= 2 ? choices : [],
  };
}

function round1(v: number): number {
  return Math.round(v * 10) / 10;
}

/** Server size names are Chinese ("A4 直", "B5 直（JIS）"); English UI gets the common words translated. */
export function sizeNameFor(name: string, lang: string): string {
  if (lang === "zh-Hant" || !name) return name;
  return name
    .replace(/\s*直/, " portrait")
    .replace(/\s*橫/, " landscape")
    .replace(/（JIS）/, " (JIS)")
    .replace(/簡報/, "slide")
    .replace(/信用卡大小/, "card size")
    .replace(/名片/, "business card")
    .replace(/吋相片/, " in photo")
    .replace(/(\d+) 開/, "$1K")
    .replace(/\s+/g, " ")
    .trim();
}

/** Aspect ratios (w/h) of the original and result layers for a finished page. */
export function pageGeometry(page: PageInfo | undefined, doc: LocalDoc | null, index: number) {
  const local = doc?.sizes[index];
  const W = page?.width_pt ?? local?.width ?? 595;
  const H = page?.height_pt ?? local?.height ?? 842;
  const placement = page?.placement ?? null;
  const origAspect = placement ? placement.w / placement.h : local && !page?.width_pt ? local.width / local.height : W / H;
  return { width: W, height: H, placement, resultAspect: W / H, origAspect };
}

/**
 * Card settings that reproduce a job's intent (used when a job is reopened from the list or after a reload):
 * format, original size and output size. An output size matching a preset (either way round) selects the preset.
 */
export function settingsFromIntent(intent: IntentJson | null | undefined, presets: PageSizePreset[]): Partial<Settings> {
  if (!intent) return {};
  const out: Partial<Settings> = {};
  if (intent.outputs?.length) out.format = intent.outputs[0];
  const ks = intent.known_size;
  const kw = ks ? toMm(ks.width, ks.unit) : null;
  const kh = ks ? toMm(ks.height, ks.unit) : null;
  out.originW = kw != null ? fmtMm(kw) : "";
  out.originH = kh != null ? fmtMm(kh) : "";
  const ts = intent.target_size;
  const tw = ts ? toMm(ts.width, ts.unit) : null;
  const th = ts ? toMm(ts.height, ts.unit) : null;
  if (tw == null || th == null) return { ...out, sizeMode: "original", presetId: null, targetW: "", targetH: "", orientation: null };
  const near = (a: number, b: number) => Math.abs(a - b) < 0.6;
  const p = presets.find((x) => (near(x.width_mm, tw) && near(x.height_mm, th)) || (near(x.width_mm, th) && near(x.height_mm, tw)));
  if (p) return { ...out, sizeMode: "preset", presetId: p.id, targetW: "", targetH: "", orientation: orientationOf(tw, th) };
  return { ...out, sizeMode: "custom", presetId: null, targetW: fmtMm(tw), targetH: fmtMm(th), orientation: null };
}

/** Original size and output size a job was made with (mm, rounded to 0.01), null when not given. */
export interface JobSpec {
  origin: [number, number] | null;
  target: [number, number] | null;
}

/** The spec CONVERT would send for these settings, or null when a size is not valid yet. */
export function specOf(settings: Settings, presets: PageSizePreset[], src: Orientation | null): JobSpec | null {
  const origin = resolveOrigin(settings);
  const target = resolveTarget(settings, presets, src);
  if (blocks(origin) || blocks(target)) return null;
  return {
    origin: origin.kind === "ok" ? [round2(origin.width), round2(origin.height)] : null,
    target: target.kind === "ok" ? [round2(target.width), round2(target.height)] : null,
  };
}

/** The spec of a job from its intent (reopened jobs, or after a reload). */
export function specFromIntent(intent: IntentJson | null | undefined): JobSpec {
  const mm = (s: { width: number; height: number; unit: string } | null | undefined): [number, number] | null => {
    if (!s) return null;
    const w = toMm(s.width, s.unit);
    const h = toMm(s.height, s.unit);
    return w != null && h != null ? [round2(w), round2(h)] : null;
  };
  return { origin: mm(intent?.known_size), target: mm(intent?.target_size) };
}

export function sameSpec(a: JobSpec | null, b: JobSpec | null): boolean {
  if (!a || !b) return false;
  const pair = (x: [number, number] | null, y: [number, number] | null) =>
    x === null || y === null ? x === y : Math.abs(x[0] - y[0]) < 0.05 && Math.abs(x[1] - y[1]) < 0.05;
  return pair(a.origin, b.origin) && pair(a.target, b.target);
}

/**
 * The job on screen can simply get another output format: same file, same original size and output size, only the
 * format differs (or is already made). Then CONVERT adds the format to the job (export and verify only) instead of
 * uploading again, so the paper corners and corrections are kept.
 */
export function canAddFormat(s: State, presets: PageSizePreset[]): boolean {
  if (!s.jobId || !s.jobSpec || (s.phase !== "done" && s.phase !== "loaded")) return false;
  return sameSpec(specOf(s.settings, presets, sourceOrientation(s.doc, s.pages)), s.jobSpec);
}

/**
 * Scores to show for a finished job. The report's overall_score follows the weakest format, so after adding a harder
 * format (e.g. PowerPoint) it can drop a lot although the PDF on screen did not change. Show the format on screen with
 * its own score (outputs[].score), and the overall score separately when the job has more than one format.
 */
export function scoresFor(report: FidelityReportJson | null | undefined, format: string | null): { score: number | null; overall: number | null } {
  if (!report) return { score: null, overall: null };
  const overall = report.overall_score ?? null;
  const outs = report.outputs ?? [];
  const own = outs.find((o) => o.format === format)?.score;
  return { score: own ?? overall, overall: outs.length > 1 ? overall : null };
}
