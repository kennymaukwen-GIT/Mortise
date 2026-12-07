// Photos: "Which size is this paper?" — sizes with the same shape are offered as buttons (the suggestion first);
// "None of these" opens the other sizes and a custom size. Every pick is sent as a size correction.
import { fireEvent, render, screen, within } from "@testing-library/react";
import type { CorrectionIn, PageInfo, PageSizePreset } from "../api/types";
import { I18nProvider } from "../i18n/I18n";
import { sizeGuess } from "../state/derive";
import { SizeGuessBlock } from "./SettingsCard";

const MM = 72 / 25.4;
const pt = (mm: number) => Math.round(mm * MM * 100) / 100;
const size = (name: string, w: number, h: number, confidence: number) => ({ name, width_pt: pt(w), height_pt: pt(h), confidence });

const FAMILY = [size("A5 直", 148, 210, 0.55), size("A4 直", 210, 297, 0.3), size("B5 直（JIS）", 182, 257, 0.08), size("A3 直", 297, 420, 0.04), size("A6 直", 105, 148, 0.02)];

const photo = (patch: Partial<PageInfo>): PageInfo => ({
  page: 1,
  width_pt: pt(148),
  height_pt: pt(210),
  source_width_pt: pt(148),
  source_height_pt: pt(210),
  images: { original: "", result: "", overlay: "" },
  elements: "",
  input_type: "photo",
  size_basis: "standard",
  size_name: "A5 直",
  size_inferred: true,
  size_confidence: 0.55,
  size_auto_accept: 0.6,
  size_candidates: [{ ...FAMILY[0], verdict: "snapped" }, FAMILY[1], FAMILY[2], size("Letter 直", 215.9, 279.4, 0.01)],
  size_confirm: true,
  size_confirm_reason: "same_shape",
  size_choices: FAMILY,
  ...patch,
});

function show(page: PageInfo, lang: "en" | "zh-Hant" = "en", presets?: PageSizePreset[]) {
  const sent: CorrectionIn[][] = [];
  const onCorrect = vi.fn(async (items: CorrectionIn[]) => {
    sent.push(items);
  });
  render(
    <I18nProvider lang={lang}>
      <SizeGuessBlock guess={sizeGuess(page)!} onCorrect={onCorrect} presets={presets} />
    </I18nProvider>,
  );
  return { sent, onCorrect };
}

// The common output sizes (GET /api/page-sizes), portrait; slides landscape.
const PRESETS: PageSizePreset[] = [
  { id: "A4", label: "A4", width_mm: 210, height_mm: 297 },
  { id: "A5", label: "A5", width_mm: 148, height_mm: 210 },
  { id: "B4", label: "B4", width_mm: 257, height_mm: 364 },
  { id: "Letter", label: "Letter", width_mm: 215.9, height_mm: 279.4 },
  { id: "Legal", label: "Legal", width_mm: 215.9, height_mm: 355.6 },
  { id: "Slide 16:9", label: "Slide 16:9", width_mm: 338.67, height_mm: 190.5 },
];

describe("size guess from the server", () => {
  it("offers the same-shape sizes as choices in mm, the suggestion first, when the server asks", () => {
    const g = sizeGuess(photo({}))!;
    expect(g.confirm).toBe(true);
    expect(g.confirmReason).toBe("same_shape");
    expect(g.choices.map((c) => c.name)).toEqual(["A5 直", "A4 直", "B5 直（JIS）", "A3 直", "A6 直"]);
    expect(g.choices[0].w).toBeCloseTo(148, 0);
    expect(g.choices[1].h).toBeCloseTo(297, 0);
  });

  it("asks even when the confidence is high, and does not ask when the server says no", () => {
    expect(sizeGuess(photo({ size_confidence: 0.9 }))!.confirm).toBe(true);
    const sure = sizeGuess(photo({ size_confirm: false, size_confirm_reason: "", size_confidence: 0.3, size_choices: [] }))!;
    expect(sure.confirm).toBe(false); // e.g. a scan whose dpi matches a standard size
    expect(sure.choices).toEqual([]);
  });

  it("falls back to the confidence for older servers that do not say whether to ask", () => {
    const old = sizeGuess(photo({ size_confirm: undefined, size_confirm_reason: undefined, size_choices: undefined, size_confidence: 0.39 }))!;
    expect(old.confirm).toBe(true);
    expect(old.confirmReason).toBe("low_confidence");
    expect(old.choices).toEqual([]);
  });

  it("does not ask about a size the user gave", () => {
    const mine = sizeGuess(photo({ size_basis: "user", size_inferred: false, size_confirm: false, size_confirm_reason: "", size_choices: [] }))!;
    expect(mine.user).toBe(true);
    expect(mine.confirm).toBe(false);
    expect(mine.choices).toEqual([]);
  });
});

