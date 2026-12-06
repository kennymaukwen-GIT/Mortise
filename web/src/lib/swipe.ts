// 快速檢查的滑動手勢：卡片跟著手指走，放開時決定是「對」（往右）、「錯」（往左）、「跳過」（往上），或彈回原位。
// 純函數，方便測試；畫面在 components/QuickLabel.tsx。

export type SwipeAnswer = "right" | "wrong" | "skip";

export interface SwipeParams {
  /** 拖超過卡片寬度的這個比例就算數（0 到 1）。 */
  distanceShare: number;
  /** 放開時速度超過這個值（像素／毫秒）也算數（快速一甩）。 */
  flingSpeed: number;
  /** 快速一甩至少要移動這麼多像素（避免手指輕點被當成滑動）。 */
  flingMinPx: number;
}

export const SWIPE_DEFAULTS: SwipeParams = { distanceShare: 0.3, flingSpeed: 0.6, flingMinPx: 24 };

export interface SwipeMove {
  dx: number; // 往右為正（像素）
  dy: number; // 往下為正（像素）
  dtMs: number; // 從按下到放開的時間（毫秒）
  width: number; // 卡片寬度（像素）
}

/** 主要的方向：橫向移動較多就看左右，否則看上下；往下不代表任何答案。 */
function direction(dx: number, dy: number): SwipeAnswer | null {
  if (Math.abs(dx) >= Math.abs(dy)) return dx > 0 ? "right" : dx < 0 ? "wrong" : null;
  return dy < 0 ? "skip" : null;
}

/** 放開手指時的決定：拖得夠遠（超過寬度的 30%）或甩得夠快就是那個方向的答案，否則 null（彈回）。 */
export function swipeDecision(m: SwipeMove, p: SwipeParams = SWIPE_DEFAULTS): SwipeAnswer | null {
  const dir = direction(m.dx, m.dy);
  if (!dir) return null;
  const dist = dir === "skip" ? -m.dy : Math.abs(m.dx);
  if (dist >= p.distanceShare * Math.max(1, m.width)) return dir;
  const speed = dist / Math.max(1, m.dtMs);
  if (dist >= p.flingMinPx && speed >= p.flingSpeed) return dir;
  return null;
}

/** 拖動中的提示：往哪個答案、拖到門檻的幾成（0 到 1，到 1 表示放開就算數）。卡片的顏色跟著變。 */
export function swipeHint(dx: number, dy: number, width: number, p: SwipeParams = SWIPE_DEFAULTS): { answer: SwipeAnswer | null; progress: number } {
  const dir = direction(dx, dy);
  if (!dir) return { answer: null, progress: 0 };
  const dist = dir === "skip" ? -dy : Math.abs(dx);
  return { answer: dir, progress: Math.max(0, Math.min(1, dist / (p.distanceShare * Math.max(1, width)))) };
}

/** 卡片跟著手指時的位移與旋轉（往左右拖會微微傾斜，最多 12 度）。 */
export function swipeTransform(dx: number, dy: number, width: number): string {
  const deg = Math.max(-12, Math.min(12, (dx / Math.max(1, width)) * 20));
  return `translate(${Math.round(dx)}px, ${Math.round(Math.min(dy, 40))}px) rotate(${deg.toFixed(2)}deg)`;
}

/** 鍵盤：→ 對、← 錯、↑ 或空白鍵 跳過、Z 復原。其他鍵回 null。 */
export function keyAction(key: string): SwipeAnswer | "undo" | null {
  switch (key) {
    case "ArrowRight":
      return "right";
    case "ArrowLeft":
      return "wrong";
    case "ArrowUp":
    case " ":
    case "Spacebar":
      return "skip";
    case "z":
    case "Z":
      return "undo";
    default:
      return null;
  }
}
