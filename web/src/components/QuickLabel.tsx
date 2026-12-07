// 快速檢查：系統挑出最沒把握的地方（加上一些隨機抽查），一題一題問「對／錯」。
// 錯的文字可以順手改；改好的字不會每題都重跑，最後按「套用 N 筆修正」一次從第 3 步重跑。
// 答案存在伺服器的工作目錄（mortise/api/labeling.py），一答就在背景送出；斷線時留在這個瀏覽器（localStorage，依工作分開），
// 連線恢復（online 事件）、按「現在重送」、下一題、或下次打開時再送（同一個編號重送不會重複）。復原也一樣排隊送出。
// 套用：POST /labels/apply，由伺服器在鎖裡算「還沒套用的」（兩個視窗都按也只套用一次，審查 2026-12-06）。
// 上次改好、還沒套用的字：打開時（還沒答題前）與「沒有題目」畫面上方都有「套用」。
// 手勢：往右滑＝對、往左滑＝錯、往上滑＝跳過（lib/swipe.ts）；鍵盤 → ← ↑（或空白鍵）、Z 復原；三個按鈕永遠都在。
// 用滑鼠按的按鈕不拿走焦點、答完把焦點放回對話框：按過「對」再按空白鍵是「跳過」，不會又按一次「對」（審查 2026-12-06）。
import { useCallback, useEffect, useId, useRef, useState, type MouseEvent as ReactMouseEvent, type PointerEvent as ReactPointerEvent, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { ApiError, apiUrl, errorMessage } from "../api/client";
import type { CorrectionIn } from "../api/types";
import type { MessageKey } from "../i18n/dict";
import { useI18n } from "../i18n/I18n";
import { keyAction, releaseVelocity, swipeDecision, swipeHint, swipeTransform, type SwipeAnswer, type SwipePoint } from "../lib/swipe";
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
  /** 改好的字對不到現在的元素（頁面從第 2 步重新處理後找不到那一行）：不會套用，請使用者在結果畫面直接改。 */
  orphaned?: { answer_id: string; question_id: string; field: string; value: string; system_value: string; page: number }[];
  undoable: string | null;
  consented: boolean;
  /** 只算會進到校準的答案（勾了同意的工作）；counted：這份工作算不算進去；noisy：建得出校準表但筆數少。 */
  calibration: { rows: number; more_answers: number; ready?: boolean; noisy?: boolean; counted?: boolean } | null;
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

interface PostResult {
  results?: { answer_id: string; status: string }[];
}

interface UndoResult {
  undone: unknown;
}

interface ApplyResult {
  applied: number;
  orphaned: number;
  status?: { status?: string };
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
  /** 套用修正：與網頁其他地方改字相同的流程（從受影響的階段重跑、顯示進度；state/useController.ts 的 correct）。
   *  send 請伺服器套用（POST /labels/apply），回傳要不要跟著看重跑的進度；items 是畫面上列的那一批（給沒有 send 的舊用法）。 */
  onApply: (items: CorrectionIn[], send: () => Promise<boolean>) => Promise<void>;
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

// ---- 還沒送出的答案與復原：留在這個瀏覽器（依工作分開），下次打開或連線恢復時再送。送到就刪掉；超過 30 天（工作也刪了）就不送。
const UNSENT_PREFIX = "mortise.quickLabel.unsent.";
const UNSENT_MAX_AGE_MS = 30 * 24 * 3600 * 1000;

interface Unsent {
  at: number;
  answers: Sent[];
  undos: string[];
}

function storage(): Storage | null {
  try {
    return typeof window !== "undefined" ? window.localStorage : null;
  } catch {
    return null;
  }
}

export function loadUnsent(jobId: string): Unsent {
  const empty: Unsent = { at: Date.now(), answers: [], undos: [] };
  try {
    const raw = storage()?.getItem(UNSENT_PREFIX + jobId);
    if (!raw) return empty;
    const v = JSON.parse(raw) as Partial<Unsent>;
    if (!v || typeof v.at !== "number" || Date.now() - v.at > UNSENT_MAX_AGE_MS) return empty;
    const answers = Array.isArray(v.answers) ? v.answers.filter((a) => a && typeof a.answer_id === "string" && typeof a.question_id === "string") : [];
    const undos = Array.isArray(v.undos) ? v.undos.filter((u) => typeof u === "string") : [];
    return { at: v.at, answers, undos };
  } catch {
    return empty;
  }
}

function saveUnsent(jobId: string, answers: Sent[], undos: string[]): void {
  const st = storage();
  if (!st) return;
  try {
    if (answers.length || undos.length) st.setItem(UNSENT_PREFIX + jobId, JSON.stringify({ at: Date.now(), answers, undos }));
    else st.removeItem(UNSENT_PREFIX + jobId);
  } catch {
    /* 存不下（例如私密瀏覽）：只留在記憶體 */
  }
}

/** 用滑鼠按的按鈕不拿走焦點（之後的空白鍵是「跳過」，不是再按一次那顆按鈕）；用 Tab 移到按鈕再按空白鍵仍是按那顆按鈕。 */
function keepFocus(e: ReactMouseEvent<HTMLElement>) {
  const b = (e.target as HTMLElement | null)?.closest?.("button");
  if (b) e.preventDefault();
}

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
  const [notice, setNotice] = useState<string | null>(null); // 復原沒有作用、答案被鎖定等提示
  const [before, setBefore] = useState<LabelSummary | null>(null); // 打開時伺服器上的狀態（上次改好、還沒套用的字）
  const outbox = useRef<Sent[]>([]);
  const undos = useRef<string[]>([]); // 要請伺服器復原的答案（送過、但可能沒收到回應的也要；伺服器找不到時回 undone: null）
  const attempted = useRef(new Set<string>()); // 送過的答案（不論有沒有收到回應）
  const confirmed = useRef(new Set<string>()); // 伺服器確定收到的答案
  const sending = useRef<Promise<void> | null>(null);
  const dragStart = useRef<{ x: number; y: number; t: number; id: number; pts: SwipePoint[] } | null>(null);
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
  const modeRef = useRef(mode);
  modeRef.current = mode;

  const msgOf = useCallback((e: unknown) => (e instanceof ApiError && e.status === 0 ? t("ql.offline") : e instanceof Error ? e.message : String(e)), [t]);

  const persist = useCallback(() => {
    saveUnsent(jobId, outbox.current, undos.current);
    if (alive.current) setUnsent(outbox.current.length + undos.current.length);
  }, [jobId]);

  // ---- 送答案與復原（背景；連不上就留著，連線恢復、按「現在重送」、下一題或下次打開時再送）
  const flush = useCallback((): Promise<void> => {
    const base = `/api/jobs/${encodeURIComponent(jobId)}/labels`;
    // 復原先送、答案後送：復原 A1 之後同一題又答了 A2（都還沒送出）時，伺服器上留下的是 A2
    const sendUndo = async (): Promise<boolean> => {
      const id = undos.current[0];
      try {
        const r = await call<UndoResult>(`${base}/undo`, post({ answer_id: id }));
        // 伺服器確定收到過、現在卻找不到：同一題已經在別的視窗重新回答過（後送的為準）
        if (r.undone == null && confirmed.current.has(id) && alive.current) setNotice(t("ql.undoElsewhere"));
      } catch (e) {
        if (!(e instanceof ApiError && (e.status === 404 || e.status === 409 || e.status === 422))) return false;
        if (e.status === 409 && alive.current) setNotice(e.message); // 已經套用（鎖定），不能復原
      }
      confirmed.current.delete(id);
      undos.current = undos.current.filter((u) => u !== id);
      return true;
    };
    const sendAnswers = async (): Promise<boolean> => {
      {
        const batch = outbox.current.slice();
        const ids = new Set(batch.map((b) => b.answer_id));
        for (const id of ids) attempted.current.add(id);
        let res: PostResult;
        try {
          res = await call<PostResult>(base, post({ answers: batch }));
        } catch (e) {
          // 工作已經刪除（404）或資料不對（422）：再送也不會成功，丟掉；其他（斷線、伺服器忙）留著再送
          if (!(e instanceof ApiError && (e.status === 404 || e.status === 422))) return false;
          res = {};
        }
        for (const r of res.results ?? []) {
          if (r.status === "saved" || r.status === "replaced" || r.status === "duplicate") confirmed.current.add(r.answer_id);
          else if (r.status === "locked" && alive.current) setNotice(t("ql.locked"));
        }
        outbox.current = outbox.current.filter((b) => !ids.has(b.answer_id));
        return true;
      }
    };
    const run = async () => {
      for (;;) {
        const step = undos.current.length ? sendUndo : outbox.current.length ? sendAnswers : null;
        if (!step) return;
        const ok = await step();
        persist();
        if (!ok) return;
      }
    };
    const prev = sending.current ?? Promise.resolve();
    const p = prev.then(run);
    sending.current = p;
    void p.finally(() => {
      if (sending.current === p) sending.current = null;
    });
    return p;
  }, [jobId, persist, t]);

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
      setError(msgOf(e));
      setMode("error");
    }
  }, [jobId, limit, msgOf]);

  useEffect(() => {
    void loadRound();
  }, [loadRound]);

  // ---- 打開時：上次沒送出的答案（存在這個瀏覽器）先補送；再看伺服器上有沒有上次改好、還沒套用的字
  useEffect(() => {
    const stored = loadUnsent(jobId);
    outbox.current = [...stored.answers, ...outbox.current.filter((a) => !stored.answers.some((s) => s.answer_id === a.answer_id))];
    undos.current = [...new Set([...stored.undos, ...undos.current])];
    for (const a of stored.answers) attempted.current.add(a.answer_id);
    setUnsent(outbox.current.length + undos.current.length);
    void (async () => {
      if (outbox.current.length || undos.current.length) await flush();
      try {
        const s = await call<LabelSummary>(`/api/jobs/${encodeURIComponent(jobId)}/labels?calibration=false`);
        if (alive.current) setBefore(s);
      } catch {
        /* 只是提示，拿不到就算了 */
      }
    })();
  }, [jobId, flush]);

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
      if (alive.current) {
        setSummary(s);
        setError(null);
      }
    } catch (e) {
      if (alive.current) setError(msgOf(e));
    }
  }, [flush, jobId, msgOf]);

  // ---- 重送：連線恢復時自動、或按「現在重送」；結束畫面順便重新讀統計（「套用」才會出現）
  const resend = useCallback(async () => {
    await flush();
    if (modeRef.current === "end") await loadSummary();
  }, [flush, loadSummary]);

  useEffect(() => {
    const onOnline = () => void resend();
    window.addEventListener("online", onOnline);
    return () => window.removeEventListener("online", onOnline);
  }, [resend]);

  // ---- 套用：先把答案送完，再請伺服器套用（伺服器在鎖裡算要套用哪些，兩個視窗都按也只套用一次）
  const apply = useCallback(
    async (items: CorrectionIn[], back: Mode) => {
      setMode("applying");
      setError(null);
      await flush();
      const left = outbox.current.length + undos.current.length;
      if (left) {
        if (!alive.current) return;
        setError(t("ql.applyUnsent", { n: left }));
        setMode(back);
        return;
      }
      try {
        await onApply(items, async () => {
          const r = await call<ApplyResult>(`/api/jobs/${encodeURIComponent(jobId)}/labels/apply`, { method: "POST" });
          const st = r.status?.status;
          return r.applied > 0 || st === "running" || st === "queued";
        });
        onClose();
      } catch (e) {
        if (!alive.current) return;
        setError(t("ql.applyFailed", { msg: msgOf(e) }));
        setMode(back);
      }
    },
    [flush, jobId, msgOf, onApply, onClose, t],
  );

  // ---- 記下一個答案、換下一題
  const record = useCallback(
    (answer: SwipeAnswer, value?: string) => {
      if (!q) return;
      const v = value != null && value.trim() && value !== q.system_value ? value : undefined;
      const sent: Sent = { answer_id: newId(), question_id: q.id, answer, ...(v != null ? { value: v } : {}) };
      outbox.current.push(sent);
      saveUnsent(jobId, outbox.current, undos.current); // 先存在這個瀏覽器：送出前關掉分頁也不會遺失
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
      setNotice(null);
      setError(null);
      dialogRef.current?.focus({ preventScroll: true }); // 焦點回到對話框（輸入框或按鈕不再拿著焦點）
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
    [q, pos, round.length, flush, loadSummary, jobId],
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
    setNotice(null);
    dialogRef.current?.focus({ preventScroll: true });
    // 從沒送過的就直接拿掉；送過的（就算沒收到回應，伺服器可能已經存了）請伺服器復原——連不上就排隊，之後再送
    if (sending.current) await sending.current.catch(() => undefined);
    const i = outbox.current.findIndex((s) => s.answer_id === last.answer_id);
    if (i >= 0) outbox.current.splice(i, 1);
    if (i < 0 || attempted.current.has(last.answer_id)) undos.current.push(last.answer_id);
    saveUnsent(jobId, outbox.current, undos.current);
    await flush();
  }, [history, mode, jobId, flush]);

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
    const t0 = performance.now();
    dragStart.current = { x: e.clientX, y: e.clientY, t: t0, id: e.pointerId, pts: [{ x: e.clientX, y: e.clientY, t: t0 }] };
    e.currentTarget.setPointerCapture?.(e.pointerId);
    setDrag({ dx: 0, dy: 0 });
  };
  const onPointerMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    const s = dragStart.current;
    if (!s || s.id !== e.pointerId) return;
    s.pts.push({ x: e.clientX, y: e.clientY, t: performance.now() });
    if (s.pts.length > 16) s.pts.splice(0, s.pts.length - 16);
    setDrag({ dx: e.clientX - s.x, dy: e.clientY - s.y });
  };
  const onPointerUp = (e: ReactPointerEvent<HTMLDivElement>) => {
    const s = dragStart.current;
    dragStart.current = null;
    if (!s || s.id !== e.pointerId) return;
    const dx = e.clientX - s.x;
    const dy = e.clientY - s.y;
    const width = cardRef.current?.offsetWidth || 360;
    const now = performance.now();
    s.pts.push({ x: e.clientX, y: e.clientY, t: now });
    // 放手時的速度看最後約 100 毫秒（先按住不動再甩也算；lib/swipe.ts）
    const a = swipeDecision({ dx, dy, dtMs: now - s.t, width, ...releaseVelocity(s.pts) });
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
  } else if (mode === "empty" || (mode === "applying" && round.length === 0)) {
    body = (
      <div className="ql-center">
        <p>{t("ql.empty")}</p>
        <p className="ql-muted">{t("ql.emptyHint")}</p>
        <button type="button" className="ql-btn ql-btn--plain" onClick={close}>
          {t("ql.done")}
        </button>
      </div>
    );
  } else if (mode === "end" || (mode === "applying" && round.length > 0 && pos >= round.length)) {
    const pending = summary?.pending ?? [];
    const orphaned = summary?.orphaned?.length ?? 0;
    const cal = summary?.calibration ?? null;
    // 校正信心值的提示只算會進到校準的答案（勾了同意的工作）；沒勾同意的工作，答案不會算進去
    const calText = !summary
      ? null
      : !summary.consented
        ? t("ql.calibNotCounted")
        : cal
          ? cal.ready
            ? cal.noisy
              ? t("ql.calibNoisy")
              : t("ql.calibReady")
            : t("ql.calibMore", { n: cal.more_answers })
          : null;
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
              onClick={() => void apply(pending, "end")}
            >
              {mode === "applying" ? t("ql.applying") : t("ql.apply", { n: pending.length })}
            </button>
            <p className="ql-muted">{t("ql.applyHint")}</p>
          </>
        )}
        {orphaned > 0 && (
          <p className="ql-muted" data-testid="ql-orphaned">
            {t("ql.orphaned", { n: orphaned })}
          </p>
        )}
        {error && (
          <p className="ql-error" role="alert">
            {error}
          </p>
        )}
        {calText && (
          <p className="ql-muted" data-testid="ql-calib">
            {calText}
          </p>
        )}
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
              maxLength={2000}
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
  // 上次改好、還沒套用的字：這一輪還沒答題前（與「沒有題目」畫面）在上方提示並可以直接套用；答了之後在結束畫面一起套用
  const prevPending = before?.pending ?? [];
  const prevOrphaned = before?.orphaned?.length ?? 0;
  const startMode = mode === "ask" || mode === "empty" || (mode === "applying" && pos < round.length);
  const showBefore = startMode && history.length === 0 && (prevPending.length > 0 || prevOrphaned > 0);
  return createPortal(
    <div
      className="ql"
      role="dialog"
      aria-modal="true"
      aria-labelledby={uid + "-title"}
      ref={dialogRef}
      tabIndex={-1}
      data-testid="quick-label"
      onMouseDown={keepFocus}
    >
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
        <p className="ql-warn ql-warn--row" role="status" data-testid="ql-unsent">
          <span>{t("ql.sendFailed", { n: unsent })}</span>
          <button type="button" className="ql-btn ql-btn--plain ql-btn--small" onClick={() => void resend()}>
            {t("ql.resend")}
          </button>
        </p>
      )}
      {notice && (
        <p className="ql-warn" role="status" data-testid="ql-notice">
          {notice}
        </p>
      )}
      {showBefore && (
        <div className="ql-warn ql-warn--row" data-testid="ql-before">
          {prevPending.length > 0 && (
            <>
              <span>{t("ql.pendingBefore", { n: prevPending.length })}</span>
              <button
                type="button"
                className="ql-btn ql-btn--apply ql-btn--small"
                disabled={mode === "applying"}
                data-testid="ql-apply-before"
                onClick={() => void apply(prevPending, mode === "empty" ? "empty" : "ask")}
              >
                {mode === "applying" ? t("ql.applying") : t("ql.apply", { n: prevPending.length })}
              </button>
            </>
          )}
          {prevOrphaned > 0 && <span>{t("ql.orphaned", { n: prevOrphaned })}</span>}
          {error && (
            <span className="ql-error" role="alert">
              {error}
            </span>
          )}
        </div>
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

/** 結果畫面上的入口：「快速檢查：幫忙看 20 個最沒把握的地方，約 1 分鐘」。
 *  給了 jobId 時，問一次伺服器有沒有上次改好、還沒套用的字，有就加一句「還有 N 筆改好的字沒套用」（refresh 變了就再問一次）。 */
export function QuickLabelEntry({ onOpen, limit = 20, jobId, refresh }: { onOpen: () => void; limit?: number; jobId?: string | null; refresh?: unknown }) {
  const { t } = useI18n();
  const [pending, setPending] = useState(0);
  useEffect(() => {
    if (!jobId) return;
    let live = true;
    call<LabelSummary>(`/api/jobs/${encodeURIComponent(jobId)}/labels?calibration=false`)
      .then((s) => live && setPending(s.pending?.length ?? 0))
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [jobId, refresh]);
  return (
    <button type="button" className="ql-entry" data-testid="ql-entry" onClick={onOpen}>
      <span className="ql-entry__title">{t("ql.entry")}</span>
      <span className="ql-entry__text">
        {t("ql.entryHint", { n: limit })}
        {pending > 0 && (
          <span className="ql-entry__pending" data-testid="ql-entry-pending">
            {" · "}
            {t("ql.entryPending", { n: pending })}
          </span>
        )}
      </span>
      <span className="ql-entry__action">{t("ql.entryAction")}</span>
    </button>
  );
}
