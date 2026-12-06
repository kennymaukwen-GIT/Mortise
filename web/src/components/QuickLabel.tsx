// 快速檢查：系統挑出最沒把握的地方（加上一些隨機抽查），一題一題問「對／錯」。
// 錯的文字可以順手改；改好的字不會每題都重跑，最後按「套用 N 筆修正」一次從第 3 步重跑。
// 答案存在伺服器的工作目錄（mortise/api/labeling.py），一答就在背景送出；斷線時留著，下一題再送（同一個編號重送不會重複）。
// 手勢：往右滑＝對、往左滑＝錯、往上滑＝跳過（lib/swipe.ts）；鍵盤 → ← ↑（或空白鍵）、Z 復原；三個按鈕永遠都在。
import { useCallback, useEffect, useId, useRef, useState, type PointerEvent as ReactPointerEvent, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { ApiError, apiUrl, errorMessage } from "../api/client";
import type { CorrectionIn } from "../api/types";
import type { MessageKey } from "../i18n/dict";
import { useI18n } from "../i18n/I18n";
import { keyAction, swipeDecision, swipeHint, swipeTransform, type SwipeAnswer } from "../lib/swipe";
import { Close } from "./Icons";
import "./QuickLabel.css";

export interface LabelQuestion {
  id: string;
  kind: "text_line" | "table_cell" | "role";
  page: number;
  page_index: number;
  element_id: string;
  field: "text" | "role";
  target_stage: number;
  box: number[];
  /** 文字題：那一行本身的範圍（裁切圖上這個範圍以外已經由伺服器刷淡）。 */
  focus?: number[] | null;
  system_value: string;
  confidence: number;
  reason: { code: "low_confidence" | "random_check"; rank?: number | null; of?: number; stratum?: string; confidence?: number };
  sampling: Record<string, unknown>;
  choices: string[] | null;
  image: string;
}

export interface LabelSummary {
  answered: number;
  right: number;
  wrong: number;
  fixed: number;
  skipped: number;
  pending: CorrectionIn[];
  applied: number;
  undoable: string | null;
  consented: boolean;
  calibration: { rows: number; more_answers: number; ready?: boolean };
}

interface QueueResponse {
  questions: LabelQuestion[];
  candidates: number;
  open: number;
}

interface Sent {
  answer_id: string;
  question_id: string;
  answer: SwipeAnswer;
  value?: string;
}

interface Done extends Sent {
  pos: number; // 這一輪的第幾題
  fixed: boolean;
}

type Mode = "loading" | "error" | "busy" | "empty" | "ask" | "fix" | "end" | "applying";

export interface QuickLabelProps {
  jobId: string;
  /** 一次問幾題（伺服器上限 60）。 */
  limit?: number;
  onClose: () => void;
  /** 套用修正：與網頁其他地方改字相同（POST /corrections、從受影響的階段重跑、顯示進度）。 */
  onApply: (items: CorrectionIn[]) => Promise<void>;
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(apiUrl(path), init);
  } catch (e) {
    throw new ApiError(0, e instanceof Error ? e.message : String(e));
  }
  if (!res.ok) {
    let body: unknown = null;
    try {
      body = await res.json();
    } catch {
      /* 不是 JSON */
    }
    throw new ApiError(res.status, errorMessage(body, `HTTP ${res.status}`));
  }
  return (await res.json()) as T;
}

