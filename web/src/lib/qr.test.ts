import { formatName } from "./catalog";
import { qrPath } from "./qr";

describe("qr", () => {
  it("draws each run of dark modules as one rectangle, inside the quiet zone", () => {
    expect(qrPath(["110", "011"], 4)).toBe("M4 4h2v1h-2zM5 5h2v1h-2z");
    expect(qrPath(["000"])).toBe("");
    expect(qrPath(["1"], 0)).toBe("M0 0h1v1h-1z");
  });
});

describe("format names", () => {
  it("uses the server's label when known, else the built-in short name", () => {
    const formats = [{ format: "docx_fixed", label: "Word（固定版面）(.docx)", label_en: "Word, fixed layout (.docx)", available: true }];
    expect(formatName("docx_fixed", formats, "en")).toBe("Word, fixed layout");
    expect(formatName("docx_fixed", formats, "zh-Hant")).toBe("Word（固定版面）");
    expect(formatName("pdf", null, "en")).toBe("PDF");
    expect(formatName("mystery", [], "en")).toBe("mystery");
  });
});
