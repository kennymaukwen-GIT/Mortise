import { ApiError } from "./client";
import { listMyFiles, revertToRules, setJobConsent } from "./myFiles";

const json = (b: unknown, status = 200) => new Response(JSON.stringify(b), { status, headers: { "Content-Type": "application/json" } });

describe("my files api", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("lists the jobs, or nothing while the server has no list yet", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json([{ job_id: "j1", filename: "a.pdf", created_at: 1, status: "done" }, { nope: 1 }])));
    expect((await listMyFiles()).map((r) => r.job_id)).toEqual(["j1"]);
    vi.stubGlobal("fetch", vi.fn(async () => json({ detail: "Not Found" }, 404)));
    expect(await listMyFiles()).toEqual([]);
    vi.stubGlobal("fetch", vi.fn(async () => json({ detail: "Method Not Allowed" }, 405)));
    expect(await listMyFiles()).toEqual([]);
    vi.stubGlobal("fetch", vi.fn(async () => json({ detail: "只有這台電腦的擁有者可以看" }, 403)));
    await expect(listMyFiles()).rejects.toMatchObject({ status: 403, message: "只有這台電腦的擁有者可以看" });
  });

  it("posts consent changes and the switch back to the rules", async () => {
    const calls: { url: string; init?: RequestInit }[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        calls.push({ url, init });
        return json({ ok: true });
      }),
    );
    await setJobConsent("j 1", { learn: false });
    await revertToRules("j1");
    expect(calls[0].url).toBe("/api/jobs/j%201/consent");
    expect(calls[0].init?.method).toBe("POST");
    expect(calls[0].init?.body).toBe(JSON.stringify({ learn: false }));
    expect(calls[1].url).toBe("/api/jobs/j1/use-rules");
    expect(calls[1].init?.method).toBe("POST");
    vi.stubGlobal("fetch", vi.fn(async () => json({ detail: "區網上傳的工作不能補開" }, 403)));
    const err = await setJobConsent("j1", { learn: true }).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).message).toBe("區網上傳的工作不能補開");
  });
});
