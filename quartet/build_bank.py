#!/usr/bin/env python3
"""Builds a string-quartet bank for fm1-sf2 from per-note recordings, straight to FM1B (through write_bank.js, which uses the
converter's own writer in index.html).

    python build_bank.py config.json out_dir

Writes out_dir/<name>.fm1b, <name>.zones.json (what each zone was made from and how), <name>.roots.json (for measure_bank.py)
and the intermediate samples under out_dir/<name>.work/. The config names the sources and, per instrument, the zone spacing,
the stored sample rate, how much of the attack to keep and how long the loop may be: see configs/*.json and README.md.

Per zone: pick the recording of the root note (on the string a player would use), find the onset, measure the pitch of the
sustained part, resample to the zone's rate so that the stored sound is exactly in tune (the correction is in the resampling,
so the zone's fine tune stays 0), search the loop (whole periods for a straight tone, whole vibrato cycles for a recorded
vibrato), level the loop so it does not pulse, crossfade its end into what precedes its start, normalise, and set the zone's
level so that all zones are equally loud (A-weighted).

A zone stored below the bank's rate declares a root key that many semitones higher: the player then steps through it more
slowly and the pitch comes out right (FORMAT.md, "Pitch table")."""
import csv
import json
import math
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import numpy as np

import sampleprep as sp
from survey_sources import recordings

HERE = Path(__file__).resolve().parent
OPEN = {"violin": [55, 62, 69, 76], "viola": [48, 55, 62, 69], "cello": [36, 43, 50, 57]}
STRING_NAME = {"violin": "GDAE", "viola": "CGDA", "cello": "CGDA"}
FLASH = 536576


def pick_recording(pool, instrument, note, cfg):
    """the recording of `note` (or the nearest note within 2 semitones) on the string a player would choose: the highest
    open string at or below the note; among those the cleanest (survey clarity), preferring files TinySOL marks N (normal)."""
    opens = OPEN[instrument]

    def string_index(r):
        s = r["string"]
        if s.isdigit():                       # TinySOL: 1 is the highest string
            return len(opens) - int(s)
        return STRING_NAME[instrument].index(s)

    def cost(r, dist):
        n = note + dist
        want = max([i for i, o in enumerate(opens) if o <= n] or [0])
        if want > 0 and opens[want] == n:     # an open string cannot be played with vibrato and rings differently:
            want -= 1                         # take the stopped note on the string below
        c = abs(string_index(r) - want) * 10 + abs(dist) * 4
        c += 0 if r.get("flag", "N") in ("N", "") else 2
        c -= float(r.get("clarity") or 0.9) * 5
        vib = float(r.get("vib_cents") or 0)
        if cfg["mode"] == "vibrato":          # an even, moderate vibrato: a very wide one swings the level by 10 dB and more
            c += max(0.0, vib - cfg.get("vibrato_max_cents", 16.0)) * 0.8 + (8 if vib < cfg.get("vibrato_min_cents", 2.5) + 1.5 else 0)
        c += max(0.0, float(r.get("level_range") or 0) - 6.0) * 0.5
        return c
    best, best_cost = None, 1e9
    for dist in (0, 1, -1, 2, -2):
        if abs(dist) == 2 and best is not None:
            break
        for r in pool:
            if r["instrument"] == instrument and r["note"] == note + dist and r["dynamic"] == cfg["dynamic"]:
                c = cost(r, dist)
                if c < best_cost:
                    best, best_cost = r, c
    return best


