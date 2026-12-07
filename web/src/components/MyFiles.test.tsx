import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { I18nProvider } from "../i18n/I18n";
import { MyFiles } from "./MyFiles";

describe("MyFiles", () => {
  it("renders the placeholder list and closes", async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    render(
      <I18nProvider lang="en">
        <MyFiles onClose={onClose} onOpenJob={vi.fn()} currentJobId={null} />
      </I18nProvider>,
    );
    expect(screen.getByRole("dialog", { name: "My files" })).toBeInTheDocument();
    expect(screen.getByTestId("my-files")).toHaveTextContent("not ready yet");
    await user.click(screen.getByRole("button", { name: "Close" }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
