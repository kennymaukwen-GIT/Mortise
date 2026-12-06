// 快速檢查：三個按鈕與鍵盤都能答題、錯的文字題可以順手改字、Z 復原、答案在背景送出（重送不重複由伺服器處理）、
// 結束畫面的統計與「套用 N 筆修正」。伺服器用假的 fetch 代替（只回這幾個端點）。
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { CorrectionIn } from "../api/types";
import { I18nProvider } from "../i18n/I18n";
import { QuickLabel, QuickLabelEntry, type LabelQuestion } from "./QuickLabel";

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

function fakeServer(questions: LabelQuestion[]) {
  const answers: Posted[] = [];
  const undone: string[] = [];
  const calls: string[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    calls.push(`${method} ${url}`);
    const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
    if (url.includes("/label-queue")) return json({ questions, candidates: questions.length, open: questions.length });
    if (url.endsWith("/labels/undo")) {
      const id = JSON.parse(String(init?.body)).answer_id as string;
      undone.push(id);
      const i = answers.findIndex((a) => a.answer_id === id);
      if (i >= 0) answers.splice(i, 1);
      return json({ undone: { answer_id: id }, question: null });
    }
    if (url.endsWith("/labels") && method === "POST") {
      const batch = JSON.parse(String(init?.body)).answers as Posted[];
      for (const a of batch) if (!answers.some((x) => x.answer_id === a.answer_id)) answers.push(a);
      return json({ results: batch.map((a) => ({ answer_id: a.answer_id, status: "saved" })) });
    }
    if (url.endsWith("/labels")) {
      const pending: CorrectionIn[] = answers
        .filter((a) => a.answer === "wrong" && a.value)
        .map((a) => ({ field: "text", value: a.value, element_id: questions.find((x) => x.id === a.question_id)!.element_id, page: 1 }));
      return json({
        answered: answers.filter((a) => a.answer !== "skip").length,
        right: answers.filter((a) => a.answer === "right").length,
        wrong: answers.filter((a) => a.answer === "wrong").length,
        fixed: pending.length,
        skipped: answers.filter((a) => a.answer === "skip").length,
        pending,
        applied: 0,
        undoable: null,
        consented: false,
        calibration: { rows: 3, more_answers: 157 },
      });
    }
    return json({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { answers, undone, calls };
}

function show(questions: LabelQuestion[], lang: "en" | "zh-Hant" = "zh-Hant") {
  const server = fakeServer(questions);
  const onClose = vi.fn();
  const applied: CorrectionIn[][] = [];
  const onApply = vi.fn(async (items: CorrectionIn[]) => {
    applied.push(items);
  });
  render(
    <I18nProvider lang={lang}>
      <QuickLabel jobId="J1" limit={questions.length} onClose={onClose} onApply={onApply} />
    </I18nProvider>,
  );
  return { ...server, onClose, onApply, applied };
}

const progress = () => screen.getByTestId("ql-progress").textContent;
const key = (k: string) => act(() => void fireEvent.keyDown(document.body, { key: k }));

afterEach(() => {
  vi.unstubAllGlobals();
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

    // 套用修正：送出伺服器列的那一批，然後關掉
    fireEvent.click(await screen.findByTestId("ql-apply"));
    await waitFor(() => expect(s.onApply).toHaveBeenCalledTimes(1));
    expect(s.applied[0]).toEqual([{ field: "text", value: "虛構第三行", element_id: q(3).element_id, page: 1 }]);
    await waitFor(() => expect(s.onClose).toHaveBeenCalled());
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
});
