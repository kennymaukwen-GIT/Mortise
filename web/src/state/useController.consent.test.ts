import { act, renderHook } from "@testing-library/react";
import type { ConsentValue, CreateJobInput, JobStatus } from "../api/types";
import { initialState, type State } from "./store";
import { useController, type ControllerDeps } from "./useController";

const created: CreateJobInput[] = [];
vi.mock("../api/client", async (importOriginal) => {
  const real = await importOriginal<typeof import("../api/client")>();
  return {
    ...real,
    createJob: vi.fn(async (input: CreateJobInput) => {
      created.push(input);
      return { job_id: "j9", filename: "a.pdf", status: "queued", progress: 0 } as unknown as JobStatus;
    }),
    watchJob: vi.fn(() => ({ close() {} })),
  };
});

function deps(consent: ConsentValue, onConsentChanged = vi.fn()): ControllerDeps {
  return { maxMb: 50, accepted: ["application/pdf"], presets: [], formats: [], consent, onConsentChanged, onRecent: vi.fn(), onRecentRemoved: vi.fn(), notify: vi.fn() };
}

describe("useController consent", () => {
  beforeEach(() => {
    created.length = 0;
    localStorage.clear();
  });

  it("sends the three switches with the upload, and allow_training follows keep-a-copy", async () => {
    const state: State = { ...initialState, phase: "loaded", file: new File(["%PDF-1.4"], "a.pdf", { type: "application/pdf" }) };
    const { result } = renderHook(() => useController(state, vi.fn(), deps({ learn: true, keep_copy: false, cloud: false })));
    await act(() => result.current.convert());
    expect(created).toHaveLength(1);
    expect(created[0]).toMatchObject({ learn: true, keep_copy: false, cloud: false, allow_training: false });
  });

  it("stores only the switches the user changed and tells the app", () => {
    const changed = vi.fn();
    const { result } = renderHook(() => useController(initialState, vi.fn(), deps({ learn: true, keep_copy: false, cloud: false }, changed)));
    act(() => result.current.changeConsent({ learn: true, keep_copy: true, cloud: false }));
    expect(localStorage.getItem("mortise.allowTraining")).toBe("true");
    expect(localStorage.getItem("mortise.consent.learn")).toBeNull();
    expect(localStorage.getItem("mortise.consent.cloud")).toBeNull();
    expect(changed).toHaveBeenCalledTimes(1);
  });
});
