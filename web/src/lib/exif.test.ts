import { buildExifSegment, hasCameraFacts, insertSegment, readCameraExif, type CameraExif } from "./exif";

/** A JPEG skeleton: SOI, the given segments, then the start of image data (enough for the reader). */
function jpeg(...segments: Uint8Array[]): ArrayBuffer {
  const parts = [new Uint8Array([0xff, 0xd8]), ...segments, new Uint8Array([0xff, 0xda, 0, 2, 1, 2, 3])];
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let o = 0;
  for (const p of parts) {
    out.set(p, o);
    o += p.length;
  }
  return out.buffer;
}

const JFIF = new Uint8Array([0xff, 0xe0, 0, 16, 0x4a, 0x46, 0x49, 0x46, 0, 1, 1, 0, 0, 1, 0, 1, 0, 0]);

/** Big-endian ("MM") EXIF by hand: Make "Acme", Orientation 6, Exif IFD with FocalLengthIn35mmFilm 26. */
function bigEndianExif(): Uint8Array {
  const tiff = new Uint8Array(8 + (2 + 3 * 12 + 4) + (2 + 1 * 12 + 4) + 6);
  const v = new DataView(tiff.buffer);
  tiff.set([0x4d, 0x4d, 0, 42]);
  v.setUint32(4, 8);
  const ifd0 = 8;
  const sub = ifd0 + 2 + 3 * 12 + 4;
  const data = sub + 2 + 12 + 4;
  v.setUint16(ifd0, 3);
  // Make (ASCII, 5 bytes → stored at `data`)
  v.setUint16(ifd0 + 2, 271);
  v.setUint16(ifd0 + 4, 2);
  v.setUint32(ifd0 + 6, 5);
  v.setUint32(ifd0 + 10, data);
  tiff.set([0x41, 0x63, 0x6d, 0x65, 0], data);
  // Orientation (SHORT 6, inline, left-justified)
  v.setUint16(ifd0 + 14, 274);
  v.setUint16(ifd0 + 16, 3);
  v.setUint32(ifd0 + 18, 1);
  v.setUint16(ifd0 + 22, 6);
  // Exif IFD pointer
  v.setUint16(ifd0 + 26, 34665);
  v.setUint16(ifd0 + 28, 4);
  v.setUint32(ifd0 + 30, 1);
  v.setUint32(ifd0 + 34, sub);
  v.setUint32(ifd0 + 38, 0);
  v.setUint16(sub, 1);
  v.setUint16(sub + 2, 41989);
  v.setUint16(sub + 4, 3);
  v.setUint32(sub + 6, 1);
  v.setUint16(sub + 10, 26);
  const seg = new Uint8Array(10 + tiff.length);
  seg.set([0xff, 0xe1]);
  new DataView(seg.buffer).setUint16(2, 8 + tiff.length);
  seg.set([0x45, 0x78, 0x69, 0x66, 0, 0], 4);
  seg.set(tiff, 10);
  return seg;
}

describe("exif", () => {
  const facts: CameraExif = { orientation: 6, make: "Fictional", model: "Phone 1 Pro", focalLength: [6860, 1000], focal35: 24, pixelX: 8064, pixelY: 6048 };

  it("writes the camera facts and reads them back, with Orientation 1", () => {
    const seg = buildExifSegment(facts);
    expect(seg[0]).toBe(0xff);
    expect(seg[1]).toBe(0xe1);
    expect(new DataView(seg.buffer).getUint16(2)).toBe(seg.length - 2);
    const back = readCameraExif(jpeg(JFIF, seg));
    expect(back).toEqual({ ...facts, orientation: 1 });
  });

  it("keeps the subject distance (a paper-size clue for step ②)", () => {
    const withDistance: CameraExif = { ...facts, subjectDistance: [35, 100] };
    const seg = buildExifSegment(withDistance);
    expect(readCameraExif(jpeg(JFIF, seg))).toEqual({ ...withDistance, orientation: 1 });
  });

  it("finds the EXIF block after other segments and reads big-endian files", () => {
    expect(readCameraExif(jpeg(JFIF, bigEndianExif()))).toEqual({ orientation: 6, make: "Acme", model: null, focalLength: null, focal35: 26, pixelX: null, pixelY: null });
  });

  it("reads a focal length written as a DOUBLE", () => {
    // Little-endian TIFF: IFD0 with only the Exif IFD pointer; Exif IFD with FocalLength as DOUBLE 6.86.
    const tiff = new Uint8Array(8 + 18 + 18 + 8);
    const v = new DataView(tiff.buffer);
    tiff.set([0x49, 0x49, 42, 0]);
    v.setUint32(4, 8, true);
    v.setUint16(8, 1, true);
    v.setUint16(10, 34665, true);
    v.setUint16(12, 4, true);
    v.setUint32(14, 1, true);
    v.setUint32(18, 26, true);
    v.setUint16(26, 1, true);
    v.setUint16(28, 37386, true);
    v.setUint16(30, 12, true);
    v.setUint32(32, 1, true);
    v.setUint32(36, 44, true);
    v.setFloat64(44, 6.86, true);
    const seg = new Uint8Array(10 + tiff.length);
    seg.set([0xff, 0xe1]);
    new DataView(seg.buffer).setUint16(2, 8 + tiff.length);
    seg.set([0x45, 0x78, 0x69, 0x66, 0, 0], 4);
    seg.set(tiff, 10);
    expect(readCameraExif(jpeg(seg))?.focalLength).toEqual([6860, 1000]);
  });

  it("returns null for files without EXIF or that are not JPEG", () => {
    expect(readCameraExif(jpeg(JFIF))).toBeNull();
    expect(readCameraExif(new Uint8Array([0x89, 0x50, 0x4e, 0x47]).buffer)).toBeNull();
    expect(readCameraExif(new Uint8Array([0xff, 0xd8, 0xff, 0xe1, 0xff, 0xff]).buffer)).toBeNull(); // segment longer than the file
  });

  it("writes only what is known", () => {
    const seg = buildExifSegment({ orientation: 3, make: "LG", model: null, focalLength: null, focal35: null, pixelX: null, pixelY: null });
    expect(readCameraExif(jpeg(seg))).toEqual({ orientation: 1, make: "LG", model: null, focalLength: null, focal35: null, pixelX: null, pixelY: null });
    expect(hasCameraFacts(null)).toBe(false);
    expect(hasCameraFacts({ orientation: 6, make: null, model: null, focalLength: null, focal35: null, pixelX: 10, pixelY: 10 })).toBe(false);
    expect(hasCameraFacts(facts)).toBe(true);
  });

  it("inserts a segment right after the start-of-image marker", () => {
    const body = new Uint8Array(jpeg(JFIF));
    const seg = buildExifSegment(facts);
    const out = insertSegment(body, seg);
    expect(out.length).toBe(body.length + seg.length);
    expect([out[0], out[1], out[2], out[3]]).toEqual([0xff, 0xd8, 0xff, 0xe1]);
    expect(readCameraExif(out.buffer)?.make).toBe("Fictional");
    const notJpeg = new Uint8Array([1, 2, 3]);
    expect(insertSegment(notJpeg, seg)).toBe(notJpeg);
  });
});
