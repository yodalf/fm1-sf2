#!/usr/bin/env node
// Runs FM-1 firmware packages (.fwsc) headless in the fm1-emu CPU emulator (github.com/joakimeriksson/fm1-emu, MIT)
// under Node, with a bank in the emulated sample flash and a MIDI file on the emulated DIN jack, writes what the
// firmware plays to a WAV, and compares two firmwares.
//
// The emulator's own worklet.js (an AudioWorkletProcessor that owns the wasm machine) is loaded unchanged into a
// small mock of the AudioWorkletGlobalScope. Time is the number of 128-frame quanta rendered, never the wall clock:
// the worklet's performance.now() is replaced by the rendered time too, so a run depends on its inputs only.
//
//   node emu_compare.js run     --emu DIR --fw X.fwsc --bank B.fm1b --midi F.mid[:seconds] --out OUT.wav [options]
//   node emu_compare.js compare --emu DIR --a A.fwsc --b B.fwsc --bank B.fm1b --midi F.mid[:seconds] [--midi ...]
//                               --outdir DIR [options]
//   node emu_compare.js diff X.wav Y.wav            (two WAVs this script wrote)
//
//   --emu DIR        the emulator's site files (worklet.js and fm1_web.wasm are used)
//   --mhz N          emulated clock, default 320 (the real FM-1)
//   --settle S       seconds rendered between the firmware's first audio and the MIDI file's time 0, default 3
//   --tail S         seconds rendered after the cut (all notes off is sent at the cut), default 3
//   --rate N         MIDI bytes handed to the DIN jack per quantum at most, default 8 (2756 bytes/s; the wire is 3125)
//   --jit 0          the emulator's interpreter only
//   --ahead N        the emulator's fm1_ahead (frames it may run ahead of the audio), default the worklet's own
//   --base 0x7C000   where the bank goes in the flash image (as make_flash_overlay.js)
//   --info-key N     panel button pressed after the tail to read a second screen (default 13, the info page; -1: none)
//   compare: --jobs N runs at a time (default 3); --repeat-b also runs B twice
// compare runs A twice and B once per MIDI file. Exit code 0 when every A vs B is bit-identical, 1 otherwise.
'use strict';
const fs = require('fs'), path = require('path'), vm = require('vm'), zlib = require('zlib'), crypto = require('crypto');
const { execFile } = require('child_process');

const RATE = 44100, QUANTUM = 128, SECTOR = 4096, LCD = 240;

// ---------------------------------------------------------------- arguments
function parseArgs(argv) {
  const o = { _: [], midi: [] };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (!a.startsWith('--')) { o._.push(a); continue; }
    const k = a.slice(2);
    if (k === 'repeat-b') { o[k] = true; continue; }
    const v = argv[++i];
    if (v === undefined) throw new Error(`${a} needs a value`);
    if (k === 'midi') o.midi.push(v); else o[k] = v;
  }
  return o;
}
const num = (v, d) => (v === undefined ? d : Number(v));
function midiSpec(s) {                                   // file.mid or file.mid:seconds
  const m = /^(.*):(\d+(?:\.\d+)?)$/.exec(s);
  return m ? { file: m[1], seconds: Number(m[2]) } : { file: s, seconds: Infinity };
}

// ---------------------------------------------------------------- MIDI file -> [[ms, [bytes]], ...]
// (as the repo's midi_events.js, which is used when it is next to this script's folder; this copy keeps the script alone usable)
function parseMidi(buf) {
  try { return require(path.join(__dirname, '..', 'midi_events.js')).parseMidi(buf); } catch { /* the copy below */ }
  const u = new Uint8Array(buf), v = new DataView(u.buffer, u.byteOffset, u.byteLength);
  if (String.fromCharCode(...u.subarray(0, 4)) !== 'MThd') throw new Error('not a MIDI file');
  const ntracks = v.getUint16(10), division = v.getUint16(12);
  if (division & 0x8000) throw new Error('SMPTE time is not supported');
  let o = 8 + v.getUint32(4); const raw = [];
  for (let tr = 0; tr < ntracks && o < u.length; ++tr) {
    const end = o + 8 + v.getUint32(o + 4);
    let p = o + 8, tick = 0, status = 0;
    const vlq = () => { let x = 0, c; do { c = u[p++]; x = x << 7 | c & 127; } while (c & 128); return x; };
    while (p < end) {
      tick += vlq();
      let s = u[p];
      if (s & 128) ++p; else s = status;
      if (s === 0xff) { const type = u[p++], len = vlq(); if (type === 0x51) raw.push({ tick, tempo: u[p] << 16 | u[p + 1] << 8 | u[p + 2], o: raw.length }); p += len; }
      else if (s === 0xf0 || s === 0xf7) { const len = vlq(); p += len; }
      else { status = s; const n = (s & 0xf0) === 0xc0 || (s & 0xf0) === 0xd0 ? 1 : 2; raw.push({ tick, d: [s, ...u.subarray(p, p + n)], o: raw.length }); p += n; }
    }
    o = end;
  }
  raw.sort((a, b) => a.tick - b.tick || a.o - b.o);
  let tempo = 500000, last = 0, ms = 0; const ev = [];
  for (const r of raw) {
    ms += (r.tick - last) * tempo / division / 1000; last = r.tick;
    if (r.tempo) tempo = r.tempo; else ev.push([ms, r.d]);
  }
  return ev;
}

