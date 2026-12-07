// Minimal EXIF reading and writing for JPEG files: only the camera facts the server uses.
//
// When a big photo is shrunk in the browser (canvas → JPEG), the new file has no EXIF at all. The server uses:
//   - Make / Model (step ①: "taken with a camera" — only a side clue, the picture itself decides),
//   - FocalLengthIn35mmFilm and PixelXDimension / PixelYDimension (step ②: perspective from the known focal length;
//     the pixel dimensions tell it whether the photo was cropped — only their ratio is compared, so a uniform shrink is fine),
//   - SubjectDistance (step ②: how far the camera was focused, one clue for the paper size; a distance in metres, nothing personal).
// Orientation is written as 1: the canvas already drew the picture upright.
// Nothing else is copied (no location, no dates, no thumbnail, no maker notes).

export interface CameraExif {
  orientation: number | null;
  make: string | null;
  model: string | null;
  /** FocalLength (mm), RATIONAL. */
  focalLength: [number, number] | null;
  /** FocalLengthIn35mmFilm (mm). */
  focal35: number | null;
  pixelX: number | null;
  pixelY: number | null;
  /** SubjectDistance (m), RATIONAL as written by the camera (0 = unknown, 0xFFFFFFFF/1 = infinity; the server ignores both). */
  subjectDistance?: [number, number] | null;
}

const TAG = {
  make: 271,
  model: 272,
  orientation: 274,
  exifIfd: 34665,
  subjectDistance: 37382,
  focalLength: 37386,
  pixelX: 40962,
  pixelY: 40963,
  focal35: 41989,
} as const;

const TYPE_SIZE: Record<number, number> = { 1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1, 9: 4, 10: 8, 12: 8 };

/** The TIFF block inside the JPEG's "Exif" APP1 segment (offset, length), or null. */
function findTiff(view: DataView): { start: number; end: number } | null {
  if (view.byteLength < 4 || view.getUint16(0) !== 0xffd8) return null;
  let off = 2;
  while (off + 4 <= view.byteLength) {
    if (view.getUint8(off) !== 0xff) return null;
    const marker = view.getUint8(off + 1);
    if (marker === 0xd8 || (marker >= 0xd0 && marker <= 0xd7) || marker === 0x01) {
      off += 2;
      continue;
    }
    if (marker === 0xda || marker === 0xd9) return null; // image data starts: no EXIF before it
    const len = view.getUint16(off + 2);
    if (len < 2 || off + 2 + len > view.byteLength) return null;
    if (
      marker === 0xe1 &&
      len >= 8 &&
      view.getUint32(off + 4) === 0x45786966 && // "Exif"
      view.getUint16(off + 8) === 0
    ) {
      return { start: off + 10, end: off + 2 + len };
    }
    off += 2 + len;
  }
  return null;
}

