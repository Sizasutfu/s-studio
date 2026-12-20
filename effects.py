"""Audio effects for S-Studio. Pure DSP, no GUI imports.

Add new effects by subclassing Effect and registering them in the UI's
EFFECT_FACTORY dict.

Real-time rules these effects follow (they run inside the audio callback):
  * no per-sample Python loops: work is done in numpy chunks that are never
    longer than the delay line they feed back through, so the result is identical
    for any callback block size and the cost is small and predictable
  * gain changes (wet/dry sliders) are ramped across the block, no zipper clicks
  * silence in -> silence out: once a tail has decayed the buffers are zeroed,
    so there is no idle CPU use and no denormal slowdowns
"""
import numpy as np

try:
    from scipy.signal import lfilter as _lfilter
    _HAS_SCIPY = True
except ImportError:
    _lfilter = None
    _HAS_SCIPY = False

try:
    from scipy.signal import sosfilt as _sosfilt
except ImportError:
    _sosfilt = None


class Effect:
    """Base class. `process` takes mono float32 and returns mono float32 of
    the same length (may be the same array). Keeps internal state so calling
    it repeatedly on consecutive blocks behaves like a continuous stream."""

    kind = "effect"
    name = "Effect"

    def __init__(self):
        self.enabled = True

    def process(self, x):
        return x

    def reset(self):
        pass

    def to_dict(self):
        return {"kind": self.kind, "enabled": self.enabled}

    @classmethod
    def from_dict(cls, data):
        e = cls()
        e.enabled = bool(data.get("enabled", True))
        return e