describe("Which size is this paper?", () => {
  it("shows a button per size with the suggestion marked, and sends the size tapped", async () => {
    const { sent } = show(photo({}));
    const group = screen.getByRole("group", { name: "Which size is this paper?" });
    const buttons = within(group).getAllByRole("button");
    expect(buttons.map((b) => b.textContent)).toEqual([
      "A5 portrait148 × 210 mmSuggested",
      "A4 portrait210 × 297 mm",
      "B5 portrait (JIS)182 × 257 mm",
      "A3 portrait297 × 420 mm",
      "A6 portrait105 × 148 mm",
      "None of these",
    ]);
    expect(screen.getByTestId("size-confirm")).toHaveTextContent("same shape");
    expect(screen.queryByTestId("size-pick")).not.toBeInTheDocument(); // the list waits behind "None of these"
    fireEvent.click(screen.getByTestId("size-choice-1"));
    await vi.waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0]).toEqual([{ field: "size", value: { width: 210, height: 297, unit: "mm" } }]);
  });

  it("sends the suggestion too when it is tapped (the user confirmed it)", async () => {
    const { sent } = show(photo({}));
    fireEvent.click(screen.getByTestId("size-choice-0"));
    await vi.waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0]).toEqual([{ field: "size", value: { width: 148, height: 210, unit: "mm" } }]);
  });

  it("opens the other sizes and a custom size behind None of these", async () => {
    const { sent } = show(photo({}));
    const none = screen.getByRole("button", { name: "None of these" });
    expect(none).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(none);
    expect(none).toHaveAttribute("aria-expanded", "true");
    const pick = screen.getByRole("combobox", { name: "Change the paper size" });
    // Only the sizes that are not buttons already.
    expect(within(pick).getAllByRole("option").map((o) => o.textContent)).toEqual(["Other size…", "Letter portrait (216 × 279 mm)"]);
    fireEvent.change(screen.getByRole("textbox", { name: "Paper width in millimetres" }), { target: { value: "5" } });
    fireEvent.change(screen.getByRole("textbox", { name: "Paper height in millimetres" }), { target: { value: "200" } });
    fireEvent.click(screen.getByRole("button", { name: "Use this size" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("between 12.7 and 5080 mm");
    expect(sent).toHaveLength(0);
    fireEvent.change(screen.getByRole("textbox", { name: "Paper width in millimetres" }), { target: { value: "160" } });
    fireEvent.click(screen.getByRole("button", { name: "Use this size" }));
    await vi.waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0]).toEqual([{ field: "size", value: { width: 160, height: 200, unit: "mm" } }]);
  });

  it("lists every common size that is not a button yet behind None of these, at least 44 px to tap", async () => {
    // Before, the list held only the server's top guesses minus the buttons, and was often empty (a Letter page had to be typed).
    const { sent } = show(photo({ size_candidates: [{ ...FAMILY[0], verdict: "snapped" }, FAMILY[1]] }), "en", PRESETS);
    fireEvent.click(screen.getByRole("button", { name: "None of these" }));
    const pick = screen.getByRole("combobox", { name: "Change the paper size" });
    expect(within(pick).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "Other size…",
      "B4 (257 × 364 mm)",
      "Letter (216 × 279 mm)",
      "Legal (216 × 356 mm)",
      "Slide 16:9 (339 × 191 mm)",
    ]);
    fireEvent.change(pick, { target: { value: "1" } });
    await vi.waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0]).toEqual([{ field: "size", value: { width: 215.9, height: 279.4, unit: "mm" } }]);
    expect(pick.closest(".size-other")).not.toBeNull(); // .size-other selects and the apply button get 44 px in app.css
    expect(screen.getByRole("button", { name: "Use this size" })).toHaveClass("size-custom__apply");
  });

  it("turns the common sizes to the paper's orientation", () => {
    const land = photo({ width_pt: pt(210), height_pt: pt(148), source_width_pt: pt(210), source_height_pt: pt(148), size_name: "A5 橫", size_candidates: [] });
    show(land, "en", PRESETS);
    fireEvent.click(screen.getByRole("button", { name: "None of these" }));
    const opts = within(screen.getByRole("combobox", { name: "Change the paper size" })).getAllByRole("option").map((o) => o.textContent);
    expect(opts).toContain("Letter (279 × 216 mm)");
    expect(opts).toContain("Slide 16:9 (339 × 191 mm)");
  });

  it("speaks Traditional Chinese", () => {
    show(photo({}), "zh-Hant");
    const group = screen.getByRole("group", { name: "這張紙是哪個尺寸？" });
    expect(within(group).getByTestId("size-choice-0")).toHaveTextContent("A5 直148 × 210 mm建議");
    expect(within(group).getByRole("button", { name: "都不是" })).toBeInTheDocument();
    expect(screen.getByTestId("size-confirm")).toHaveTextContent("長寬比都一樣");
  });

  it("keeps the list picker when the server does not ask with choices", () => {
    show(photo({ size_confirm: undefined, size_confirm_reason: undefined, size_choices: undefined, size_confidence: 0.39 }));
    expect(screen.queryByTestId("size-choices")).not.toBeInTheDocument();
    expect(screen.getByTestId("size-confirm")).toHaveTextContent("Only 39% sure");
    expect(screen.getByRole("combobox", { name: "Change the paper size" })).toBeInTheDocument();
  });
});
