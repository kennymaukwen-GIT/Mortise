import { buildExifSegment, readCameraExif } from "./exif";
import { isHeicHead, JPEG_QUALITY, looksHeic, MAX_UPLOAD_SIDE, preparePicture, PrepError, prepKind, shrunkSize, type Decoded, type PrepDeps } from "./imagePrep";

const ascii = (s: string) => Array.from(s, (c) => c.charCodeAt(0));
/** HEIC / AVIF file heads (ISO BMFF "ftyp" box). */
const HEIC = new Uint8Array([0, 0, 0, 0x18, ...ascii("ftypheic"), 0, 0, 0, 0, ...ascii("mif1heic"), ...new Array(40).fill(0)]);
const HEIF = new Uint8Array([0, 0, 0, 0x14, ...ascii("ftypmif1"), 0, 0, 0, 0, ...ascii("mif1"), ...new Array(40).fill(0)]);
const AVIF = new Uint8Array([0, 0, 0, 0x1c, ...ascii("ftypavif"), 0, 0, 0, 0, ...ascii("avifmif1miaf"), ...new Array(40).fill(0)]);
const MP4 = new Uint8Array([0, 0, 0, 0x18, ...ascii("ftypisom"), 0, 0, 0, 0, ...ascii("isommp42"), ...new Array(40).fill(0)]);
const JPEG_BODY = new Uint8Array([0xff, 0xe0, 0, 16, ...ascii("JFIF"), 0, 1, 1, 0, 0, 1, 0, 1, 0, 0, 0xff, 0xda, 0, 2, 9, 9, 9]);

function jpegFile(name: string, exif?: Uint8Array<ArrayBuffer>): File {
  const parts: BlobPart[] = [new Uint8Array([0xff, 0xd8])];
  if (exif) parts.push(exif);
  parts.push(JPEG_BODY);
  return new File(parts, name, { type: "image/jpeg" });
}

/** Fake decoder: a picture of the given (upright) size; toJpeg records what was asked and returns a tiny JPEG. */
function fakeDeps(width: number, height: number, opts: { fail?: boolean; drawFailAbove?: number } = {}) {
  const calls: { width: number; height: number; quality: number }[] = [];
  let closed = 0;
  const deps: PrepDeps = {
    async decode(): Promise<Decoded> {
      if (opts.fail) throw new Error("cannot decode");
      return {
        width,
        height,
        async toJpeg(w, h, quality) {
          calls.push({ width: w, height: h, quality });
          // Like iOS running out of canvas memory: canvas.toBlob gives null above some size.
          if (opts.drawFailAbove != null && w * h > opts.drawFailAbove) throw new Error("canvas.toBlob failed");
          return new Blob([new Uint8Array([0xff, 0xd8]), JPEG_BODY], { type: "image/jpeg" });
        },
        close() {
          closed++;
        },
      };
    },
  };
  return { deps, calls, closed: () => closed };
}

