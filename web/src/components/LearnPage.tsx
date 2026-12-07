// 學習紀錄頁（規格 7.1；只有擁有者看得到入口）。
// 地基版只有標題、沒有資料時的說明、「什麼會離開這台電腦」的那一句與關閉；狀態表、退回、時間軸等由上線站補。
import { useId } from "react";
import { useI18n } from "../i18n/I18n";
import { Close } from "./Icons";

export interface LearnPageProps {
  onClose: () => void;
}

export function LearnPage(props: LearnPageProps) {
  const { t } = useI18n();
  const titleId = useId();
  return (
    <div className="page-panel learn-page" role="dialog" aria-modal="true" aria-labelledby={titleId} data-testid="learn-page">
      <div className="page-panel__head">
        <h1 className="page-panel__title" id={titleId}>
          {t("learn.title")}
        </h1>
        <button type="button" className="page-panel__close" onClick={props.onClose}>
          <Close size={18} /> {t("learn.close")}
        </button>
      </div>
      <p className="page-panel__empty" data-testid="learn-empty">
        {t("learn.empty")}
      </p>
      <p className="page-panel__note">{t("learn.aiNote")}</p>
    </div>
  );
}