class Reverb(Effect):
    """Freeverb-style mono reverb: 8 damped combs + 4 series allpasses."""

    kind = "reverb"
    name = "Reverb"

    _COMB_TUNINGS = [1116, 1188, 1277, 1356, 1422, 1491, 1557, 1617]
    _ALLPASS_TUNINGS = [556, 441, 341, 225]
    _MAX_PRE_MS = 100.0
    _SILENT_IN = 1e-8        # input below this counts as silence
    _SILENT_TAIL = 1e-7      # stored energy below this = tail finished (about -110 dB)
    _LP_TAPS = 24            # damping filter without scipy: d1**24 is below 1e-9, so the cut-off is inaudible

    def __init__(self, room_size=0.7, damping=0.3, wet=0.35, dry=1.0,
                 pre_delay_ms=15.0, enabled=True, sr=44100):
        super().__init__()
        self.room_size = float(room_size)     # 0..1 -> feedback 0.70..0.98
        self.damping = float(damping)         # 0..1
        self.wet = float(wet)                 # 0..1 (x3 internal scaling)
        self.dry = float(dry)                 # 0..1
        self.pre_delay_ms = float(pre_delay_ms)
        self.enabled = bool(enabled)
        self._sr = sr
        self._gains = {}                      # last wet/dry gain, for ramping
        self._idle = False
        self._init_buffers()

    def _init_buffers(self):
        scale = self._sr / 44100.0
        sizes = [max(1, int(round(d * scale))) for d in self._COMB_TUNINGS]
        self._csz = np.array(sizes, dtype=np.int64)
        self._cb = np.zeros((len(sizes), max(sizes)), dtype=np.float32)   # comb ring buffers
        self._ci = np.zeros(len(sizes), dtype=np.int64)                   # write positions
        self._cfs = np.zeros(len(sizes), dtype=np.float64)                # damping filter state
        self._allpasses = [
            {"buf": np.zeros(max(1, int(round(d * scale))), dtype=np.float32), "idx": 0}
            for d in self._ALLPASS_TUNINGS
        ]
        self._hist = np.zeros(int(self._sr * self._MAX_PRE_MS / 1000.0), dtype=np.float32)
        # the combs are limited to their shortest delay line (the allpasses are chunked on
        # their own, see _allpass)
        self._chunk = int(min(sizes))
        self._ar = np.arange(self._chunk)
        self._yh = np.zeros((len(sizes), self._LP_TAPS - 1), dtype=np.float64)   # no-scipy damping

    @property
    def feedback(self):
        return 0.7 + 0.28 * self.room_size

    @property
    def damp1(self):
        return 0.4 * self.damping

    @property
    def damp2(self):
        return 1.0 - self.damp1

    def reset(self):
        self._cb.fill(0)
        self._ci[:] = 0
        self._cfs[:] = 0.0
        self._yh[:] = 0.0
        for a in self._allpasses:
            a["buf"].fill(0)
            a["idx"] = 0
        self._hist.fill(0)

    # ---------- stages ----------
    def _combs_block(self, x):
        """All 8 combs at once. x has n <= chunk samples. Returns their summed output."""
        n = x.size
        pos = (self._ci[:, None] + self._ar[None, :n]) % self._csz[:, None]
        y = np.take_along_axis(self._cb, pos, axis=1)                    # (8, n) delayed output
        d1, d2 = self.damp1, self.damp2
        if _HAS_SCIPY:
            fs, _ = _lfilter([d2], [1.0, -d1], y, axis=1,
                             zi=(d1 * self._cfs)[:, None])
        else:
            # one-pole damping as a short FIR (no scipy): no matrices to rebuild when Damp moves
            K = self._LP_TAPS
            coef = d2 * d1 ** np.arange(K)
            yy = np.concatenate((self._yh, y.astype(np.float64)), axis=1)
            fs = coef[0] * yy[:, K - 1: K - 1 + n]
            for j in range(1, K):
                fs += coef[j] * yy[:, K - 1 - j: K - 1 - j + n]
            self._yh = yy[:, -(K - 1):].copy()
        new = x[None, :] + self.feedback * fs
        np.put_along_axis(self._cb, pos, new.astype(np.float32), axis=1)
        self._cfs = fs[:, -1].copy()
        self._ci = (self._ci + n) % self._csz
        return y.sum(axis=0)

    def _allpass(self, a, x):
        """One Schroeder allpass over the whole block. Works in slices of the ring buffer
        (never longer than the delay itself), so there is no index arithmetic or fancy
        indexing and no dependence on the block size."""
        buf = a["buf"]
        size = buf.size
        out = np.empty_like(x)
        i = a["idx"]
        s = 0
        n_total = x.size
        while s < n_total:
            n = min(n_total - s, size - i)
            seg = x[s: s + n]
            bo = buf[i: i + n].copy()
            out[s: s + n] = bo - seg
            buf[i: i + n] = seg + bo * 0.5
            i += n
            s += n
            if i >= size:
                i = 0
        a["idx"] = i
        return out

    def _predelay(self, x):
        """Delay by pre_delay_ms using a rolling history (works for any block size,
        and the Pre slider takes effect immediately)."""
        H = self._hist.size
        d = int(round(self.pre_delay_ms * self._sr / 1000.0))
        d = max(0, min(d, H))
        cat = np.concatenate((self._hist, x))
        self._hist = cat[-H:]
        return cat[H - d: H - d + x.size]

    def _state_peak(self):
        """Loudest value still stored in any delay line (the tail not yet heard)."""
        peak = max(float(np.abs(self._cb).max()), float(np.abs(self._hist).max()))
        for a in self._allpasses:
            peak = max(peak, float(np.abs(a["buf"]).max()))
        return peak

    def _ramped(self, key, cur, n):
        prev = self._gains.get(key, cur)
        self._gains[key] = cur
        if prev == cur:
            return cur
        return np.linspace(prev, cur, n + 1, dtype=np.float32)[1:]

    # ---------- main ----------
    def process(self, x):
        if not self.enabled:
            return x
        N = len(x)
        if N == 0:
            return x
        x = np.asarray(x, dtype=np.float32)
        dry_g = self._ramped("dry", self.dry, N)
        wet_g = self._ramped("wet", self.wet * 3.0, N)

        silent_in = float(np.max(np.abs(x))) < self._SILENT_IN
        if self._idle and silent_in:
            return (x * dry_g).astype(np.float32, copy=False)     # finished tail: no work

        pre = self._predelay(x * 0.015)                           # freeverb input gain
        wet = np.empty(N, dtype=np.float32)
        for s in range(0, N, self._chunk):
            seg = pre[s: s + self._chunk]
            wet[s: s + seg.size] = self._combs_block(seg)
        for a in self._allpasses:
            wet = self._allpass(a, wet)

        if silent_in and self._state_peak() < self._SILENT_TAIL:
            self.reset()                  # tail is inaudible: zero it (no denormals, no idle CPU)
            self._idle = True
        else:
            self._idle = False

        return (x * dry_g + wet * wet_g).astype(np.float32, copy=False)

    def to_dict(self):
        return {
            "kind": self.kind,
            "enabled": self.enabled,
            "room_size": self.room_size,
            "damping": self.damping,
            "wet": self.wet,
            "dry": self.dry,
            "pre_delay_ms": self.pre_delay_ms,
        }

    @classmethod
    def from_dict(cls, data):
        return cls(
            room_size=float(data.get("room_size", 0.7)),
            damping=float(data.get("damping", 0.3)),
            wet=float(data.get("wet", 0.35)),
            dry=float(data.get("dry", 1.0)),
            pre_delay_ms=float(data.get("pre_delay_ms", 15.0)),
            enabled=bool(data.get("enabled", True)),
        )


