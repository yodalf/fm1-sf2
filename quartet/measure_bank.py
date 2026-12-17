#!/usr/bin/env python3
"""Measures a plain BFP8 bank zone by zone, through the firmware's own engine (render_host.js): each zone's root note is played
for 1.6 s at velocity 100 with reverb and chorus off, and from the rendered sound come
  tuning   the mean pitch of the sustained part against the note's equal-tempered pitch, in cents
  level    the A-weighted level of the sustained part, in dB relative to full scale
  ripple   how much the level (30 ms RMS) moves during the sustain, peak to peak in dB: a loop that pulses shows here
  vibrato  the rate and depth (+/- cents) of the pitch modulation heard
and from the bank's own data
  seam     the jump from the loop's last sample to its first, and the change of slope there, each in dB relative to the
           typical step between neighbouring samples of that loop (0 dB or less: the seam is no rougher than the waveform)
  rate     the rate the zone's samples are really stored at (the bank's rate, moved by the root key the zone declares)

    python measure_bank.py bank.fm1b out_prefix [--programs 40,41,42] [--true-roots roots.json]

Writes out_prefix.json and out_prefix.md. --true-roots: the JSON build_bank.py writes beside a bank, naming the note each zone
was recorded at (a zone stored at a lower rate declares a higher root key, so the bank alone cannot tell)."""
import json
import struct
import subprocess
import sys
from pathlib import Path

import mido
import numpy as np
import soundfile as sf

import sampleprep as sp

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
NOTE_S, GAP_S, LEAD_S = 1.6, 0.7, 0.3


def read_bank(path):
    b = Path(path).read_bytes()
    if b[:4] != b"FM1B":
        sys.exit("not an FM1B bank")
    version, flags, rate, np_, nz = struct.unpack_from("<HHIHH", b, 4)
    if version != 1 or not flags & 8:
        sys.exit("measure_bank reads plain BFP8 banks (version 1, flags bit 3)")
    off_pitch, off_map, off_pre, off_key, off_zone, off_smp, size, off_env, off_extra = struct.unpack_from("<9I", b, 16)
    off_mod, n_mod, mod_size = struct.unpack_from("<3I", b, 56)
    slots = struct.unpack_from("<256H", b, off_map)
    presets = []
    for p in range(np_):
        first, count = struct.unpack_from("<HH", b, off_pre + p * 24)
        name = b[off_pre + p * 24 + 4:off_pre + p * 24 + 24].split(b"\0")[0].decode("ascii", "replace")
        keymap = b[off_key + p * 128:off_key + p * 128 + 128]
        zones = []
        for k in range(count):
            o = off_zone + (first + k) * 24
            data, length, ls, le, root, zf, env, fine, pan = struct.unpack_from("<4IBBHhh", b, o)
            keys = [n for n in range(128) if keymap[n] == k]
            x = off_extra + (first + k) * 8
            atten = b[x]
            modn = struct.unpack_from("<H", b, x + 6)[0]
            vib = struct.unpack_from("<h", b, off_mod + (modn - 1) * mod_size + 4)[0] if modn and off_mod else 0
            zones.append({"index": k, "data": data, "length": length, "loop_start": ls, "loop_end": le, "root": root, "loop": bool(zf & 1),
                          "fine": fine, "atten_db": atten * 0.5, "lo": min(keys) if keys else None, "hi": max(keys) if keys else None,
                          "lfo_vibrato_cents": vib})
        presets.append({"index": p, "name": name, "programs": [s for s in range(128) if slots[s] == p], "zones": zones})
    return {"bytes": b, "rate": rate, "presets": presets, "size": size, "sample_bytes": size - off_smp, "table_bytes": off_smp}


