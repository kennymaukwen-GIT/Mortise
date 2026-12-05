// Drawing a QR code that the server made (GET /api/lan sends its rows; the server encodes it, mortise/serve.py).
// No QR package is needed in the browser: the code is drawn as one SVG path.

/** SVG path of a QR code's dark modules ("1" in each row), one rectangle per run, offset by the quiet zone. */
export function qrPath(rows: string[], quiet = 4): string {
  const parts: string[] = [];
  rows.forEach((row, y) => {
    let x = 0;
    while (x < row.length) {
      if (row[x] !== "1") {
        x++;
        continue;
      }
      let end = x;
      while (end < row.length && row[end] === "1") end++;
      parts.push(`M${x + quiet} ${y + quiet}h${end - x}v1h-${end - x}z`);
      x = end;
    }
  });
  return parts.join("");
}
