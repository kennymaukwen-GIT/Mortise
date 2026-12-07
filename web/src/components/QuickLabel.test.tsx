// 快速檢查：三個按鈕與鍵盤都能答題、錯的文字題可以順手改字、Z 復原、答案在背景送出（重送不重複由伺服器處理）、
// 結束畫面的統計與「套用 N 筆修正」。伺服器用假的 fetch 代替（只回這幾個端點）。
// 審查 2026-12-06 的情境：回應在路上斷掉後復原、按過「對」再按空白鍵、斷線時的答案留在瀏覽器並在連線恢復時補送、
// 上次改好還沒套用的字、套用走 /labels/apply、別的視窗回答過的復原提示、沒勾同意時的校正提示。
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { CorrectionIn } from "../api/types";
import { I18nProvider } from "../i18n/I18n";
import { loadUnsent, QuickLabel, QuickLabelEntry, type LabelQuestion } from "./QuickLabel";

const q = (n: number, field: "text" | "role" = "text", value = `虛構第 ${n} 行`): LabelQuestion => ({
  id: `q-${String(n).padStart(12, "0")}`,
  kind: field === "text" ? "text_line" : "role",
  page: 1,
  page_index: 0,
  element_id: field === "text" ? `p001-t-0000000${n}` : `p001-p-0000000${n}`,
  field,
  target_stage: field === "text" ? 3 : 4,
  box: [0.1, 0.1, 0.9, 0.15],
  system_value: value,
  confidence: 0.4 + n / 100,
  reason: n === 2 ? { code: "random_check", stratum: "0.85-0.95" } : { code: "low_confidence", rank: n, of: 30 },
  sampling: { method: n === 2 ? "stratified" : "uncertain" },
  choices: field === "role" ? ["title", "subtitle", "body", "caption"] : null,
  image: `/api/jobs/J1/pages/1/crop?box=0.1,0.1,0.9,0.15&width=720&n=${n}`,
});

interface Posted {
  answer_id: string;
  question_id: string;
  answer: string;
  value?: string;
}

interface ServerOpts {
  consented?: boolean;
  /** 伺服器上已經有的答案（例如上次改好、還沒套用的字）。 */
  answers?: Posted[];
  /** 這些題目以外的元素（上次的題目）：給上次的答案對元素用。 */
  extra?: LabelQuestion[];
}