/** Read the camera facts from a JPEG (ArrayBuffer of the whole file, or at least its first 128 KB). */
export function readCameraExif(buf: ArrayBuffer): CameraExif | null {
  const view = new DataView(buf);
  const tiff = findTiff(view);
  if (!tiff) return null;
  const { start, end } = tiff;
  if (end - start < 8) return null;
  const order = view.getUint16(start);
  if (order !== 0x4949 && order !== 0x4d4d) return null;
  const le = order === 0x4949;
  const u16 = (o: number) => view.getUint16(start + o, le);
  const u32 = (o: number) => view.getUint32(start + o, le);
  const inside = (o: number, n: number) => o >= 0 && start + o + n <= end;
  if (!inside(2, 6) || u16(2) !== 42) return null;

  const out: CameraExif = {
    orientation: null,
    make: null,
    model: null,
    focalLength: null,
    focal35: null,
    pixelX: null,
    pixelY: null,
  }; // subjectDistance: only set when the camera wrote it
  const readIfd = (ifd: number, visit: (tag: number, type: number, count: number, valueOff: number) => void) => {
    if (!inside(ifd, 2)) return;
    const n = u16(ifd);
    for (let i = 0; i < n && i < 512; i++) {
      const e = ifd + 2 + i * 12;
      if (!inside(e, 12)) return;
      const type = u16(e + 2);
      const count = u32(e + 4);
      const size = (TYPE_SIZE[type] ?? 0) * count;
      const valueOff = size <= 4 ? e + 8 : u32(e + 8);
      if (size === 0 || !inside(valueOff, size)) continue;
      visit(u16(e), type, count, valueOff);
    }
  };
  const ascii = (o: number, count: number) => {
    let s = "";
    for (let i = 0; i < count; i++) {
      const c = view.getUint8(start + o + i);
      if (c === 0) break;
      s += String.fromCharCode(c);
    }
    return s.trim() || null;
  };
  const int = (type: number, o: number) => (type === 3 ? u16(o) : type === 4 ? u32(o) : null);
  let exifIfd: number | null = null;
  readIfd(u32(4), (tag, type, count, o) => {
    if (tag === TAG.make && type === 2) out.make = ascii(o, count);
    else if (tag === TAG.model && type === 2) out.model = ascii(o, count);
    else if (tag === TAG.orientation) out.orientation = int(type, o);
    else if (tag === TAG.exifIfd) exifIfd = int(type, o);
  });
  if (exifIfd != null) {
    readIfd(exifIfd, (tag, type, _count, o) => {
      if (tag === TAG.focalLength && type === 5) {
        const den = u32(o + 4);
        if (den) out.focalLength = [u32(o), den];
      } else if (tag === TAG.focalLength && type === 12) {
        // Some programs write it as a DOUBLE: keep it as a rational with 3 decimals.
        const mm = view.getFloat64(start + o, le);
        if (Number.isFinite(mm) && mm > 0) out.focalLength = [Math.round(mm * 1000), 1000];
      } else if (tag === TAG.subjectDistance && type === 5) {
        out.subjectDistance = [u32(o), u32(o + 4)];
      } else if (tag === TAG.focal35) out.focal35 = int(type, o);
      else if (tag === TAG.pixelX) out.pixelX = int(type, o);
      else if (tag === TAG.pixelY) out.pixelY = int(type, o);
    });
  }
  return out;
}

/** True when there is anything worth writing back. */
export function hasCameraFacts(e: CameraExif | null): e is CameraExif {
  return !!e && !!(e.make || e.model || e.focal35 || e.focalLength);
}

interface Entry {
  tag: number;
  type: number;
  count: number;
  /** Bytes of the value (already in little-endian order). */
  data: Uint8Array;
}

function asciiBytes(s: string): Uint8Array {
  // EXIF ASCII is 7-bit; anything else becomes "?" (camera names are plain ASCII in practice).
  const b = new Uint8Array(s.length + 1);
  for (let i = 0; i < s.length; i++) {
    const c = s.charCodeAt(i);
    b[i] = c >= 0x20 && c < 0x7f ? c : 0x3f;
  }
  return b;
}

function le(n: number, size: 2 | 4): Uint8Array {
  const b = new Uint8Array(size);
  const v = new DataView(b.buffer);
  if (size === 2) v.setUint16(0, n, true);
  else v.setUint32(0, n >>> 0, true);
  return b;
}

/**
 * An "Exif" APP1 segment (marker included) with the camera facts and Orientation = 1.
 * Little-endian TIFF: IFD0 (Make, Model, Orientation, pointer to the Exif IFD) and the Exif IFD
 * (SubjectDistance, FocalLength, PixelXDimension, PixelYDimension, FocalLengthIn35mmFilm). Tags are written in ascending order.
 */
