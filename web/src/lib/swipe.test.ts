import { keyAction, SWIPE_DEFAULTS, swipeDecision, swipeHint, swipeTransform } from "./swipe";

describe("swipeDecision（放開手指時的答案）", () => {
  const W = 360;

  it("拖超過卡片寬度的 30% 才算數：右是對、左是錯、上是跳過", () => {
    expect(swipeDecision({ dx: 0.31 * W, dy: 10, dtMs: 800, width: W })).toBe("right");
    expect(swipeDecision({ dx: -0.31 * W, dy: -10, dtMs: 800, width: W })).toBe("wrong");
    expect(swipeDecision({ dx: 12, dy: -0.31 * W, dtMs: 800, width: W })).toBe("skip");
    expect(swipeDecision({ dx: 0.29 * W, dy: 0, dtMs: 800, width: W })).toBeNull();
    expect(swipeDecision({ dx: 0, dy: -0.29 * W, dtMs: 800, width: W })).toBeNull();
  });

  it("往下拖不代表任何答案", () => {
    expect(swipeDecision({ dx: 5, dy: 0.8 * W, dtMs: 300, width: W })).toBeNull();
  });

  it("快速一甩：距離不到 30% 但速度夠快也算數；太短的移動（輕點）不算", () => {
    expect(swipeDecision({ dx: 60, dy: 4, dtMs: 80, width: W })).toBe("right"); // 0.75 px/ms
    expect(swipeDecision({ dx: -60, dy: 4, dtMs: 80, width: W })).toBe("wrong");
    expect(swipeDecision({ dx: 60, dy: 4, dtMs: 200, width: W })).toBeNull(); // 0.3 px/ms：太慢
    expect(swipeDecision({ dx: 20, dy: 0, dtMs: 10, width: W })).toBeNull(); // 2 px/ms 但只動 20 px
    expect(swipeDecision({ dx: 0, dy: 0, dtMs: 50, width: W })).toBeNull();
  });

  it("斜著拖時看移動較多的方向", () => {
    expect(swipeDecision({ dx: 150, dy: -120, dtMs: 500, width: W })).toBe("right");
    expect(swipeDecision({ dx: 100, dy: -140, dtMs: 500, width: W })).toBe("skip");
  });

  it("門檻可以調整", () => {
    const p = { ...SWIPE_DEFAULTS, distanceShare: 0.5 };
    expect(swipeDecision({ dx: 0.4 * W, dy: 0, dtMs: 800, width: W }, p)).toBeNull();
    expect(swipeDecision({ dx: 0.51 * W, dy: 0, dtMs: 800, width: W }, p)).toBe("right");
  });
});

describe("swipeHint 與 swipeTransform（拖動中的提示）", () => {
  it("進度是拖到門檻的幾成，最多 1", () => {
    expect(swipeHint(54, 0, 360)).toEqual({ answer: "right", progress: 0.5 });
    expect(swipeHint(-500, 0, 360)).toEqual({ answer: "wrong", progress: 1 });
    expect(swipeHint(0, -54, 360)).toEqual({ answer: "skip", progress: 0.5 });
    expect(swipeHint(0, 0, 360)).toEqual({ answer: null, progress: 0 });
  });

  it("往左右拖會傾斜，最多 12 度", () => {
    expect(swipeTransform(0, 0, 360)).toBe("translate(0px, 0px) rotate(0.00deg)");
    expect(swipeTransform(1000, 0, 360)).toContain("rotate(12.00deg)");
    expect(swipeTransform(-1000, 0, 360)).toContain("rotate(-12.00deg)");
  });
});

describe("keyAction（鍵盤）", () => {
  it("→ 對、← 錯、↑ 或空白鍵 跳過、Z 復原", () => {
    expect(keyAction("ArrowRight")).toBe("right");
    expect(keyAction("ArrowLeft")).toBe("wrong");
    expect(keyAction("ArrowUp")).toBe("skip");
    expect(keyAction(" ")).toBe("skip");
    expect(keyAction("z")).toBe("undo");
    expect(keyAction("Z")).toBe("undo");
    expect(keyAction("Enter")).toBeNull();
    expect(keyAction("ArrowDown")).toBeNull();
  });
});
