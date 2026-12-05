// Getting phone photos ready before they are shown and uploaded: iPhone HEIC → JPEG, big photos shrunk.
//
// HEIC (iPhone's default photo format) is not accepted by the server. When the browser can decode it
// (Safari draws HEIC in <img>), it is turned into a JPEG here; otherwise the user gets a plain explanation.
// On an iPhone the browser itself usually hands over JPEG (camera: always; photo library: the "compatible" form),
// and Safari on a Mac converts HEIC to the first type in `accept` (JPEG). Sources in docs/mobile.md §3 (WebKit
// source and commits; not tried on a real iPhone here). This is the fallback when a HEIC still arrives.
//
// Photos whose long side is above MAX_UPLOAD_SIDE are shrunk to it and saved as JPEG (quality JPEG_QUALITY),
// drawn upright (the browser applies the EXIF orientation when it draws the picture), with the camera facts the
// server uses copied into a small new EXIF block (lib/exif.ts). Smaller photos, PNGs and PDFs are sent untouched.

import { buildExifSegment, hasCameraFacts, insertSegment, readCameraExif, type CameraExif } from "./exif";
import { MAX_CANVAS_PIXELS } from "./localDoc";

/**
 * Long side (pixels) above which a photo is shrunk before upload.
 * 4096 keeps a 12 MP phone photo (4032 × 3024, iPhone default) untouched, and turns a 48 MP one (8064 × 6048) into
 * 4096 × 3072: a page filling most of the frame still has about 250 dpi, well above the 150 dpi the server works at
 * (step ②'s working image), and the upload shrinks about 4× (measured in docs/mobile.md). It also stays under the
 * canvas size iOS Safari can draw (about 16.7 million pixels).
 */
export const MAX_UPLOAD_SIDE = 4096;
/** JPEG quality of a shrunk or converted photo (0–1). */
export const JPEG_QUALITY = 0.9;

export type PrepKind = "heic" | "jpeg" | "other";

/** Why a photo could not be prepared. */
export class PrepError extends Error {
  readonly reason: "heic" | "decode";
  constructor(reason: "heic" | "decode", message?: string) {
    super(message ?? reason);
    this.reason = reason;
  }
}

const HEIC_BRANDS = new Set(["heic", "heix", "hevc", "hevx", "heim", "heis", "hevm", "hevs", "mif1", "msf1"]);
const AVIF_BRANDS = new Set(["avif", "avis"]);

function brand(head: Uint8Array, at: number): string {
  return String.fromCharCode(head[at], head[at + 1], head[at + 2], head[at + 3]);
}

/** The first bytes say HEIC/HEIF (an ISO BMFF "ftyp" box with an HEIF brand; AVIF is not HEIC). */
export function isHeicHead(head: Uint8Array): boolean {
  if (head.length < 16 || brand(head, 4) !== "ftyp") return false;
  const size = (head[0] << 24) | (head[1] << 16) | (head[2] << 8) | head[3];
  const end = Math.min(head.length, size >= 16 && size <= 4096 ? size : 64);
  const major = brand(head, 8);
  if (AVIF_BRANDS.has(major)) return false;
  const brands = [major];
  for (let i = 16; i + 4 <= end; i += 4) brands.push(brand(head, i));
  return brands.some((b) => HEIC_BRANDS.has(b));
}

/** HEIC by name or type, for when the bytes cannot be read yet. */
export function looksHeic(file: { name: string; type: string }): boolean {
  return /^image\/hei[cf](-sequence)?$/i.test(file.type || "") || /\.(heic|heif)$/i.test(file.name);
}

/** What kind of picture the bytes are. */
export async function prepKind(file: Blob & { name?: string; type: string }): Promise<PrepKind> {
  const head = new Uint8Array(await file.slice(0, 64).arrayBuffer());
  if (isHeicHead(head)) return "heic";
  if (head[0] === 0xff && head[1] === 0xd8 && head[2] === 0xff) return "jpeg";
  return "other";
}

/** Size after shrinking (long side at most MAX_UPLOAD_SIDE, area under the canvas limit), or null when it fits. */
export function shrunkSize(w: number, h: number, maxSide = MAX_UPLOAD_SIDE, maxPixels = MAX_CANVAS_PIXELS): { width: number; height: number } | null {
  let scale = Math.min(1, maxSide / Math.max(w, h));
  if (w * h * scale * scale > maxPixels) scale = Math.sqrt(maxPixels / (w * h));
  if (scale >= 1) return null;
  return { width: Math.max(1, Math.round(w * scale)), height: Math.max(1, Math.round(h * scale)) };
}

/** A decoded picture (upright: the browser applies the EXIF orientation) that can be drawn into a JPEG. */
export interface Decoded {
  width: number;
  height: number;
  toJpeg(width: number, height: number, quality: number): Promise<Blob>;
  close(): void;
}

export interface PrepDeps {
  decode(file: Blob): Promise<Decoded>;
}

