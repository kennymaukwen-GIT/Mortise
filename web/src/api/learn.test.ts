import { fetchLearnStatus } from "./learn";

const json = (b: unknown, status = 200) => new Response(JSON.stringify(b), { status, headers: { "Content-Type": "application/json" } });

describe("learn api", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("reads the owner's status with the consent defaults (same-origin, with the cookie)", async () => {
    const fetchMock = vi.fn(async () => json({ owner: true, enabled: true, consent_defaults: { learn: true, keep_copy: false, cloud: false }, slots: [], warnings: ["icloud"], later: 1 }));
    vi.stubGlobal("fetch", fetchMock);
    const s = await fetchLearnStatus();
    expect(s).toMatchObject({ owner: true, enabled: true, consent_defaults: { learn: true, keep_copy: false, cloud: false }, slots: [], warnings: ["icloud"], later: 1 });
    expect(fetchMock).toHaveBeenCalledWith("/api/learn/status", expect.objectContaining({ credentials: "same-origin" }));
  });

  it("treats anything else as not the owner", async () => {
    for (const res of [json({ owner: false }), json({ owner: "yes" }), json({}, 403), json({}, 404), new Response("<html>", { status: 200 })]) {
      vi.stubGlobal("fetch", vi.fn(async () => res));
      expect(await fetchLearnStatus()).toEqual({ owner: false });
    }
    vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new TypeError("offline"))));
    expect(await fetchLearnStatus()).toEqual({ owner: false });
  });

  it("drops consent defaults it cannot read", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ owner: true, consent_defaults: { learn: "on" } })));
    const s = await fetchLearnStatus();
    expect(s.owner).toBe(true);
    expect(s.consent_defaults).toBeUndefined();
  });
});
