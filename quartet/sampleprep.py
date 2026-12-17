"""Sample preparation for the quartet bank: reading, onset, pitch and vibrato measurement, resampling with the tuning
correction, loop search with crossfade, loudness, and the BFP8 encoder. Used by build_bank.py and measure_bank.py.
Needs numpy, soundfile and soxr."""
import math
import numpy as np
import soundfile as sf
import soxr

A4 = 440.0


def midi_hz(n):
    return A4 * 2.0 ** ((n - 69) / 12.0)


def note_name(n):
    return "C C# D D# E F F# G G# A A# B".split()[n % 12] + str(n // 12 - 1)


def load_mono(path, start=None, stop=None):
    """the file as float64 mono and its rate. A stereo file is the mean of its channels, or the left one if they cancel."""
    x, sr = sf.read(str(path), dtype="float64", always_2d=True, start=start or 0, stop=stop)
    if x.shape[1] == 1:
        return x[:, 0], sr
    m = x.mean(axis=1)
    if rms(m) < 0.5 * max(rms(x[:, 0]), 1e-12):
        return x[:, 0], sr
    return m, sr


def rms(x):
    return float(np.sqrt(np.mean(np.square(x)))) if len(x) else 0.0


def db(v):
    return 20.0 * math.log10(max(v, 1e-12))


def envelope(x, sr, ms=10.0):
    """RMS envelope, one value a sample, over a window of ms"""
    n = max(1, int(sr * ms / 1000))
    c = np.cumsum(np.concatenate(([0.0], x * x)))
    e = np.sqrt(np.maximum(0.0, (c[n:] - c[:-n]) / n))
    return np.concatenate((np.full(n // 2, e[0]), e, np.full(len(x) - len(e) - n // 2, e[-1])))[:len(x)]


def find_onset(x, sr, threshold_db=-30.0):
    """(onset, attack_end, sustain_level): the first sample within threshold_db of the sustain level (looking back to the
    start of the rise), where the envelope first reaches 90 % of it, and that level (the median of the loudest stretch)."""
    e = envelope(x, sr, 10.0)
    top = np.percentile(e, 95)
    body = e[e > top * 0.5]
    sustain = float(np.median(body)) if len(body) else float(top)
    above = np.nonzero(e > sustain * 10 ** (threshold_db / 20))[0]
    if not len(above):
        return 0, 0, sustain
    onset = int(above[0])
    reach = np.nonzero(e[onset:] >= 0.9 * sustain)[0]
    attack_end = onset + (int(reach[0]) if len(reach) else 0)
    return onset, attack_end, sustain


def f0_track(x, sr, expected_hz, hop_s=0.01, span_semitones=2.5):
    """pitch by normalised autocorrelation in frames, searched within span_semitones of expected_hz. Returns (times, hz, clarity)."""
    lag_lo = int(sr / (expected_hz * 2 ** (span_semitones / 12)))
    lag_hi = int(math.ceil(sr / (expected_hz * 2 ** (-span_semitones / 12)))) + 1
    win = max(int(sr * 0.03), lag_hi * 4)
    hop = max(1, int(sr * hop_s))
    times, hz, clarity = [], [], []
    n = 1 << int(math.ceil(math.log2(win + lag_hi + 1)))
    for start in range(0, len(x) - win - lag_hi, hop):
        a = x[start:start + win]
        b = x[start:start + win + lag_hi]
        fa = np.fft.rfft(a, n)
        fb = np.fft.rfft(b, n)
        corr = np.fft.irfft(np.conj(fa) * fb, n)[:lag_hi + 1]
        cb = np.cumsum(np.concatenate(([0.0], b * b)))
        energy = np.sqrt(np.maximum(1e-20, (cb[win:win + lag_hi + 1] - cb[:lag_hi + 1]) * float(np.dot(a, a))))
        nc = corr / energy
        k = lag_lo + int(np.argmax(nc[lag_lo:lag_hi]))
        if 0 < k < lag_hi:
            y0, y1, y2 = nc[k - 1], nc[k], nc[k + 1]
            d = y0 - 2 * y1 + y2
            frac = 0.5 * (y0 - y2) / d if abs(d) > 1e-12 else 0.0
        else:
            frac = 0.0
        times.append((start + win / 2) / sr)
        hz.append(sr / (k + frac))
        clarity.append(float(nc[k]))
    return np.array(times), np.array(hz), np.array(clarity)


def vibrato(times, hz):
    """(rate_hz, depth_cents): the strongest pitch modulation between 3.5 and 8.5 Hz, as half the peak-to-peak excursion"""
    if len(hz) < 32:
        return 0.0, 0.0
    cents = 1200 * np.log2(hz / np.median(hz))
    cents = cents - np.polyval(np.polyfit(times, cents, 1), times)
    dt = float(np.median(np.diff(times)))
    n = 1 << int(math.ceil(math.log2(len(cents) * 8)))
    spec = np.abs(np.fft.rfft(cents * np.hanning(len(cents)), n)) / (np.hanning(len(cents)).sum() / 2)
    f = np.fft.rfftfreq(n, dt)
    band = (f >= 3.5) & (f <= 8.5)
    k = int(np.argmax(spec[band]))
    return float(f[band][k]), float(spec[band][k])


def a_weight(f):
    f2 = np.square(np.maximum(f, 1e-3))
    ra = (12194.0 ** 2 * f2 * f2) / ((f2 + 20.6 ** 2) * np.sqrt((f2 + 107.7 ** 2) * (f2 + 737.9 ** 2)) * (f2 + 12194.0 ** 2))
    return ra * 10 ** (2.0 / 20)


def a_level(x, sr):
    """A-weighted RMS level of x (linear), by weighting its spectrum"""
    if len(x) < 16:
        return 0.0
    spec = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1.0 / sr)
    p = np.square(np.abs(spec)) * np.square(a_weight(f))
    p[1:-1] *= 2
    return float(np.sqrt(p.sum()) / len(x))


def bandwidth(x, sr, fraction=0.999):
    """the frequency below which `fraction` of the energy lies"""
    p = np.square(np.abs(np.fft.rfft(x * np.hanning(len(x)))))
    c = np.cumsum(p)
    k = int(np.searchsorted(c, fraction * c[-1]))
    return float(np.fft.rfftfreq(len(x), 1.0 / sr)[min(k, len(p) - 1)])


def resample(x, sr_in, sr_out):
    if abs(sr_in - sr_out) < 1e-9:
        return x.copy()
    return soxr.resample(x, float(sr_in), float(sr_out), quality="VHQ")


def find_loop(x, sr, period, start_min, length_targets, xfade, search_s=0.25, strict_periods=True, step_periods=0.5):
    """the best loop in x: (start, end, score, info). The loop starts at or after start_min; its length is near one of
    length_targets (samples), a whole number of periods when strict_periods. The score is the normalised correlation of the
    xfade samples before the start with the xfade samples before the end (what the crossfade blends), less a penalty for a
    level difference between them. search_s: how far after start_min a start may lie."""
    best = None
    s_hi = min(len(x) - int(max(length_targets)) - 2, start_min + int(search_s * sr))
    s_step = max(1, int(period * step_periods))
    match = int(min(xfade, max(12 * period, 0.012 * sr)))     # what is compared: the end of the fade, where the two must agree
    for s in range(max(start_min, xfade + 1), max(start_min, xfade + 1, s_hi) + 1, s_step):
        ref = x[s - match:s]
        er = float(np.dot(ref, ref))
        if er <= 0:
            continue
        for target in length_targets:
            if strict_periods:
                n0 = max(1, round(target / period))
                cands = sorted({int(round(n * period)) for n in range(max(1, n0 - 2), n0 + 3)})
            else:
                half = int(period * 1.5)
                cands = range(int(target) - half, int(target) + half + 1)
            for L in cands:
                e = s + L
                if e > len(x) or L < 8:
                    continue
                seg = x[e - match:e]
                es = float(np.dot(seg, seg))
                if es <= 0:
                    continue
                corr = float(np.dot(ref, seg)) / math.sqrt(er * es)
                level = abs(db(math.sqrt(es / er)))
                # the two halves of the loop should be as loud as each other, or the loop pulses
                h = L // 2
                wob = abs(db(rms(x[s:s + h]) / max(rms(x[s + h:e]), 1e-12)))
                score = corr - 0.02 * level - 0.02 * wob
                if best is None or score > best[2]:
                    best = (s, e, score, {"corr": corr, "level_db": level, "halves_db": wob, "periods": L / period})
    return best


def crossfade_loop(x, start, end, xfade):
    """a copy of x[:end] whose last xfade samples fade into the xfade samples before the loop start, so that the sample
    after end - 1 is, seamlessly, the one at start. Equal-gain fade (the two ends are correlated: the search made them so)."""
    y = x[:end].copy()
    xfade = min(xfade, start, end - start)
    if xfade > 0:
        w = (np.arange(xfade) + 1.0) / (xfade + 1.0)
        y[end - xfade:end] = x[end - xfade:end] * (1.0 - w) + x[start - xfade:start] * w
    return y


def seam_level(y, start, end, period):
    """How audible the loop seam is, in dB below the loop's own level: the jump from the last sample to the loop start compared
    with the typical step between neighbouring samples there (0 dB above it: no worse than the waveform itself), and the RMS
    of the difference between one period after the seam (played looped) and one period before it."""
    n = max(8, int(round(period)))
    loop = y[start:end]
    if len(loop) < 2 * n + 2:
        n = max(2, len(loop) // 2 - 1)
    step = np.abs(np.diff(loop))
    typical = float(np.sqrt(np.mean(step ** 2))) + 1e-12
    jump = abs(float(loop[0] - loop[-1]))
    # predicted next sample from the slope at the end against the real loop start
    pred = loop[-1] + (loop[-1] - loop[-2])
    slope_err = abs(float(loop[0] - pred))
    return {"jump_db": db(jump / typical), "kink_db": db(slope_err / typical), "level": rms(loop)}


def encode_bfp8(pcm16, shape=0.0):
    """BFP8 as the firmware reads it: groups of 32 samples, a shift byte (0..8) and 32 signed 8-bit mantissas. With shape > 0
    the rounding error of each sample is fed back to the next (first-order noise shaping: the noise moves up in frequency,
    where it is heard less). Returns (bytes, decoded int16 array)."""
    n = len(pcm16)
    groups = (n + 31) // 32
    out = np.zeros(groups * 33, dtype=np.uint8)
    dec = np.zeros(groups * 32, dtype=np.int32)
    x = np.zeros(groups * 32, dtype=np.float64)
    x[:n] = pcm16
    err = 0.0
    for g in range(groups):
        seg = x[g * 32:g * 32 + 32]
        shift = 0
        while True:
            q = float(1 << shift)
            e = err
            m = np.zeros(32, dtype=np.int32)
            ok = True
            for i in range(32):
                v = seg[i] - shape * e
                mi = int(math.floor(v / q + 0.5))
                if mi > 127 or mi < -128:
                    if shift < 8:
                        ok = False
                        break
                    mi = max(-128, min(127, mi))
                m[i] = mi
                e = mi * q - v
            if ok:
                break
            shift += 1
        err = e
        out[g * 33] = shift
        out[g * 33 + 1:g * 33 + 33] = (m & 255).astype(np.uint8)
        dec[g * 32:g * 32 + 32] = m * (1 << shift)
    return out.tobytes(), dec[:n].astype(np.int16)


def decode_bfp8(data, n):
    b = np.frombuffer(data, dtype=np.uint8).reshape(-1, 33)
    m = b[:, 1:].astype(np.int8).astype(np.int32) << b[:, :1].astype(np.int32)
    return m.reshape(-1)[:n]