class Delay(Effect):
    """Mono feedback delay (echo) with a tone control on the repeats.

    Same real-time rules as Reverb: numpy chunks no longer than the delay time,
    ramped wet/dry gains, and the buffer is zeroed once the echoes have died away.
    Changing the Time slider crossfades between the old and new delay time over
    one block, so dragging it doesn't click.
    """

    kind = "delay"
    name = "Delay"

    _MAX_MS = 1000.0
    _SILENT_IN = 1e-8
    _SILENT_TAIL = 1e-7

    def __init__(self, time_ms=350.0, feedback=0.4, tone=0.3, wet=0.35, dry=1.0,
                 enabled=True, sr=44100):
        super().__init__()
        self.time_ms = float(time_ms)         # 20..1000
        self.feedback = float(feedback)       # 0..0.9 (repeats)
        self.tone = float(tone)               # 0..1: higher = darker repeats
        self.wet = float(wet)                 # 0..1
        self.dry = float(dry)                 # 0..1
        self.enabled = bool(enabled)
        self._sr = sr
        self._size = int(sr * self._MAX_MS / 1000.0) + 8
        self._buf = np.zeros(self._size, dtype=np.float32)
        self._w = 0                           # write position
        self._lp = 0.0                        # tone filter state
        self._cur_d = self._delay_samples()   # delay the last block ended on
        self._gains = {}
        self._lp_cache = {}
        self._idle = False

    def _delay_samples(self):
        d = int(round(self.time_ms * self._sr / 1000.0))
        return max(8, min(d, self._size - 8))

    def reset(self):
        self._buf.fill(0)
        self._w = 0
        self._lp = 0.0

    def _ramped(self, key, cur, n):
        prev = self._gains.get(key, cur)
        self._gains[key] = cur
        if prev == cur:
            return cur
        return np.linspace(prev, cur, n + 1, dtype=np.float32)[1:]

    def _onepole(self, y, a):
        """y_out[k] = (1-a)*y[k] + a*y_out[k-1], state carried between chunks."""
        if a < 1e-4:
            return y
        n = y.size
        if _HAS_SCIPY:
            out, zf = _lfilter([1.0 - a], [1.0, -a], y, zi=[a * self._lp])
            self._lp = float(out[-1])
            return out.astype(np.float32, copy=False)
        key = (n, round(a, 6))
        hit = self._lp_cache.get(key)
        if hit is None:
            if len(self._lp_cache) > 16:
                self._lp_cache.clear()
            k = np.arange(n)
            diff = k[:, None] - k[None, :]
            T = np.where(diff >= 0, (1.0 - a) * a ** np.maximum(diff, 0), 0.0)
            hit = (T, a ** (k + 1.0))
            self._lp_cache[key] = hit
        T, decay = hit
        out = T @ y + self._lp * decay
        self._lp = float(out[-1])
        return out.astype(np.float32, copy=False)

    def process(self, x):
        if not self.enabled:
            return x
        N = len(x)
        if N == 0:
            return x
        x = np.asarray(x, dtype=np.float32)
        dry_g = self._ramped("dry", self.dry, N)
        wet_g = self._ramped("wet", self.wet, N)

        silent_in = float(np.max(np.abs(x))) < self._SILENT_IN
        if self._idle and silent_in:
            return (x * dry_g).astype(np.float32, copy=False)

        d_new = self._delay_samples()
        d_old = self._cur_d
        fb = max(0.0, min(0.95, self.feedback))
        a = 0.85 * max(0.0, min(1.0, self.tone))
        fade = (np.linspace(0.0, 1.0, N + 1, dtype=np.float32)[1:]
                if d_new != d_old else None)
        chunk = max(1, min(d_new, d_old))      # reads must stay behind the writes
        size = self._size
        wet = np.empty(N, dtype=np.float32)
        for s0 in range(0, N, chunk):
            xs = x[s0: s0 + chunk]
            n = xs.size
            ar = np.arange(n)
            y = self._buf[(self._w - d_new + ar) % size]
            if fade is not None:
                y_old = self._buf[(self._w - d_old + ar) % size]
                f = fade[s0: s0 + n]
                y = y_old * (1.0 - f) + y * f
            self._buf[(self._w + ar) % size] = xs + fb * self._onepole(y, a)
            self._w = (self._w + n) % size
            wet[s0: s0 + n] = y
        self._cur_d = d_new

        if silent_in and float(np.abs(self._buf).max()) < self._SILENT_TAIL:
            self.reset()
            self._idle = True
        else:
            self._idle = False

        return (x * dry_g + wet * wet_g).astype(np.float32, copy=False)

    def to_dict(self):
        return {
            "kind": self.kind,
            "enabled": self.enabled,
            "time_ms": self.time_ms,
            "feedback": self.feedback,
            "tone": self.tone,
            "wet": self.wet,
            "dry": self.dry,
        }

    @classmethod
    def from_dict(cls, data):
        return cls(
            time_ms=float(data.get("time_ms", 350.0)),
            feedback=float(data.get("feedback", 0.4)),
            tone=float(data.get("tone", 0.3)),
            wet=float(data.get("wet", 0.35)),
            dry=float(data.get("dry", 1.0)),
            enabled=bool(data.get("enabled", True)),
        )