/** 假的伺服器。offline：連不上（fetch 丟出 TypeError，像瀏覽器斷線）；loseResponse：下一次 POST /labels 存下了，但回應在路上斷掉。 */
function fakeServer(questions: LabelQuestion[], opts: ServerOpts = {}) {
  const answers: Posted[] = [...(opts.answers ?? [])];
  const undone: string[] = [];
  const calls: string[] = [];
  const appliedKeys = new Set<string>();
  const net = { offline: false, loseResponse: false };
  const all = [...questions, ...(opts.extra ?? [])];
  const pendingOf = (): CorrectionIn[] =>
    answers
      .filter((a) => a.answer === "wrong" && a.value && !appliedKeys.has(a.answer_id))
      .map((a) => ({ field: "text", value: a.value, element_id: all.find((x) => x.id === a.question_id)!.element_id, page: 1 }));
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const path = url.split("?")[0];
    const method = init?.method ?? "GET";
    calls.push(`${method} ${url}`);
    if (net.offline) throw new TypeError("Failed to fetch");
    const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
    if (path.endsWith("/label-queue")) return json({ questions, candidates: questions.length, open: questions.length });
    if (path.endsWith("/labels/undo")) {
      const id = JSON.parse(String(init?.body)).answer_id as string;
      undone.push(id);
      const i = answers.findIndex((a) => a.answer_id === id);
      if (i < 0) return json({ undone: null, question: null });
      answers.splice(i, 1);
      return json({ undone: { answer_id: id }, question: null });
    }
    if (path.endsWith("/labels/apply")) {
      const pend = pendingOf();
      for (const a of answers) if (a.answer === "wrong" && a.value) appliedKeys.add(a.answer_id);
      return json({ applied: pend.length, orphaned: 0, status: { status: pend.length ? "running" : "done" } }, 202);
    }
    if (path.endsWith("/labels") && method === "POST") {
      const batch = JSON.parse(String(init?.body)).answers as Posted[];
      const results = batch.map((a) => {
        if (answers.some((x) => x.answer_id === a.answer_id)) return { answer_id: a.answer_id, status: "duplicate" };
        const prev = answers.findIndex((x) => x.question_id === a.question_id);
        if (prev >= 0) answers.splice(prev, 1);
        answers.push(a);
        return { answer_id: a.answer_id, status: prev >= 0 ? "replaced" : "saved" };
      });
      if (net.loseResponse) {
        net.loseResponse = false;
        throw new TypeError("Failed to fetch"); // 伺服器存下了，回應沒有回來
      }
      return json({ results });
    }
    if (path.endsWith("/labels")) {
      const pending = pendingOf();
      return json({
        answered: answers.filter((a) => a.answer !== "skip").length,
        right: answers.filter((a) => a.answer === "right").length,
        wrong: answers.filter((a) => a.answer === "wrong").length,
        fixed: pending.length,
        skipped: answers.filter((a) => a.answer === "skip").length,
        pending,
        applied: appliedKeys.size,
        orphaned: [],
        undoable: null,
        consented: opts.consented ?? true,
        calibration: url.includes("calibration=false") ? null : { rows: 3, more_answers: 157, ready: false, counted: opts.consented ?? true },
      });
    }
    return json({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { answers, undone, calls, net };
}

function show(questions: LabelQuestion[], lang: "en" | "zh-Hant" = "zh-Hant", opts: ServerOpts = {}) {
  const server = fakeServer(questions, opts);
  const onClose = vi.fn();
  const applied: CorrectionIn[][] = [];
  const sends: boolean[] = [];
  // 和網頁一樣：有 send 就請伺服器套用（POST /labels/apply），沒有才自己送 /corrections
  const onApply = vi.fn(async (items: CorrectionIn[], send?: () => Promise<boolean>) => {
    applied.push(items);
    if (send) sends.push(await send());
  });
  const utils = render(
    <I18nProvider lang={lang}>
      <QuickLabel jobId="J1" limit={questions.length} onClose={onClose} onApply={onApply} />
    </I18nProvider>,
  );
  return { ...server, onClose, onApply, applied, sends, utils };
}

const progress = () => screen.getByTestId("ql-progress").textContent;
const key = (k: string) => act(() => void fireEvent.keyDown(document.body, { key: k }));

afterEach(() => {
  vi.unstubAllGlobals();
  window.localStorage.clear();
});

describe("QuickLabel（快速檢查）", () => {
  it("按鈕：對、跳過、錯（改字），進度與送出的答案", async () => {
    const s = show([q(1), q(2), q(3)]);
    expect(await screen.findByTestId("ql-system")).toHaveTextContent("虛構第 1 行");
    expect(progress()).toBe("1 / 3");
    for (const id of ["ql-wrong", "ql-skip", "ql-right"]) expect(screen.getByTestId(id).tagName).toBe("BUTTON");
    expect(screen.getByText("最沒把握的第 1 名（共 30 個）")).toBeInTheDocument();
    expect(screen.getByRole("img")).toHaveAttribute("src", expect.stringContaining("/crop?box="));

    fireEvent.click(screen.getByTestId("ql-right"));
    expect(progress()).toBe("2 / 3");
    expect(screen.getByText("隨機抽查（信心值 0.85–0.95）")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("ql-skip"));
    expect(progress()).toBe("3 / 3");

    // 錯：輸入框預先填好系統的字，改了再按下一題
    fireEvent.click(screen.getByTestId("ql-wrong"));
    const input = screen.getByTestId("ql-fix") as HTMLInputElement;
    expect(input.value).toBe("虛構第 3 行");
    fireEvent.change(input, { target: { value: "虛構第三行" } });
    fireEvent.submit(input.closest("form")!);

    expect(await screen.findByTestId("ql-end")).toBeInTheDocument();
    await waitFor(() => expect(s.answers.map((a) => [a.question_id, a.answer, a.value ?? null])).toEqual([
      [q(1).id, "right", null],
      [q(2).id, "skip", null],
      [q(3).id, "wrong", "虛構第三行"],
    ]));
    expect(screen.getByTestId("ql-counts")).toHaveTextContent("1 個對 · 1 個錯 · 1 個改好了");
    expect(await screen.findByTestId("ql-calib")).toHaveTextContent("再累積約 157 筆就可以校正信心值。");

    // 套用修正：請伺服器套用（POST /labels/apply，由伺服器算要套用哪些），然後關掉
    fireEvent.click(await screen.findByTestId("ql-apply"));
    await waitFor(() => expect(s.onApply).toHaveBeenCalledTimes(1));
    expect(s.applied[0]).toEqual([{ field: "text", value: "虛構第三行", element_id: q(3).element_id, page: 1 }]);
    await waitFor(() => expect(s.onClose).toHaveBeenCalled());
    expect(s.calls.filter((c) => c.startsWith("POST") && c.endsWith("/labels/apply"))).toHaveLength(1);
    expect(s.calls.some((c) => c.includes("/corrections"))).toBe(false);
    expect(s.sends).toEqual([true]); // 有重跑：網頁跟著看進度
  });

  it("鍵盤：→ 對、← 錯（不改字直接下一題）、↑ 跳過、Z 復原", async () => {
    const s = show([q(1), q(2), q(3), q(4)]);
    await screen.findByTestId("ql-system");
    key("ArrowRight");
    expect(progress()).toBe("2 / 4");
    key("ArrowLeft");
    expect(screen.getByTestId("ql-fix")).toHaveValue("虛構第 2 行");
    fireEvent.click(screen.getByText("不改，下一題"));
    expect(progress()).toBe("3 / 4");
    key("ArrowUp");
    expect(progress()).toBe("4 / 4");
    await waitFor(() => expect(s.answers.length).toBe(3));

    // Z：復原上一題（跳過的第 3 題），回到第 3 題；伺服器收到復原
    const last = s.answers[2].answer_id;
    key("z");
    await waitFor(() => expect(progress()).toBe("3 / 4"));
    expect(screen.getByTestId("ql-system")).toHaveTextContent("虛構第 3 行");
    await waitFor(() => expect(s.undone).toEqual([last]));
    expect(s.answers.map((a) => a.answer)).toEqual(["right", "wrong"]);
    expect(s.answers[1].value).toBeUndefined(); // 沒改字：只記「錯」

    key(" ");
    key("ArrowRight");
    expect(await screen.findByTestId("ql-end")).toBeInTheDocument();
    expect(screen.queryByTestId("ql-apply")).toBeNull(); // 沒有改字就沒有要套用的
  });

  it("角色題：錯的時候選正確的角色", async () => {
    const s = show([q(1, "role", "body")]);
    expect(await screen.findByTestId("ql-system")).toHaveTextContent("內文");
    expect(screen.getByText("這一段是「內文」嗎？")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("ql-wrong"));
    fireEvent.click(screen.getByRole("button", { name: "標題" }));
    await waitFor(() => expect(s.answers).toEqual([expect.objectContaining({ answer: "wrong", value: "title" })]));
  });

  it("Esc 關閉；鍵盤事件不會漏到頁面（← → 換頁）", async () => {
    const s = show([q(1), q(2)]);
    await screen.findByTestId("ql-system");
    const pageKeys = vi.fn((e: KeyboardEvent) => e.defaultPrevented);
    window.addEventListener("keydown", pageKeys);
    key("ArrowRight");
    expect(pageKeys).toHaveReturnedWith(true);
    window.removeEventListener("keydown", pageKeys);
    key("Escape");
    expect(s.onClose).toHaveBeenCalled();
  });

  it("沒有題目時說明原因", async () => {
    show([]);
    expect(await screen.findByText("這份檔案沒有要檢查的地方了。")).toBeInTheDocument();
  });

  it("入口按鈕的文字（英文）", () => {
    const onOpen = vi.fn();
    render(
      <I18nProvider lang="en">
        <QuickLabelEntry onOpen={onOpen} />
      </I18nProvider>,
    );
    const b = screen.getByTestId("ql-entry");
    expect(b).toHaveTextContent("Quick check");
    expect(b).toHaveTextContent("Look at the 20 places the program is least sure about. About 1 minute.");
    fireEvent.click(b);
    expect(onOpen).toHaveBeenCalled();
  });

  it("回應在路上斷掉後復原：伺服器上那一筆（含改好的字）也被拿掉", async () => {
    const s = show([q(1), q(2)]);
    await screen.findByTestId("ql-system");
    s.net.loseResponse = true; // 伺服器存下了，但瀏覽器沒收到回應
    fireEvent.click(screen.getByTestId("ql-wrong"));
    fireEvent.change(screen.getByTestId("ql-fix"), { target: { value: "LOST RESPONSE FIX" } });
    fireEvent.submit(screen.getByTestId("ql-fix").closest("form")!);
    expect(await screen.findByTestId("ql-unsent")).toHaveTextContent("還有 1 個答案沒送出，連線恢復後會自動再送。");
    expect(s.answers.map((a) => a.value)).toEqual(["LOST RESPONSE FIX"]);
    const id = s.answers[0].answer_id;

    key("z");
    await waitFor(() => expect(s.undone).toEqual([id]));
    expect(s.answers).toEqual([]);
    expect(progress()).toBe("1 / 2");
    await waitFor(() => expect(screen.queryByTestId("ql-unsent")).toBeNull());
    expect(loadUnsent("J1")).toMatchObject({ answers: [], undos: [] });
    expect(screen.queryByTestId("ql-notice")).toBeNull(); // 伺服器確實拿掉了，不必提示
  });

  it("用滑鼠按過「對」之後按空白鍵是「跳過」（按鈕不拿走焦點、答完焦點回到對話框）", async () => {
    const s = show([q(1), q(2), q(3)]);
    await screen.findByTestId("ql-system");
    const right = screen.getByTestId("ql-right");
    expect(fireEvent.mouseDown(right)).toBe(false); // 滑鼠按下：不讓按鈕拿到焦點
    right.focus(); // 就算瀏覽器還是給了焦點
    fireEvent.click(right);
    expect(document.activeElement).toBe(screen.getByTestId("quick-label"));
    act(() => void fireEvent.keyDown(document.activeElement!, { key: " " }));
    expect(progress()).toBe("3 / 3");
    await waitFor(() => expect(s.answers.map((a) => a.answer)).toEqual(["right", "skip"]));
  });

  it("斷線：答案留在這個瀏覽器，連線恢復時自動補送；送完結束畫面才出現「套用」", async () => {
    const s = show([q(1), q(2)]);
    await screen.findByTestId("ql-system");
    s.net.offline = true;
    fireEvent.click(screen.getByTestId("ql-right"));
    fireEvent.click(screen.getByTestId("ql-wrong"));
    fireEvent.change(screen.getByTestId("ql-fix"), { target: { value: "OFFLINE FIX" } });
    fireEvent.submit(screen.getByTestId("ql-fix").closest("form")!);
    expect(await screen.findByTestId("ql-end")).toBeInTheDocument();
    expect(await screen.findByTestId("ql-unsent")).toHaveTextContent("還有 2 個答案沒送出，連線恢復後會自動再送。");
    expect(await screen.findByText("連不上伺服器（網路斷了嗎？）。")).toBeInTheDocument(); // 不是英文的 Failed to fetch
    expect(screen.queryByTestId("ql-apply")).toBeNull();
    expect(loadUnsent("J1").answers.map((a) => a.answer)).toEqual(["right", "wrong"]); // 關掉分頁也不會遺失
    expect(s.answers).toEqual([]);

    s.net.offline = false;
    act(() => void window.dispatchEvent(new Event("online")));
    await waitFor(() => expect(s.answers.map((a) => a.value ?? null)).toEqual([null, "OFFLINE FIX"]));
    expect(await screen.findByTestId("ql-apply")).toHaveTextContent("套用 1 筆修正");
    expect(screen.queryByTestId("ql-unsent")).toBeNull();
    expect(screen.queryByText("連不上伺服器（網路斷了嗎？）。")).toBeNull();
    expect(loadUnsent("J1").answers).toEqual([]);
  });

  it("「現在重送」按鈕也會補送", async () => {
    const s = show([q(1), q(2)]);
    await screen.findByTestId("ql-system");
    s.net.offline = true;
    fireEvent.click(screen.getByTestId("ql-right"));
    const warn = await screen.findByTestId("ql-unsent");
    s.net.offline = false;
    fireEvent.click(within(warn).getByRole("button", { name: "現在重送" }));
    await waitFor(() => expect(s.answers).toHaveLength(1));
    await waitFor(() => expect(screen.queryByTestId("ql-unsent")).toBeNull());
  });

  it("上次沒送出的答案（存在這個瀏覽器）下次打開時補送，上次改好的字可以馬上套用", async () => {
    window.localStorage.setItem(
      "mortise.quickLabel.unsent.J1",
      JSON.stringify({ at: Date.now(), answers: [{ answer_id: "old-1", question_id: q(9).id, answer: "wrong", value: "STRANDED FIX" }], undos: [] }),
    );
    const s = show([q(1), q(2)], "zh-Hant", { extra: [q(9)] });
    await waitFor(() => expect(s.answers.map((a) => a.answer_id)).toEqual(["old-1"]));
    const banner = await screen.findByTestId("ql-before");
    expect(banner).toHaveTextContent("上次改好的 1 筆還沒套用。");
    expect(loadUnsent("J1").answers).toEqual([]);
    fireEvent.click(within(banner).getByTestId("ql-apply-before"));
    await waitFor(() => expect(s.onClose).toHaveBeenCalled());
    expect(s.applied[0]).toEqual([{ field: "text", value: "STRANDED FIX", element_id: q(9).element_id, page: 1 }]);
    expect(s.sends).toEqual([true]);
  });

  it("超過 30 天的未送出答案不再送（工作也已經刪了）", () => {
    window.localStorage.setItem("mortise.quickLabel.unsent.J1", JSON.stringify({ at: Date.now() - 31 * 24 * 3600 * 1000, answers: [{ answer_id: "x", question_id: "q-1", answer: "right" }], undos: [] }));
    expect(loadUnsent("J1").answers).toEqual([]);
  });

  it("題目都答完了（沒有題目的畫面）也能套用上次改好的字", async () => {
    const s = show([], "zh-Hant", { answers: [{ answer_id: "a0", question_id: q(9).id, answer: "wrong", value: "LEFT OVER" }], extra: [q(9)] });
    expect(await screen.findByText("這份檔案沒有要檢查的地方了。")).toBeInTheDocument();
    fireEvent.click(await screen.findByTestId("ql-apply-before"));
    await waitFor(() => expect(s.onClose).toHaveBeenCalled());
    expect(s.sends).toEqual([true]);
  });

  it("答了題之後，上次的提示收起來（結束畫面一起套用）", async () => {
    show([q(1), q(2)], "zh-Hant", { answers: [{ answer_id: "a0", question_id: q(9).id, answer: "wrong", value: "LEFT OVER" }], extra: [q(9)] });
    await screen.findByTestId("ql-before");
    fireEvent.click(screen.getByTestId("ql-right"));
    expect(screen.queryByTestId("ql-before")).toBeNull();
    fireEvent.click(screen.getByTestId("ql-right"));
    expect(await screen.findByTestId("ql-apply")).toHaveTextContent("套用 1 筆修正");
  });

  it("另一個視窗已經套用：這裡按「套用」不再重跑（伺服器回 0 筆）", async () => {
    const s = show([q(1)]);
    await screen.findByTestId("ql-system");
    fireEvent.click(screen.getByTestId("ql-wrong"));
    fireEvent.change(screen.getByTestId("ql-fix"), { target: { value: "TWO TABS" } });
    fireEvent.submit(screen.getByTestId("ql-fix").closest("form")!);
    const btn = await screen.findByTestId("ql-apply");
    await fetch("/api/jobs/J1/labels/apply", { method: "POST" }); // 另一個視窗先套用了
    fireEvent.click(btn);
    await waitFor(() => expect(s.onClose).toHaveBeenCalled());
    expect(s.sends).toEqual([false]);
  });

  it("同一題在別的視窗重新回答過：復原沒有作用時說明", async () => {
    const s = show([q(1), q(2)]);
    await screen.findByTestId("ql-system");
    fireEvent.click(screen.getByTestId("ql-right"));
    await waitFor(() => expect(s.answers).toHaveLength(1));
    s.answers.splice(0, 1, { answer_id: "other-window", question_id: q(1).id, answer: "wrong", value: "TAB B FIX" });
    key("z");
    expect(await screen.findByTestId("ql-notice")).toHaveTextContent("這一題已經在別的視窗重新回答過");
    expect(s.answers.map((a) => a.answer_id)).toEqual(["other-window"]);
  });

  it("沒勾「用我的檔案幫忙改善辨識」：不說「再累積 N 筆」，說明答案不會算進校正", async () => {
    show([q(1)], "zh-Hant", { consented: false });
    await screen.findByTestId("ql-system");
    fireEvent.click(screen.getByTestId("ql-right"));
    expect(await screen.findByTestId("ql-calib")).toHaveTextContent("這份工作沒有勾「用我的檔案幫忙改善辨識」：答案只留在這份工作，不會算進信心值校正。");
  });

  it("入口：有上次改好、還沒套用的字時提示", async () => {
    fakeServer([], { answers: [{ answer_id: "a0", question_id: q(9).id, answer: "wrong", value: "LEFT OVER" }], extra: [q(9)] });
    render(
      <I18nProvider lang="zh-Hant">
        <QuickLabelEntry onOpen={() => {}} jobId="J1" />
      </I18nProvider>,
    );
    expect(await screen.findByTestId("ql-entry-pending")).toHaveTextContent("還有 1 筆改好的字沒套用");
  });
});