const post = (body: unknown): RequestInit => ({ method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

function newId(): string {
  const c = (globalThis as { crypto?: Crypto }).crypto;
  if (c && typeof c.randomUUID === "function") return c.randomUUID();
  return Date.now().toString(36) + Math.random().toString(36).slice(2, 12);
}

/** 裁切圖的寬度（像素）：卡片的寬度 × 螢幕倍率，伺服器另有上限。 */
function cropWidth(): number {
  if (typeof window === "undefined") return 720;
  const css = Math.min(window.innerWidth || 360, 640);
  return Math.max(320, Math.min(1600, Math.round(css * (window.devicePixelRatio || 1))));
}

const FLY_MS = 160;

export function QuickLabel({ jobId, limit = 20, onClose, onApply }: QuickLabelProps) {
  const { t } = useI18n();
  const uid = useId();
  const [mode, setMode] = useState<Mode>("loading");
  const [round, setRound] = useState<LabelQuestion[]>([]);
  const [pos, setPos] = useState(0);
  const [history, setHistory] = useState<Done[]>([]); // 這一輪的回答（復原用）
  const [stats, setStats] = useState({ right: 0, wrong: 0, fixed: 0 });
  const [fixValue, setFixValue] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [unsent, setUnsent] = useState(0);
  const [summary, setSummary] = useState<LabelSummary | null>(null);
  const [drag, setDrag] = useState<{ dx: number; dy: number } | null>(null);
  const [fly, setFly] = useState<{ dx: number; dy: number } | null>(null);
  const outbox = useRef<Sent[]>([]);
  const sending = useRef<Promise<void> | null>(null);
  const dragStart = useRef<{ x: number; y: number; t: number; id: number } | null>(null);
  const cardRef = useRef<HTMLDivElement>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const preloaded = useRef(new Map<string, HTMLImageElement>());
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const q = round[pos] as LabelQuestion | undefined;

  // ---- 送答案（背景；失敗就留著，下一次再送）
  const flush = useCallback((): Promise<void> => {
    const run = async () => {
      while (outbox.current.length) {
        const batch = outbox.current.slice();
        try {
          await call(`/api/jobs/${encodeURIComponent(jobId)}/labels`, post({ answers: batch }));
        } catch {
          if (alive.current) setUnsent(outbox.current.length);
          return;
        }
        const ids = new Set(batch.map((b) => b.answer_id));
        outbox.current = outbox.current.filter((b) => !ids.has(b.answer_id));
        if (alive.current) setUnsent(outbox.current.length);
      }
    };
    const prev = sending.current ?? Promise.resolve();
    const p = prev.then(run);
    sending.current = p;
    void p.finally(() => {
      if (sending.current === p) sending.current = null;
    });
    return p;
  }, [jobId]);

  // ---- 載入一輪題目
  const loadRound = useCallback(async () => {
    setMode("loading");
    setError(null);
    try {
      const r = await call<QueueResponse>(`/api/jobs/${encodeURIComponent(jobId)}/label-queue?limit=${limit}&width=${cropWidth()}`);
      if (!alive.current) return;
      setRound(r.questions);
      setPos(0);
      setHistory([]);
      setMode(r.questions.length ? "ask" : "empty");
    } catch (e) {
      if (!alive.current) return;
      if (e instanceof ApiError && e.status === 409) {
        setMode("busy");
        return;
      }
      setError(e instanceof Error ? e.message : String(e));
      setMode("error");
    }
  }, [jobId, limit]);

  useEffect(() => {
    void loadRound();
  }, [loadRound]);

  useEffect(() => {
    dialogRef.current?.focus();
  }, []);

  // ---- 預先載入下兩題的圖（答完立刻看得到下一張）
  useEffect(() => {
    for (const next of round.slice(pos + 1, pos + 3)) {
      if (preloaded.current.has(next.id) || typeof Image === "undefined") continue;
      const img = new Image();
      img.src = apiUrl(next.image);
      preloaded.current.set(next.id, img);
    }
  }, [round, pos]);

  const loadSummary = useCallback(async () => {
    try {
      await flush();
      const s = await call<LabelSummary>(`/api/jobs/${encodeURIComponent(jobId)}/labels`);
      if (alive.current) setSummary(s);
    } catch (e) {
      if (alive.current) setError(e instanceof Error ? e.message : String(e));
    }
  }, [flush, jobId]);

  // ---- 記下一個答案、換下一題
  const record = useCallback(
    (answer: SwipeAnswer, value?: string) => {
      if (!q) return;
      const v = value != null && value.trim() && value !== q.system_value ? value : undefined;
      const sent: Sent = { answer_id: newId(), question_id: q.id, answer, ...(v != null ? { value: v } : {}) };
      outbox.current.push(sent);
      void flush();
      setHistory((h) => [...h, { ...sent, pos, fixed: v != null }]);
      setStats((s) => ({
        right: s.right + (answer === "right" ? 1 : 0),
        wrong: s.wrong + (answer === "wrong" ? 1 : 0),
        fixed: s.fixed + (v != null ? 1 : 0),
      }));
      setFixValue("");
      setDrag(null);
      setFly(null);
      const next = pos + 1;
      setPos(next);
      if (next >= round.length) {
        setMode("end");
        setSummary(null);
        void loadSummary();
      } else {
        setMode("ask");
      }
    },
    [q, pos, round.length, flush, loadSummary],
  );

  const choose = useCallback(
    (a: SwipeAnswer) => {
      if (mode !== "ask" || !q) return;
      if (a === "wrong") {
        // 錯：文字題可以順手改字（預先填好系統的字）；角色題可以選正確的角色。都可以不改直接下一題
        setFixValue(q.field === "text" ? q.system_value : "");
        setDrag(null);
        setMode("fix");
        return;
      }
      record(a);
    },
    [mode, q, record],
  );

  const undo = useCallback(async () => {
    if (mode === "applying" || mode === "loading") return;
    const last = history[history.length - 1];
    if (!last) return;
    setHistory((h) => h.slice(0, -1));
    setStats((s) => ({
      right: s.right - (last.answer === "right" ? 1 : 0),
      wrong: s.wrong - (last.answer === "wrong" ? 1 : 0),
      fixed: s.fixed - (last.fixed ? 1 : 0),
    }));
    setPos(last.pos);
    setFixValue("");
    setDrag(null);
    setFly(null);
    setMode("ask");
    setSummary(null);
    // 還沒送出的就直接拿掉；送出去的請伺服器復原
    if (sending.current) await sending.current.catch(() => undefined);
    const i = outbox.current.findIndex((s) => s.answer_id === last.answer_id);
    if (i >= 0) {
      outbox.current.splice(i, 1);
      setUnsent(outbox.current.length);
      return;
    }
    try {
      await call(`/api/jobs/${encodeURIComponent(jobId)}/labels/undo`, post({ answer_id: last.answer_id }));
    } catch (e) {
      if (alive.current) setError(e instanceof Error ? e.message : String(e));
    }
  }, [history, jobId, mode]);

  const close = useCallback(() => {
    if (outbox.current.length) void flush();
    onClose();
  }, [flush, onClose]);

  // ---- 鍵盤
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey || e.defaultPrevented) return;
      const tgt = e.target as HTMLElement | null;
      const tag = tgt?.tagName ?? "";
      const typing = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || !!tgt?.isContentEditable;
      if (e.key === "Escape") {
        e.preventDefault();
        if (mode === "fix") setMode("ask");
        else close();
        return;
      }
      if (typing) return;
      const act = keyAction(e.key);
      if (!act) return;
      if (e.key === " " && (tag === "BUTTON" || tag === "A")) return; // 按鈕上的空白鍵就是按那個按鈕
      if (act === "undo") {
        e.preventDefault();
        void undo();
        return;
      }
      e.preventDefault();
      if (mode === "ask" && !fly) choose(act);
    };
    // 捕獲階段：比頁面上其他快捷鍵（例如 ← → 換頁）先處理，處理過就 preventDefault，它們就不會再動作
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [mode, choose, undo, close, fly]);

  useEffect(() => {
    if (mode === "fix" && q?.field === "text") {
      inputRef.current?.focus();
      inputRef.current?.select();
    }
  }, [mode, q]);

  // ---- 滑動
  const onPointerDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (mode !== "ask" || fly) return;
    if (e.pointerType === "mouse" && e.button !== 0) return;
    dragStart.current = { x: e.clientX, y: e.clientY, t: performance.now(), id: e.pointerId };
    e.currentTarget.setPointerCapture?.(e.pointerId);
    setDrag({ dx: 0, dy: 0 });
  };
  const onPointerMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    const s = dragStart.current;
    if (!s || s.id !== e.pointerId) return;
    setDrag({ dx: e.clientX - s.x, dy: e.clientY - s.y });
  };
  const onPointerUp = (e: ReactPointerEvent<HTMLDivElement>) => {
    const s = dragStart.current;
    dragStart.current = null;
    if (!s || s.id !== e.pointerId) return;
    const dx = e.clientX - s.x;
    const dy = e.clientY - s.y;
    const width = cardRef.current?.offsetWidth || 360;
    const a = swipeDecision({ dx, dy, dtMs: performance.now() - s.t, width });
    if (!a || a === "wrong") {
      setDrag(null);
      if (a) choose(a);
      return;
    }
    // 對、跳過：卡片飛出去再換下一題
    setFly({ dx: a === "right" ? width * 1.5 : dx, dy: a === "skip" ? -width * 1.5 : dy });
    window.setTimeout(() => choose(a), FLY_MS);
  };
  const onPointerCancel = () => {
    dragStart.current = null;
    setDrag(null);
  };

  const width = cardRef.current?.offsetWidth || 360;
  const hint = drag ? swipeHint(drag.dx, drag.dy, width) : { answer: null, progress: 0 };
  const cardStyle = fly
    ? { transform: swipeTransform(fly.dx, fly.dy, width), transition: `transform ${FLY_MS}ms ease-in`, opacity: 0 }
    : drag
      ? { transform: swipeTransform(drag.dx, drag.dy, width), transition: "none" }
      : undefined;

  const roleName = (r: string) => t(`ql.role.${r}` as MessageKey);
  const fmtRange = (s?: string) => (s ?? "").replace(/^[a-z_]+:/, "").replace("-", "–");

  const progress = round.length ? t("ql.progress", { n: Math.min(pos + 1, round.length), total: round.length }) : "";

  let body: ReactNode = null;
  if (mode === "loading") {
    body = (
      <div className="ql-center" role="status">
        <span className="spinner spinner--inline" aria-hidden="true" /> {t("ql.loading")}
      </div>
    );
  } else if (mode === "error" || mode === "busy") {
    body = (
      <div className="ql-center" role="alert">
        <p>{mode === "busy" ? t("ql.busy") : t("ql.error", { msg: error ?? "" })}</p>
        <button type="button" className="ql-btn ql-btn--plain" onClick={() => void loadRound()}>
          {t("ql.retry")}
        </button>
      </div>
    );
  } else if (mode === "empty") {
    body = (
      <div className="ql-center">
        <p>{t("ql.empty")}</p>
        <p className="ql-muted">{t("ql.emptyHint")}</p>
        <button type="button" className="ql-btn ql-btn--plain" onClick={close}>
          {t("ql.done")}
        </button>
      </div>
    );
  } else if (mode === "end" || mode === "applying") {
    const pending = summary?.pending ?? [];
    const more = summary?.calibration?.more_answers ?? null;
    body = (
      <div className="ql-end" data-testid="ql-end">
        <h3 className="ql-end__title">{t("ql.doneTitle")}</h3>
        <p className="ql-end__counts" data-testid="ql-counts">
          {t("ql.doneCounts", { right: stats.right, wrong: stats.wrong, fixed: stats.fixed })}
        </p>
        {pending.length > 0 && (
          <>
            <button
              type="button"
              className="ql-btn ql-btn--apply"
              disabled={mode === "applying"}
              data-testid="ql-apply"
              onClick={async () => {
                setMode("applying");
                setError(null);
                try {
                  await onApply(pending);
                  onClose();
                } catch (e) {
                  if (!alive.current) return;
                  setError(t("ql.applyFailed", { msg: e instanceof Error ? e.message : String(e) }));
                  setMode("end");
                }
              }}
            >
              {mode === "applying" ? t("ql.applying") : t("ql.apply", { n: pending.length })}
            </button>
            <p className="ql-muted">{t("ql.applyHint")}</p>
          </>
        )}
        {error && (
          <p className="ql-error" role="alert">
            {error}
          </p>
        )}
        {more != null && <p className="ql-muted" data-testid="ql-calib">{more > 0 ? t("ql.calibMore", { n: more }) : t("ql.calibReady")}</p>}
        {summary && <p className="ql-muted">{summary.consented ? t("ql.savedConsent") : t("ql.saved")}</p>}
        <div className="ql-end__row">
          <button type="button" className="ql-btn ql-btn--plain" disabled={mode === "applying"} onClick={() => void loadRound()}>
            {t("ql.more", { n: limit })}
          </button>
          <button type="button" className="ql-btn ql-btn--plain" disabled={mode === "applying"} onClick={close}>
            {t("ql.done")}
          </button>
        </div>
      </div>
    );
  } else if (q) {
    const isText = q.field === "text";
    const tone = hint.answer ? ` ql-card--${hint.answer}` : "";
    body = (
      <>
        <div
          key={q.id /* 每一題一張新的卡片：在原地出現，不從上一張飛走的位置滑回來 */}
          ref={cardRef}
          className={"ql-card" + tone}
          style={{ ...cardStyle, ["--ql-hint" as string]: String(hint.progress) }}
          data-testid="ql-card"
          data-question={q.id}
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          onPointerCancel={onPointerCancel}
          role="group"
          aria-label={t(`ql.kind.${q.kind}` as MessageKey)}
        >
          {hint.answer && (
            <span className={"ql-stamp ql-stamp--" + hint.answer} aria-hidden="true" style={{ opacity: hint.progress }}>
              {t(`ql.${hint.answer}` as MessageKey)}
            </span>
          )}
          <div className="ql-crop">
            <img key={q.id} src={apiUrl(q.image)} alt={t("ql.imageAlt", { page: q.page })} draggable={false} data-testid="ql-img" />
          </div>
          <div className="ql-meta">
            <span>{t(`ql.kind.${q.kind}` as MessageKey)}</span>
            <span>
              {q.reason.code === "low_confidence"
                ? t("ql.reason.low", { rank: q.reason.rank ?? "?", of: q.reason.of ?? "?" })
                : t("ql.reason.random", { range: fmtRange(q.reason.stratum) })}
            </span>
            <span>{t("ql.confidence", { pct: Math.round(q.confidence * 100) })}</span>
          </div>
          <p className="ql-label">{isText ? t("ql.system") : t("ql.systemRole")}</p>
          <p className={"ql-system" + (isText ? "" : " ql-system--role")} data-testid="ql-system">
            {isText ? q.system_value : roleName(q.system_value)}
          </p>
          <p className="ql-ask">{isText ? t("ql.askText") : t("ql.askRole", { role: roleName(q.system_value) })}</p>
        </div>
        {mode === "fix" && isText && (
          <form
            className="ql-fix"
            onSubmit={(e) => {
              e.preventDefault();
              record("wrong", fixValue);
            }}
          >
            <label htmlFor={uid + "-fix"}>{t("ql.fixLabel")}</label>
            <input
              id={uid + "-fix"}
              ref={inputRef}
              data-testid="ql-fix"
              type="text"
              value={fixValue}
              autoComplete="off"
              autoCorrect="off"
              spellCheck={false}
              onChange={(e) => setFixValue(e.target.value)}
            />
            <p className="ql-muted">{t("ql.fixHint")}</p>
            <div className="ql-fix__row">
              <button type="button" className="ql-btn ql-btn--plain" onClick={() => record("wrong")}>
                {t("ql.fixKeep")}
              </button>
              <button type="submit" className="ql-btn ql-btn--go">
                {t("ql.fixSave")}
              </button>
            </div>
          </form>
        )}
        {mode === "fix" && !isText && (
          <div className="ql-fix" role="group" aria-label={t("ql.rolePick")}>
            <p>{t("ql.rolePick")}</p>
            <div className="ql-roles">
              {(q.choices ?? []).filter((r) => r !== q.system_value).map((r) => (
                <button key={r} type="button" className="ql-btn ql-btn--chip" onClick={() => record("wrong", r)}>
                  {roleName(r)}
                </button>
              ))}
              <button type="button" className="ql-btn ql-btn--chip" onClick={() => record("wrong")}>
                {t("ql.roleUnknown")}
              </button>
            </div>
          </div>
        )}
      </>
    );
  }

  const asking = mode === "ask" && !!q && !fly;
  return createPortal(
    <div className="ql" role="dialog" aria-modal="true" aria-labelledby={uid + "-title"} ref={dialogRef} tabIndex={-1} data-testid="quick-label">
      <div className="ql-top">
        <button type="button" className="ql-icon" aria-label={t("ql.close")} onClick={close}>
          <Close size={20} />
        </button>
        <h2 className="ql-title" id={uid + "-title"}>
          {t("ql.title")}
        </h2>
        <span className="ql-progress" aria-live="polite" data-testid="ql-progress">
          {mode === "ask" || mode === "fix" ? progress : ""}
        </span>
        <button type="button" className="ql-btn ql-btn--plain ql-undo" onClick={() => void undo()} disabled={!history.length || mode === "applying"} title={t("ql.undoHint")}>
          {t("ql.undo")}
        </button>
      </div>
      {unsent > 0 && (
        <p className="ql-warn" role="status">
          {t("ql.sendFailed", { n: unsent })}
        </p>
      )}
      <div className="ql-body">{body}</div>
      {(mode === "ask" || mode === "fix") && q && (
        <>
          <div className="ql-actions">
            <button type="button" className="ql-btn ql-btn--wrong" disabled={!asking} onClick={() => choose("wrong")} data-testid="ql-wrong">
              <span aria-hidden="true">←</span> {t("ql.wrong")}
            </button>
            <button type="button" className="ql-btn ql-btn--skip" disabled={!asking} onClick={() => choose("skip")} data-testid="ql-skip">
              <span aria-hidden="true">↑</span> {t("ql.skip")}
            </button>
            <button type="button" className="ql-btn ql-btn--right" disabled={!asking} onClick={() => choose("right")} data-testid="ql-right">
              {t("ql.right")} <span aria-hidden="true">→</span>
            </button>
          </div>
          <p className="ql-keys">
            <span className="ql-keys--touch">{t("ql.swipeHint")}</span>
            <span className="ql-keys--desk">{t("ql.keys")}</span>
          </p>
        </>
      )}
    </div>,
    document.body,
  );
}

/** 結果畫面上的入口：「快速檢查：幫忙看 20 個最沒把握的地方，約 1 分鐘」。 */
export function QuickLabelEntry({ onOpen, limit = 20 }: { onOpen: () => void; limit?: number }) {
  const { t } = useI18n();
  return (
    <button type="button" className="ql-entry" data-testid="ql-entry" onClick={onOpen}>
      <span className="ql-entry__title">{t("ql.entry")}</span>
      <span className="ql-entry__text">{t("ql.entryHint", { n: limit })}</span>
      <span className="ql-entry__action">{t("ql.entryAction")}</span>
    </button>
  );
}
