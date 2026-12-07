import { useEffect, useId, useRef, useState, type Dispatch } from "react";
import { downloadUrl } from "../api/client";
import type { CorrectionIn, FormatInfo, PageSizePreset } from "../api/types";
import { useI18n } from "../i18n/I18n";
import { formatLabel, formatName, shortFormatLabel } from "../lib/catalog";
import { checkPair, fmtMm, orient, ptToMm, SIZE_MAX_MM, SIZE_MIN_MM, type Orientation } from "../lib/units";
import { blocks, canAddFormat, effectiveOrientation, resolveOrigin, resolveTarget, sizeGuess, sizeNameFor, sourceOrientation, type SizeGuess } from "../state/derive";
import { ratingFeedback } from "../state/feedback";
import type { Action, State } from "../state/store";
import type { FeedbackState } from "../state/useFeedback";
import { FeedbackNote, RatingStars, SavedCount } from "./Feedback";
import { ArrowCircle, Caret, Landscape, Portrait } from "./Icons";

export interface SettingsCardProps {
  state: State;
  dispatch: Dispatch<Action>;
  formats: FormatInfo[] | null;
  formatsError: string | null;
  presets: PageSizePreset[];
  onConvert: () => void;
  onConvertAgain: () => void;
  /** Ratings and reports of the job on screen. */
  feedback?: FeedbackState;
  /** Sends corrections for the job on screen (a size picked from the guesses; reruns from step 2, nothing is uploaded again). */
  onCorrect?: (items: CorrectionIn[]) => Promise<void>;
}

type ListedSize = { name: string; w: number; h: number };

/** "None of these": the server's other guesses, then the common sizes, minus the buttons (same size within 1 mm, either way round). */
function otherSizes(guess: SizeGuess, presets: PageSizePreset[]): ListedSize[] {
  const same = (a: ListedSize, b: ListedSize) =>
    (Math.abs(a.w - b.w) <= 1 && Math.abs(a.h - b.h) <= 1) || (Math.abs(a.w - b.h) <= 1 && Math.abs(a.h - b.w) <= 1);
  const out: ListedSize[] = [];
  const add = (c: ListedSize) => {
    if (!(c.w > 0) || !(c.h > 0)) return;
    if (guess.choices.some((x) => same(x, c)) || out.some((x) => same(x, c))) return;
    out.push(c);
  };
  for (const c of guess.candidates) add(c);
  const landscape = guess.w > guess.h;
  for (const p of presets) {
    const slide = p.width_mm > p.height_mm; // slides are listed landscape; the paper sizes portrait
    const turn = !slide && landscape;
    add({ name: p.label, w: turn ? p.height_mm : p.width_mm, h: turn ? p.width_mm : p.height_mm });
  }
  return out;
}

/**
 * Photos: the paper size the system guessed, how sure it is, and a one-click picker for other likely sizes.
 * When the server asks (sizes with the paper's shape can't be told apart in a photo), the likely sizes are buttons,
 * the suggestion first; "None of these" opens the other sizes and a custom size.
 */
