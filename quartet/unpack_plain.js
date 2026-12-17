// Turns a packed bank WITHOUT MP3 (pack_bank.js --mp3 none: every sound BFP8, some with 4..7-bit mantissas, codec 4) into a plain
// BFP8 bank that render_host.js and test_sim.js can play. Upstream's unpack_bank.js stops on codec 4; this handles codec 0 and 4
// and refuses MP3 sounds (codec 2). The narrow sounds are decoded to what the firmware plays and stored again as BFP8, which
// holds them exactly (a narrow mantissa fits in 8 bits with the same shift).
//   node quartet/unpack_plain.js packed.fm1b out.fm1b
const fs = require('fs');
const [inFile, outFile] = process.argv.slice(2);
if (!inFile || !outFile) { console.error('usage: node unpack_plain.js packed.fm1b out.fm1b'); process.exit(1); }
const P = new Uint8Array(fs.readFileSync(inFile)), dv = new DataView(P.buffer, P.byteOffset), u32 = o => dv.getUint32(o, true);
const offPack = u32(80), nPack = u32(84), offSmp = u32(36);
if (dv.getUint16(4, true) !== 2 || !offPack || !nPack) throw new Error('not a packed bank');
let total = 0; for (let i = 0; i < nPack; i++) total = Math.max(total, u32(offPack + i * 24) + u32(offPack + i * 24 + 4));
const U = new Uint8Array(total); U.set(P.subarray(0, offSmp));
const uv = new DataView(U.buffer); uv.setUint16(4, 1, true); uv.setUint16(6, 8, true); uv.setUint32(40, U.length, true); uv.setUint32(80, 0, true); uv.setUint32(84, 0, true); uv.setUint32(88, 0, true);
const count = {};
for (let i = 0; i < nPack; i++) {
  const e = offPack + i * 24, uOff = u32(e), uBytes = u32(e + 4), at = offSmp + u32(e + 8), codec = P[e + 16], bits = P[e + 17];
  if (codec === 0) { U.set(P.subarray(at, at + uBytes), uOff); count.bfp8 = (count.bfp8 || 0) + 1; continue; }
  if (codec !== 4 || bits < 4 || bits > 7) throw new Error(`sound ${i}: codec ${codec} is not handled here (MP3 sounds need unpack_bank.js)`);
  const groups = uBytes / 33, G = 1 + 4 * bits;
  for (let g = 0; g < groups; g++) {
    const src = at + g * G, dst = uOff + g * 33;
    U[dst] = P[src] & 15;
    for (let k = 0; k < 32; k++) {
      const bit = k * bits, b = src + 1 + (bit >> 3), w = P[b] | (P[b + 1] << 8);
      U[dst + 1 + k] = (((w >> (bit & 7)) << (32 - bits)) >> (32 - bits)) & 255;
    }
  }
  count['bfp' + bits] = (count['bfp' + bits] || 0) + 1;
}
fs.writeFileSync(outFile, U);
console.log(`${outFile}: ${U.length} bytes`, JSON.stringify(count));