// ---------------------------------------------------------------- the bank as flash sectors (as make_flash_overlay.js)
function flashOverlay(bank, base) {
  if (base % SECTOR) throw new Error('the bank must start on a sector');
  const sectors = Math.ceil(bank.length / SECTOR);
  if (sectors > 256) throw new Error('the emulator takes at most 256 sectors');
  const out = Buffer.alloc(sectors * (4 + SECTOR), 0xff);
  for (let i = 0; i < sectors; i++) {
    const o = i * (4 + SECTOR);
    out.writeUInt32LE(base + i * SECTOR, o);
    bank.copy(out, o + 4, i * SECTOR, Math.min(bank.length, (i + 1) * SECTOR));
  }
  return out;
}

// ---------------------------------------------------------------- the screen: text and picture
// The player's 5x7 font, as test_emu/song_test.js reads it back (fm1_open/app/sf2player.c)
const glyphs = [[0x3e,0x51,0x49,0x45,0x3e],[0,0x42,0x7f,0x40,0],[0x42,0x61,0x51,0x49,0x46],[0x21,0x41,0x45,0x4b,0x31],[0x18,0x14,0x12,0x7f,0x10],
  [0x27,0x45,0x45,0x45,0x39],[0x3c,0x4a,0x49,0x49,0x30],[0x01,0x71,0x09,0x05,0x03],[0x36,0x49,0x49,0x49,0x36],[0x06,0x49,0x49,0x29,0x1e],
  [0x7e,0x11,0x11,0x11,0x7e],[0x7f,0x49,0x49,0x49,0x36],[0x3e,0x41,0x41,0x41,0x22],[0x7f,0x41,0x41,0x22,0x1c],[0x7f,0x49,0x49,0x49,0x41],
  [0x7f,0x09,0x09,0x09,0x01],[0x3e,0x41,0x49,0x49,0x7a],[0x7f,0x08,0x08,0x08,0x7f],[0,0x41,0x7f,0x41,0],[0x20,0x40,0x41,0x3f,0x01],
  [0x7f,0x08,0x14,0x22,0x41],[0x7f,0x40,0x40,0x40,0x40],[0x7f,0x02,0x0c,0x02,0x7f],[0x7f,0x04,0x08,0x10,0x7f],[0x3e,0x41,0x41,0x41,0x3e],
  [0x7f,0x09,0x09,0x09,0x06],[0x3e,0x41,0x51,0x21,0x5e],[0x7f,0x09,0x19,0x29,0x46],[0x46,0x49,0x49,0x49,0x31],[0x01,0x01,0x7f,0x01,0x01],
  [0x3f,0x40,0x40,0x40,0x3f],[0x1f,0x20,0x40,0x20,0x1f],[0x3f,0x40,0x38,0x40,0x3f],[0x63,0x14,0x08,0x14,0x63],[0x07,0x08,0x70,0x08,0x07],
  [0x61,0x51,0x49,0x45,0x43]];
const shapes = new Map([['0,0,0,0,0', ' ']]);
glyphs.forEach((g, i) => shapes.set(g.join(), '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ'[i]));
[['-',8,8,8,8,8],['/',0x60,0x18,6,1,0],['+',8,8,0x3e,8,8],['%',0x63,0x13,8,0x64,0x63],['.',0,0x60,0x60,0,0],[':',0,0x36,0x36,0,0],
 ['#',0x14,0x7f,0x14,0x7f,0x14],['(',0,0x1c,0x22,0x41,0],[')',0,0x41,0x22,0x1c,0],['_',0x40,0x40,0x40,0x40,0x40]].forEach((p) => shapes.set(p.slice(1).join(), p[0]));
