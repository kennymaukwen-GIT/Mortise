import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ConsentValue } from "../api/types";
import { I18nProvider } from "../i18n/I18n";
import { ConsentSwitches } from "./ConsentSwitches";

const OFF: ConsentValue = { learn: false, keep_copy: false, cloud: false };

describe("ConsentSwitches", () => {
  it("gives the owner three switches and other devices two (no cloud)", () => {
    const { rerender } = render(
      <I18nProvider lang="en">
        <ConsentSwitches value={{ learn: true, keep_copy: false, cloud: false }} onChange={vi.fn()} owner />
      </I18nProvider>,
    );
    const names = () => screen.getAllByRole("switch").map((s) => s.textContent);
    expect(names()).toEqual(["Use it to learn", "Keep a copy of the original", "Let Claude see small crops"]);
    expect(screen.getByRole("switch", { name: "Use it to learn" })).toHaveAttribute("aria-checked", "true");
    rerender(
      <I18nProvider lang="zh-Hant">
        <ConsentSwitches value={OFF} onChange={vi.fn()} owner={false} />
      </I18nProvider>,
    );
    expect(names()).toEqual(["拿去學", "保留原檔副本"]);
    for (const s of screen.getAllByRole("switch")) expect(s).toHaveAttribute("aria-checked", "false");
  });

  it("reports the whole new value when a switch is flipped", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(
      <I18nProvider lang="en">
        <ConsentSwitches value={{ learn: true, keep_copy: false, cloud: false }} onChange={onChange} owner />
      </I18nProvider>,
    );
    await user.click(screen.getByRole("switch", { name: "Keep a copy of the original" }));
    expect(onChange).toHaveBeenLastCalledWith({ learn: true, keep_copy: true, cloud: false });
    await user.click(screen.getByRole("switch", { name: "Use it to learn" }));
    expect(onChange).toHaveBeenLastCalledWith({ learn: false, keep_copy: false, cloud: false });
  });

  it("explains each switch behind its question mark", async () => {
    const user = userEvent.setup();
    render(
      <I18nProvider lang="en">
        <ConsentSwitches value={OFF} onChange={vi.fn()} owner />
      </I18nProvider>,
    );
    const what = screen.getByRole("button", { name: "What is “Keep a copy of the original”?" });
    expect(what).toHaveAttribute("aria-expanded", "false");
    const hint = document.getElementById(what.getAttribute("aria-controls")!)!;
    expect(hint).not.toBeVisible();
    await user.click(what);
    expect(what).toHaveAttribute("aria-expanded", "true");
    expect(hint).toBeVisible();
    expect(hint).toHaveTextContent("365 days");
    expect(within(screen.getByTestId("consent-switches")).getByText(/MORTISE_AI=off/)).toBeInTheDocument();
  });

  it("cannot be changed while disabled", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(
      <I18nProvider lang="en">
        <ConsentSwitches value={OFF} onChange={onChange} owner disabled />
      </I18nProvider>,
    );
    await user.click(screen.getByRole("switch", { name: "Use it to learn" }));
    expect(onChange).not.toHaveBeenCalled();
  });
});
