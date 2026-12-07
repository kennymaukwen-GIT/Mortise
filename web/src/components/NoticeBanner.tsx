// 通知橫幅（規格 7.5）：擁有者有未讀通知時，在頂端顯示一條可以關掉的橫幅，點了進學習紀錄頁。
// 地基版沒有通知可讀（GET /api/learn/notices 由上線站做），所以什麼都不顯示；App 已經把它掛在頁首下方。
export interface NoticeBannerProps {
  /** 只有擁有者才會看到通知。 */
  owner: boolean;
  /** 點橫幅：打開學習紀錄頁。 */
  onOpenLearn: () => void;
}

export function NoticeBanner(props: NoticeBannerProps) {
  if (!props.owner) return null;
  return null;
}