def main():
    pos = [a for a in sys.argv[1:] if not a.startswith("--")]
    opts = dict(a[2:].split("=", 1) for a in sys.argv[1:] if a.startswith("--") and "=" in a)
    if len(pos) != 2:
        sys.exit(__doc__)
    bank_path, prefix = Path(pos[0]).resolve(), Path(pos[1])
    bank = read_bank(bank_path)
    want = [int(x) for x in opts["programs"].split(",")] if "programs" in opts else None
    true_roots = json.loads(Path(opts["true-roots"]).read_text()) if "true-roots" in opts else {}

    plan = []          # (program, preset, zone, note, start)
    t = LEAD_S
    for p in bank["presets"]:
        if not p["programs"] or (want is not None and not set(want) & set(p["programs"])):
            continue
        prog = next(s for s in p["programs"] if want is None or s in want)
        for z in p["zones"]:
            if z["lo"] is None:
                continue
            true = true_roots.get(p["name"], {}).get(str(z["index"]), z["root"])
            note = min(max(true, z["lo"]), z["hi"])
            plan.append({"program": prog, "preset": p["name"], "zone": z, "note": note, "true_root": true, "start": t})
            t += NOTE_S + GAP_S
    total = t + 0.5
    mid = mido.MidiFile(type=0, ticks_per_beat=480)
    tr = mido.MidiTrack()
    mid.tracks.append(tr)
    tr.append(mido.MetaMessage("set_tempo", tempo=500000, time=0))
    ev = [(0.0, 0, mido.Message("control_change", channel=0, control=91, value=0)),
          (0.0, 0, mido.Message("control_change", channel=0, control=93, value=0)),
          (0.0, 0, mido.Message("control_change", channel=0, control=10, value=64))]
    for e in plan:
        ev.append((e["start"] - 0.1, 0, mido.Message("program_change", channel=0, program=e["program"])))
        ev.append((e["start"], 2, mido.Message("note_on", channel=0, note=e["note"], velocity=100)))
        ev.append((e["start"] + NOTE_S, 1, mido.Message("note_off", channel=0, note=e["note"], velocity=0)))
    ev.sort(key=lambda x: (x[0], x[1]))
    last = 0
    for when, _, m in ev:
        tick = round(when * 960)
        tr.append(m.copy(time=tick - last))
        last = tick
    prefix.parent.mkdir(parents=True, exist_ok=True)
    mid_path, wav_path = prefix.with_suffix(".measure.mid"), prefix.with_suffix(".measure.wav")
    mid.save(mid_path)
    subprocess.run(["node", str(REPO / "render_host.js"), str(mid_path), str(wav_path), f"--bank={bank_path}", "--interp4=1",
                    f"--seconds={total:.1f}", "--tail=0.5"], check=True, stdout=subprocess.DEVNULL)
    x, sr = sf.read(str(wav_path), dtype="float64", always_2d=True)
    x = x.mean(axis=1)

    rows = []
    for e in plan:
        z = e["zone"]
        a, b = int((e["start"] + 0.55) * sr), int((e["start"] + NOTE_S - 0.05) * sr)
        seg = x[a:b]
        hz_nominal = sp.midi_hz(e["note"])
        times, hz, clarity = sp.f0_track(seg, sr, hz_nominal, span_semitones=1.5)
        cents = 1200 * np.log2(hz / hz_nominal)
        vib_rate, vib_depth = sp.vibrato(times, hz)
        env = sp.envelope(seg, sr, 30.0)[int(0.02 * sr):-int(0.02 * sr)]
        ripple = sp.db(float(env.max()) / max(float(env.min()), 1e-9))
        rate = bank["rate"] * 2.0 ** (-(z["root"] - e["true_root"]) / 12.0) * 2.0 ** (-z["fine"] / 1200.0)
        row = {"preset": e["preset"], "zone": z["index"], "keys": f"{sp.note_name(z['lo'])}-{sp.note_name(z['hi'])}", "note": sp.note_name(e["note"]),
               "tuning_cents": round(float(np.mean(cents)), 1), "level_dba": round(sp.db(sp.a_level(seg, sr)), 1), "peak_db": round(sp.db(float(np.abs(seg).max())), 1),
               "ripple_db": round(ripple, 1), "vibrato_hz": round(vib_rate, 1), "vibrato_cents": round(vib_depth, 1), "clarity": round(float(np.median(clarity)), 3),
               "stored_rate": round(rate), "seconds": round(z["length"] / rate, 3), "samples": z["length"], "atten_db": z["atten_db"]}
        if z["loop"]:
            n = z["length"]
            data = sp.decode_bfp8(bank["bytes"][z["data"]:z["data"] + ((n + 31) // 32) * 33], n).astype(np.float64)
            period = rate / sp.midi_hz(e["true_root"])
            seam = sp.seam_level(data, z["loop_start"], z["loop_end"], period)
            loop_len = z["loop_end"] - z["loop_start"]
            row.update({"loop_seconds": round(loop_len / rate, 3), "loop_periods": round(loop_len / period, 2),
                        "seam_jump_db": round(seam["jump_db"], 1), "seam_kink_db": round(seam["kink_db"], 1)})
        rows.append(row)

    out = {"bank": bank_path.name, "bytes": bank["size"], "rate": bank["rate"], "table_bytes": bank["table_bytes"], "sample_bytes": bank["sample_bytes"], "zones": rows}
    prefix.with_suffix(".json").write_text(json.dumps(out, indent=1))
    lines = [f"# {bank_path.name}: per-zone measurements", "",
             f"{bank['size']} bytes ({bank['table_bytes']} tables, {bank['sample_bytes']} samples), bank rate {bank['rate']} Hz. Played through the firmware's engine, velocity 100.", "",
             "| preset | keys | note | stored at | length | loop | tuning | level | ripple | vibrato | seam jump / kink |",
             "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |"]
    for r in rows:
        loop = f"{r['loop_seconds']:.3f} s ({r['loop_periods']:.1f} periods)" if "loop_seconds" in r else "none"
        seam = f"{r['seam_jump_db']:+.1f} / {r['seam_kink_db']:+.1f} dB" if "seam_jump_db" in r else ""
        lines.append(f"| {r['preset']} | {r['keys']} | {r['note']} | {r['stored_rate']} Hz | {r['seconds']:.3f} s | {loop} | {r['tuning_cents']:+.1f} c | {r['level_dba']:.1f} dBA | "
                     f"{r['ripple_db']:.1f} dB | {r['vibrato_hz']:.1f} Hz, +/-{r['vibrato_cents']:.0f} c | {seam} |")
    by = {}
    for r in rows:
        by.setdefault(r["preset"], []).append(r)
    lines += ["", "| preset | zones | seconds of audio | worst tuning | level spread | worst ripple |", "| --- | ---: | ---: | ---: | ---: | ---: |"]
    for name, rs in by.items():
        lv = [r["level_dba"] for r in rs]
        lines.append(f"| {name} | {len(rs)} | {sum(r['seconds'] for r in rs):.2f} | {max(abs(r['tuning_cents']) for r in rs):.1f} c | {max(lv) - min(lv):.1f} dB | {max(r['ripple_db'] for r in rs):.1f} dB |")
    prefix.with_suffix(".md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines[-len(by) - 2:]))


if __name__ == "__main__":
    main()
