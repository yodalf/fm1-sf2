#!/usr/bin/env python3
"""Writes the quartet audition MIDI file and a JSON list of its sections (start and end in seconds), so that every candidate
bank is heard on exactly the same notes.

    python make_test_midi.py out.mid [sections.json]

Channels 1 to 4: violin 1, violin 2, viola, cello on GM programs 41, 41, 42, 43 (1-based). Sections:
  sustain_<instrument>   notes every major third across the sounding range, at velocity 110 then 60
  legato_<instrument>    an overlapped phrase
  short_<instrument>     repeated short notes, then a quick scale
  wheel                  one violin and one cello note with the modulation wheel (CC 1) rising: the player's own vibrato
  chorale                a four-part chorale, the last chord with an expression (CC 11) swell
"""
import json
import sys
import mido

TPB = 480
RANGES = {"violin": (55, 100), "viola": (48, 88), "cello": (36, 81)}     # G3-E7, C3-E6, C2-A5
CH = {"violin": 0, "violin2": 1, "viola": 2, "cello": 3}
PROGRAM = {0: 40, 1: 40, 2: 41, 3: 42}                                    # 0-based: GM 41, 41, 42, 43

events = []          # (seconds, order, message)
sections = []
now = 0.0


def add(t, msg, order=1):
    events.append((t, order, msg))


def note(ch, key, vel, start, dur):
    add(start, mido.Message("note_on", channel=ch, note=key, velocity=vel), 2)
    add(start + dur, mido.Message("note_off", channel=ch, note=key, velocity=0), 0)


def section(name, length):
    global now
    sections.append({"name": name, "start": round(now, 3), "end": round(now + length, 3)})
    start = now
    now += length
    return start


for ch, prog in PROGRAM.items():
    add(0.0, mido.Message("program_change", channel=ch, program=prog), 0)
    add(0.0, mido.Message("control_change", channel=ch, control=7, value=100), 0)
    add(0.0, mido.Message("control_change", channel=ch, control=11, value=127), 0)
    add(0.0, mido.Message("control_change", channel=ch, control=1, value=0), 0)
    add(0.0, mido.Message("control_change", channel=ch, control=10, value=[52, 76, 58, 70][ch]), 0)
now = 0.5

# 1. sustained notes across the range, two velocities
for inst in ("violin", "viola", "cello"):
    lo, hi = RANGES[inst]
    keys = list(range(lo, hi + 1, 4))
    if keys[-1] != hi:
        keys.append(hi)
    t = section(f"sustain_{inst}", len(keys) * 2 * 1.6 + 0.6)
    for vel in (110, 60):
        for k in keys:
            note(CH[inst], k, vel, t, 1.3)
            t += 1.6

# 2. legato phrases (notes overlap by 40 ms), in each instrument's middle register
PHRASE = [(0, 1.0), (2, 0.5), (4, 0.5), (5, 1.0), (4, 0.5), (2, 0.5), (0, 0.75), (-1, 0.25), (0, 1.0), (7, 1.0), (5, 0.5), (4, 0.5),
          (2, 1.0), (0, 2.0)]
for inst, base in (("violin", 74), ("viola", 62), ("cello", 50)):
    total = sum(d for _, d in PHRASE) * 0.6
    t = section(f"legato_{inst}", total + 1.4)
    for step, beats in PHRASE:
        d = beats * 0.6
        note(CH[inst], base + step, 92, t, d + 0.04)
        t += d

# 3. repeated short notes, then a quick two-octave scale
SCALE = [0, 2, 4, 5, 7, 9, 11, 12, 14, 16, 17, 19, 21, 23, 24]
for inst, base in (("violin", 67), ("viola", 55), ("cello", 43)):
    t = section(f"short_{inst}", 16 * 0.2 + len(SCALE) * 2 * 0.14 + 1.6)
    for i in range(16):
        note(CH[inst], base + (7 if i >= 8 else 0), 104 if i % 4 == 0 else 84, t, 0.11)
        t += 0.2
    t += 0.3
    for s in SCALE + SCALE[-2::-1]:
        note(CH[inst], base + s, 96, t, 0.13)
        t += 0.14

# 4. the player's own vibrato: CC 1 rises from 0 to 90 during a long note
t = section("wheel", 2 * 4.6 + 0.6)
for inst, key in (("violin", 76), ("cello", 52)):
    note(CH[inst], key, 96, t, 4.0)
    for i in range(31):
        add(t + 1.0 + i * 0.08, mido.Message("control_change", channel=CH[inst], control=1, value=i * 3))
    add(t + 4.2, mido.Message("control_change", channel=CH[inst], control=1, value=0))
    t += 4.6

# 5. a four-part chorale in G major (written for this test), one chord a beat at 60 beats a minute; None holds the note before
S = [71, 71, 72, 74, 74, 72, 71, 69, 67, 67, 69, 71, 71, None, 69, None,
     71, 71, 72, 74, 74, 72, 71, 69, 67, 67, 69, 71, 69, None, 67, None]
A = [62, 62, 64, 62, 62, 64, 62, 62, 62, 60, 62, 62, 62, None, 62, None,
     62, 62, 64, 66, 67, 64, 62, 62, 59, 60, 64, 62, 62, None, 59, None]
T = [55, 55, 55, 57, 59, 57, 55, 54, 55, 52, 54, 55, 55, None, 54, None,
     55, 55, 55, 57, 59, 57, 55, 54, 52, 52, 57, 55, 54, None, 50, None]
B = [43, 47, 48, 54, 55, 45, 47, 50, 47, 48, 50, 43, 50, None, 38, None,
     43, 47, 48, 50, 43, 45, 47, 50, 52, 48, 45, 50, 38, None, 43, None]
BEAT = 0.9
t0 = section("chorale", len(S) * BEAT + 3.5)
for line, ch in ((S, 0), (A, 1), (T, 2), (B, 3)):
    i = 0
    while i < len(line):
        n = 1
        while i + n < len(line) and line[i + n] is None:
            n += 1
        last = i + n == len(line)
        note(ch, line[i], 88, t0 + i * BEAT, n * BEAT * (1.0 if not last else 1.0) + (1.6 if last else 0.03))
        i += n
# the last chord swells and fades with CC 11
end = t0 + (len(S) - 2) * BEAT
for ch in range(4):
    for i in range(21):
        v = int(70 + 57 * (i / 10 if i <= 10 else (20 - i) / 10))
        add(end + i * 0.16, mido.Message("control_change", channel=ch, control=11, value=v))
    add(end + 3.6, mido.Message("control_change", channel=ch, control=11, value=127))

events.sort(key=lambda e: (e[0], e[1]))
mid = mido.MidiFile(type=0, ticks_per_beat=TPB)
track = mido.MidiTrack()
mid.tracks.append(track)
track.append(mido.MetaMessage("set_tempo", tempo=500000, time=0))        # 120 beats a minute: one tick is 1/960 s
track.append(mido.MetaMessage("track_name", name="quartet audition", time=0))
last = 0
for t, _, msg in events:
    tick = round(t * 960)
    track.append(msg.copy(time=tick - last))
    last = tick
track.append(mido.MetaMessage("end_of_track", time=960))
mid.save(sys.argv[1])
total = round(now + 1.0, 3)
if len(sys.argv) > 2:
    json.dump({"seconds": total, "sections": sections}, open(sys.argv[2], "w"), indent=1)
print(f"{sys.argv[1]}: {total:.1f} s, {len(sections)} sections")
for s in sections:
    print(f"  {s['start']:7.1f} - {s['end']:7.1f}  {s['name']}")