/** Decode with an <img> (applies EXIF orientation; Safari also reads HEIC) and draw on a canvas. */
export const browserDeps: PrepDeps = {
  async decode(file: Blob): Promise<Decoded> {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.decoding = "async";
    img.src = url;
    try {
      await img.decode();
    } catch (e) {
      URL.revokeObjectURL(url);
      throw e;
    }
    return {
      width: img.naturalWidth,
      height: img.naturalHeight,
      async toJpeg(width, height, quality) {
        const canvas = document.createElement("canvas");
        canvas.width = width;
        canvas.height = height;
        const ctx = canvas.getContext("2d");
        if (!ctx) throw new Error("no 2d canvas");
        ctx.imageSmoothingEnabled = true;
        ctx.imageSmoothingQuality = "high";
        ctx.fillStyle = "#fff"; // transparent parts (none in photos) become white, not black
        ctx.fillRect(0, 0, width, height);
        ctx.drawImage(img, 0, 0, width, height);
        const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/jpeg", quality));
        canvas.width = canvas.height = 0; // free the memory now (iOS keeps canvases around)
        if (!blob) throw new Error("canvas.toBlob failed");
        return blob;
      },
      close() {
        URL.revokeObjectURL(url);
        img.src = "";
      },
    };
  },
};

export interface PrepInfo {
  kind: PrepKind;
  /** The file was changed (converted or shrunk). */
  changed: boolean;
  convertedFromHeic: boolean;
  /** Upright pixel size before and after. */
  from: [number, number] | null;
  to: [number, number] | null;
  bytesBefore: number;
  bytesAfter: number;
  /** Camera facts copied into the new file (false when the original had none, or for HEIC). */
  exifKept: boolean;
  /** The photo was too big to shrink in this browser (drawing it failed): the original file is sent instead. */
  shrinkFailed?: boolean;
}

export interface Prepared {
  file: File;
  info: PrepInfo;
}

function renamed(name: string, ext: string): string {
  const dot = name.lastIndexOf(".");
  return (dot > 0 ? name.slice(0, dot) : name || "photo") + ext;
}

/**
 * Get a picture ready for preview and upload: HEIC → JPEG (or PrepError("heic") when this browser cannot decode it),
 * JPEG with a long side above `maxSide` → shrunk JPEG with the camera facts kept. Anything else comes back unchanged.
 */
export async function preparePicture(file: File, deps: PrepDeps = browserDeps, maxSide = MAX_UPLOAD_SIDE): Promise<Prepared> {
  const kind = await prepKind(file);
  // iOS may hand over a JPEG still named "IMG_0001.HEIC" (type image/heic): label it by its bytes.
  const labelled = kind === "jpeg" && looksHeic(file) ? new File([file], renamed(file.name, ".jpg"), { type: "image/jpeg", lastModified: file.lastModified }) : file;
  const same: Prepared = {
    file: labelled,
    info: { kind, changed: false, convertedFromHeic: false, from: null, to: null, bytesBefore: file.size, bytesAfter: file.size, exifKept: true },
  };
  if (kind === "other") return same;
  let pic: Decoded;
  try {
    pic = await deps.decode(file);
  } catch (e) {
    if (kind === "heic") throw new PrepError("heic", e instanceof Error ? e.message : String(e));
    return same; // the preview will say if the JPEG is broken; nothing to shrink
  }
  try {
    const from: [number, number] = [pic.width, pic.height];
    if (!pic.width || !pic.height) {
      if (kind === "heic") throw new PrepError("heic", "empty picture");
      return same;
    }
    const size = shrunkSize(pic.width, pic.height, maxSide);
    if (!size && kind === "jpeg") return { ...same, info: { ...same.info, from, to: from } };
    let { width, height } = size ?? { width: pic.width, height: pic.height };
    let exif: CameraExif | null = null;
    if (kind === "jpeg") exif = readCameraExif(await file.slice(0, 256 * 1024).arrayBuffer());
    let bytes: Uint8Array<ArrayBuffer>;
    try {
      bytes = new Uint8Array(await (await pic.toJpeg(width, height, JPEG_QUALITY)).arrayBuffer());
    } catch (e) {
      // Drawing the picture failed (e.g. iOS runs out of canvas memory: canvas.toBlob gives null).
      // A JPEG is sent as it is (the server takes up to its size limit); a HEIC must become a JPEG, so try once at half size.
      if (kind === "jpeg") return { ...same, info: { ...same.info, from, to: from, shrinkFailed: true } };
      const half = shrunkSize(width, height, Math.max(1, Math.round(Math.max(width, height) / 2)));
      if (!half) throw new PrepError("heic", e instanceof Error ? e.message : String(e));
      ({ width, height } = half);
      try {
        bytes = new Uint8Array(await (await pic.toJpeg(width, height, JPEG_QUALITY)).arrayBuffer());
      } catch (e2) {
        throw new PrepError("heic", e2 instanceof Error ? e2.message : String(e2));
      }
    }
    let keep = hasCameraFacts(exif);
    if (keep) {
      try {
        bytes = insertSegment(bytes, buildExifSegment(exif!));
      } catch {
        keep = false; // the server tells a photo from a screenshot by the picture itself as well (docs/mobile.md)
      }
    }
    const out = new File([bytes], renamed(file.name, ".jpg"), { type: "image/jpeg", lastModified: file.lastModified });
    return {
      file: out,
      info: { kind, changed: true, convertedFromHeic: kind === "heic", from, to: [width, height], bytesBefore: file.size, bytesAfter: out.size, exifKept: keep },
    };
  } finally {
    pic.close();
  }
}
