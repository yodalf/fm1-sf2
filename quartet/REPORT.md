# A string-quartet bank for fm1-sf2

State: 2026-12-17. Firmware fm1-sf2 v1.2.0 (commit `3bf0074`), unmodified. Nothing here was run on an FM-1: the firmware was compared
in an emulator and the banks were rendered through the firmware's engine on a computer.

## 1. Firmware

Built from commit `3bf0074fd03bd8f889e54609657a70af3f0c3a15` with the JieLi Linux toolchain (`linux-build/`, which runs upstream's own
`build_fw.ps1` and `Build.ps1` under PowerShell on Linux; no file of the tree is changed).

| | upstream release v1.2.0 | this build |
| --- | ---: | ---: |
| package `sf2player.fwsc` | 492,084 B | 492,084 B |
| app image (limit 453,921) | 452,860 B | 452,892 B |
| `.ram0_data` / `.ram0_bss` | 101,692 / 309,484 | 101,692 / 309,484 |
| heap | 112,364 | 112,364 |
| voices | 40 | 40 |

The app image is 32 bytes larger, all in `.text`. The cause is not proven (a rebuild at another path length gave the same size; the
likely reason is the Linux build of the compiler). A second build gave the same sizes.

Behaviour: both packages were run in the fm1-emu emulator with the default bank on two MIDI files (the test file of section 5 and
Eine kleine Nachtmusik, which reaches 40 voices). The audio is bit-identical, and so are the LCD screens. Only the info page differs
(build date, CRC32, size). This is an emulator result, not a hardware one.

## 2. What the engine allows

Read in `fm1_open/app/fm1b.c`:

- **One dynamic layer only.** Every zone on a key sounds, whatever the velocity; velocity only scales the gain. A second, velocity-switched
  layer needs an engine change, which this task rules out. All candidates have one layer.
- **One sample rate per bank, but a zone can be stored lower.** A zone resampled to `bank rate × 2^(−k/12)` and declared with a root key
  `k` semitones higher plays at the right pitch. The banks use this: bank rate 32,000 Hz, violin stored at 30,204 Hz (k=1), viola at
  22,627 Hz (k=6), cello at 19,027 Hz (k=9). The rates follow the measured bandwidth of the recordings (99.99 % of the energy below
  about 15 kHz for violin, 10.6 kHz for viola, 9.6 kHz for cello).