export function SizeGuessBlock({
  guess,
  disabled,
  onCorrect,
  presets,
}: {
  guess: SizeGuess;
  disabled?: boolean;
  onCorrect?: (items: CorrectionIn[]) => Promise<void>;
  /** The common output sizes (GET /api/page-sizes): "None of these" lists the ones that are not buttons yet. */
  presets?: PageSizePreset[];
}) {
  const { t, lang } = useI18n();
  const uid = useId();
  const [error, setError] = useState(false);
  const [other, setOther] = useState(false);
  const [cw, setCw] = useState("");
  const [ch, setCh] = useState("");
  const [customBad, setCustomBad] = useState(false);
  const w = fmtMm(guess.w);
  const h = fmtMm(guess.h);
  const value = guess.name
    ? t("card.sizeNamed", { name: sizeNameFor(guess.name, lang), w, h })
    : guess.user || !guess.inferred
      ? t("card.sizePlain", { w, h })
      : guess.nearName
        ? t("card.sizeNear", { name: sizeNameFor(guess.nearName, lang), w, h })
        : guess.verdict === "assumed"
          ? t("card.sizeAssumed", { w, h })
          : t("card.sizeNonstandard", { w, h });
  const asking = guess.choices.length >= 2 && !!onCorrect;
  // Asking: the list holds the sizes that are not already buttons: the server's other guesses, then every common size
  // (Letter, Legal, B4…), turned to the paper's orientation. Before, it held only the top guesses minus the buttons,
  // and was often empty (a Letter page then had to be typed in by hand).
  const listed = asking ? otherSizes(guess, presets ?? []) : guess.candidates;
  const send = async (width: number, height: number) => {
    if (!onCorrect) return;
    setError(false);
    try {
      await onCorrect([{ field: "size", value: { width, height, unit: "mm" } }]);
    } catch {
      setError(true);
    }
  };
  const pick = (i: number) => {
    const c = listed[i];
    if (c) void send(c.w, c.h);
  };
  const note = guess.confirmReason === "same_shape" ? t("card.sizeSameShape") : guess.confidence != null ? t("card.sizeConfirm", { pct: Math.round(guess.confidence * 100) }) : "";
  const picker = listed.length > 0 && onCorrect && (
    <div className="pill-select pill-select--small">
      <select
        id={uid + "-pick"}
        aria-label={t("card.sizeChange")}
        value=""
        disabled={disabled}
        data-testid="size-pick"
        onChange={(e) => {
          const i = Number(e.target.value);
          if (e.target.value !== "" && Number.isFinite(i)) pick(i);
        }}
      >
        <option value="">{t("card.sizePick")}</option>
        {listed.map((c, i) => (
          <option key={c.name} value={i}>
            {t("card.sizeOption", { name: sizeNameFor(c.name, lang), w: fmtMm(c.w), h: fmtMm(c.h) })}
          </option>
        ))}
      </select>
      <Caret className="pill-select__caret" />
    </div>
  );
  return (
    <div className={"result-card__size" + (guess.confirm ? " result-card__size--confirm" : "")} data-testid="size-guess">
      <div className="result-card__size-row">
        <span className="result-card__label result-card__label--small">{guess.user ? t("card.sizeUser") : t("card.sizeGuess")}</span>
        <span className="result-card__size-value" data-testid="size-guess-value">
          {value}
        </span>
      </div>
      {guess.confirm && note && (
        <p className="result-card__size-note" data-testid="size-confirm">
          {note}
        </p>
      )}
      {asking ? (
        <>
          <div className="size-choices" role="group" aria-labelledby={uid + "-ask"} data-testid="size-choices">
            <p className="size-choices__title" id={uid + "-ask"}>
              {t("card.sizeAsk")}
            </p>
            <div className="size-choices__row">
              {guess.choices.map((c, i) => (
                <button
                  key={c.name}
                  type="button"
                  className={"size-choice" + (i === 0 ? " size-choice--suggested" : "")}
                  disabled={disabled}
                  data-testid={`size-choice-${i}`}
                  onClick={() => void send(c.w, c.h)}
                >
                  <span className="size-choice__name">{sizeNameFor(c.name, lang)}</span>
                  <span className="size-choice__mm">{t("card.sizePlain", { w: fmtMm(c.w), h: fmtMm(c.h) })}</span>
                  {i === 0 && <span className="size-choice__tag">{t("card.sizeSuggested")}</span>}
                </button>
              ))}
              <button
                type="button"
                className="size-choice size-choice--none"
                aria-expanded={other}
                aria-controls={uid + "-other"}
                disabled={disabled}
                data-testid="size-none"
                onClick={() => setOther((v) => !v)}
              >
                <span className="size-choice__name">{t("card.sizeNone")}</span>
              </button>
            </div>
          </div>
          {other && (
            <div className="size-other" id={uid + "-other"} data-testid="size-other">
              {picker}
              <form
                className="size-custom"
                aria-label={t("card.sizeCustom")}
                onSubmit={(e) => {
                  e.preventDefault();
                  const r = checkPair(cw, ch);
                  if (r.kind !== "ok") {
                    setCustomBad(true);
                    return;
                  }
                  setCustomBad(false);
                  void send(r.width, r.height);
                }}
              >
                <span className="size-custom__label">{t("card.sizeCustom")}</span>
                <input
                  className="size-custom__input"
                  inputMode="decimal"
                  aria-label={t("card.sizeCustomW")}
                  placeholder={t("card.w")}
                  value={cw}
                  disabled={disabled}
                  data-testid="size-custom-w"
                  onChange={(e) => setCw(e.target.value)}
                />
                <span aria-hidden="true">×</span>
                <input
                  className="size-custom__input"
                  inputMode="decimal"
                  aria-label={t("card.sizeCustomH")}
                  placeholder={t("card.h")}
                  value={ch}
                  disabled={disabled}
                  data-testid="size-custom-h"
                  onChange={(e) => setCh(e.target.value)}
                />
                <span className="size-custom__unit">mm</span>
                <button type="submit" className="btn btn--outline btn--small size-custom__apply" disabled={disabled} data-testid="size-custom-apply">
                  {t("card.sizeCustomApply")}
                </button>
              </form>
              {customBad && (
                <p className="card-error" role="alert">
                  {t("card.sizeCustomBad", { min: fmtMm(SIZE_MIN_MM), max: fmtMm(SIZE_MAX_MM) })}
                </p>
              )}
            </div>
          )}
        </>
      ) : (
        picker
      )}
      {error && (
        <p className="card-error" role="alert">
          {t("card.sizeFailed")}
        </p>
      )}
    </div>
  );
}

