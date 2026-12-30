// Offline asset build only. Node 18+, Inkscape 1.4 and ImageMagick 7.
// The packaged Windows application needs none of these build tools.
import { execFileSync } from "node:child_process";
import { readFileSync, writeFileSync } from "node:fs";
import { deflateSync } from "node:zlib";
import { fileURLToPath } from "node:url";

const assets = new URL("../app/win/64/112/lib/shamela_ext/branding/", import.meta.url);
const pathFor = name => fileURLToPath(new URL(name, assets));
const svg = readFileSync(pathFor("splash.svg"), "utf8");
const seal = svg.match(/<g id="seal">[\s\S]*?<\/g>/);
if (!seal) throw Error("The approved source must contain the quill seal");
writeFileSync(pathFor("quill.svg"),
  '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"' +
  ' width="512" height="512" viewBox="-46 -46 92 92">\n' + seal[0] + '\n</svg>\n');

function render(file, width, height) {
  const png = execFileSync("inkscape", [pathFor(file), "--export-type=png", "--export-filename=-",
    "--export-width=" + width, "--export-height=" + height], {maxBuffer: 8 * 1024 * 1024});
  if (png.readUInt32BE(16) !== width || png.readUInt32BE(20) !== height)
    throw Error("Unexpected dimensions for " + file);
  return png;
}

// Native Windows startup is on a worker thread and can precede Qt initialization.
// Pack the exact byte order consumed by UpdateLayeredWindow and Qt's ARGB32_Premultiplied.
for (const scale of [100, 125, 150, 175, 200, 225, 250, 300]) {
  // Round half to even, matching the original Python splash sizes.
  function pixels(n) {
    const p = n * scale / 100;
    return p % 2 === 0.5 ? Math.floor(p) : Math.round(p);
  }
  const width = pixels(398), height = pixels(122);
  const bgra = execFileSync("magick", ["png:-", "-depth", "8", "bgra:-"], {
    input: render("splash.svg", width, height), maxBuffer: 8 * 1024 * 1024,
  });
  if (bgra.length !== 4 * width * height) throw Error("Incomplete splash");
  for (let i = 0; i < bgra.length; i += 4) {
    for (let k = i; k < i + 3; k++) bgra[k] = Math.round(bgra[k] * bgra[i+3] / 255);
  }
  writeFileSync(pathFor("splash-" + scale + ".bgra.z"), deflateSync(bgra, {level: 9}));
}

// Windows supports a PNG image per ICO directory entry. Qt uses PNG directly since
// the bundled PySide2 imageformat plugins need not include qico.
const sizes = [16, 20, 24, 32, 40, 48, 64, 96, 128, 256];
const header = Buffer.alloc(6 + 16 * sizes.length);
header.writeUInt16LE(1, 2);
header.writeUInt16LE(sizes.length, 4);
let offset = header.length;
const frames = sizes.map((size, i) => {
  const png = render("quill.svg", size, size);
  const p = 6 + i * 16;
  header[p] = header[p+1] = size % 256;
  header.writeUInt16LE(1, p+4);
  header.writeUInt16LE(32, p+6);
  header.writeUInt32LE(png.length, p+8);
  header.writeUInt32LE(offset, p+12);
  offset += png.length;
  return png;
});
writeFileSync(pathFor("quill.ico"), Buffer.concat([header, ...frames]));
writeFileSync(pathFor("quill.png"), frames[frames.length - 1]);
