// Checks done in the browser before anything is uploaded.
export type FileKind = "pdf" | "image";

export type FileCheck =
  | { ok: true; kind: FileKind; mime: string }
  | { ok: false; reason: "type" }
  | { ok: false; reason: "size"; sizeMb: number };

const EXT_MIME: Record<string, string> = {
  pdf: "application/pdf",
  png: "image/png",
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  jpe: "image/jpeg",
};

/** Browsers sometimes report an empty or generic type; fall back to the extension. */
export function mimeOf(file: { name: string; type: string }): string {
  const t = (file.type || "").toLowerCase();
  if (t && t !== "application/octet-stream") return t === "image/jpg" || t === "image/pjpeg" ? "image/jpeg" : t;
  const ext = file.name.toLowerCase().split(".").pop() ?? "";
  return EXT_MIME[ext] ?? t;
}

export function checkFile(file: { name: string; type: string; size: number }, accepted: string[], maxMb: number): FileCheck {
  const mime = mimeOf(file);
  if (!accepted.includes(mime)) return { ok: false, reason: "type" };
  const sizeMb = file.size / (1024 * 1024);
  if (sizeMb > maxMb) return { ok: false, reason: "size", sizeMb };
  return { ok: true, kind: mime === "application/pdf" ? "pdf" : "image", mime };
}

/**
 * The file picker's `accept` list: JPEG first and no HEIC (sources and what each browser does: docs/mobile.md §3).
 * - iPhone photo library: WebKit asks the picker for the "compatible" form (HEIC → JPEG) whatever `accept` says
 *   (WKFileUploadPanel.mm; the option to keep the original format is off by default).
 * - Safari on a Mac: a HEIC file is converted to the first listed type the system can write, so JPEG first matters;
 *   with only `image/*` it is not converted (WebKit commits 1fd3fe3f40, ac5ea97ba2).
 * - Listing `image/heic` made Safari 17 turn JPEG and PNG into HEIC (fixed in WebKit 4a46daaf00): never list it.
 * HEIC that still arrives (e.g. from the Files app on another browser) is converted in lib/imagePrep.ts.
 */
export function pickerAccept(accepted: string[]): string {
  const mimes = accepted.filter((m) => !/^image\/hei[cf]/i.test(m));
  const ordered = [...mimes.filter((m) => m === "image/jpeg"), ...mimes.filter((m) => m !== "image/jpeg")];
  return [...new Set([...ordered, ".jpg", ".jpeg", ".png", ".pdf"])].join(",");
}

/**
 * `accept` of the "Take a photo" input (with capture="environment"). Image types only, so the camera opens directly:
 * iOS opens it when an accepted type is an image type (WKFileUploadPanel.mm), Chrome on Android when every accepted
 * type is an image type (SelectFileDialog.java). A photo from the iOS camera is always handed over as a JPEG
 * ("image.jpg", without the camera facts); JPEG first so that, without a camera, the picker that opens instead also
 * hands over JPEG. Checked in the browsers' source code, not on a real phone (docs/mobile.md §3).
 */
export const CAMERA_ACCEPT = "image/jpeg,image/png";

/** Sniff the first bytes so a renamed file is caught before upload. */
export async function sniff(file: Blob): Promise<"pdf" | "png" | "jpeg" | null> {
  const head = new Uint8Array(await file.slice(0, 1024).arrayBuffer());
  const s = String.fromCharCode(...head.slice(0, 1024));
  if (s.includes("%PDF-")) return "pdf";
  if (head[0] === 0x89 && head[1] === 0x50 && head[2] === 0x4e && head[3] === 0x47) return "png";
  if (head[0] === 0xff && head[1] === 0xd8 && head[2] === 0xff) return "jpeg";
  return null;
}

export function shortName(name: string, max = 22): string {
  if (name.length <= max) return name;
  const dot = name.lastIndexOf(".");
  const ext = dot > 0 && name.length - dot <= 6 ? name.slice(dot) : "";
  const keep = max - ext.length - 1;
  return name.slice(0, Math.max(4, keep)) + "…" + ext;
}
