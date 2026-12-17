// Writes an FM1B bank from prepared samples with the converter's own writer (writeFm1 and packBfp8 in index.html), so the file
// is laid out exactly as the converter page and make_bank.js lay theirs out. build_bank.py prepares the samples and calls this.
//   node quartet/write_bank.js spec.json out.fm1b
// spec.json: { rate, name, date, samples: [{ file (raw mono s16le), bfp (optional: the same sound already as BFP8 bytes) }],
//   presets: [{ name, program (0-based), zones: [{ lo, hi, root, fine, atten (0.5 dB steps), pan, reverb, chorus, sample (index),
//     loop: [start, end] or null, env: { attack (ms), hold (ms), decayTime (s for 100 dB), sustainDb, releaseTime (s for 100 dB) },
//     mod: { vibPitch, vibDelay, vibFreq, lfoVolume, lfoDelay, lfoFreq, filterFc, ... } or null }] }] }
// Zones of a preset must be ordered so that the lowest-numbered zone of a key is the one to play (the key map takes it).
const fs = require('fs'), path = require('path');
const [specFile, outFile] = process.argv.slice(2);
if (!specFile || !outFile) { console.error('usage: node write_bank.js spec.json out.fm1b'); process.exit(1); }
const html = fs.readFileSync(path.join(__dirname, '..', 'index.html'), 'utf8');
eval(html.match(/<script id="core">([\s\S]*?)<\/script>/)[1] + '\nglobalThis.api = { writeFm1, packBfp8, modRecord, FM1_SAMPLE_BANK };');
const A = globalThis.api;
const spec = JSON.parse(fs.readFileSync(specFile, 'utf8')), dir = path.dirname(specFile);

const samples = spec.samples.map((s, index) => {
  const raw = fs.readFileSync(path.resolve(dir, s.file));
  const pcm = new Int16Array(raw.buffer.slice(raw.byteOffset, raw.byteOffset + raw.length));
  let enc;
  if (s.bfp) {                                             // encoded by build_bank.py: check it is BFP8 of this length
    enc = new Uint8Array(fs.readFileSync(path.resolve(dir, s.bfp)));
    if (enc.length !== Math.ceil(pcm.length / 32) * 33) throw new Error(`${s.bfp}: ${enc.length} bytes is not BFP8 of ${pcm.length} samples`);
    for (let g = 0; g < enc.length; g += 33) if (enc[g] > 8) throw new Error(`${s.bfp}: shift ${enc[g]} in group ${g / 33}`);
  } else enc = A.packBfp8(pcm);
  return { id: index, name: s.name || path.basename(s.file), pcm, enc, bytes: enc.length, offset: 0, index };
});

const STEP = 32 / 44100;                                   // as envRecord in index.html
const factor = t => Math.max(1, Math.min(65535, Math.round(65536 * Math.pow(10, -5 * STEP / Math.max(0.001, t)))));
const zones = [], presets = [];
for (const p of spec.presets) {
  const first = zones.length;
  for (const z of p.zones) {
    const s = samples[z.sample], e = z.env || {};
    if (!s) throw new Error(`${p.name}: no sample ${z.sample}`);
    if (z.loop && !(z.loop[0] >= 0 && z.loop[1] > z.loop[0] && z.loop[1] <= s.pcm.length)) throw new Error(`${p.name}: loop ${z.loop} outside ${s.pcm.length} samples`);
    zones.push({ lo: z.lo, hi: z.hi, root: z.root, fine: z.fine || 0, pan: z.pan || 0, atten: z.atten || 0, excl: 0, scale: 100,
      reverb: z.reverb || 0, chorus: z.chorus || 0, mod: z.mod ? A.modRecord(z.mod) : null,
      loop: !!z.loop, loopStart: z.loop ? z.loop[0] : 0, loopEnd: z.loop ? z.loop[1] : 0, sample: s, presetName: p.name,
      env: { attack: Math.max(2, Math.round(e.attack || 2)), hold: Math.round(e.hold || 0), decay: factor(e.decayTime || 0.001),
             sustain: Math.max(0, Math.min(65535, Math.round(65536 * Math.pow(10, -(e.sustainDb || 0) / 20)))),
             release: factor(Math.max(0.015, e.releaseTime || 0.3)), fixed: !!e.fixed } });
  }
  presets.push({ name: p.name, bank: 0, preset: p.program, first, count: zones.length - first });
}
const bank = { zones, samples, presets, rate: spec.rate, bits: 16, sea: false, seaBits: 0, bfp: true };
const bin = A.writeFm1(bank, { name: spec.name || path.basename(outFile), date: spec.date || '' });
fs.writeFileSync(outFile, bin);
const dv = new DataView(bin.buffer, bin.byteOffset, bin.length), tables = dv.getUint32(36, true);
console.log(JSON.stringify({ file: outFile, bytes: bin.length, limit: A.FM1_SAMPLE_BANK, spare: A.FM1_SAMPLE_BANK - bin.length, tables, sampleBytes: bin.length - tables,
  presets: presets.length, zones: zones.length, sounds: bank.soundsWritten, layerEntries: bank.layerEntries }));
if (bin.length > A.FM1_SAMPLE_BANK) { console.error(`TOO BIG by ${bin.length - A.FM1_SAMPLE_BANK} bytes`); process.exit(2); }