/** "Rate page n" with stars, what was saved, and what happens with feedback. */
function PageRating({ page, feedback, disabled }: { page: number; feedback: FeedbackState; disabled?: boolean }) {
  const { t } = useI18n();
  const [fresh, setFresh] = useState(false);
  useEffect(() => {
    if (!fresh) return;
    const id = setTimeout(() => setFresh(false), 5000);
    return () => clearTimeout(id);
  }, [fresh]);
  useEffect(() => setFresh(false), [page]);
  return (
    <div className="result-card__rate" data-testid="page-rating">
      <div className="result-card__rate-row">
        <span className="result-card__label result-card__label--small">{t("fb.rateTitle", { n: page })}</span>
        <RatingStars
          page={page}
          value={feedback.ratings[page] ?? null}
          disabled={disabled}
          onRate={async (n) => {
            await feedback.send(ratingFeedback(page, n));
            setFresh(true);
          }}
        />
      </div>
      <SavedCount count={feedback.items.length} fresh={fresh} />
      <FeedbackNote consented={feedback.consented} className="fb-note--card" />
    </div>
  );
}

function PairInputs(props: {
  idPrefix: string;
  w: string;
  h: string;
  placeholderW: string;
  placeholderH: string;
  labelW: string;
  labelH: string;
  invalid: boolean;
  describedBy?: string;
  disabled?: boolean;
  onChange: (w: string, h: string) => void;
  onBlur: () => void;
}) {
  const { t } = useI18n();
  return (
    <div className="pair">
      <span className="pair__letter" aria-hidden="true">
        {t("card.w")}
      </span>
      <input
        id={props.idPrefix + "-w"}
        className="pill-input"
        inputMode="decimal"
        autoComplete="off"
        aria-label={props.labelW}
        aria-invalid={props.invalid || undefined}
        aria-describedby={props.describedBy}
        placeholder={props.placeholderW}
        value={props.w}
        disabled={props.disabled}
        onChange={(e) => props.onChange(e.target.value, props.h)}
        onBlur={props.onBlur}
      />
      <span className="pair__letter" aria-hidden="true">
        {t("card.h")}
      </span>
      <input
        id={props.idPrefix + "-h"}
        className="pill-input"
        inputMode="decimal"
        autoComplete="off"
        aria-label={props.labelH}
        aria-invalid={props.invalid || undefined}
        aria-describedby={props.describedBy}
        placeholder={props.placeholderH}
        value={props.h}
        disabled={props.disabled}
        onChange={(e) => props.onChange(props.w, e.target.value)}
        onBlur={props.onBlur}
      />
      <span className="pair__unit">{t("card.mm")}</span>
    </div>
  );
}

