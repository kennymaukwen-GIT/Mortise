import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import App from "./App";

const formats = [
  { format: "pptx", label: "PowerPoint（.pptx）", label_en: "PowerPoint (.pptx)", available: true },
  { format: "pdf", label: "可編輯 PDF（.pdf）", label_en: "Editable PDF (.pdf)", available: true },
  { format: "svg", label: "SVG 整頁（.svg；多頁為 .zip）", label_en: "SVG (.svg)", available: true },
  { format: "idml", label: "InDesign（.idml）", label_en: "InDesign (.idml)", available: false },
];

function mockServer() {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    const json = (b: unknown) => new Response(JSON.stringify(b), { status: 200, headers: { "Content-Type": "application/json" } });
    if (url.endsWith("/api/health")) return json({ ok: true, verify_engine: null, formats: ["pptx", "pdf", "svg"], max_file_mb: 1, accepted: ["application/pdf", "image/png", "image/jpeg"] });
    if (url.endsWith("/api/formats")) return json(formats);
    if (url.endsWith("/api/page-sizes")) return json([{ id: "A3", label: "A3", width_mm: 297, height_mm: 420 }, { id: "A4", label: "A4", width_mm: 210, height_mm: 297 }]);
    return new Response("{}", { status: 404 });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("App", () => {
  beforeEach(() => {
    localStorage.clear();
    mockServer();
  });
  afterEach(() => vi.unstubAllGlobals());

  it("shows the mockup's controls with SVG chosen by default", async () => {
    render(<App />);
    expect(screen.getByText("MORTISE")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "File menu" })).toHaveTextContent("File");
    expect(screen.getByRole("button", { name: "Account" })).toBeInTheDocument();
    const fmt = await screen.findByRole("combobox", { name: "Output format" });
    await vi.waitFor(() => expect(fmt).toHaveValue("svg"));
    expect(within(fmt).getByRole("option", { name: /InDesign/ })).toBeDisabled();
    const size = screen.getByRole("combobox", { name: "Output page size" });
    expect(size).toHaveValue("original");
    expect(within(size).getAllByRole("option").map((o) => o.textContent)).toEqual(["Original size", "A3", "A4", "Custom"]);
    expect(screen.getByRole("button", { name: /CONVERT/ })).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByText("Drop a PDF, PNG or JPEG here")).toBeInTheDocument();
  });

  it("switches the output size to Custom when W or H is typed", async () => {
    const user = userEvent.setup();
    render(<App />);
    const size = screen.getByRole("combobox", { name: "Output page size" });
    await user.type(screen.getByRole("textbox", { name: "Output width in millimetres" }), "300");
    expect(size).toHaveValue("custom");
    await user.tab();
    await user.tab();
    expect(await screen.findByText("Fill in both W and H.")).toBeInTheDocument();
    await user.type(screen.getByRole("textbox", { name: "Output height in millimetres" }), "200");
    expect(screen.queryByText("Fill in both W and H.")).not.toBeInTheDocument();
    await user.selectOptions(size, "A3");
    expect(screen.getByRole("textbox", { name: "Output width in millimetres" })).toHaveValue("");
    expect(screen.getByRole("radiogroup", { name: "Orientation" })).toBeInTheDocument();
  });

  it("warns about a half-filled origin size", async () => {
    const user = userEvent.setup();
    render(<App />);
    await user.type(screen.getByRole("textbox", { name: "Original width in millimetres" }), "0");
    await user.tab();
    expect(await screen.findByText("Use numbers greater than 0.")).toBeInTheDocument();
  });

  it("rejects unsupported and oversized files inside the frame", async () => {
    render(<App />);
    await screen.findByRole("combobox", { name: "Output format" });
    const input = screen.getByTestId("file-input") as HTMLInputElement;
    await act(async () => {
      fireEvent.change(input, { target: { files: [new File(["hello"], "notes.docx", { type: "application/msword" })] } });
    });
    expect(await screen.findByRole("alert")).toHaveTextContent("“notes.docx” is not a PDF, PNG or JPEG.");
    await vi.waitFor(() => expect(screen.getByText(/Up to 1 MB/)).toBeInTheDocument());
    const big = new File([new Uint8Array(2 * 1024 * 1024)], "big.pdf", { type: "application/pdf" });
    await act(async () => {
      fireEvent.change(input, { target: { files: [big] } });
    });
    expect(await screen.findByRole("alert")).toHaveTextContent("“big.pdf” is 2.0 MB. The limit is 1 MB.");
  });

  it("switches the interface to Traditional Chinese and remembers it", async () => {
    const user = userEvent.setup();
    const { unmount } = render(<App />);
    await user.click(screen.getByRole("button", { name: "Account" }));
    const dialog = screen.getByRole("dialog", { name: "Account" });
    expect(within(dialog).getByText("Accounts are coming soon")).toBeInTheDocument();
    await user.click(within(dialog).getByRole("radio", { name: "繁體中文" }));
    expect(screen.getByRole("button", { name: /轉換/ })).toBeInTheDocument();
    expect(screen.getByText("轉換為：")).toBeInTheDocument();
    expect(document.documentElement.lang).toBe("zh-Hant");
    const fmt = screen.getByRole("combobox", { name: "輸出格式" });
    await vi.waitFor(() => expect(within(fmt).getByRole("option", { name: "SVG 整頁（.svg；多頁為 .zip）" })).toBeInTheDocument());
    unmount();
    render(<App />);
    expect(screen.getByText("把 PDF、PNG 或 JPEG 拖到這裡")).toBeInTheDocument();
  });

  it("stores the keep-a-copy consent (off by default) and shows it on the upload screen too", async () => {
    const user = userEvent.setup();
    render(<App />);
    await user.click(screen.getByRole("button", { name: "Account" }));
    const dialog = screen.getByRole("dialog", { name: "Account" });
    const sw = within(dialog).getByRole("switch", { name: "Keep a copy of the original" });
    expect(sw).toHaveAttribute("aria-checked", "false");
    // Not the owner: no learning record or my-files entries.
    expect(within(dialog).queryByTestId("owner-entries")).not.toBeInTheDocument();
    await user.click(sw);
    expect(sw).toHaveAttribute("aria-checked", "true");
    expect(localStorage.getItem("mortise.allowTraining")).toBe("true");
    const upload = within(screen.getByTestId("consent-switches"));
    expect(upload.getByRole("switch", { name: "Keep a copy of the original" })).toHaveAttribute("aria-checked", "true");
  });

  it("starts with every switch off and no cloud switch when the server does not say this is the owner", async () => {
    render(<App />);
    const box = await screen.findByTestId("consent-switches");
    expect(box).toHaveAttribute("data-owner", "0");
    const switches = within(box).getAllByRole("switch");
    expect(switches.map((s) => s.getAttribute("data-consent"))).toEqual(["learn", "keep_copy"]);
    for (const s of switches) expect(s).toHaveAttribute("aria-checked", "false");
  });

  it("gives the owner the server's defaults, the learning record and my files", async () => {
    const base = mockServer();
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input).endsWith("/api/learn/status")) {
        return new Response(JSON.stringify({ owner: true, enabled: true, consent_defaults: { learn: true, keep_copy: false, cloud: false }, slots: [], warnings: [] }), { status: 200 });
      }
      return base(input);
    });
    vi.stubGlobal("fetch", fetchMock);
    const user = userEvent.setup();
    render(<App />);
    const box = await screen.findByTestId("consent-switches");
    await vi.waitFor(() => expect(box).toHaveAttribute("data-owner", "1"));
    const learn = within(box).getByRole("switch", { name: "Use it to learn" });
    expect(learn).toHaveAttribute("aria-checked", "true");
    expect(within(box).getByRole("switch", { name: "Keep a copy of the original" })).toHaveAttribute("aria-checked", "false");
    expect(within(box).getByRole("switch", { name: /Claude/ })).toHaveAttribute("aria-checked", "false");
    await user.click(learn);
    expect(learn).toHaveAttribute("aria-checked", "false");
    expect(localStorage.getItem("mortise.consent.learn")).toBe("false");

    await user.click(screen.getByRole("button", { name: "Account" }));
    await user.click(within(screen.getByRole("dialog", { name: "Account" })).getByTestId("open-learn"));
    const page = await screen.findByRole("dialog", { name: "Learning record" });
    expect(within(page).getByTestId("learn-empty")).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(screen.queryByTestId("learn-page")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Account" }));
    await user.click(within(screen.getByRole("dialog", { name: "Account" })).getByTestId("open-my-files"));
    const files = await screen.findByRole("dialog", { name: "My files" });
    await user.click(within(files).getByRole("button", { name: "Close" }));
    expect(screen.queryByTestId("my-files")).not.toBeInTheDocument();
  });

  it("shows the file actions once a job is on screen; the owner can go back to the rules; delete asks first", async () => {
    vi.stubGlobal(
      "ResizeObserver",
      class {
        observe() {}
        disconnect() {}
      },
    );
    const base = mockServer();
    const calls: { method: string; url: string }[] = [];
    const json = (b: unknown) => new Response(JSON.stringify(b), { status: 200, headers: { "Content-Type": "application/json" } });
    const job = { job_id: "j3", filename: "sample.pdf", status: "done", progress: 1, stage: null, stage_name: null, page: null, pages: 1, error: null,
      rounds: [], corrections: 0, intent: { outputs: ["pdf"], known_size: null, target_size: null }, created_at: 0, allow_training: false, outputs: ["pdf"],
      consent: { learn: true, keep_copy: false, cloud: false, at: null, origin: "owner" }, origin: "owner",
      learned_models: [{ slot: "bold", group: "*", model: "m-001" }] };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        calls.push({ method, url });
        if (url.endsWith("/api/learn/status")) return json({ owner: true, enabled: true, consent_defaults: { learn: true, keep_copy: false, cloud: false }, slots: [], warnings: [] });
        if (url.endsWith("/api/jobs/j3") && method === "GET") return json(job);
        if (url.endsWith("/api/jobs/j3") && method === "DELETE") return new Response(null, { status: 204 });
        if (url.endsWith("/api/jobs/j3/pages")) return json([{ page: 1, width_pt: 595, height_pt: 842, images: { original: "", result: "", overlay: "" }, elements: "" }]);
        if (url.endsWith("/api/jobs/j3/report")) return json({ overall_score: 0.8, notes: [], outputs: [{ format: "pdf", vector_count: 1, score: 0.8 }] });
        return base(input);
      }),
    );
    window.history.replaceState(null, "", "/?job=j3");
    const user = userEvent.setup();
    try {
      render(<App />);
      const bar = await screen.findByRole("group", { name: "File actions" });
      expect(within(bar).getByTestId("jobbar-name")).toHaveTextContent("sample.pdf");
      expect(within(bar).getByRole("button", { name: "Another file" })).toBeEnabled();
      expect(within(bar).getByRole("button", { name: "Start over" })).toBeEnabled();
      expect(await within(bar).findByRole("button", { name: "Back to rules" })).toBeInTheDocument();
      await user.click(within(bar).getByRole("button", { name: "Delete" }));
      const ask = screen.getByRole("alertdialog", { name: "Delete “sample.pdf”?" });
      expect(calls.some((c) => c.method === "DELETE")).toBe(false); // nothing deleted before the second yes
      await user.click(within(ask).getByRole("button", { name: "Delete" }));
      await vi.waitFor(() => expect(calls.some((c) => c.method === "DELETE" && c.url.endsWith("/api/jobs/j3"))).toBe(true));
      await vi.waitFor(() => expect(screen.queryByRole("group", { name: "File actions" })).not.toBeInTheDocument());
    } finally {
      window.history.replaceState(null, "", "/");
    }
  });

  it("adds a format to the job on screen instead of uploading again, and lists every download", async () => {
    vi.stubGlobal(
      "ResizeObserver",
      class {
        observe() {}
        disconnect() {}
      },
    );
    const base = mockServer();
    const calls: { method: string; url: string; body?: string }[] = [];
    let outputs = ["pdf"];
    const json = (b: unknown) => new Response(JSON.stringify(b), { status: 200, headers: { "Content-Type": "application/json" } });
    const job = () => ({
      job_id: "j1", filename: "scan.jpg", status: "done", progress: 1, stage: null, stage_name: null, page: null, pages: 1, error: null,
      rounds: [], corrections: 1, intent: { outputs: ["pdf"], known_size: null, target_size: null }, created_at: 0, allow_training: false, outputs,
    });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        calls.push({ method, url, body: typeof init?.body === "string" ? init.body : undefined });
        if (url.endsWith("/api/jobs/j1") && method === "GET") return json(job());
        if (url.endsWith("/api/jobs/j1/outputs") && method === "POST") {
          outputs = [...outputs, JSON.parse(String(init?.body)).format];
          return json(job());
        }
        if (url.endsWith("/api/jobs/j1/pages")) return json([{ page: 1, width_pt: 595, height_pt: 842, images: { original: "", result: "", overlay: "" }, elements: "" }]);
        if (url.endsWith("/api/jobs/j1/report")) {
          // Each format has its own score; the overall score follows the weakest one.
          const own: Record<string, number> = { pdf: 0.7, svg: 0.9 };
          return json({ overall_score: outputs.length > 1 ? 0.72 : 0.7, notes: [], outputs: outputs.map((format) => ({ format, vector_count: 3, score: own[format] })) });
        }
        return base(input);
      }),
    );
    window.history.replaceState(null, "", "/?job=j1");
    const user = userEvent.setup();
    try {
      render(<App />);
      expect(await screen.findByTestId("download-pdf")).toHaveTextContent("Download");
      expect(screen.getByTestId("score")).toHaveTextContent("70%");
      expect(screen.queryByTestId("score-overall")).toBeNull(); // one format: no separate overall score
      const fmt = screen.getByRole("combobox", { name: "Output format" });
      await vi.waitFor(() => expect(within(fmt).getByRole("option", { name: "Editable PDF (.pdf)" })).toBeInTheDocument());
      // The formats list of this test has no Word: offer it like the server would.
      fireEvent.change(fmt, { target: { value: "svg" } });
      expect(await screen.findByTestId("add-format-hint")).toHaveTextContent("the same job gets a SVG file");
      await user.click(screen.getByRole("button", { name: /CONVERT/ }));
      await vi.waitFor(() => expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/api/jobs/j1/outputs"))).toBe(true));
      expect(calls.find((c) => c.url.endsWith("/outputs"))?.body).toBe(JSON.stringify({ format: "svg" }));
      expect(calls.some((c) => c.method === "POST" && /\/api\/jobs$/.test(c.url))).toBe(false); // nothing uploaded again
      // Both formats can be downloaded; the new one is shown first.
      expect(await screen.findByTestId("download-svg")).toHaveTextContent("Download SVG");
      expect(screen.getByTestId("download-svg")).toHaveAttribute("href", "/api/jobs/j1/download/svg");
      expect(screen.getByTestId("download-pdf")).toHaveTextContent("Download Editable PDF");
      // The score is the format on screen's own score; the overall score (weakest format) is shown apart.
      expect(screen.getByTestId("score")).toHaveTextContent("90%");
      expect(screen.getByTestId("score-overall")).toHaveTextContent("All formats together: 72%");
    } finally {
      window.history.replaceState(null, "", "/");
    }
  });

  it("shows the guessed paper size of a photo and sends the size picked from the list as a correction", async () => {
    vi.stubGlobal(
      "ResizeObserver",
      class {
        observe() {}
        disconnect() {}
      },
    );
    const base = mockServer();
    const calls: { method: string; url: string; body?: string }[] = [];
    const json = (b: unknown) => new Response(JSON.stringify(b), { status: 200, headers: { "Content-Type": "application/json" } });
    const job = { job_id: "j2", filename: "photo.jpg", status: "done", progress: 1, stage: null, stage_name: null, page: null, pages: 1, error: null,
      rounds: [], corrections: 0, intent: { outputs: ["pdf"], known_size: null, target_size: null }, created_at: 0, allow_training: false, outputs: ["pdf"] };
    const page = { page: 1, width_pt: 595.28, height_pt: 841.89, source_width_pt: 595.28, source_height_pt: 841.89, images: { original: "", result: "", overlay: "" }, elements: "",
      input_type: "photo", size_basis: "standard", size_name: "A4 直", size_inferred: true, size_confidence: 0.39, size_auto_accept: 0.6,
      size_candidates: [{ name: "A4 直", width_pt: 595.28, height_pt: 841.89, confidence: 0.39, verdict: "snapped" }, { name: "A5 直", width_pt: 419.53, height_pt: 595.28, confidence: 0.2 }] };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        calls.push({ method, url, body: typeof init?.body === "string" ? init.body : undefined });
        if (url.endsWith("/api/jobs/j2") && method === "GET") return json(job);
        if (url.endsWith("/api/jobs/j2/corrections") && method === "POST") return json(job);
        if (url.endsWith("/api/jobs/j2/pages")) return json([page]);
        if (url.endsWith("/api/jobs/j2/report")) return json({ overall_score: 0.7, notes: [], outputs: [{ format: "pdf", vector_count: 0, score: 0.7 }] });
        return base(input);
      }),
    );
    window.history.replaceState(null, "", "/?job=j2");
    try {
      render(<App />);
      expect(await screen.findByTestId("size-guess-value")).toHaveTextContent("A4 portrait · 210 × 297 mm");
      expect(screen.getByTestId("size-confirm")).toHaveTextContent("Only 39% sure");
      const pick = screen.getByRole("combobox", { name: "Change the paper size" });
      expect(within(pick).getByRole("option", { name: "A5 portrait (148 × 210 mm)" })).toBeInTheDocument();
      fireEvent.change(pick, { target: { value: "0" } });
      await vi.waitFor(() => expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/api/jobs/j2/corrections"))).toBe(true));
      const sent = JSON.parse(calls.find((c) => c.url.endsWith("/corrections"))!.body!);
      expect(sent).toEqual([{ field: "size", value: { width: 148, height: 210, unit: "mm" } }]);
      expect(calls.some((c) => c.method === "POST" && /\/api\/jobs$/.test(c.url))).toBe(false); // nothing uploaded again
    } finally {
      window.history.replaceState(null, "", "/");
    }
  });

  it("shows a QR code to open the app on a phone", async () => {
    const base = mockServer();
    const json = (b: unknown) => new Response(JSON.stringify(b), { status: 200, headers: { "Content-Type": "application/json" } });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        if (String(input).endsWith("/api/lan"))
          return json({ lan: true, urls: ["http://192.168.1.20:8000/"], url: "http://192.168.1.20:8000/", qr: { size: 2, rows: ["10", "01"] }, command: "python -m mortise serve --lan" });
        return base(input);
      }),
    );
    const user = userEvent.setup();
    render(<App />);
    await user.click(screen.getByRole("button", { name: "Account" }));
    const qr = await screen.findByRole("img", { name: "QR code for http://192.168.1.20:8000/" });
    expect(qr.querySelector("path")?.getAttribute("d")).toBe("M4 4h1v1h-1zM5 5h1v1h-1z");
    expect(screen.getByTestId("phone-url")).toHaveTextContent("http://192.168.1.20:8000/");
  });

  it("explains how to open the app on a phone when it is not shared on the Wi-Fi", async () => {
    const base = mockServer();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) =>
        String(input).endsWith("/api/lan")
          ? new Response(JSON.stringify({ lan: false, urls: [], url: null, qr: null, command: "python -m mortise serve --lan" }), { status: 200, headers: { "Content-Type": "application/json" } })
          : base(input),
      ),
    );
    const user = userEvent.setup();
    render(<App />);
    await user.click(screen.getByRole("button", { name: "Account" }));
    const sec = await screen.findByTestId("phone-open");
    await vi.waitFor(() => expect(sec).toHaveTextContent("python -m mortise serve --lan"));
    expect(screen.queryByTestId("phone-qr")).not.toBeInTheDocument();
  });

  it("keeps download items disabled until a job is done", async () => {
    const user = userEvent.setup();
    render(<App />);
    await user.click(screen.getByRole("button", { name: "File menu" }));
    const menu = screen.getByRole("menu");
    expect(within(menu).getByRole("menuitem", { name: "Open file…" })).not.toHaveAttribute("aria-disabled");
    expect(within(menu).getByRole("menuitem", { name: "Download" })).toHaveAttribute("aria-disabled", "true");
    expect(within(menu).getByRole("menuitem", { name: "Download report" })).toHaveAttribute("aria-disabled", "true");
    expect(within(menu).getByRole("menuitem", { name: "Delete from server" })).toHaveAttribute("aria-disabled", "true");
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
  });
});
