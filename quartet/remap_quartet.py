#!/usr/bin/env python3
"""Rewrites a quartet MIDI file for the quartet bank, on the computer: every melodic channel gets Violin (GM 41), Viola (42) or
Cello (43), chosen by the notes the channel really plays, whatever program the file asked for (String Ensemble on every track,
piano, nothing at all). The notes are not touched.

    python remap_quartet.py in.mid out.mid [--map 1=violin,2=violin,3=viola,4=cello] [--keep-pizzicato]

Without --map the channels are ordered by their median pitch: the lowest is the cello, the next the viola, the others violins
(one channel: violin if its lowest note is G3 or above, else viola from C3, else cello). --map names channels (1-based) by hand.
Existing program changes and bank selects (CC 0, CC 32) on melodic channels are removed and one program change is written at the
start of each channel. With --keep-pizzicato a change to Pizzicato Strings (GM 46) and the change back are kept."""
import statistics
import sys
import mido

PROG = {"violin": 40, "viola": 41, "cello": 42}


def main():
    pos = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(pos) != 2:
        sys.exit(__doc__)
    keep_pizz = "--keep-pizzicato" in sys.argv
    forced = {}
    for i, a in enumerate(sys.argv):
        if a == "--map" or a.startswith("--map="):
            spec = a.split("=", 1)[1] if "=" in a and a != "--map" else sys.argv[i + 1]
            for item in spec.split(","):
                c, inst = item.split("=")
                forced[int(c) - 1] = inst.strip().lower()
    mid = mido.MidiFile(pos[0])
    notes = {}
    for track in mid.tracks:
        for msg in track:
            if msg.type == "note_on" and msg.velocity > 0 and msg.channel != 9:
                notes.setdefault(msg.channel, []).append(msg.note)
    if not notes:
        sys.exit("no notes on a melodic channel")
    order = sorted(notes, key=lambda c: statistics.median(notes[c]))
    role = {}
    if len(order) == 1:
        low = min(notes[order[0]])
        role[order[0]] = "violin" if low >= 55 else "viola" if low >= 48 else "cello"
    elif len(order) == 2:
        role[order[0]], role[order[1]] = "cello", "violin"
    else:
        role[order[0]], role[order[1]] = "cello", "viola"
        for c in order[2:]:
            role[c] = "violin"
    role.update({c: r for c, r in forced.items() if c in notes})
    for r in role.values():
        if r not in PROG:
            sys.exit(f"unknown instrument {r}")
    limits = {"violin": 55, "viola": 48, "cello": 36}
    for c in order:
        below = sum(1 for n in notes[c] if n < limits[role[c]])
        print(f"channel {c + 1}: {role[c]} (GM {PROG[role[c]] + 1}), {len(notes[c])} notes, {min(notes[c])}-{max(notes[c])}"
              + (f", {below} below the instrument's lowest string" if below else ""))
    done = set()
    for track in mid.tracks:
        out = []
        carry = 0
        for msg in track:
            drop = False
            if not msg.is_meta and hasattr(msg, "channel") and msg.channel in role:
                if msg.type == "program_change":
                    if keep_pizz and msg.program == 45:
                        pass
                    elif keep_pizz and msg.program != 45:
                        msg = msg.copy(program=PROG[role[msg.channel]])
                    else:
                        drop = True
                elif msg.type == "control_change" and msg.control in (0, 32):
                    drop = True
            if drop:
                carry += msg.time
                continue
            if not msg.is_meta and hasattr(msg, "channel") and msg.channel in role and msg.channel not in done:
                done.add(msg.channel)
                out.append(mido.Message("program_change", channel=msg.channel, program=PROG[role[msg.channel]], time=msg.time + carry))
                out.append(msg.copy(time=0))
            else:
                out.append(msg.copy(time=msg.time + carry))
            carry = 0
        track[:] = out
    mid.save(pos[1])
    print(f"wrote {pos[1]}")


if __name__ == "__main__":
    main()
