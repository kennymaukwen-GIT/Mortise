import { keyAction, releaseVelocity, SWIPE_DEFAULTS, swipeDecision, swipeHint, swipeTransform, type SwipePoint } from "./swipe";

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

  it("先按住不動、再快速一甩也算數（看放手前的速度，不是從按下到放開的平均）", () => {
    // 停 150 ms，再在 80 ms 內甩 25% 卡寬：平均 0.39 px/ms（不夠），放手時約 1.1 px/ms
    const pts: SwipePoint[] = [{ x: 0, y: 0, t: 0 }, { x: 1, y: 0, t: 150 }];
    for (let i = 1; i <= 4; i++) pts.push({ x: 1 + (0.25 * W * i) / 4, y: 1, t: 150 + 20 * i });
    const last = pts[pts.length - 1];
    const v = releaseVelocity(pts);
    expect(v.vx).toBeGreaterThan(1);
    expect(swipeDecision({ dx: last.x, dy: last.y, dtMs: last.t, width: W })).toBeNull(); // 只看平均：彈回（修正前的行為）
    expect(swipeDecision({ dx: last.x, dy: last.y, dtMs: last.t, width: W, ...v })).toBe("right");
    // 停 250 ms 再甩 15%（54 px，60 ms）也算
    const p2: SwipePoint[] = [{ x: 0, y: 0, t: 0 }, { x: 0, y: -1, t: 250 }, { x: 0, y: -27, t: 280 }, { x: 0, y: -54, t: 310 }];
    expect(swipeDecision({ dx: 0, dy: -54, dtMs: 310, width: W, ...releaseVelocity(p2) })).toBe("skip");
  });

  it("放手前往回收、或甩得太短，都不算", () => {
    // 往右拖 80 px 後慢慢收回：放手時的速度往左，不算「對」也不算「錯」
    const back: SwipePoint[] = [{ x: 0, y: 0, t: 0 }, { x: 80, y: 0, t: 400 }, { x: 70, y: 0, t: 460 }, { x: 60, y: 0, t: 520 }];
    const v = releaseVelocity(back);
    expect(v.vx).toBeLessThan(0);
    expect(swipeDecision({ dx: 60, dy: 0, dtMs: 520, width: W, ...v })).toBeNull();
    // 很快但只動 20 px（輕點）
    expect(swipeDecision({ dx: 20, dy: 0, dtMs: 300, width: W, vx: 3, vy: 0 })).toBeNull();
    expect(releaseVelocity([{ x: 5, y: 5, t: 9 }])).toEqual({ vx: 0, vy: 0 });
  });

  it("放手那一點緊跟在最後一次移動之後（同一個位置）不攤薄速度；停住一陣子才放手就不算甩", () => {
    const fling: SwipePoint[] = [{ x: 0, y: 0, t: 0 }, { x: 30, y: 0, t: 175 }, { x: 60, y: 0, t: 200 }, { x: 90, y: 0, t: 225 }];
    const v1 = releaseVelocity([...fling, { x: 90, y: 0, t: 250 }]); // 觸控事件 25 ms 後放手
    expect(v1.vx).toBeCloseTo(60 / 50, 5);
    expect(swipeDecision({ dx: 90, dy: 0, dtMs: 250, width: W, ...v1 })).toBe("right");
    const v2 = releaseVelocity([...fling, { x: 90, y: 0, t: 600 }]); // 停住快 0.4 秒才放手
    expect(v2.vx).toBe(0);
    expect(swipeDecision({ dx: 90, dy: 0, dtMs: 600, width: W, ...v2 })).toBeNull();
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
