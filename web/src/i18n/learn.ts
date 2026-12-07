// 學習紀錄頁與通知橫幅的介面文字（規格第 7 節；前綴只用 learn.、notice.）。由 dict.ts 併進總字典。
export const learnEn = {
  "learn.menu": "Learning record",
  "learn.title": "Learning record",
  "learn.empty": "No learning record yet. Keep using Mortise as usual and fix what is wrong; it starts sorting things out at night.",
  "learn.aiNote": "When Claude is on for converting, page images are sent to Claude to judge layout and text; that is part of converting and does not depend on “Use it to learn”. To keep everything on this computer, start Mortise with MORTISE_AI=off.",
  "learn.close": "Close",
} as const;

export const learnZh: Record<keyof typeof learnEn, string> = {
  "learn.menu": "學習紀錄",
  "learn.title": "學習紀錄",
  "learn.empty": "還沒有學習紀錄。照常使用、看到錯就改，夜裡會開始整理。",
  "learn.aiNote": "轉檔本身開著 Claude 時，會把頁面圖送給 Claude 判斷版面與文字；這是轉檔功能的一部分，跟「拿去學」無關。想要任何東西都不離開這台電腦：啟動前設定 MORTISE_AI=off。",
  "learn.close": "關閉",
};
