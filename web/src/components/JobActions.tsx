// 有工作載入時，舞台上方固定顯示的動作列（規格 7.3）：左邊檔名，右邊「換一份檔案」「重新開始」「刪除」，
// 擁有者而且這份工作用了學出來的模型時多一個「改回規則」。刪除與改回規則都先問一次。
// 「檔案」選單裡原本的項目照樣保留（鍵盤與螢幕報讀器的使用者已經習慣）。
import { useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode, type RefObject } from "react";
import { revertToRules } from "../api/myFiles";
import type { LearnedModel } from "../api/types";
import { useI18n } from "../i18n/I18n";
import "./JobActions.css";

export interface JobActionsProps {
  jobId: string;
  filename: string | null;
  owner: boolean;
  learnedModels: LearnedModel[];
  /** 換一份檔案（打開選檔視窗）。 */
  onReplace: () => void;
  /** 重新開始：回到空白畫面（伺服器上的工作留著）。 */
  onRestart: () => void;
  /** 確認後從伺服器刪除。 */
  onDelete: () => void;
  /** 「改回規則」送出之後：伺服器從第 5 步重跑，畫面要跟著進度。 */
  onRestarted: () => void;
  /** 上傳或轉檔中：「換一份檔案」「重新開始」暫時不能按（刪除可以）。 */
  busy?: boolean;
}

type P = { size?: number };
const svg = (size = 20) => ({ width: size, height: size, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", strokeWidth: 1.8, strokeLinecap: "round" as const, strokeLinejoin: "round" as const, "aria-hidden": true, focusable: false });
const FileIcon = ({ size }: P) => (
  <svg {...svg(size)}>
    <path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z" />
    <path d="M14 3v5h5M9 14.5h6M12 11.5v6" />
  </svg>
);
const RestartIcon = ({ size }: P) => (
  <svg {...svg(size)}>
    <path d="M4 12a8 8 0 1 0 2.4-5.7" />
    <path d="M4 4.5v4.5h4.5" />
  </svg>
);
const TrashIcon = ({ size }: P) => (
  <svg {...svg(size)}>
    <path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3" />
  </svg>
);
const RulesIcon = ({ size }: P) => (
  <svg {...svg(size)}>
    <path d="M5 6h14M5 12h9M5 18h6" />
    <path d="M16.5 15.5 19 18l-2.5 2.5" />
  </svg>
);

interface AskProps {
  title: string;
  body: string;
  confirm: string;
  danger?: boolean;
  error?: string | null;
  sending?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}

/** 確認框：一開始焦點在「取消」，Esc 等於取消，Tab 只在框裡轉。 */
function Ask({ title, body, confirm, danger, error, sending, onConfirm, onCancel }: AskProps) {
  const { t } = useI18n();
  const uid = useId();
  const cancel = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => cancel.current?.focus(), []);
  const onKeyDown = (e: KeyboardEvent) => {
    if (e.key === "Escape") {
      e.stopPropagation();
      onCancel();
      return;
    }
    if (e.key !== "Tab" || !panel.current) return;
    const items = Array.from(panel.current.querySelectorAll<HTMLElement>("button:not([disabled])"));
    if (!items.length) return;
    const first = items[0];
    const last = items[items.length - 1];
    if (e.shiftKey && document.activeElement === first) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first.focus();
    }
  };
  return (
    <div className="jobbar-ask" onPointerDown={(e) => e.target === e.currentTarget && onCancel()}>
      <div ref={panel} className="dialog jobbar-ask__panel" role="alertdialog" aria-modal="true" aria-labelledby={uid + "-t"} aria-describedby={uid + "-b"} onKeyDown={onKeyDown}>
        <h2 className="jobbar-ask__title" id={uid + "-t"}>
          {title}
        </h2>
        <p className="jobbar-ask__body" id={uid + "-b"}>
          {body}
        </p>
        {error && (
          <p className="jobbar-ask__error" role="alert">
            {error}
          </p>
        )}
        <div className="jobbar-ask__actions">
          <button ref={cancel} type="button" className="btn btn--outline" onClick={onCancel}>
            {t("jobbar.cancel")}
          </button>
          <button type="button" className={"btn " + (danger ? "jobbar-ask__danger" : "btn--primary")} onClick={onConfirm} disabled={sending} data-testid="jobbar-confirm">
            {confirm}
          </button>
        </div>
      </div>
    </div>
  );
}

function Btn({ icon, label, onClick, disabled, danger, btnRef, testId }: { icon: ReactNode; label: string; onClick: () => void; disabled?: boolean; danger?: boolean; btnRef?: RefObject<HTMLButtonElement | null>; testId: string }) {
  return (
    <button ref={btnRef} type="button" className={"jobbar__btn" + (danger ? " jobbar__btn--danger" : "")} onClick={onClick} disabled={disabled} data-testid={testId}>
      {icon}
      <span className="jobbar__btn-text">{label}</span>
    </button>
  );
}

export function JobActions(p: JobActionsProps) {
  const { t } = useI18n();
  const [ask, setAsk] = useState<null | "delete" | "rules">(null);
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const delBtn = useRef<HTMLButtonElement>(null);
  const rulesBtn = useRef<HTMLButtonElement>(null);
  const name = p.filename || p.jobId;
  const canUseRules = p.owner && p.learnedModels.length > 0;

  // 換了一份工作：先前沒回答的問題作廢。
  useEffect(() => {
    setAsk(null);
    setError(null);
  }, [p.jobId]);

  const close = () => {
    const back = ask === "rules" ? rulesBtn : delBtn;
    setAsk(null);
    setError(null);
    back.current?.focus();
  };

  const revertNow = async () => {
    setSending(true);
    setError(null);
    try {
      await revertToRules(p.jobId);
      setAsk(null);
      p.onRestarted();
    } catch (e) {
      setError(t("jobbar.useRulesFailed", { msg: e instanceof Error ? e.message : String(e) }));
    } finally {
      setSending(false);
    }
  };

  return (
    <div className="jobbar-wrap">
      <div className="jobbar" role="group" aria-label={t("jobbar.label")} data-testid="job-actions">
        <span className="jobbar__name" title={name} data-testid="jobbar-name">
          {name}
        </span>
        <div className="jobbar__buttons">
          <Btn icon={<FileIcon />} label={t("jobbar.replace")} onClick={p.onReplace} disabled={p.busy} testId="jobbar-replace" />
          <Btn icon={<RestartIcon />} label={t("jobbar.restart")} onClick={p.onRestart} disabled={p.busy} testId="jobbar-restart" />
          {canUseRules && <Btn icon={<RulesIcon />} label={t("jobbar.useRules")} onClick={() => setAsk("rules")} btnRef={rulesBtn} testId="jobbar-rules" />}
          <Btn icon={<TrashIcon />} label={t("jobbar.delete")} onClick={() => setAsk("delete")} danger btnRef={delBtn} testId="jobbar-delete" />
        </div>
      </div>
      {ask === "delete" && (
        <Ask
          title={t("jobbar.deleteTitle", { name })}
          body={t("jobbar.deleteBody")}
          confirm={t("jobbar.deleteConfirm")}
          danger
          onCancel={close}
          onConfirm={() => {
            setAsk(null);
            p.onDelete();
          }}
        />
      )}
      {ask === "rules" && (
        <Ask
          title={t("jobbar.useRulesTitle")}
          body={t("jobbar.useRulesBody")}
          confirm={t("jobbar.useRulesConfirm")}
          error={error}
          sending={sending}
          onCancel={close}
          onConfirm={() => void revertNow()}
        />
      )}
    </div>
  );
}