function lcdLine(l, y, s) {                              // one line of text at y, scale 1 or 2; the background is the line's last pixel
  const bg = l[y * LCD + LCD - 1];
  let out = '';
  for (let c = 0; (c + 1) * 6 * s <= LCD; c++) {
    const g = [];
    for (let col = 0; col < 5; col++) {
      let b = 0;
      for (let r = 0; r < 7; r++) if (l[(y + r * s) * LCD + c * 6 * s + col * s] !== bg) b |= 1 << r;
      g.push(b);
    }
    out += shapes.get(g.join()) ?? '?';
  }
  return out.trimEnd();
}
// Every row where a line of text can be read, at either scale: no list of pages to keep in step with the firmware
function lcdText(l) {
  const lines = [];
  for (let y = 0; y + 7 <= LCD; y++) {
    let best = null;
    for (const s of [2, 1]) {
      if (y + 7 * s > LCD) continue;
      const t = lcdLine(l, y, s), known = t.replace(/[? ]/g, '').length, bad = (t.match(/\?/g) || []).length;
      if (known >= 2 && bad * 4 <= known && (!best || known - bad > best.score)) best = { t, s, score: known - bad };
    }
    if (best) { lines.push({ y, scale: best.s, text: best.t }); y += 7 * best.s - 1; }
  }
  return lines;
}
const lcdHash = (l) => crypto.createHash('sha256').update(Buffer.from(l.buffer, l.byteOffset, l.byteLength)).digest('hex').slice(0, 16);
function lcdPng(l, swap) {                               // RGB565 -> PNG (swap: the two bytes of a pixel the other way round)
  const raw = Buffer.alloc(LCD * (1 + LCD * 3));
  for (let y = 0; y < LCD; y++) for (let x = 0; x < LCD; x++) {
    let p = l[y * LCD + x]; if (swap) p = (p >> 8 | p << 8) & 0xffff;
    const o = y * (1 + LCD * 3) + 1 + x * 3;
    raw[o] = (p >> 11) * 255 / 31; raw[o + 1] = (p >> 5 & 63) * 255 / 63; raw[o + 2] = (p & 31) * 255 / 31;
  }
  const chunk = (type, data) => {
    const b = Buffer.alloc(12 + data.length); b.writeUInt32BE(data.length, 0); b.write(type, 4, 'latin1'); data.copy(b, 8);
    b.writeUInt32BE(zlib.crc32(b.subarray(4, 8 + data.length)) >>> 0, 8 + data.length); return b;
  };
  const head = Buffer.alloc(13); head.writeUInt32BE(LCD, 0); head.writeUInt32BE(LCD, 4); head[8] = 8; head[9] = 2;
  return Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk('IHDR', head), chunk('IDAT', zlib.deflateSync(raw)), chunk('IEND', Buffer.alloc(0))]);
}

// ---------------------------------------------------------------- WAV, 32-bit float stereo: what the emulator hands out, unchanged
function writeWav(file, l, r) {
  const n = l.length, b = Buffer.alloc(44 + n * 8);
  b.write('RIFF', 0); b.writeUInt32LE(36 + n * 8, 4); b.write('WAVEfmt ', 8); b.writeUInt32LE(16, 16); b.writeUInt16LE(3, 20); b.writeUInt16LE(2, 22);
  b.writeUInt32LE(RATE, 24); b.writeUInt32LE(RATE * 8, 28); b.writeUInt16LE(8, 32); b.writeUInt16LE(32, 34); b.write('data', 36); b.writeUInt32LE(n * 8, 40);
  const f = new Float32Array(b.buffer, b.byteOffset + 44, n * 2);
  for (let i = 0; i < n; i++) { f[2 * i] = l[i]; f[2 * i + 1] = r[i]; }
  fs.writeFileSync(file, b);
}
function readWav(file) {
  const b = fs.readFileSync(file);
  if (b.toString('latin1', 0, 4) !== 'RIFF' || b.readUInt16LE(20) !== 3 || b.readUInt16LE(22) !== 2 || b.toString('latin1', 36, 40) !== 'data') throw new Error(`${file}: not a WAV this script wrote`);
  const n = b.readUInt32LE(40) / 8, f = new Float32Array(b.buffer.slice(b.byteOffset + 44, b.byteOffset + 44 + n * 8));
  const l = new Float32Array(n), r = new Float32Array(n);
  for (let i = 0; i < n; i++) { l[i] = f[2 * i]; r[i] = f[2 * i + 1]; }
  return { l, r };
}

