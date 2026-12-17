// Renders a MIDI file through the firmware's own engine and output stage, as render_host.js does (the same WebAssembly build of
// fm1b.c + sf2fx.c + sf2out.c, the same MIDI handling), with two differences for auditioning banks:
//   - the effect levels are the v1.2.0 firmware's defaults, reverb 14 and chorus 30 (render_host.js passes 30 and 30);
//   - the file is 24-bit PCM, which every player opens (render_host.js writes 32-bit float), and the peak level is printed.
//   node quartet/render_quartet.js <song.mid> <out.wav> --bank=<plain BFP8 bank> [--seconds=N] [--tail=3] [--reverb=14] [--chorus=30] [--gain=1]
// --seconds defaults to the length of the MIDI file. The engine is built at 44.1 kHz with four-point interpolation, as the firmware.
const fs = require('fs'), path = require('path'), { execFileSync } = require('child_process');
const root = path.join(__dirname, '..'), { parseMidi } = require(path.join(root, 'midi_events'));
const opt = {}, pos = [];
for (const a of process.argv.slice(2)) { const m = a.match(/^--([^=]+)=(.*)$/); if (m) opt[m[1]] = m[2]; else pos.push(a); }
if (pos.length !== 2 || !opt.bank) { console.error('usage: node render_quartet.js <song.mid> <out.wav> --bank=<bank.fm1b> [--seconds=N] [--tail=3] [--reverb=14] [--chorus=30] [--gain=1]'); process.exit(1); }
const rate = 44100, tail = +(opt.tail || 3), gain = +(opt.gain || 1);
const wasm = path.join(root, 'test_fluid/out/host_44100_i4.wasm');
if (!fs.existsSync(wasm)) {                                   // render_host.js builds it: let it, on a one-note file
  const tmp = path.join(require('os').tmpdir(), `rq_${process.pid}`);
  execFileSync('node', [path.join(root, 'render_host.js'), pos[0], tmp + '.wav', '--seconds=0.1', '--tail=0', `--bank=${path.resolve(opt.bank)}`, '--interp4=1'], { stdio: 'ignore' });
  fs.rmSync(tmp + '.wav', { force: true });
}
const w = new WebAssembly.Instance(new WebAssembly.Module(fs.readFileSync(wasm)), { wasi_snapshot_preview1: new Proxy({}, { get: () => () => 0 }) }).exports;
if (w._initialize) w._initialize();
const bank = fs.readFileSync(path.resolve(opt.bank));
new Uint8Array(w.memory.buffer, w.cf_bank(), bank.length).set(bank);
if (w.cf_bind(bank.length) !== 0 || w.cf_program(0) !== 0) throw new Error('bank rejected: ' + opt.bank);
w.cf_fx(+(opt.reverb ?? 14), +(opt.chorus ?? 30));
const events = parseMidi(fs.readFileSync(pos[0])), msb = new Uint8Array(16), lsb = new Uint8Array(16);
const seconds = +(opt.seconds || (events.length ? events[events.length - 1][0] / 1000 + 0.05 : 1));
const midi = d => {                                           // as render_host.js (transfer.c's fm1_app_midi_received)
  const type = d[0] & 0xf0, ch = d[0] & 15;
  if (type === 0x80 || type === 0x90) { const v = type === 0x90 ? d[2] : 0; if (ch === 9) w.cf_drum(ch, d[1], v); else w.cf_note(ch, d[1], v); }
  else if (type === 0xc0) { const drum = msb[ch] === 120 || (msb[ch] === 1 && !lsb[ch]); if (ch !== 9) w.cf_channel_program(ch, drum ? 128 : 0, d[1]); }
  else if (type === 0xb0) { if (d[1] === 0) msb[ch] = d[2]; else if (d[1] === 32) lsb[ch] = d[2]; else w.cf_control(ch, d[1], d[2]); }
  else if (type === 0xe0) w.cf_bend(ch, d[1] | d[2] << 7);
};
const BLOCK = 128, blocks = Math.ceil((seconds + tail) * rate / BLOCK), out = Buffer.alloc(blocks * BLOCK * 6);
let e = 0, ended = false, peak = 0, clipped = 0;
for (let b = 0; b < blocks; ++b) {
  const t = b * BLOCK / rate * 1000;
  while (e < events.length && events[e][0] <= t && events[e][0] <= seconds * 1000) midi(events[e++][1]);
  if (!ended && t >= seconds * 1000) { ended = true; for (let c = 0; c < 16; ++c) w.cf_control(c, 123, 0); }
  w.cf_block();
  const o = new Int32Array(w.memory.buffer, w.cf_out(), BLOCK * 2);
  for (let i = 0; i < BLOCK * 2; ++i) {
    let v = Math.round(o[i] * gain);                          // the engine's output is 24-bit
    peak = Math.max(peak, Math.abs(v));
    if (v > 8388607) { v = 8388607; ++clipped; } else if (v < -8388608) { v = -8388608; ++clipped; }
    out.writeIntLE(v, (b * BLOCK * 2 + i) * 3, 3);
  }
}
const hdr = Buffer.alloc(44);
hdr.write('RIFF', 0); hdr.writeUInt32LE(36 + out.length, 4); hdr.write('WAVEfmt ', 8); hdr.writeUInt32LE(16, 16); hdr.writeUInt16LE(1, 20); hdr.writeUInt16LE(2, 22);
hdr.writeUInt32LE(rate, 24); hdr.writeUInt32LE(rate * 6, 28); hdr.writeUInt16LE(6, 32); hdr.writeUInt16LE(24, 34); hdr.write('data', 36); hdr.writeUInt32LE(out.length, 40);
fs.writeFileSync(pos[1], Buffer.concat([hdr, out]));
console.log(`${path.basename(pos[1])}: ${seconds.toFixed(1)} s + ${tail} s, ${events.length} messages, peak ${(20 * Math.log10(Math.max(peak, 1) / 8388608)).toFixed(1)} dBFS` + (clipped ? `, ${clipped} samples clipped` : ''));