- **A program without a bank entry keeps the channel on program 1's preset.** The banks therefore put a combined preset "Solo Strings"
  on program 1 (cello up to E3, viola F3 to F#4, violin from G4). It costs no samples, makes the FM-1 sound at power-on, and gives files
  with other programs (49 String Ensemble, for example) a usable sound.

## 3. Budget

Flash for the bank: 536,576 bytes. BFP8 stores 32 samples in 33 bytes.

| | bytes |
| --- | ---: |
| tables (header, maps, presets, zones, envelopes, modulation) | 3,824 (42 sounds) to 6,864 (66 sounds) |
| left for samples | about 530,000 |
| in samples (× 32/33) | about 514,000 |

At the stored rates this is about 7 s for each instrument (see the table). Per zone that is 0.5 s with 14 zones an instrument
(an attack of about 0.12 s and a loop of two vibrato cycles, 0.36 s) or 0.3 s with 20 to 23 zones (the same attack, a 0.16 s loop).

**Pizzicato (program 46) is not in the banks.** A plucked note cannot be looped; at about 0.5 s a zone and one zone every four
semitones across three instruments it needs about 110 KB, a fifth of the bowed sounds. The 7 to 20 KB left over are not enough for it.

## 4. Sources

| source | licence | used |
| --- | --- | --- |
| TinySOL 6.0 (Ircam, Zenodo 10.5281/zenodo.3685367) | CC BY 4.0 | yes: recorded vibrato, all three instruments |
| University of Iowa MIS | "any projects, without restrictions" (their page; no formal licence text) | yes: non-vibrato, anechoic, all three |
| Karoryfer x bigcat cello | CC0 | no: cello only; kept as a fallback for the cello |
| VSCO 2 CE | CC0 | no: solo violin only, no solo viola or cello |
| Sonatina Symphonic Orchestra | CC Sampling Plus 1.0 | no: redistribution of a derived bank is unclear; hall reverb in the violin and cello |
| Arianna's Violin | no licence text in the file | no: violin only, licence not verifiable |
| Florestan String Quartet, Cadenza Strings | "Public Domain" / "CC BY 3.0" by the compilers | **rejected**: contain samples named after Kurzweil and Roland instruments |
| Virtual Playing Orchestra, No Budget Orchestra | mixed, contradictory | **rejected**: provenance of the solo strings cannot be checked |
| Philharmonia Orchestra samples | their own terms | **rejected**: may not be redistributed as a sampler instrument |

No source gave everything for one instrument: TinySOL has vibrato of uneven depth from note to note and slow attacks below ff;
Iowa has short cello and viola notes (1.5 to 2.5 s) and tuning as played (up to 19 cents off, corrected here).

## 5. Candidates

All three: 536,576 limit kept, `test_sim.js` ALL OK, BFP8 only, bank rate 32 kHz, one dynamic layer, programs 41 Violin, 42 Viola,
43 Cello and 1 Solo Strings.

| | A `quartet_tinysol_vibrato_ff` | B `quartet_tinysol_vibrato_mf` | C `quartet_iowa_straight_lfo` |
| --- | --- | --- | --- |
| source, licence | TinySOL ff, CC BY 4.0 | TinySOL mf, CC BY 4.0 | Iowa MIS ff, unrestricted |
| vibrato | recorded | recorded | none recorded; LFO in the bank, 5.6 to 6.2 Hz, about ±10 cents, after 0.22 s |
| zones (violin / viola / cello) | 14 / 14 / 14, every 3 semitones | 14 / 14 / 14 | 23 / 20 / 23, every 2 semitones |
| seconds of audio (violin / viola / cello) | 6.92 / 7.13 / 7.29 | 6.98 / 6.81 / 7.20 | 7.03 / 6.29 / 7.29 |
| loop length (median) | 0.36 s, two vibrato cycles | 0.37 s | 0.16 s |
| total bytes (spare) | 529,480 (7,096) | 522,232 (14,344) | 516,260 (20,316) |
| worst tuning error | 1.4 cents | 2.4 cents | 5.0 cents |
| level spread between zones (A-weighted) | 0.5 dB | 0.5 dB | 0.6 dB |
| level swing in the sustain, worst zone | 4.4 dB | 6.2 dB | 3.5 dB |
| loop match, worst zone (correlation of the two ends) | 0.96 | 0.95 | 0.94 |

Measured by playing each zone's root at velocity 100 through the firmware's engine (`measure_bank.py`); the full tables for every
zone, with the step at each loop seam, are written beside each bank. The tuning of C includes its LFO vibrato, which makes the
measurement less exact. In A and B a recorded vibrato that swings the level by more than 4 dB is pressed down to 4 dB.

What was investigated:

- **Recorded vibrato against straight tone with LFO:** A and B against C. Recorded vibrato needs a loop of whole vibrato cycles
  (0.36 s for two), which leaves room for 14 zones an instrument; a straight tone loops in 0.16 s and leaves room for 20 to 23.
- **Zone spacing against sample length:** 3 semitones with long loops (A, B) against 2 semitones with short loops (C).
- **Dynamic layers:** not possible in this engine (section 2). A (ff) and B (mf) are the two single layers to choose from: ff has
  the fast bow attack (0.03 to 0.08 s), mf is softer in tone and starts slower.
- **Sample rate per instrument:** section 2.
- **Attack, tuning, loudness, loops:** the recorded attack is kept (about 0.12 s) and joined to the loop with one phase-matched
  crossfade; each sample is resampled so that it is in tune; zones are matched in A-weighted level; loops are crossfaded.

The test file (`make_test_midi.py`, 213 s): sustained notes across each range at two velocities, a legato phrase and repeated short
notes for each instrument, pitch wheel, and a four-part chorale. Peak polyphony 8 voices of 40.

## 6. String Ensemble (program 49) and other programs

No folder of quartet MIDI files was given. In the 19 MIDI files of the fm1-sf2 repository, 10 use a string ensemble program
(GM 49 to 52), all 19 use at least one program the quartet bank does not have, and 9 go over 40 voices.

With these banks such a channel plays Solo Strings. The fix belongs on the computer: `remap_quartet.py` rewrites a copy of the file
with programs 41, 42, 43 (by the pitch range of each channel, or by `--map`), and `midi_report.py` lists programs and peak voices.

## 7. Install (not executed)

This replaces the firmware now on the FM-1 and erases its sample flash. See the repository's README, section 5.

1. Pack: `node make_install.js <bank.fm1b> --fwsc=<sf2player.fwsc> --identity=<build-identity.json> --name=sf2player.fwsc`
2. Serve the repository folder: `python3 -m http.server 8790 --bind 127.0.0.1`
3. Open `http://localhost:8790/install.html` in Chrome or Edge, tick what to install, click Install.

On an FM-1 that already runs this firmware, only the bank is sent (tick **Send the sound bank** alone, or pick the file under
*Choose another bank*).