// ---------------------------------------------------------------- one run
async function runOne(o) {
  const mhz = num(o.mhz, 320), settle = num(o.settle, 3), tail = num(o.tail, 3), rate = num(o.rate, 8), infoKey = num(o['info-key'], 13);
  const spec = midiSpec(o.midi[0]);
  const all = parseMidi(fs.readFileSync(spec.file));
  const events = all.filter((e) => e[0] <= spec.seconds * 1000);
  const seconds = Math.min(spec.seconds, all.length ? all[all.length - 1][0] / 1000 : 0);
  const bank = fs.readFileSync(o.bank), pkg = fs.readFileSync(o.fw);
  const sectors = flashOverlay(bank, num(o.base, 0x7C000));
  const wasm = fs.readFileSync(path.join(o.emu, 'fm1_web.wasm'));

  // the AudioWorkletGlobalScope, as far as worklet.js uses it
  let quanta = 0, Processor = null;
  const messages = [];
  class AudioWorkletProcessor {
    constructor() { this.port = { onmessage: null, onmessageerror: null, postMessage: (m) => messages.push(m) }; }
  }
  const scope = {
    AudioWorkletProcessor, registerProcessor: (_name, cls) => { Processor = cls; }, sampleRate: RATE,
    get currentTime() { return quanta * QUANTUM / RATE; }, get currentFrame() { return quanta * QUANTUM; },
    performance: { now: () => quanta * QUANTUM / RATE * 1000 },      // the rendered time, not the wall clock
    WebAssembly, console,
  };
  scope.globalThis = scope;
  vm.runInNewContext(fs.readFileSync(path.join(o.emu, 'worklet.js'), 'utf8'), scope, { filename: 'worklet.js' });
  if (!Processor) throw new Error('worklet.js registered no processor');
  const proc = new Processor();
  const post = (m) => proc.port.onmessage({ data: m });

  const buf = (b) => b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength);
  await post({ type: 'boot', seq: 1, wasm: buf(wasm), package: buf(pkg), sectors: buf(sectors), syx: null, script: null,
    mhz, jit: o.jit !== '0', chip: o.chip || 'p25q80', ahead: o.ahead === undefined ? undefined : Number(o.ahead) });
  const failed = messages.find((m) => m.type === 'error');
  if (failed) throw new Error(failed.message);
  if (!messages.some((m) => m.type === 'booted')) throw new Error('the emulator did not boot');
  const x = proc.x;

  const outL = new Float32Array(QUANTUM), outR = new Float32Array(QUANTUM), outputs = [[outL, outR]];
  let lcd = null, lcdAt = -1, fatal = null;
  const stat = { voicesMax: 0, limitMin: Infinity, cpuMax: 0, cpuPeakMax: 0, lines: 0, lcdUpdates: 0 };
  const step = () => {
    proc.process([], outputs);
    quanta++;
    for (const m of messages.splice(0)) {
      if (m.type === 'error') fatal = m.message;
      if (m.type === 'frame' && m.lcd) {
        lcd = m.lcd; lcdAt = quanta; stat.lcdUpdates++;
        // the program page's "VOICES n/limit CPU a% MAX p%" (RUNNING.md section 7), wherever it is drawn
        for (let y = 130; y <= 150; y++) {
          const v = /VOICES (\d+)\/(\d+)(?: +CPU +(\d+)% +MAX +(\d+)%)?/.exec(lcdLine(lcd, y, 1));
          if (!v) continue;
          stat.lines++;
          stat.voicesMax = Math.max(stat.voicesMax, +v[1]); stat.limitMin = Math.min(stat.limitMin, +v[2]);
          if (v[3]) { stat.cpuMax = Math.max(stat.cpuMax, +v[3]); stat.cpuPeakMax = Math.max(stat.cpuPeakMax, +v[4]); }
          break;
        }
      }
    }
    if (fatal) throw new Error(fatal);
  };

  // 1. boot: until the firmware's audio runs (the worklet's "playing"), then --settle seconds
  let bootQuanta = 0;
  while (!proc.playing) {
    step();
    if (++bootQuanta > 60 * RATE / QUANTUM) throw new Error('no audio from the firmware after 60 s of quanta');
    if (x.fm1_halted()) throw new Error('the emulated CPU halted while booting');
  }
  const bootMs = x.fm1_ms();
  for (let i = 0, n = Math.round(settle * RATE / QUANTUM); i < n; i++) step();
  const screen = (l) => (l ? { hash: lcdHash(l), text: lcdText(l) } : null);
  const boot = { quantaToAudio: bootQuanta, emulatedMsAtAudio: bootMs, emulatedMsAtMidi0: x.fm1_ms(), lcd: screen(lcd) };
  const pngBase = o.out ? o.out.replace(/\.wav$/i, '') : null;
  if (pngBase && lcd) fs.writeFileSync(pngBase + '.boot.png', lcdPng(lcd, o['lcd-swap'] === '1'));

  // 2. the MIDI file from here: an event goes into the byte queue in the quantum its time falls in, the queue into
  //    the DIN jack at --rate bytes a quantum
  const t0 = quanta, idle0 = x.fm1_idle_ms?.() ?? 0, ms0 = x.fm1_ms(), starved0 = x.fm1_starved?.() ?? 0, short0 = proc.short;
  const total = Math.ceil((seconds + tail) * RATE / QUANTUM), cut = Math.floor(seconds * RATE / QUANTUM);
  const L = new Float32Array(total * QUANTUM), R = new Float32Array(total * QUANTUM);
  const queue = []; let e = 0, backlogMax = 0, sent = 0, cutSent = false;
  for (let q = 0; q < total; q++) {
    while (e < events.length && Math.floor(events[e][0] * RATE / 1000 / QUANTUM) <= q) queue.push(...events[e++][1]);
    if (q >= cut && e >= events.length && !cutSent) {
      cutSent = true;
      for (let ch = 0; ch < 16; ch++) queue.push(0xb0 | ch, 64, 0, 0xb0 | ch, 123, 0);
    }
    backlogMax = Math.max(backlogMax, queue.length);
    const now = queue.splice(0, rate);
    if (now.length) { post({ type: 'midi', bytes: now }); sent += now.length; }
    step();
    L.set(outL, q * QUANTUM); R.set(outR, q * QUANTUM);
  }
  const end = { lcd: screen(lcd) };
  if (pngBase && lcd) fs.writeFileSync(pngBase + '.end.png', lcdPng(lcd, o['lcd-swap'] === '1'));
  const emulated = x.fm1_ms() - ms0, idle = (x.fm1_idle_ms?.() ?? 0) - idle0;

  // 3. a second screen (the info page), not part of the WAV
  let info = null;
  if (infoKey >= 0) {
    const before = lcdAt;
    post({ type: 'key', id: infoKey, down: true });
    for (let i = 0; i < 20; i++) step();
    post({ type: 'key', id: infoKey, down: false });
    for (let i = 0, n = Math.round(1 * RATE / QUANTUM); i < n; i++) step();
    info = { changed: lcdAt !== before, lcd: screen(lcd) };
    if (pngBase && lcd) fs.writeFileSync(pngBase + '.info.png', lcdPng(lcd, o['lcd-swap'] === '1'));
  }

  if (o.out) writeWav(o.out, L, R);
  let peak = 0, sum = 0, ints = true;
  for (let i = 0; i < L.length; i++) {
    const a = Math.abs(L[i]), b = Math.abs(R[i]); if (a > peak) peak = a; if (b > peak) peak = b; sum += L[i] * L[i] + R[i] * R[i];
    if (ints && (!Number.isInteger(L[i] * 32768) || !Number.isInteger(R[i] * 32768))) ints = false;
  }
  return {
    fw: path.basename(o.fw), fwSha256: crypto.createHash('sha256').update(pkg).digest('hex'), fwBytes: pkg.length,
    bankBytes: bank.length, midi: path.basename(spec.file), seconds, tail, mhz, settle, rate,
    events: events.length, midiBytes: sent, midiBacklogMaxBytes: backlogMax, frames: L.length,
    boot, end, info, firmwareReported: stat.lines ? stat : null,
    emulator: {
      emulatedMs: emulated, idleMs: idle, load: emulated > 0 ? +(1 - idle / emulated).toFixed(4) : null,
      starvedBlocks: (x.fm1_starved?.() ?? 0) - starved0, shortQuanta: proc.short - short0, halted: !!x.fm1_halted(),
      cpu1Fault: x.fm1_cpu1_fault ? x.fm1_cpu1_fault() : null, jit: { regions: proc.jit.regions, failed: proc.jit.failed, error: proc.jit.error },
      quantaTotal: quanta, midi0AtQuantum: t0,
    },
    audio: { peak, rmsDb: db(Math.sqrt(sum / (2 * L.length))), all16bit: ints,
      sha256: crypto.createHash('sha256').update(Buffer.from(L.buffer)).update(Buffer.from(R.buffer)).digest('hex') },
    out: o.out || null,
  };
}

