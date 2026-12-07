// 我的檔案（規格 7.2；只有擁有者看得到入口）。
// 地基版只有標題、一句目前的說明與關閉；清單、每份工作的開關、改回規則、刪除由收集站補（GET /api/jobs）。
import { useId } from "react";
import { useI18n } from "../i18n/I18n";
import { Close } from "./Icons";

export interface MyFilesProps {
  onClose: () => void;
  /** 開啟清單裡的一份工作（之後由收集站接上）。 */
  onOpenJob: (jobId: string) => void;
  /** 畫面上正在看的工作，清單裡要標出來。 */
  currentJobId: string | null;
}

export function MyFiles(props: MyFilesProps) {
  const { t } = useI18n();
  const titleId = useId();
  return (
    <div className="page-panel my-files" role="dialog" aria-modal="true" aria-labelledby={titleId} data-testid="my-files">
      <div className="page-panel__head">
        <h1 className="page-panel__title" id={titleId}>
          {t("myfiles.title")}
        </h1>
        <button type="button" className="page-panel__close" onClick={props.onClose}>
          <Close size={18} /> {t("myfiles.close")}
        </button>
      </div>
      <p className="page-panel__empty">{t("myfiles.soon")}</p>
    </div>
  );
}