export function SettingsCard({ state, dispatch, formats, formatsError, presets, onConvert, onConvertAgain, feedback, onCorrect }: SettingsCardProps) {
  const { t, lang } = useI18n();
  const uid = useId();
  const [touched, setTouched] = useState({ origin: false, target: false });
  const targetW = useRef<HTMLDivElement>(null);
  const s = state.settings;
  const busy = state.phase === "uploading" || state.phase === "converting" || state.phase === "opening";
  const hasFile = !!state.file;
  const src = sourceOrientation(state.doc, state.pages);

  const origin = resolveOrigin(s);
  const target = resolveTarget(s, presets, src);
  const range = { min: SIZE_MIN_MM, max: SIZE_MAX_MM };
  // Out-of-range sizes are flagged as soon as they are typed (they would only fail on the server).
  const originMsg =
    origin.kind === "range"
      ? t("card.rangeOrigin", range)
      : touched.origin && (origin.kind === "incomplete" ? t("card.pairIncomplete") : origin.kind === "invalid" ? t("card.pairInvalid") : null);
  const targetMsg =
    s.sizeMode === "custom" &&
    (target.kind === "range"
      ? t("card.rangeTarget", range)
      : touched.target && (target.kind === "incomplete" ? t("card.pairIncomplete") : target.kind === "invalid" ? t("card.pairInvalid") : null));

  // Placeholders: the PDF's own page size for Origin, the preset's size for Size.
  const page0 = state.doc?.sizes[0];
  const auto = t("card.auto");
  const originPh = page0 && page0.unit === "pt" ? { w: fmtMm(ptToMm(page0.width)), h: fmtMm(ptToMm(page0.height)) } : { w: auto, h: auto };
  const preset = presets.find((p) => p.id === s.presetId);
  const orientation: Orientation | null = s.sizeMode === "preset" && preset ? effectiveOrientation(s, preset, src) : null;
  const presetDims = preset && orientation ? orient(preset.width_mm, preset.height_mm, orientation) : null;
  const targetPh = s.sizeMode === "preset" && presetDims ? { w: fmtMm(presetDims.width), h: fmtMm(presetDims.height) } : { w: "—", h: "—" };

  const available = (formats ?? []).filter((f) => f.available);
  const sizeValue = s.sizeMode === "original" ? "original" : s.sizeMode === "custom" ? "custom" : s.presetId ?? "original";
  const uploading = state.phase === "uploading";
  const pct = Math.round((uploading ? (state.progress.upload ?? 0) : state.progress.fraction) * 100);
  const current = (formats ?? []).find((f) => f.format === s.format);
  const shortLabel = current ? shortFormatLabel(formatLabel(current, lang)) : null;

  const convert = () => {
    setTouched({ origin: true, target: true });
    if (blocks(origin) || blocks(target)) return;
    onConvert();
  };

  // Orientation radio group (WAI-ARIA): arrow keys move the choice, only the chosen button is in the Tab order.
  const orientKey = (e: React.KeyboardEvent) => {
    const keys: Record<string, Orientation> = { ArrowLeft: "portrait", ArrowUp: "portrait", ArrowRight: "landscape", ArrowDown: "landscape" };
    const o = keys[e.key];
    if (!o) return;
    e.preventDefault();
    e.stopPropagation();
    dispatch({ type: "SETTINGS", patch: { orientation: o } });
    (e.currentTarget.querySelector(`[data-orient="${o}"]`) as HTMLElement | null)?.focus();
  };

  // Same file and sizes, only the format differs: CONVERT adds the format to this job (nothing is uploaded again).
  const addable = canAddFormat(state, presets);
  const adds = addable && !state.jobOutputs.includes(s.format);
  const ready = hasFile || addable;
  const convertDisabled = !ready || busy || !available.length;
  const done = state.phase === "done" && !!state.jobId;
  // Every format this job has made (the one on screen first); older jobs only know the format they were made in.
  const shown = state.jobFormat ?? s.format;
  const made = [shown, ...state.jobOutputs.filter((f) => f !== shown)];
  const guess = done ? sizeGuess(state.pages?.[0]) : null;

  return (
    <div className="side">
      <form
        className="card"
        aria-label={t("card.title")}
        onSubmit={(e) => {
          e.preventDefault();
          if (!convertDisabled) convert();
        }}
        noValidate
      >
        {/* Convert to */}
        <div className="card-row card-row--format">
          <label className="card-label" htmlFor={uid + "-fmt"}>
            {t("card.convertTo")}
          </label>
          <div className={"pill-select" + (shortLabel ? " pill-select--short" : "")}>
            {shortLabel && (
              <span className="pill-select__value" aria-hidden="true">
                {shortLabel}
              </span>
            )}
            <select
              id={uid + "-fmt"}
              value={formats ? s.format : ""}
              disabled={busy || !formats}
              aria-label={t("card.formatLabel")}
              onChange={(e) => dispatch({ type: "SETTINGS", patch: { format: e.target.value } })}
            >
              {!formats && <option value="">{formatsError ?? t("card.loadingFormats")}</option>}
              {(formats ?? []).map((f) => (
                <option key={f.format} value={f.format} disabled={!f.available}>
                  {formatLabel(f, lang)}
                  {f.available ? "" : ` — ${t("card.unavailable")}`}
                </option>
              ))}
            </select>
            <Caret className="pill-select__caret" />
          </div>
        </div>

        {/* Origin Size */}
        <div className="card-row card-row--origin">
          <div className="card-label card-label--stack">
            <span id={uid + "-origin"}>{t("card.originSize")}</span>
            <span className="card-optional">{t("card.optional")}</span>
          </div>
          <div role="group" aria-labelledby={uid + "-origin"}>
            <PairInputs
              idPrefix={uid + "-origin"}
              w={s.originW}
              h={s.originH}
              placeholderW={originPh.w}
              placeholderH={originPh.h}
              labelW={t("card.originW")}
              labelH={t("card.originH")}
              invalid={!!originMsg}
              describedBy={originMsg ? uid + "-origin-msg" : undefined}
              disabled={busy}
              onChange={(w, h) => dispatch({ type: "SETTINGS", patch: { originW: w, originH: h } })}
              onBlur={() => setTouched((x) => ({ ...x, origin: true }))}
            />
          </div>
        </div>
        {originMsg && (
          <p className="card-error" id={uid + "-origin-msg"} role="alert">
            {originMsg}
          </p>
        )}

        {/* Size */}
        <div className="card-row card-row--size">
          <div className="card-label card-label--stack card-label--size">
            <span id={uid + "-size"}>{t("card.size")}</span>
            {s.sizeMode === "preset" && (
              <div className="orient" role="radiogroup" aria-label={t("card.orientation")} onKeyDown={orientKey}>
                {(["portrait", "landscape"] as const).map((o) => (
                  <button
                    key={o}
                    type="button"
                    role="radio"
                    data-orient={o}
                    aria-checked={orientation === o}
                    tabIndex={orientation === o ? 0 : -1}
                    className="orient__btn"
                    title={t(o === "portrait" ? "card.portrait" : "card.landscape")}
                    aria-label={t(o === "portrait" ? "card.portrait" : "card.landscape")}
                    disabled={busy}
                    onClick={() => dispatch({ type: "SETTINGS", patch: { orientation: o } })}
                  >
                    {o === "portrait" ? <Portrait size={16} /> : <Landscape size={16} />}
                  </button>
                ))}
              </div>
            )}
          </div>
          <div className="size-stack" role="group" aria-labelledby={uid + "-size"}>
            <div className="pill-select">
              <select
                value={sizeValue}
                disabled={busy}
                aria-label={t("card.sizeLabel")}
                onChange={(e) => {
                  const v = e.target.value;
                  if (v === "original") dispatch({ type: "SETTINGS", patch: { sizeMode: "original", presetId: null, targetW: "", targetH: "" } });
                  else if (v === "custom") {
                    dispatch({ type: "SETTINGS", patch: { sizeMode: "custom", presetId: null } });
                    requestAnimationFrame(() => targetW.current?.querySelector("input")?.focus());
                  } else dispatch({ type: "SETTINGS", patch: { sizeMode: "preset", presetId: v, targetW: "", targetH: "", orientation: null } });
                }}
              >
                <option value="original">{t("card.originalSize")}</option>
                {presets.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.label}
                  </option>
                ))}
                <option value="custom">{t("card.custom")}</option>
              </select>
              <Caret className="pill-select__caret" />
            </div>
            <span className="card-or" aria-hidden="true">
              {t("card.or")}
            </span>
            <div ref={targetW}>
              <PairInputs
                idPrefix={uid + "-target"}
                w={s.targetW}
                h={s.targetH}
                placeholderW={targetPh.w}
                placeholderH={targetPh.h}
                labelW={t("card.targetW")}
                labelH={t("card.targetH")}
                invalid={!!targetMsg}
                describedBy={targetMsg ? uid + "-target-msg" : undefined}
                disabled={busy}
                onChange={(w, h) => {
                  const empty = !w.trim() && !h.trim();
                  dispatch({
                    type: "SETTINGS",
                    patch: empty && s.sizeMode === "custom" ? { targetW: w, targetH: h, sizeMode: "original", presetId: null } : { targetW: w, targetH: h, sizeMode: "custom", presetId: null },
                  });
                }}
                onBlur={() => setTouched((x) => ({ ...x, target: true }))}
              />
            </div>
          </div>
        </div>
        {targetMsg && (
          <p className="card-error" id={uid + "-target-msg"} role="alert">
            {targetMsg}
          </p>
        )}

        <button
          type="submit"
          className={"convert-btn" + (busy ? " convert-btn--busy" : "")}
          aria-disabled={convertDisabled || undefined}
          disabled={busy}
          title={!ready ? t("card.needFile") : undefined}
          aria-describedby={!ready ? uid + "-need" : adds ? uid + "-add" : undefined}
          style={busy ? ({ "--pct": `${pct}%` } as React.CSSProperties) : undefined}
        >
          <span className="convert-btn__fill" aria-hidden="true" />
          <span className="convert-btn__label">
            {uploading ? t("card.uploading", { pct }) : busy && state.phase !== "opening" ? t("card.converting", { pct }) : t("card.convert")}
          </span>
          <ArrowCircle className="convert-btn__icon" size={28} />
        </button>
        {!ready && (
          <span id={uid + "-need"} className="visually-hidden">
            {t("card.needFile")}
          </span>
        )}
        {adds && !busy && (
          <p className="card-hint" id={uid + "-add"} data-testid="add-format-hint">
            {t("card.addHint", { format: formatName(s.format, formats, lang) })}
          </p>
        )}
      </form>

      {done && (
        <section className="result-card" aria-label={t("card.resultTitle")}>
          <div className="result-card__score">
            <span className="result-card__label">
              {state.overallScore != null ? t("card.scoreOf", { format: formatName(shown, formats, lang) }) : t("card.score")}
            </span>
            <span className="result-card__value" data-testid="score">
              {state.score != null ? `${Math.round(state.score * 100)}%` : "—"}
            </span>
          </div>
          {state.overallScore != null && (
            <p className="result-card__overall" data-testid="score-overall">
              {t("card.scoreOverall", { pct: Math.round(state.overallScore * 100) })}
            </p>
          )}
          {guess && <SizeGuessBlock guess={guess} disabled={busy || state.progress.background} onCorrect={onCorrect} presets={presets} />}
          {state.noGraphics && (
            <p className="result-card__warn" role="note" data-testid="no-graphics">
              {t("done.noGraphics")}
            </p>
          )}
          <div className="result-card__actions">
            {made.map((f, i) => (
              <a
                key={f}
                className={"btn " + (i === 0 ? "btn--primary" : "btn--outline")}
                href={downloadUrl(state.jobId!, f)}
                download
                data-testid={"download-" + f}
              >
                {made.length > 1 ? t("card.downloadFormat", { format: formatName(f, formats, lang) }) : t("card.download")}
              </a>
            ))}
            <a className="btn btn--outline" href={downloadUrl(state.jobId!, "report")} download>
              {t("card.downloadReport")}
            </a>
            {state.file && (
              <button type="button" className="btn btn--text" onClick={onConvertAgain}>
                {t("card.convertAgain")}
              </button>
            )}
          </div>
          {feedback && <PageRating page={state.pageIndex + 1} feedback={feedback} disabled={state.progress.background} />}
        </section>
      )}
    </div>
  );
}
