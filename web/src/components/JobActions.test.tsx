import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { I18nProvider } from "../i18n/I18n";
import { JobActions, type JobActionsProps } from "./JobActions";

vi.mock("../api/myFiles", () => ({ revertToRules: vi.fn(async () => ({ ok: true })) }));
import { revertToRules } from "../api/myFiles";

function setup(patch: Partial<JobActionsProps> = {}, lang: "en" | "zh-Hant" = "en") {
  const props: JobActionsProps = {
    jobId: "j1",
    filename: "sample.pdf",
    owner: false,
    learnedModels: [],
    onReplace: vi.fn(),
    onRestart: vi.fn(),
    onDelete: vi.fn(),
    onRestarted: vi.fn(),
    ...patch,
  };
  render(
    <I18nProvider lang={lang}>
      <JobActions {...props} />
    </I18nProvider>,
  );
  return props;
}

describe("JobActions", () => {
  afterEach(() => vi.mocked(revertToRules).mockClear());

  it("shows another file, start over and delete for any job", async () => {
    const user = userEvent.setup();
    const p = setup();
    const bar = screen.getByRole("group", { name: "File actions" });
    expect(within(bar).getAllByRole("button").map((b) => b.textContent)).toEqual(["Another file", "Start over", "Delete"]);
    await user.click(screen.getByRole("button", { name: "Another file" }));
    expect(p.onReplace).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole("button", { name: "Start over" }));
    expect(p.onRestart).toHaveBeenCalledTimes(1);
  });

  it("asks before deleting; cancel (or Esc) deletes nothing and gives the focus back", async () => {
    const user = userEvent.setup();
    const p = setup();
    const del = screen.getByRole("button", { name: "Delete" });
    await user.click(del);
    const ask = screen.getByRole("alertdialog", { name: "Delete “sample.pdf”?" });
    expect(ask).toHaveAccessibleDescription(/Time Machine backups are not deleted/);
    expect(within(ask).getByRole("button", { name: "Cancel" })).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(del).toHaveFocus();
    expect(p.onDelete).not.toHaveBeenCalled();
    await user.click(del);
    await user.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Delete" }));
    expect(p.onDelete).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });

  it("cannot replace or start over while the job is running", () => {
    setup({ busy: true });
    expect(screen.getByRole("button", { name: "Another file" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Start over" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Delete" })).toBeEnabled();
  });

  it("offers going back to the rules only to the owner of a job that used learned models", async () => {
    const user = userEvent.setup();
    const models = [{ slot: "bold", group: "*", model: "m-001" }];
    const { unmount } = render(
      <I18nProvider lang="en">
        <JobActions jobId="j1" filename="a.pdf" owner={false} learnedModels={models} onReplace={vi.fn()} onRestart={vi.fn()} onDelete={vi.fn()} onRestarted={vi.fn()} />
      </I18nProvider>,
    );
    expect(screen.queryByRole("button", { name: "Back to rules" })).not.toBeInTheDocument();
    unmount();
    const p = setup({ owner: true, learnedModels: models });
    await user.click(screen.getByRole("button", { name: "Back to rules" }));
    await user.click(within(screen.getByRole("alertdialog", { name: "Use the rules again for this file?" })).getByTestId("jobbar-confirm"));
    await vi.waitFor(() => expect(p.onRestarted).toHaveBeenCalledTimes(1));
    expect(revertToRules).toHaveBeenCalledWith("j1");
  });

  it("speaks Traditional Chinese", () => {
    setup({}, "zh-Hant");
    expect(screen.getByRole("button", { name: "換一份檔案" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "重新開始" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "刪除" })).toBeInTheDocument();
  });
});
