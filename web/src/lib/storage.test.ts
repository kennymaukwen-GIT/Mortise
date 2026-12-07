import { loadAllowTraining, loadConsent, loadLang, loadRecent, removeRecent, resolveConsent, saveAllowTraining, saveConsent, saveLang, saveRecent, upsertRecent } from "./storage";

describe("storage", () => {
  beforeEach(() => localStorage.clear());

  it("remembers the language and the training consent (default off)", () => {
    expect(loadAllowTraining()).toBe(false);
    saveAllowTraining(true);
    expect(loadAllowTraining()).toBe(true);
    saveLang("zh-Hant");
    expect(loadLang()).toBe("zh-Hant");
  });

  it("keeps recent jobs newest first, without duplicates", () => {
    let list = upsertRecent([], { jobId: "a", filename: "a.pdf", format: "svg", createdAt: 1 });
    list = upsertRecent(list, { jobId: "b", filename: "b.pdf", format: "pdf", createdAt: 2 });
    list = upsertRecent(list, { jobId: "a", filename: "a.pdf", format: "svg", createdAt: 3, score: 0.9 });
    expect(list.map((j) => j.jobId)).toEqual(["a", "b"]);
    expect(list[0].score).toBe(0.9);
    saveRecent(list);
    expect(loadRecent()).toEqual(list);
    expect(removeRecent(list, "a").map((j) => j.jobId)).toEqual(["b"]);
  });

  it("ignores corrupt data", () => {
    localStorage.setItem("mortise.recentJobs", "{not json");
    expect(loadRecent()).toEqual([]);
    localStorage.setItem("mortise.recentJobs", JSON.stringify([{ nope: 1 }, { jobId: "x", filename: "x", format: "svg", createdAt: 1 }]));
    expect(loadRecent().map((j) => j.jobId)).toEqual(["x"]);
  });

  it("stores only the consent switches the user changed; keep_copy is the old allow-training key", () => {
    expect(loadConsent()).toEqual({});
    saveConsent({ learn: false });
    expect(loadConsent()).toEqual({ learn: false });
    expect(localStorage.getItem("mortise.consent.learn")).toBe("false");
    saveConsent({ keep_copy: true, cloud: true });
    expect(localStorage.getItem("mortise.allowTraining")).toBe("true");
    expect(loadAllowTraining()).toBe(true);
    expect(loadConsent()).toEqual({ learn: false, keep_copy: true, cloud: true });
    // A choice made before the rename (the old switch) still counts.
    localStorage.clear();
    saveAllowTraining(true);
    expect(loadConsent()).toEqual({ keep_copy: true });
    localStorage.setItem("mortise.consent.cloud", "maybe");
    expect(loadConsent()).toEqual({ keep_copy: true });
  });

  it("works out the upload switches: owner defaults from the server, everything off otherwise", () => {
    // Owner: the server's defaults (only learn on by the spec), or the spec's defaults when the server sent none.
    expect(resolveConsent(true, { learn: true, keep_copy: false, cloud: false }, {})).toEqual({ learn: true, keep_copy: false, cloud: false });
    expect(resolveConsent(true, undefined, {})).toEqual({ learn: true, keep_copy: false, cloud: false });
    expect(resolveConsent(true, { learn: false, keep_copy: true, cloud: true }, {})).toEqual({ learn: false, keep_copy: true, cloud: true });
    // What this browser stored wins over the defaults.
    expect(resolveConsent(true, { learn: true, keep_copy: false, cloud: false }, { learn: false, cloud: true })).toEqual({ learn: false, keep_copy: false, cloud: true });
    // Not the owner (LAN, or the server could not be asked): all off; only learn and keep_copy can be switched on.
    expect(resolveConsent(false, { learn: true, keep_copy: true, cloud: true }, {})).toEqual({ learn: false, keep_copy: false, cloud: false });
    expect(resolveConsent(false, undefined, { learn: true, keep_copy: true, cloud: true })).toEqual({ learn: true, keep_copy: true, cloud: false });
  });
});