def flatten_level(x, sr, a, b):
    """a gain ramp (linear in dB) over x[a:b] that makes its first and last quarter equally loud; the gain stays constant
    outside. Stops a loop whose recording swells or fades from pulsing."""
    q = max(16, (b - a) // 4)
    l0, l1 = sp.rms(x[a:a + q]), sp.rms(x[b - q:b])
    if l0 <= 0 or l1 <= 0:
        return x, 0.0
    diff = sp.db(l1 / l0)                         # dB by which the end is louder
    diff = max(-6.0, min(6.0, diff))
    span = (b - a) - q                            # centre of first quarter to centre of last
    y = x.copy()
    idx = np.arange(len(x))
    pos = np.clip((idx - (a + q / 2)) / max(1, span), 0.0, 1.0)
    y *= 10 ** ((-diff * (pos - 0.5)) / 20)
    return y, diff


def make_zone(rec, root, rate_z, cfg, work, tag):
    x, sr = sp.load_mono(rec["file"])
    x = x - np.mean(x)
    onset, attack_end, sustain = sp.find_onset(x, sr, -30.0)
    env = sp.envelope(x, sr, 10.0)
    # where the stored sound starts
    from_db = cfg.get("attack_from_db", -30.0)
    reach = np.nonzero(env[onset:] >= sustain * 10 ** (from_db / 20))[0]
    start = onset + (int(reach[0]) if len(reach) else 0)
    start = max(0, start - int(0.002 * sr))
    # pitch of the sustained part
    a0 = max(attack_end, start) + int(0.08 * sr)
    held = np.nonzero(env > sustain * 0.5)[0]
    b0 = min(int(held[-1]) if len(held) else len(x), a0 + int(2.0 * sr))
    times, hz, clarity = sp.f0_track(x[a0:b0], sr, sp.midi_hz(rec["note"]))
    f_meas = float(np.exp(np.mean(np.log(hz))))
    vib_hz, vib_cents = sp.vibrato(times, hz)
    f_nom = sp.midi_hz(root)
    # resample: the stored sound, read at rate_z, is at f_nom
    y = sp.resample(x[start:], sr, rate_z * (f_meas / sp.midi_hz(rec["note"])) * (sp.midi_hz(rec["note"]) / f_nom) * (f_nom / sp.midi_hz(rec["note"])))
    period = rate_z / sp.midi_hz(rec["note"])       # the recording's own note (root may differ by a semitone or two)
    scale = len(y) / max(1, len(x) - start)
    keep = cfg["attack_keep_s"]
    if cfg.get("attack_natural", False):          # keep the recorded attack until it has reached the sustain level
        keep = max(keep, (attack_end - start) / sr + cfg.get("after_attack_s", 0.03))
        keep = min(keep, cfg.get("attack_max_s", 0.3))
    xfade = int(min(cfg["xfade_s"] * rate_z, max(60 * period, 0.012 * rate_z)))   # high notes: a shorter fade, their pitch wanders over a long one
    start_min = max(int(keep * rate_z), xfade + 2)
    if cfg["mode"] == "vibrato" and vib_cents >= cfg.get("vibrato_min_cents", 2.5) and 4.0 <= vib_hz <= 7.5:
        cycle = rate_z / vib_hz
        targets = [c * cycle for c in cfg["loop_cycles"]]
        strict = False
    else:
        targets = [s * rate_z for s in cfg["loop_s"]]
        strict = False
    straight = not (cfg["mode"] == "vibrato" and vib_cents >= cfg.get("vibrato_min_cents", 2.5) and 4.0 <= vib_hz <= 7.5)
    if straight:                                  # a straight tone must not change level inside its loop: even it out before the search
        e = sp.envelope(y, rate_z, 60.0)
        ref_level = float(np.median(e[start_min:max(start_min + 1, min(len(e), start_min + int(1.5 * rate_z)))]))
        g = np.clip(ref_level / np.maximum(e, 1e-9), 0.5, 2.0)
        g[:start_min] = g[start_min]             # the attack keeps its shape
        y = y * g
    elif cfg.get("ripple_limit_db"):              # a recorded vibrato that swings the level by more than this is pressed down to it
        e = sp.envelope(y, rate_z, 25.0)
        slow = sp.envelope(y, rate_z, 400.0)
        dev = 20 * np.log10(np.maximum(e, 1e-9) / np.maximum(slow, 1e-9))
        seg = dev[start_min:max(start_min + 1, min(len(dev), start_min + int(1.5 * rate_z)))]
        swing = float(np.percentile(seg, 98) - np.percentile(seg, 2))
        if swing > cfg["ripple_limit_db"]:
            g = 10 ** (-dev * (1 - cfg["ripple_limit_db"] / swing) / 20)
            g[:start_min] = 1.0
            k = min(int(0.03 * rate_z), len(g) - start_min)
            g[start_min:start_min + k] = 1 + (g[start_min:start_min + k] - 1) * np.linspace(0, 1, k)
            y = y * g
    limit = min(len(y), int((held[-1] - start) * scale) if len(held) else len(y)) - int(0.05 * rate_z)
    limit = min(limit, start_min + int((cfg.get("search_s", 1.5) + 0.1) * rate_z) + int(max(targets)) + 4)
    best = sp.find_loop(y[:max(limit, start_min + int(max(targets)) + 4)], rate_z, period, start_min, targets, xfade,
                        search_s=cfg.get("search_s", 1.5), strict_periods=strict, step_periods=cfg.get("step_periods", 0.5))
    if best is None:
        raise RuntimeError(f"{tag}: no loop found")
    ls, le, score, info = best
    y, level_fix = flatten_level(y, rate_z, ls, le)
    # second pass after levelling: the best end near the first one
    again = sp.find_loop(y[:le + int(2 * period) + 2], rate_z, period, ls, [le - ls], xfade, search_s=0.0, strict_periods=strict)
    if again and again[2] >= score:
        ls, le, score, info = again
    z = sp.crossfade_loop(y, ls, le, xfade)
    # The best loop may lie well into the note. What is between the attack and the loop is not stored: the attack is joined to
    # the sound shortly before the loop start, at a point where the two waveforms agree, with one crossfade (heard once a
    # note, where the loop seam is heard on every turn).
    head = start_min                              # samples of attack kept
    pre = xfade + int(2 * period)                 # what must precede the loop start untouched: the loop crossfade reads it
    join_corr = 1.0
    if ls - pre > head + int(0.02 * rate_z):
        m = int(min(0.02 * rate_z, max(6 * period, 0.008 * rate_z), head - 2))
        ref = z[head - m:head]
        er = float(np.dot(ref, ref))
        lo_j = max(head + m, ls - pre - int(cfg.get("join_search_s", 0.06) * rate_z))
        bj, bc = ls - pre, -2.0
        for j in range(lo_j, ls - pre + 1):
            seg = z[j - m:j]
            es = float(np.dot(seg, seg))
            if es > 0 and er > 0:
                c = float(np.dot(ref, seg)) / math.sqrt(er * es) - 0.02 * abs(sp.db(math.sqrt(es / er)))
                if c > bc:
                    bj, bc = j, c
        w = (np.arange(m) + 1.0) / (m + 1.0)
        gain = math.sqrt(er / max(float(np.dot(z[bj - m:bj], z[bj - m:bj])), 1e-20))   # the attack meets the sustain at its level
        gain = max(0.5, min(2.0, gain))
        ramp = np.concatenate((np.full(head - m, 1.0 / gain), 1.0 / gain + (1.0 - 1.0 / gain) * w))
        joined = np.concatenate((z[:head - m] / gain, (z[head - m:head] / gain) * (1.0 - w) + z[bj - m:bj] * w, z[bj:]))
        shift = bj - head
        z, ls, le, join_corr = joined, ls - shift, le - shift, bc
    fade = max(8, int(cfg.get("fade_in_s", 0.004) * rate_z))
    z[:fade] *= np.linspace(0.0, 1.0, fade)
    # the pitch the loop really has: it holds a whole number of periods (the search matched its ends), so count them
    lt, lhz, _ = sp.f0_track(np.tile(z[ls:le], 3) if le - ls < int(0.5 * rate_z) else z[ls:le], rate_z, sp.midi_hz(rec["note"]), span_semitones=1.0)
    local = float(np.exp(np.mean(np.log(lhz)))) if len(lhz) else sp.midi_hz(rec["note"])
    n_periods = max(1, round((le - ls) * local / rate_z))
    loop_cents = 1200 * math.log2((n_periods * rate_z / (le - ls)) / sp.midi_hz(rec["note"]))
    peak = float(np.abs(z).max())
    z = z / peak * 0.97
    loud = sp.a_level(z[ls:le], rate_z * sp.midi_hz(root) / sp.midi_hz(rec["note"]))
    pcm = np.clip(np.round(z * 32767), -32768, 32767).astype("<i2")
    raw = work / f"{tag}.s16"
    raw.write_bytes(pcm.tobytes())
    return {"file": raw.name, "samples": len(pcm), "loop": [int(ls), int(le)], "a_level_db": sp.db(loud), "source": Path(rec["file"]).name,
            "recorded_note": rec["note"], "string": rec["string"], "measured_cents": round(1200 * math.log2(f_meas / sp.midi_hz(rec["note"])), 1),
            "vibrato_hz": round(vib_hz, 2), "vibrato_cents": round(vib_cents, 1), "loop_score": round(score, 4), "loop_corr": round(info["corr"], 4),
            "loop_periods": round(info["periods"], 2), "loop_cents": round(loop_cents, 2), "level_fix_db": round(level_fix, 2),
            "attack_s": round(ls / rate_z, 3), "join_corr": round(join_corr, 3), "loop_s": round((le - ls) / rate_z, 3), "rate": rate_z,
            "recorded_attack_s": round((attack_end - onset) / sr, 3), "mode": "straight" if straight else "vibrato"}


def lfo_mod(cfg, root):
    m = cfg.get("lfo")
    if not m:
        return None
    tc = lambda seconds: round(1200 * math.log2(seconds))
    hz = m["rate_hz"] + m.get("rate_per_octave", 0.0) * (root - 60) / 12
    cents = m["cents"] + m.get("cents_per_octave", 0.0) * (root - 60) / 12
    out = {"vibPitch": round(cents), "vibDelay": tc(m["delay_s"]), "vibFreq": round(1200 * math.log2(hz / 8.176))}
    if m.get("tremolo_db"):
        out.update({"lfoVolume": round(m["tremolo_db"] * 10), "lfoDelay": tc(m["delay_s"]), "lfoFreq": out["vibFreq"]})
    return out


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    cfg_path, out_dir = Path(args[0]), Path(args[1])
    cfg = json.loads(cfg_path.read_text())
    opts = dict(a[2:].split("=", 1) if "=" in a else (a[2:], "1") for a in sys.argv[1:] if a.startswith("--"))
    trims = json.loads(Path(opts["trim"]).read_text()) if "trim" in opts else {}     # --trim=file: cents to add per zone, from a measurement
    if "no-lfo" in opts:                          # --no-lfo: the same bank without the LFO vibrato, to measure its tuning
        cfg["name"] += "_nolfo"
        cfg.get("defaults", {}).pop("lfo", None)
        for i in cfg["instruments"]:
            i.pop("lfo", None)
    name = cfg["name"]
    work = out_dir / f"{name}.work"
    work.mkdir(parents=True, exist_ok=True)
    base = cfg_path.parent
    pools = {}
    bank_rate = cfg["bank_rate"]
    samples, presets, report, roots = [], [], [], {}
    solo_zones = []
    for inst in cfg["instruments"]:
        c = dict(cfg.get("defaults", {}), **inst)
        src = cfg["sources"][c["source"]]
        if c["source"] not in pools:
            pool = list(recordings(src["kind"], (base / src["path"]).resolve()))
            if src.get("survey"):                 # clarity from the survey, to prefer clean takes
                by = {Path(r["file"]).name: r for r in csv.DictReader(open((base / src["survey"]).resolve()))}
                for r in pool:
                    row = by.get(Path(r["file"]).name, {})
                    r["clarity"] = row.get("clarity") or 0.9
                    r["vib_cents"] = row.get("vib_cents") or 0
                    r["level_range"] = row.get("level_range") or 0
            pools[c["source"]] = [r for r in pool if r["technique"] in ("arco", "ord")]
        pool = pools[c["source"]]
        lo, hi = c["range"]
        k = c["rate_shift"]                        # semitones below the bank rate
        rate_z = bank_rate * 2.0 ** (-k / 12.0)
        root_list = c.get("roots") or list(range(lo + c.get("first_offset", 1), hi + 1, c["spacing"]))
        zones = []
        for i, root in enumerate(root_list):
            rec = pick_recording(pool, c["instrument"], root, c)
            if rec is None:
                raise SystemExit(f"{c['instrument']}: no recording near {sp.note_name(root)}")
            tag = f"{c['instrument']}_{root:03d}"
            z = make_zone(rec, rec["note"], rate_z, c, work, tag)
            z.update({"instrument": c["instrument"], "root": rec["note"], "declared_root": rec["note"] + k, "index": i})
            zones.append(z)
            print(f"  {tag} {sp.note_name(rec['note']):4s} {z['source'][:34]:34s} {z['mode'][:4]} attack {z['attack_s']:.3f} loop {z['loop_s']:.3f} s "
                  f"({z['loop_periods']:.1f} per) corr {z['loop_corr']:.3f} join {z['join_corr']:.2f} vib {z['vibrato_cents']:.0f}c lvl {z['level_fix_db']:+.1f}", flush=True)
        # key ranges: the boundary between two zones is halfway between their roots
        zones.sort(key=lambda z: z["root"])
        for i, z in enumerate(zones):
            z["lo"] = 0 if i == 0 else (zones[i - 1]["root"] + z["root"]) // 2 + 1
            z["hi"] = 127 if i == len(zones) - 1 else (z["root"] + zones[i + 1]["root"]) // 2
            z["index"] = i
        presets.append({"cfg": c, "zones": zones})
        report += zones
    # levels: every zone as loud as the quietest one (A-weighted, at full-scale peak), plus the instrument's trim
    target = min(z["a_level_db"] for z in report)
    spec_presets = []
    for p in presets:
        c = p["cfg"]
        out = []
        for z in p["zones"]:
            atten_db = (z["a_level_db"] - target) + c.get("trim_db", 0.0) + cfg.get("level_db", 0.0)
            z["atten_steps"] = max(0, min(255, round(atten_db * 2)))
            z["sample"] = len(samples)
            samples.append({"file": f"{name}.work/{z['file']}", "name": f"{c['instrument']} {sp.note_name(z['root'])}"})
            env = {"attack": c.get("env_attack_ms", 4), "hold": 0, "decayTime": 0.001, "sustainDb": 0, "releaseTime": c.get("release_s", 0.45)}
            out.append({"lo": z["lo"], "hi": z["hi"], "root": z["declared_root"], "fine": -round(z["loop_cents"]) + trims.get(f"{c['instrument']}_{z['root']:03d}", 0), "atten": z["atten_steps"], "pan": 0, "sample": z["sample"],
                        "loop": z["loop"], "env": env, "mod": lfo_mod(c, z["root"]), "_true": z["root"], "_inst": c["instrument"]})
        spec_presets.append({"name": c["preset_name"], "program": c["program"], "zones": out})
        roots[c["preset_name"]] = {str(i): z["_true"] for i, z in enumerate(out)}
    # program 1 (the player's power-on program, and what a channel plays when a file asks for a program the bank lacks):
    # the three instruments across the keyboard, sharing their samples
    solo = cfg.get("solo_strings")
    if solo:
        by = {p["name"]: p for p in spec_presets}
        zs = []
        for part in solo["parts"]:                # [{preset, lo, hi}]
            for z in by[part["preset"]]["zones"]:
                lo, hi = max(z["lo"], part["lo"]), min(z["hi"], part["hi"])
                if lo <= hi:
                    zs.append(dict(z, lo=lo, hi=hi))
        spec_presets.insert(0, {"name": solo["name"], "program": solo["program"], "zones": zs})
        roots[solo["name"]] = {str(i): z["_true"] for i, z in enumerate(zs)}
    for p in spec_presets:
        for z in p["zones"]:
            z.pop("_true", None)
            z.pop("_inst", None)
    spec = {"rate": bank_rate, "name": f"{name}.fm1b", "date": datetime.now().strftime("%Y-%m-%d %H:%M"), "samples": samples, "presets": spec_presets}
    spec_path = out_dir / f"{name}.spec.json"
    spec_path.write_text(json.dumps(spec))
    r = subprocess.run(["node", str(HERE / "write_bank.js"), str(spec_path), str(out_dir / f"{name}.fm1b")], capture_output=True, text=True)
    print(r.stdout.strip(), r.stderr.strip())
    (out_dir / f"{name}.roots.json").write_text(json.dumps(roots))
    summary = {}
    for z in report:
        s = summary.setdefault(z["instrument"], {"zones": 0, "samples": 0, "seconds": 0.0, "rate": round(z["rate"])})
        s["zones"] += 1
        s["samples"] += z["samples"]
        s["seconds"] += z["samples"] / z["rate"]
    total = sum(s["samples"] for s in summary.values())
    for k_, s in summary.items():
        s["seconds"] = round(s["seconds"], 2)
        print(f"  {k_}: {s['zones']} zones, {s['samples']} samples at {s['rate']} Hz = {s['seconds']} s, {math.ceil(s['samples'] / 32) * 33} bytes")
    print(f"  total {total} samples = {math.ceil(total / 32) * 33} bytes of BFP8 (flash {FLASH})")
    (out_dir / f"{name}.zones.json").write_text(json.dumps({"config": cfg, "summary": summary, "writer": json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip().startswith("{") else r.stdout,
                                                             "zones": report}, indent=1))
    if r.returncode:
        sys.exit(r.returncode)


if __name__ == "__main__":
    main()