export function buildExifSegment(e: CameraExif): Uint8Array<ArrayBuffer> {
  const ifd0: Entry[] = [];
  if (e.make) ifd0.push({ tag: TAG.make, type: 2, count: e.make.length + 1, data: asciiBytes(e.make) });
  if (e.model) ifd0.push({ tag: TAG.model, type: 2, count: e.model.length + 1, data: asciiBytes(e.model) });
  ifd0.push({ tag: TAG.orientation, type: 3, count: 1, data: le(1, 2) });
  const sub: Entry[] = [];
  if (e.subjectDistance) {
    const d = new Uint8Array(8);
    d.set(le(e.subjectDistance[0], 4), 0);
    d.set(le(e.subjectDistance[1], 4), 4);
    sub.push({ tag: TAG.subjectDistance, type: 5, count: 1, data: d });
  }
  if (e.focalLength) {
    const d = new Uint8Array(8);
    d.set(le(e.focalLength[0], 4), 0);
    d.set(le(e.focalLength[1], 4), 4);
    sub.push({ tag: TAG.focalLength, type: 5, count: 1, data: d });
  }
  if (e.pixelX) sub.push({ tag: TAG.pixelX, type: 4, count: 1, data: le(e.pixelX, 4) });
  if (e.pixelY) sub.push({ tag: TAG.pixelY, type: 4, count: 1, data: le(e.pixelY, 4) });
  if (e.focal35) sub.push({ tag: TAG.focal35, type: 3, count: 1, data: le(e.focal35, 2) });
  if (sub.length) ifd0.push({ tag: TAG.exifIfd, type: 4, count: 1, data: le(0, 4) }); // offset filled in below

  const ifdSize = (n: number) => 2 + n * 12 + 4;
  const ifd0Off = 8;
  const subOff = ifd0Off + ifdSize(ifd0.length);
  let dataOff = subOff + (sub.length ? ifdSize(sub.length) : 0);
  const tiffLen = dataOff + [...ifd0, ...sub].reduce((n, x) => n + (x.data.length > 4 ? x.data.length + (x.data.length % 2) : 0), 0);
  const tiff = new Uint8Array(tiffLen);
  const v = new DataView(tiff.buffer);
  tiff.set([0x49, 0x49, 42, 0], 0);
  v.setUint32(4, ifd0Off, true);
  const writeIfd = (at: number, entries: Entry[]) => {
    v.setUint16(at, entries.length, true);
    entries.forEach((x, i) => {
      const e0 = at + 2 + i * 12;
      v.setUint16(e0, x.tag, true);
      v.setUint16(e0 + 2, x.type, true);
      v.setUint32(e0 + 4, x.count, true);
      if (x.tag === TAG.exifIfd) v.setUint32(e0 + 8, subOff, true);
      else if (x.data.length <= 4) tiff.set(x.data, e0 + 8);
      else {
        v.setUint32(e0 + 8, dataOff, true);
        tiff.set(x.data, dataOff);
        dataOff += x.data.length + (x.data.length % 2); // values start on even offsets
      }
    });
    v.setUint32(at + 2 + entries.length * 12, 0, true); // no next IFD
  };
  writeIfd(ifd0Off, ifd0);
  if (sub.length) writeIfd(subOff, sub);

  const seg = new Uint8Array(4 + 6 + tiff.length);
  seg.set([0xff, 0xe1], 0);
  new DataView(seg.buffer).setUint16(2, 2 + 6 + tiff.length);
  seg.set([0x45, 0x78, 0x69, 0x66, 0, 0], 4); // "Exif\0\0"
  seg.set(tiff, 10);
  return seg;
}

/** Put an APP1 segment right after the JPEG's start-of-image marker. */
export function insertSegment(jpeg: Uint8Array<ArrayBuffer>, segment: Uint8Array): Uint8Array<ArrayBuffer> {
  if (jpeg.length < 2 || jpeg[0] !== 0xff || jpeg[1] !== 0xd8) return jpeg;
  const out = new Uint8Array(jpeg.length + segment.length);
  out.set(jpeg.subarray(0, 2), 0);
  out.set(segment, 2);
  out.set(jpeg.subarray(2), 2 + segment.length);
  return out;
}