class Eq(Effect):
    """5-band parametric EQ: low shelf, three peaking bands, high shelf (RBJ biquads).

    Each band is a dict {"type", "freq", "gain", "q", "on"}. Edit the dicts directly
    (the GUI does); the filter is rebuilt on the next block when any value changed.

    With scipy the bands run as a cascade of biquads (sosfilt). Without scipy the
    same curve is applied as a minimum-phase FIR through FFT convolution, so there
    are still no per-sample Python loops. Either way the result is identical for
    any callback block size, and a flat EQ costs nothing.
    """

    kind = "eq"
    name = "EQ"

    MIN_HZ = 20.0
    MAX_HZ = 20000.0
    MAX_DB = 18.0
    MIN_Q = 0.2
    MAX_Q = 10.0
    BAND_NAMES = ["Low", "Lo-Mid", "Mid", "Hi-Mid", "High"]
    _DEFAULTS = [("lowshelf", 100.0, 0.71), ("peak", 400.0, 1.0), ("peak", 1500.0, 1.0),
                 ("peak", 5000.0, 1.0), ("highshelf", 10000.0, 0.71)]
    _SILENT_IN = 1e-8
    _QUIET = 1e-9
    _FIR_LEN = 4096
    _FIR_FFT = 16384

    def __init__(self, bands=None, enabled=True, sr=44100):
        super().__init__()
        self.enabled = bool(enabled)
        self._sr = sr
        self.bands = [{"type": t, "freq": f, "gain": 0.0, "q": q, "on": True}
                      for t, f, q in self._DEFAULTS]
        for dst, src in zip(self.bands, bands or []):
            for k in ("freq", "gain", "q"):
                if k in src:
                    dst[k] = float(src[k])
            dst["on"] = bool(src.get("on", True))
            self._clamp(dst)
        self._sig = None
        self._sos = None
        self._zi = np.zeros((len(self.bands), 2), dtype=np.float64)
        self._act = []
        self._h = None
        self._hf = {}
        self._tail = np.zeros(self._FIR_LEN - 1, dtype=np.float64)

    # ---------- band maths ----------
    def _clamp(self, b):
        b["freq"] = max(self.MIN_HZ, min(self.MAX_HZ, float(b["freq"])))
        b["gain"] = max(-self.MAX_DB, min(self.MAX_DB, float(b["gain"])))
        b["q"] = max(self.MIN_Q, min(self.MAX_Q, float(b["q"])))

    def reset_bands(self):
        for b, (t, f, q) in zip(self.bands, self._DEFAULTS):
            b.update(freq=f, gain=0.0, q=q, on=True)

    def _coeffs(self, b):
        """RBJ cookbook biquad -> (b0, b1, b2, a1, a2), normalised by a0."""
        f = min(max(b["freq"], self.MIN_HZ), self._sr * 0.45)
        A = 10.0 ** (b["gain"] / 40.0)
        w0 = 2.0 * np.pi * f / self._sr
        cw, sw = np.cos(w0), np.sin(w0)
        al = sw / (2.0 * max(b["q"], 1e-3))
        if b["type"] == "peak":
            b0, b1, b2 = 1 + al * A, -2 * cw, 1 - al * A
            a0, a1, a2 = 1 + al / A, -2 * cw, 1 - al / A
        else:
            sq = 2.0 * np.sqrt(A) * al
            if b["type"] == "lowshelf":
                b0 = A * ((A + 1) - (A - 1) * cw + sq)
                b1 = 2 * A * ((A - 1) - (A + 1) * cw)
                b2 = A * ((A + 1) - (A - 1) * cw - sq)
                a0 = (A + 1) + (A - 1) * cw + sq
                a1 = -2 * ((A - 1) + (A + 1) * cw)
                a2 = (A + 1) + (A - 1) * cw - sq
            else:
                b0 = A * ((A + 1) + (A - 1) * cw + sq)
                b1 = -2 * A * ((A - 1) + (A + 1) * cw)
                b2 = A * ((A + 1) + (A - 1) * cw - sq)
                a0 = (A + 1) - (A - 1) * cw + sq
                a1 = 2 * ((A - 1) - (A + 1) * cw)
                a2 = (A + 1) - (A - 1) * cw - sq
        return b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0

    def _active(self):
        return [i for i, b in enumerate(self.bands) if b["on"] and abs(b["gain"]) >= 0.05]

    def response_db(self, freqs):
        """Combined magnitude response in dB at the given frequencies (for the GUI curve)."""
        freqs = np.asarray(freqs, dtype=np.float64)
        w = 2.0 * np.pi * freqs / self._sr
        z1 = np.exp(-1j * w)
        z2 = z1 * z1
        total = np.zeros(freqs.shape, dtype=np.float64)
        for i in self._active():
            b0, b1, b2, a1, a2 = self._coeffs(self.bands[i])
            h = (b0 + b1 * z1 + b2 * z2) / (1.0 + a1 * z1 + a2 * z2)
            total += 20.0 * np.log10(np.abs(h) + 1e-12)
        return total

    # ---------- filter set-up ----------
    def reset(self):
        self._zi[:] = 0.0
        self._tail[:] = 0.0
        self._sig = None

    def _signature(self):
        return tuple((b["freq"], b["gain"], b["q"], b["on"]) for b in self.bands)

    def _rebuild(self, act):
        if _sosfilt is not None:
            self._sos = np.array([[*self._coeffs(self.bands[i])[:3], 1.0,
                                   *self._coeffs(self.bands[i])[3:]] for i in act],
                                 dtype=np.float64)
            for i in range(len(self.bands)):
                if i not in act:
                    self._zi[i] = 0.0
        else:
            self._h = self._design_fir()
            self._hf = {}
        self._act = list(act)

    def _design_fir(self):
        """Minimum-phase FIR of the current curve (cepstral method)."""
        n = self._FIR_FFT
        f = np.arange(n // 2 + 1) * self._sr / n
        logmag = self.response_db(f) * (np.log(10.0) / 20.0)
        c = np.fft.irfft(logmag, n)
        fold = np.zeros(n)
        fold[0] = c[0]
        fold[1: n // 2] = 2.0 * c[1: n // 2]
        fold[n // 2] = c[n // 2]
        h = np.fft.irfft(np.exp(np.fft.rfft(fold)), n)[: self._FIR_LEN]
        t = 512
        h[-t:] *= np.cos(np.linspace(0.0, np.pi / 2.0, t)) ** 2
        return h

    def _fir(self, x):
        L = self._h.size
        N = x.size
        nfft = 1 << int(np.ceil(np.log2(N + L - 1)))
        hf = self._hf.get(nfft)
        if hf is None:
            hf = self._hf[nfft] = np.fft.rfft(self._h, nfft)
        y = np.fft.irfft(np.fft.rfft(x, nfft) * hf, nfft)
        out = y[:N].copy()
        k = min(N, L - 1)
        out[:k] += self._tail[:k]
        new_tail = np.zeros(L - 1)
        if N < L - 1:
            new_tail[: L - 1 - N] = self._tail[N:]
        new_tail += y[N: N + L - 1]
        self._tail = new_tail
        return out

    def _quiet(self):
        if _sosfilt is not None:
            return not np.any(np.abs(self._zi) > self._QUIET)
        return not np.any(np.abs(self._tail) > self._QUIET)

    # ---------- main ----------
    def process(self, x):
        if not self.enabled:
            return x
        N = len(x)
        if N == 0:
            return x
        x = np.asarray(x, dtype=np.float32)
        act = self._active()
        if not act:
            if not self._quiet():
                self.reset()
            return x
        if float(np.max(np.abs(x))) < self._SILENT_IN and self._quiet():
            return x                                   # nothing in, nothing ringing: no work
        sig = self._signature()
        if sig != self._sig:
            self._sig = sig
            self._rebuild(act)
        if _sosfilt is not None:
            y, zf = _sosfilt(self._sos, x.astype(np.float64), zi=self._zi[act])
            self._zi[act] = zf
        else:
            y = self._fir(x.astype(np.float64))
        return y.astype(np.float32, copy=False)

    def to_dict(self):
        return {
            "kind": self.kind,
            "enabled": self.enabled,
            "bands": [{"freq": b["freq"], "gain": b["gain"], "q": b["q"], "on": b["on"]}
                      for b in self.bands],
        }

    @classmethod
    def from_dict(cls, data):
        return cls(bands=data.get("bands") or [], enabled=bool(data.get("enabled", True)))


# Registry the UI uses when deserializing effect dicts
EFFECT_CLASSES = {
    "reverb": Reverb,
    "delay": Delay,
    "eq": Eq,
}


def effect_from_dict(data):
    cls = EFFECT_CLASSES.get(data.get("kind", ""))
    if cls is None:
        return None
    return cls.from_dict(data)