// ---------------------------------------------------------------- comparing two recordings
const db = (v) => (v > 0 ? +(20 * Math.log10(v)).toFixed(2) : -Infinity);
function fft(re, im, inverse) {
  const n = re.length;
  for (let i = 1, j = 0; i < n; i++) {
    let bit = n >> 1;
    for (; j & bit; bit >>= 1) j ^= bit;
    j ^= bit;
    if (i < j) { let t = re[i]; re[i] = re[j]; re[j] = t; t = im[i]; im[i] = im[j]; im[j] = t; }
  }
  for (let len = 2; len <= n; len <<= 1) {
    const ang = 2 * Math.PI / len * (inverse ? 1 : -1), wr = Math.cos(ang), wi = Math.sin(ang);
    for (let i = 0; i < n; i += len) {
      let cr = 1, ci = 0;
      for (let k = 0; k < len / 2; k++) {
        const a = i + k, b = a + len / 2, xr = re[b] * cr - im[b] * ci, xi = re[b] * ci + im[b] * cr;
        re[b] = re[a] - xr; im[b] = im[a] - xi; re[a] += xr; im[a] += xi;
        const t = cr * wr - ci * wi; ci = cr * wi + ci * wr; cr = t;
      }
    }
  }
}
// The lag (frames) at which y matches x best, over the whole recordings (mono sums): y[i + lag] ~ x[i]
function bestLag(x, y) {
  let n = 1; while (n < 2 * x.length) n <<= 1;
  const ar = new Float64Array(n), ai = new Float64Array(n), br = new Float64Array(n), bi = new Float64Array(n);
  ar.set(x); br.set(y);
  fft(ar, ai); fft(br, bi);
  for (let i = 0; i < n; i++) { const r = ar[i] * br[i] + ai[i] * bi[i], m = ar[i] * bi[i] - ai[i] * br[i]; ar[i] = r; ai[i] = m; }
  fft(ar, ai, true);
  let best = 0;
  for (let i = 1; i < n; i++) if (ar[i] > ar[best]) best = i;
  let ex = 0, ey = 0;
  for (let i = 0; i < x.length; i++) { ex += x[i] * x[i]; ey += y[i] * y[i]; }
  return { lag: best > n / 2 ? best - n : best, correlation: ex && ey ? +(ar[best] / n / Math.sqrt(ex * ey)).toFixed(6) : null };
}
function diffStats(a, b, lag) {                           // b delayed by lag frames against a
  const n = a.l.length, from = Math.max(0, -lag), to = Math.min(n, n - lag);
  let sa = 0, sb = 0, sd = 0, max = 0, maxAt = -1, first = -1, differing = 0;
  for (let i = from; i < to; i++) {
    for (const [p, q] of [[a.l, b.l], [a.r, b.r]]) {
      const u = p[i], v = q[i + lag], d = u - v;
      sa += u * u; sb += v * v; sd += d * d;
      if (d !== 0) { differing++; if (first < 0) first = i; if (Math.abs(d) > max) { max = Math.abs(d); maxAt = i; } }
    }
  }
  const m = 2 * (to - from), ra = Math.sqrt(sa / m), rb = Math.sqrt(sb / m), rd = Math.sqrt(sd / m);
  return { frames: to - from, rmsADb: db(ra), rmsBDb: db(rb), rmsDiffDb: db(rd), diffRelDb: ra > 0 && rd > 0 ? +(20 * Math.log10(rd / ra)).toFixed(2) : -Infinity,
    maxAbsDiff: max, maxAbsDiffLsb16: +(max * 32768).toFixed(3), maxAtSeconds: maxAt < 0 ? null : +(maxAt / RATE).toFixed(4),
    firstDiffSeconds: first < 0 ? null : +(first / RATE).toFixed(4), differingSamples: differing, samples: m };
}
function compareAudio(a, b) {
  const n = a.l.length;
  if (n !== b.l.length) return { identical: false, error: `lengths differ: ${n} and ${b.l.length} frames` };
  const same = (p, q) => Buffer.from(p.buffer, p.byteOffset, p.byteLength).equals(Buffer.from(q.buffer, q.byteOffset, q.byteLength));
  const identical = same(a.l, b.l) && same(a.r, b.r);
  const res = { identical, ...diffStats(a, b, 0) };
  if (!identical) {
    const ma = new Float64Array(n), mb = new Float64Array(n);
    for (let i = 0; i < n; i++) { ma[i] = a.l[i] + a.r[i]; mb[i] = b.l[i] + b.r[i]; }
    const { lag, correlation } = bestLag(ma, mb);
    res.lagFrames = lag; res.correlationAtLag = correlation;
    if (lag) res.aligned = diffStats(a, b, lag);
    // where they differ: the difference's level per second, relative to A in that second
    res.perSecondDiffRelDb = [];
    for (let s = 0; s * RATE < n; s++) {
      let sa = 0, sd = 0;
      for (let i = s * RATE, e = Math.min(n, i + RATE); i < e; i++) { const dl = a.l[i] - b.l[i], dr = a.r[i] - b.r[i]; sa += a.l[i] ** 2 + a.r[i] ** 2; sd += dl * dl + dr * dr; }
      res.perSecondDiffRelDb.push(sd === 0 ? null : sa === 0 ? Infinity : Math.round(10 * Math.log10(sd / sa)));
    }
  }
  return res;
}
const screenText = (s) => (s ? s.text.map((t) => t.text).join(' | ') : '(no frame)');
function compareScreens(a, b) {
  if (!a || !b) return { sameHash: false, sameText: false };
  return { sameHash: a.hash === b.hash, sameText: screenText(a) === screenText(b) };
}

