// 審查 F5：選了檔案之後（按「轉換」之前），三個同意開關要還看得到、改得到——真正上傳是在按「轉換」的時候，
// 用的就是這時候的開關。手機上「拍照 → 轉換」原本完全看不到會分享什麼。
import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { CreateJobInput, JobStatus } from "./api/types";
import App from "./App";

const created = vi.hoisted(() => [] as CreateJobInput[]);

// 瀏覽器裡打開檔案（pdf.js、圖片解碼）在 jsdom 做不到：換成一份假的一頁文件。
vi.mock("./lib/localDoc", async (importOriginal) => {
  const real = await importOriginal<typeof import("./lib/localDoc")>();
  return {
    ...real,
    openLocal: vi.fn(async () => ({
      id: 9001,
      kind: "image" as const,
      pageCount: 1,
      sizes: [{ width: 800, height: 600, unit: "px" as const }],
      render: () => Promise.resolve("blob:fake"),
      destroy: () => {},
    })),
  };
});

vi.mock("./api/client", async (importOriginal) => {
  const real = await importOriginal<typeof import("./api/client")>();
  return {
    ...real,
    createJob: vi.fn(async (input: CreateJobInput) => {
      created.push(input);
      return { job_id: "20261207-0a0b0c0d0e0f", filename: "shot.png", status: "queued", progress: 0 } as unknown as JobStatus;
    }),
    watchJob: vi.fn(() => ({ close() {} })),
  };
});

function mockServer(owner: boolean) {
  const json = (b: unknown) => new Response(JSON.stringify(b), { status: 200, headers: { "Content-Type": "application/json" } });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/health")) return json({ ok: true, verify_engine: null, formats: ["pptx", "pdf", "svg"], max_file_mb: 5, accepted: ["application/pdf", "image/png", "image/jpeg"] });
      if (url.endsWith("/api/formats")) return json([{ format: "pdf", label: "可編輯 PDF（.pdf）", label_en: "Editable PDF (.pdf)", available: true }]);
      if (url.endsWith("/api/page-sizes")) return json([]);
      if (url.endsWith("/api/learn/status")) return json(owner ? { owner: true, enabled: true, consent_defaults: { learn: true, keep_copy: false, cloud: false }, slots: [], warnings: [] } : { owner: false });
      return new Response("{}", { status: 404 });
    }),
  );
}

const PNG = () => new File([new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0, 0, 0, 0])], "shot.png", { type: "image/png" });

describe("consent switches after a file is picked", () => {
  beforeEach(() => {
    created.length = 0;
    localStorage.clear();
    // 預覽的框（Viewer）量自己的大小用 ResizeObserver；jsdom 沒有
    vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  });
  afterEach(() => vi.unstubAllGlobals());

  it("stay on screen until CONVERT, and the upload uses what they show", async () => {
    mockServer(true);
    const user = userEvent.setup();
    render(<App />);
    const empty = await screen.findByTestId("consent-switches");
    await vi.waitFor(() => expect(empty).toHaveAttribute("data-owner", "1"));
    fireEvent.change(screen.getByTestId("file-input"), { target: { files: [PNG()] } });
    // 預覽出來了（還沒上傳）：開關仍在，值跟剛才一樣
    const box = await screen.findByTestId("consent-before-convert");
    const sw = within(box);
    expect(sw.getByRole("switch", { name: "Use it to learn" })).toHaveAttribute("aria-checked", "true");
    expect(sw.getByRole("switch", { name: /Claude/ })).toHaveAttribute("aria-checked", "false");
    expect(screen.getAllByTestId("consent-switches")).toHaveLength(1); // 只有一份（放檔區那份已經換成預覽）
    // 在這裡改，上傳就用改過的值
    await user.click(sw.getByRole("switch", { name: "Keep a copy of the original" }));
    await user.click(sw.getByRole("switch", { name: "Use it to learn" }));
    await user.click(screen.getByRole("button", { name: /^convert/i }));
    await vi.waitFor(() => expect(created).toHaveLength(1));
    expect(created[0]).toMatchObject({ learn: false, keep_copy: true, cloud: false, allow_training: true });
    // 工作建好了：開關收起來（之後要改是「我的檔案」的事）
    await vi.waitFor(() => expect(screen.queryByTestId("consent-before-convert")).not.toBeInTheDocument());
  });

  it("shows only the two switches on the LAN, all off", async () => {
    mockServer(false);
    render(<App />);
    await screen.findByTestId("consent-switches");
    fireEvent.change(screen.getByTestId("file-input"), { target: { files: [PNG()] } });
    const box = await screen.findByTestId("consent-before-convert");
    const switches = within(box).getAllByRole("switch");
    expect(switches.map((s) => s.getAttribute("data-consent"))).toEqual(["learn", "keep_copy"]);
    for (const s of switches) expect(s).toHaveAttribute("aria-checked", "false");
  });
});
