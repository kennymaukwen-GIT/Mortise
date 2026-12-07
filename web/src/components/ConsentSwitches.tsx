// 上傳時的三個同意開關（規格 7.7、3.5）：拿去學、保留原檔副本、讓 Claude 看裁切小圖。
// 放在上傳區下方；預設值由 App 依伺服器（是不是擁有者）決定，改過一次就記在這個瀏覽器。
// 區網上傳（不是擁有者）不顯示第三個。每個開關旁邊一個「這是什麼」，說明文字與規格 3.5 的表一致。
import { useId, useState } from "react";
import type { ConsentValue } from "../api/types";
import type { MessageKey } from "../i18n/dict";
import { useI18n } from "../i18n/I18n";
import "./ConsentSwitches.css";

export interface ConsentSwitchesProps {
  value: ConsentValue;
  onChange: (v: ConsentValue) => void;
  /** 擁有者才看得到「讓 Claude 看裁切小圖」。 */
  owner: boolean;
  disabled?: boolean;
}

const ROWS: { key: keyof ConsentValue; label: MessageKey; hint: MessageKey; ownerOnly?: boolean }[] = [
  { key: "learn", label: "consent.learn", hint: "consent.learnHint" },
  { key: "keep_copy", label: "consent.keepCopy", hint: "consent.keepCopyHint" },
  { key: "cloud", label: "consent.cloud", hint: "consent.cloudHint", ownerOnly: true },
];

export function ConsentSwitches({ value, onChange, owner, disabled }: ConsentSwitchesProps) {
  const { t } = useI18n();
  const uid = useId();
  const [open, setOpen] = useState<keyof ConsentValue | null>(null);
  const rows = ROWS.filter((r) => owner || !r.ownerOnly);
  return (
    <section className="consent" aria-labelledby={uid + "-title"} data-testid="consent-switches" data-owner={owner ? "1" : "0"}>
      <h2 className="consent__title" id={uid + "-title"}>
        {t("consent.title")}
      </h2>
      <ul className="consent__list">
        {rows.map((r) => {
          const label = t(r.label);
          const hintId = `${uid}-${r.key}-hint`;
          return (
            <li key={r.key} className="consent__item">
              <div className="consent__row">
                <button
                  type="button"
                  role="switch"
                  aria-checked={value[r.key]}
                  className="consent__switch"
                  disabled={disabled}
                  data-consent={r.key}
                  onClick={() => onChange({ ...value, [r.key]: !value[r.key] })}
                >
                  <span className="consent__label">{label}</span>
                  <span className="consent__track" aria-hidden="true">
                    <span className="consent__knob" />
                  </span>
                </button>
                <button
                  type="button"
                  className="consent__what"
                  aria-expanded={open === r.key}
                  aria-controls={hintId}
                  aria-label={t("consent.what", { name: label })}
                  title={t("consent.what", { name: label })}
                  onClick={() => setOpen((o) => (o === r.key ? null : r.key))}
                >
                  ?
                </button>
              </div>
              <p id={hintId} className="consent__hint" hidden={open !== r.key}>
                {t(r.hint)}
              </p>
            </li>
          );
        })}
      </ul>
      <p className="consent__note">{t("consent.aiNote")}</p>
    </section>
  );
}