// ---------------------------------------------------------------- compare: A, A again, B for each MIDI file
function child(args) {
  return new Promise((resolve, reject) => {
    execFile(process.execPath, [__filename, 'run', ...args], { maxBuffer: 64 << 20 }, (err, stdout, stderr) => {
      if (err) return reject(new Error(`run ${args.join(' ')}\n${stderr || err.message}`));
      resolve(JSON.parse(stdout));
    });
  });
}
async function pool(tasks, jobs) {
  const results = new Array(tasks.length); let next = 0;
  await Promise.all(Array.from({ length: Math.min(jobs, tasks.length) }, async () => {
    while (next < tasks.length) { const i = next++; results[i] = await tasks[i](); }
  }));
  return results;
}
async function compare(o) {
  for (const k of ['emu', 'a', 'b', 'bank', 'outdir']) if (!o[k]) throw new Error(`--${k} is needed`);
  if (!o.midi.length) throw new Error('--midi is needed');
  fs.mkdirSync(o.outdir, { recursive: true });
  const pass = [];
  for (const k of ['mhz', 'settle', 'tail', 'rate', 'jit', 'ahead', 'base', 'info-key', 'chip', 'lcd-swap']) if (o[k] !== undefined) pass.push('--' + k, o[k]);
  const plan = [];
  for (const m of o.midi) {
    const stem = path.basename(midiSpec(m).file).replace(/\.[^.]*$/, '');
    const runs = [['A1', o.a], ['A2', o.a], ['B1', o.b], ...(o['repeat-b'] ? [['B2', o.b]] : [])];
    for (const [tag, fw] of runs) plan.push({ m, stem, tag, out: path.join(o.outdir, `${stem}.${tag}.wav`), fw });
  }
  const started = Date.now();
  const done = await pool(plan.map((p) => () => {
    process.stderr.write(`run ${p.stem} ${p.tag}\n`);
    return child(['--emu', o.emu, '--fw', p.fw, '--bank', o.bank, '--midi', p.m, '--out', p.out, ...pass]);
  }), num(o.jobs, 3));
  process.stderr.write(`${plan.length} runs in ${((Date.now() - started) / 1000).toFixed(0)} s\n`);
  const report = { a: o.a, b: o.b, bank: o.bank, files: [] };
  let allSame = true;
  for (const m of o.midi) {
    const stem = path.basename(midiSpec(m).file).replace(/\.[^.]*$/, '');
    const get = (tag) => { const i = plan.findIndex((p) => p.m === m && p.tag === tag); return i < 0 ? null : { run: done[i], audio: readWav(plan[i].out) }; };
    const A1 = get('A1'), A2 = get('A2'), B1 = get('B1'), B2 = get('B2');
    const entry = {
      midi: m, runs: { A1: A1.run, A2: A2.run, B1: B1.run, ...(B2 ? { B2: B2.run } : {}) },
      AvsA: compareAudio(A1.audio, A2.audio), ...(B2 ? { BvsB: compareAudio(B1.audio, B2.audio) } : {}), AvsB: compareAudio(A1.audio, B1.audio),
      screens: { boot: compareScreens(A1.run.boot.lcd, B1.run.boot.lcd), end: compareScreens(A1.run.end.lcd, B1.run.end.lcd),
        info: A1.run.info && B1.run.info ? compareScreens(A1.run.info.lcd, B1.run.info.lcd) : null,
        bootAvsA: compareScreens(A1.run.boot.lcd, A2.run.boot.lcd) },
    };
    if (!entry.AvsB.identical) allSame = false;
    report.files.push(entry);
  }
  fs.writeFileSync(path.join(o.outdir, 'report.json'), JSON.stringify(report, null, 1));
  for (const f of report.files) {
    const line = (name, c) => console.log(`  ${name}: ${c.identical ? 'BIT-IDENTICAL' : 'DIFFERENT'}  rms ${c.rmsADb} / ${c.rmsBDb} dBFS` +
      (c.identical ? '' : `  diff ${c.diffRelDb} dB re signal, max |diff| ${c.maxAbsDiff} (${c.maxAbsDiffLsb16} LSB of 16 bit) at ${c.maxAtSeconds} s, ` +
        `first at ${c.firstDiffSeconds} s, ${c.differingSamples}/${c.samples} samples, lag ${c.lagFrames} frames (correlation ${c.correlationAtLag})` +
        (c.aligned ? `, at that lag: diff ${c.aligned.diffRelDb} dB, max ${c.aligned.maxAbsDiff}` : '')));
    const r = f.runs;
    console.log(`${f.midi}: ${r.A1.seconds} s + ${r.A1.tail} s, ${r.A1.events} messages, ${r.A1.midiBytes} bytes`);
    line('A vs A', f.AvsA); if (f.BvsB) line('B vs B', f.BvsB); line('A vs B', f.AvsB);
    for (const tag of Object.keys(r)) {
      const u = r[tag], s = u.firmwareReported;
      console.log(`  ${tag}: audio after ${u.boot.quantaToAudio} quanta (${u.boot.emulatedMsAtAudio} ms emulated); peak ${u.audio.peak.toFixed(4)}; ` +
        (s ? `firmware: voices max ${s.voicesMax}, limit min ${s.limitMin}, CPU max ${s.cpuMax}%, MAX ${s.cpuPeakMax}% (${s.lines} readings); ` : 'firmware: no VOICES line read; ') +
        `emulator: load ${u.emulator.load}, starved ${u.emulator.starvedBlocks}, short ${u.emulator.shortQuanta}, JIT ${u.emulator.jit.regions} regions/${u.emulator.jit.failed} failed, MIDI backlog max ${u.midiBacklogMaxBytes} bytes`);
    }
    console.log(`  screen after boot  A: ${screenText(r.A1.boot.lcd)}  [${r.A1.boot.lcd?.hash}]`);
    console.log(`  screen after boot  B: ${screenText(r.B1.boot.lcd)}  [${r.B1.boot.lcd?.hash}]  same pixels: ${f.screens.boot.sameHash}, same text: ${f.screens.boot.sameText}`);
    console.log(`  screen at the end  A: ${screenText(r.A1.end.lcd)}`);
    console.log(`  screen at the end  B: ${screenText(r.B1.end.lcd)}  same pixels: ${f.screens.end.sameHash}`);
    if (f.screens.info) {
      console.log(`  second screen      A: ${screenText(r.A1.info.lcd)}`);
      console.log(`  second screen      B: ${screenText(r.B1.info.lcd)}  same pixels: ${f.screens.info.sameHash}`);
    }
  }
  console.log(`report: ${path.join(o.outdir, 'report.json')}`);
  return allSame ? 0 : 1;
}

(async () => {
  const [mode, ...rest] = process.argv.slice(2), o = parseArgs(rest);
  if (mode === 'run') {
    for (const k of ['emu', 'fw', 'bank']) if (!o[k]) throw new Error(`--${k} is needed`);
    if (o.midi.length !== 1) throw new Error('run takes one --midi');
    console.log(JSON.stringify(await runOne(o), null, 1));
  } else if (mode === 'compare') {
    process.exitCode = await compare(o);
  } else if (mode === 'diff' && o._.length === 2) {
    const c = compareAudio(readWav(o._[0]), readWav(o._[1]));
    console.log(JSON.stringify(c, null, 1));
    process.exitCode = c.identical ? 0 : 1;
  } else {
    console.error(fs.readFileSync(__filename, 'utf8').split('\n').slice(1, 26).map((l) => l.replace(/^\/\/ ?/, '')).join('\n'));
    process.exitCode = 2;
  }
})().catch((e) => { console.error(String(e.stack || e)); process.exitCode = 2; });
