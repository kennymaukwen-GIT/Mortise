import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { I18nProvider } from "../i18n/I18n";
import { LearnPage } from "./LearnPage";

describe("LearnPage", () => {
  it("shows the empty learning record and closes", async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    render(
      <I18nProvider lang="zh-Hant">
        <LearnPage onClose={onClose} />
      </I18nProvider>,
    );
    expect(screen.getByRole("dialog", { name: "學習紀錄" })).toBeInTheDocument();
    expect(screen.getByTestId("learn-empty")).toHaveTextContent("還沒有學習紀錄");
    expect(screen.getByText(/MORTISE_AI=off/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "關閉" }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
