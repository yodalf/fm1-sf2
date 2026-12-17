#!/usr/bin/env python3
"""Surveys per-note recordings (University of Iowa MIS per-note files, TinySOL): for each file its length, attack, pitch error,
vibrato, bandwidth and level steadiness, as CSV. Used to choose sources and sample rates.
    python survey_sources.py iowa DIR out.csv      # *.arco.ff.sul?.<note>.stereo.aif
    python survey_sources.py tinysol DIR out.csv   # Strings/<Instrument>/ordinario/*.wav
"""
import csv
import re
import sys
from pathlib import Path
import numpy as np
import sampleprep as sp

NAMES = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}


def midi_of(name):
    m = re.fullmatch(r"([A-G])([#b]?)(-?\d)", name)
    if not m:
        return None
    return 12 * (int(m.group(3)) + 1) + NAMES[m.group(1)] + {"#": 1, "b": -1, "": 0}[m.group(2)]


def recordings(kind, root):
    root = Path(root)
    if kind == "iowa":
        for f in sorted(root.glob("*.aif*")):
            p = f.name.split(".")
            if len(p) < 6:
                continue
            note = midi_of(p[4])
            if note is not None:
                yield {"file": f, "instrument": p[0].lower(), "technique": p[1], "dynamic": p[2], "string": p[3][3:], "note": note}
    else:
        inst = {"Vn": "violin", "Va": "viola", "Vc": "cello"}
        for f in sorted(root.rglob("*.wav")):
            p = f.stem.split("-")
            note = midi_of(p[2])
            if note is not None and p[0] in inst:
                yield {"file": f, "instrument": inst[p[0]], "technique": p[1], "dynamic": p[3], "string": p[4][0], "note": note,
                       "flag": p[5] if len(p) > 5 else ""}


def measure(r):
    x, sr = sp.load_mono(r["file"])
    onset, attack_end, sustain = sp.find_onset(x, sr)
    env = sp.envelope(x, sr, 20.0)
    above = np.nonzero(env > sustain * 0.5)[0]
    held = (above[-1] - onset) / sr if len(above) else 0.0
    a, b = attack_end + int(0.1 * sr), min(len(x), attack_end + int(1.6 * sr), (above[-1] if len(above) else len(x)))
    out = dict(r, file=str(r["file"]), rate=sr, seconds=round(len(x) / sr, 2), held=round(held, 2), attack=round((attack_end - onset) / sr, 3))
    if b - a < int(0.3 * sr):
        return out
    seg = x[a:b]
    t, hz, cl = sp.f0_track(seg, sr, sp.midi_hz(r["note"]))
    rate, depth = sp.vibrato(t, hz)
    e = sp.envelope(seg, sr, 30.0)
    pre = x[:max(1, onset - int(0.02 * sr))]
    out.update(cents=round(float(1200 * np.log2(np.median(hz) / sp.midi_hz(r["note"]))), 1), clarity=round(float(np.median(cl)), 3),
               vib_hz=round(rate, 1), vib_cents=round(depth, 1), drift=round(float(np.std(1200 * np.log2(hz / np.median(hz)))), 1),
               bw999=round(sp.bandwidth(seg, sr, 0.999)), bw9999=round(sp.bandwidth(seg, sr, 0.9999)),
               level_range=round(sp.db(float(e.max()) / max(float(e.min()), 1e-9)), 1),
               noise=round(sp.db(sp.rms(pre) / sustain), 1) if len(pre) > 200 else "", peak=round(sp.db(float(np.abs(x).max())), 1))
    return out


def main():
    kind, root, dest = sys.argv[1:4]
    rows = []
    for r in recordings(kind, root):
        if kind == "iowa" and r["technique"] != "arco":
            continue
        try:
            rows.append(measure(r))
        except Exception as e:
            print("skip", r["file"], e, file=sys.stderr)
    keys = []
    for r in rows:
        for k in r:
            if k not in keys:
                keys.append(k)
    with open(dest, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)
    print(len(rows), "recordings ->", dest)


if __name__ == "__main__":
    main()
