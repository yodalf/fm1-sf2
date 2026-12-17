#!/usr/bin/env python3
"""What a folder of MIDI files asks of the quartet bank: the programs each file uses, how many use String Ensemble (GM 49 to 52)
or nothing at all, and the peak number of notes sounding at once against the firmware's 40 voices.

    python midi_report.py FILE_OR_FOLDER ... [--release 0.35]

A note counts as one voice from its note-on until its note-off plus --release seconds (the bank's release time: the voice still
sounds while it fades). The sustain pedal (CC 64) holds notes as the player does."""
import sys
from pathlib import Path
import mido

GM = {40: "Violin", 41: "Viola", 42: "Cello", 43: "Contrabass", 44: "Tremolo Strings", 45: "Pizzicato Strings",
      48: "String Ensemble 1", 49: "String Ensemble 2", 50: "Synth Strings 1", 51: "Synth Strings 2"}
QUARTET = {40, 41, 42, 45}


def analyse(path, release):
    mid = mido.MidiFile(path)
    program = [0] * 16
    used = {}                 # (channel, program) -> notes
    low = {}
    high = {}
    spans = []                # (start, end)
    on = {}
    pedal = [False] * 16
    held = {c: [] for c in range(16)}
    t = 0.0
    for msg in mid:           # merged, in seconds
        t += msg.time
        if msg.is_meta:
            continue
        if msg.type == "program_change":
            program[msg.channel] = msg.program
        elif msg.type == "control_change" and msg.control == 64:
            pedal[msg.channel] = msg.value >= 64
            if not pedal[msg.channel]:
                for start in held[msg.channel]:
                    spans.append((start, t + release))
                held[msg.channel] = []
        elif msg.type == "note_on" and msg.velocity > 0:
            key = (msg.channel, msg.note)
            on.setdefault(key, []).append(t)
            if msg.channel != 9:
                k = (msg.channel, program[msg.channel])
                used[k] = used.get(k, 0) + 1
                low[k] = min(low.get(k, 127), msg.note)
                high[k] = max(high.get(k, 0), msg.note)
        elif msg.type in ("note_off", "note_on"):
            key = (msg.channel, msg.note)
            if on.get(key):
                start = on[key].pop(0)
                if pedal[msg.channel]:
                    held[msg.channel].append(start)
                else:
                    spans.append((start, t + release))
    for starts in on.values():
        for start in starts:
            spans.append((start, t + release))
    edges = sorted([(s, 1) for s, _ in spans] + [(e, -1) for _, e in spans], key=lambda x: (x[0], x[1]))
    peak = cur = 0
    for _, d in edges:
        cur += d
        peak = max(peak, cur)
    return {"seconds": t, "used": used, "low": low, "high": high, "peak": peak, "notes": len(spans)}


def name(n):
    return "C C# D D# E F F# G G# A A# B".split()[n % 12] + str(n // 12 - 1)


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    release = 0.35
    for a in sys.argv[1:]:
        if a.startswith("--release"):
            release = float(a.split("=")[1] if "=" in a else sys.argv[sys.argv.index(a) + 1])
    files = []
    for a in args:
        p = Path(a)
        files += sorted(q for q in p.rglob("*") if q.suffix.lower() in (".mid", ".midi")) if p.is_dir() else [p]
    if not files:
        sys.exit("no MIDI files")
    ensemble = silent = over = 0
    for f in files:
        try:
            r = analyse(f, release)
        except Exception as e:      # a broken file is reported, the rest still counted
            print(f"{f.name}: cannot read ({e})")
            continue
        progs = {p for (_, p) in r["used"]}
        outside = sorted(p for p in progs if p not in QUARTET)
        if progs & {48, 49, 50, 51}:
            ensemble += 1
        if r["peak"] > 40:
            over += 1
        print(f"{f.name}: {r['seconds']:.0f} s, {r['notes']} notes, peak {r['peak']} voices" + (" - OVER 40" if r["peak"] > 40 else ""))
        for (ch, p), n in sorted(r["used"].items()):
            flag = "" if p in QUARTET else "   <- not in the quartet bank: silent unless remapped"
            print(f"    channel {ch + 1:2d}  program {p + 1:3d} {GM.get(p, ''):18s} {n:5d} notes  {name(r['low'][(ch, p)])}-{name(r['high'][(ch, p)])}{flag}")
        if outside:
            silent += 1
    print(f"\n{len(files)} files: {ensemble} use a string ensemble program (GM 49-52), {silent} use at least one program the quartet bank"
          f" does not have, {over} go over 40 voices (release {release} s)")


if __name__ == "__main__":
    main()