describe("imagePrep", () => {
  it("recognises HEIC by its bytes, not AVIF or MP4", () => {
    expect(isHeicHead(HEIC)).toBe(true);
    expect(isHeicHead(HEIF)).toBe(true);
    expect(isHeicHead(AVIF)).toBe(false);
    expect(isHeicHead(MP4)).toBe(false);
    expect(isHeicHead(new Uint8Array([0xff, 0xd8, 0xff]))).toBe(false);
    expect(looksHeic({ name: "IMG_0001.HEIC", type: "" })).toBe(true);
    expect(looksHeic({ name: "x.jpg", type: "image/heif" })).toBe(true);
    expect(looksHeic({ name: "x.jpg", type: "image/jpeg" })).toBe(false);
  });

  it("tells HEIC, JPEG and others apart", async () => {
    expect(await prepKind(new Blob([HEIC]))).toBe("heic");
    expect(await prepKind(jpegFile("a.jpg"))).toBe("jpeg");
    expect(await prepKind(new Blob(["%PDF-1.7"]))).toBe("other");
  });

  it("shrinks only above the limit, keeping the shape", () => {
    expect(MAX_UPLOAD_SIDE).toBe(4096);
    expect(shrunkSize(4032, 3024)).toBeNull(); // 12 MP phone photo: untouched
    expect(shrunkSize(8064, 6048)).toEqual({ width: 4096, height: 3072 }); // 48 MP → 12.6 MP
    expect(shrunkSize(6048, 8064)).toEqual({ width: 3072, height: 4096 });
    const sq = shrunkSize(6000, 6000)!; // square: also kept under the canvas area limit
    expect(sq.width * sq.height).toBeLessThanOrEqual(16_000_000);
  });

  it("leaves small JPEGs, PNGs and PDFs untouched", async () => {
    const small = jpegFile("small.jpg");
    const f = fakeDeps(4032, 3024);
    const r = await preparePicture(small, f.deps);
    expect(r.file).toBe(small);
    expect(r.info.changed).toBe(false);
    expect(f.calls).toEqual([]);
    expect(f.closed()).toBe(1);
    const pdf = new File(["%PDF-1.7"], "a.pdf", { type: "application/pdf" });
    expect((await preparePicture(pdf, fakeDeps(1, 1).deps)).file).toBe(pdf);
  });

  it("shrinks a 48 MP photo to JPEG and keeps the camera facts with Orientation 1", async () => {
    const exif = buildExifSegment({ orientation: 6, make: "Fictional", model: "Phone 1", focalLength: [686, 100], focal35: 24, pixelX: 8064, pixelY: 6048 });
    const big = jpegFile("IMG_0001.JPG", exif);
    const f = fakeDeps(6048, 8064); // upright (portrait) as the browser draws it
    const r = await preparePicture(big, f.deps);
    expect(f.calls).toEqual([{ width: 3072, height: 4096, quality: JPEG_QUALITY }]);
    expect(r.info).toMatchObject({ kind: "jpeg", changed: true, convertedFromHeic: false, from: [6048, 8064], to: [3072, 4096], exifKept: true });
    expect(r.file.name).toBe("IMG_0001.jpg");
    expect(r.file.type).toBe("image/jpeg");
    const back = readCameraExif(await r.file.arrayBuffer());
    expect(back).toEqual({ orientation: 1, make: "Fictional", model: "Phone 1", focalLength: [686, 100], focal35: 24, pixelX: 8064, pixelY: 6048 });
  });

  it("shrinks a photo without EXIF and says the facts were not kept", async () => {
    const r = await preparePicture(jpegFile("scan.jpg"), fakeDeps(9000, 3000).deps);
    expect(r.info.changed).toBe(true);
    expect(r.info.exifKept).toBe(false);
    expect(readCameraExif(await r.file.arrayBuffer())).toBeNull();
  });

  it("converts HEIC to JPEG when the browser can decode it", async () => {
    const f = fakeDeps(3024, 4032);
    const r = await preparePicture(new File([HEIC], "IMG_0002.HEIC", { type: "image/heic" }), f.deps);
    expect(f.calls).toEqual([{ width: 3024, height: 4032, quality: JPEG_QUALITY }]); // converted at full size
    expect(r.info).toMatchObject({ kind: "heic", changed: true, convertedFromHeic: true });
    expect(r.file.name).toBe("IMG_0002.jpg");
    expect(await prepKind(r.file)).toBe("jpeg");
  });

  it("explains HEIC the browser cannot decode", async () => {
    await expect(preparePicture(new File([HEIC], "IMG_0003.heic"), fakeDeps(1, 1, { fail: true }).deps)).rejects.toBeInstanceOf(PrepError);
    // A JPEG that cannot be decoded is passed on unchanged (the preview reports a broken file).
    const bad = jpegFile("bad.jpg");
    expect((await preparePicture(bad, fakeDeps(1, 1, { fail: true }).deps)).file).toBe(bad);
  });

  it("sends the original JPEG when the browser cannot draw the smaller copy", async () => {
    const exif = buildExifSegment({ orientation: 6, make: "Fictional", model: "Phone 1", focalLength: [686, 100], focal35: 24, pixelX: 8064, pixelY: 6048 });
    const big = jpegFile("IMG_0004.JPG", exif);
    const f = fakeDeps(6048, 8064, { drawFailAbove: 0 });
    const r = await preparePicture(big, f.deps);
    expect(r.file).toBe(big); // the original file, untouched (the server takes it up to its size limit)
    expect(r.info).toMatchObject({ kind: "jpeg", changed: false, shrinkFailed: true, from: [6048, 8064] });
    expect(f.closed()).toBe(1);
  });

  it("converts a HEIC at half size when the full size cannot be drawn, and explains when nothing can", async () => {
    const f = fakeDeps(4032, 3024, { drawFailAbove: 4_000_000 });
    const r = await preparePicture(new File([HEIC], "IMG_0005.HEIC", { type: "image/heic" }), f.deps);
    expect(f.calls.map((c) => [c.width, c.height])).toEqual([
      [4032, 3024],
      [2016, 1512],
    ]);
    expect(r.info).toMatchObject({ kind: "heic", changed: true, convertedFromHeic: true, to: [2016, 1512] });
    await expect(preparePicture(new File([HEIC], "IMG_0006.HEIC"), fakeDeps(4032, 3024, { drawFailAbove: 0 }).deps)).rejects.toBeInstanceOf(PrepError);
  });
});
