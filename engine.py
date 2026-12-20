"""S-Studio audio engine: pattern-based sequencer with per-track effects.

Data model (FL-style):
  tracks   : channel rack instruments + per-track effect chain
  patterns : each Pattern has steps[track][step] = bool or [(semitone, vel), ...]
  playlist : list of bars; each bar is a LIST of pattern indices (stacked)
  lanes    : audio lanes under the patterns in the playlist; each lane holds clips (a sample
             loop placed at a bar, repeated to fill `bars` bars)
  playback : for each bar, trigger every pattern in playlist[bar] together,
             then process each track's dry signal through its effect chain;
             audio clips that start on the bar are mixed in next to the tracks
"""
import copy
import math
import os
from collections import deque

import numpy as np
import sounddevice as sd
import soundfile as sf

from effects import effect_from_dict

SR = 44100
# Audio stream tuning. Bigger block + 'high' latency = more cushion against
# dropouts (crackle). If you want snappier response, try BLOCK_SIZE = 512 and
# LATENCY = "low" and watch the console for "[audio]" messages.
BLOCK_SIZE = 1024
LATENCY = "high"
STEPS = 16                         # steps in ONE bar (kept under this name for the other modules)
STEPS_PER_BAR = STEPS
MIN_PATTERN_BARS = 4               # a pattern is shown at least this long...
MAX_PATTERN_BARS = 64              # ...and grows (one spare bar ahead of your notes) up to this
MAX_STEPS = MAX_PATTERN_BARS * STEPS_PER_BAR
MAX_SAMPLE_SECONDS = 8.0
PLAYLIST_BARS = 4                  # default arrangement length; it grows as you add bars
MAX_PLAYLIST_BARS = 64             # hard cap on arrangement length
MAX_CLIP_SECONDS = 180.0           # longest audio clip (loop) that is loaded
PEAKS_PER_SEC = 100                # waveform preview resolution


def _t(seconds):
    return np.arange(int(SR * seconds)) / SR


def _noise(n, seed):
    return np.random.default_rng(seed).uniform(-1, 1, n)


def make_kick():
    t = _t(0.45)
    freq = 45 + 120 * np.exp(-t * 28)
    phase = 2 * np.pi * np.cumsum(freq) / SR
    return (np.sin(phase) * np.exp(-t * 8)).astype(np.float32)


def make_snare():
    t = _t(0.30)
    noise = _noise(t.size, 1) * np.exp(-t * 20)
    tone = np.sin(2 * np.pi * 190 * t) * np.exp(-t * 28)
    return (0.6 * noise + 0.5 * tone).astype(np.float32)


def make_hat():
    t = _t(0.14)
    bright = np.diff(_noise(t.size, 2), prepend=0)
    return (0.5 * bright * np.exp(-t * 40)).astype(np.float32)


def make_closed_hat():
    t = _t(0.06)
    bright = np.diff(_noise(t.size, 4), prepend=0)
    return (0.55 * bright * np.exp(-t * 110)).astype(np.float32)


def make_open_hat():
    t = _t(0.50)
    bright = np.diff(_noise(t.size, 5), prepend=0)
    return (0.4 * bright * np.exp(-t * 9)).astype(np.float32)


def make_clap():
    t = _t(0.25)
    noise = _noise(t.size, 3)
    env = np.exp(-t * 22)
    for off in (0.0, 0.012, 0.024):
        env += np.where(t > off, np.exp(-(t - off) * 90), 0) * 0.8
    env *= np.exp(-t * 6)
    return (0.45 * noise * env).astype(np.float32)


def make_rimshot():
    t = _t(0.10)
    click = _noise(t.size, 6) * np.exp(-t * 300) * 0.5
    body = np.sin(2 * np.pi * 480 * t) * np.exp(-t * 60) * 0.6
    ring = np.sin(2 * np.pi * 1250 * t) * np.exp(-t * 90) * 0.3
    return (click + body + ring).astype(np.float32)


def make_perc():
    t = _t(0.28)
    freq = 280 + 160 * np.exp(-t * 35)
    phase = 2 * np.pi * np.cumsum(freq) / SR
    return (0.8 * np.sin(phase) * np.exp(-t * 14)).astype(np.float32)


MAKERS = [make_kick, make_snare, make_hat, make_closed_hat,
          make_open_hat, make_clap, make_rimshot, make_perc]


# ---------- step helpers ----------
# A step entry is False, True, or a list of notes. A note is (semitone, velocity) or
# (semitone, velocity, length) where length is in steps. Length 1 (the default, stored
# as a plain 2-tuple) plays the whole sample; length > 1 cuts the sample off after that
# many steps ("gate"), with a short fade so it doesn't click.
def step_notes_ex(entry):
    """Notes of a step as (semitone, velocity, length) tuples."""
    if entry is True:
        return [(0, 1.0, 1)]
    if entry is None or entry is False:
        return []
    if isinstance(entry, (list, tuple)):
        out = []
        for n in entry:
            if isinstance(n, (list, tuple)) and len(n) >= 1:
                try:
                    semis = int(n[0])
                    vel = float(n[1]) if len(n) > 1 else 1.0
                    length = int(n[2]) if len(n) > 2 else 1
                    out.append((semis, max(0.0, min(1.0, vel)), max(1, min(MAX_STEPS, length))))
                except (ValueError, TypeError):
                    pass
        return out
    return []


def step_notes(entry):
    """Notes of a step as (semitone, velocity) tuples (lengths dropped)."""
    return [(s, v) for s, v, _ in step_notes_ex(entry)]


def pack_notes(notes):
    """(semitone, velocity, length) tuples -> a storable step entry."""
    packed = [(s, v) if l <= 1 else (s, v, l) for s, v, l in notes]
    return packed if packed else False


def _sanitize_step(raw):
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return False
    if isinstance(raw, (list, tuple)):
        return pack_notes(step_notes_ex(raw))
    return False


def _serialize_step(entry):
    if isinstance(entry, bool):
        return entry
    if isinstance(entry, (list, tuple)):
        return [[int(s), float(v)] + ([int(l)] if l > 1 else [])
                for s, v, l in step_notes_ex(entry)]
    return False


def load_sample_file(path):
    data, sr = sf.read(path, dtype="float32", always_2d=True)
    mono = data.mean(axis=1)
    if mono.size == 0:
        raise ValueError("The audio file is empty.")

    if sr != SR:
        n = max(1, int(round(mono.size * SR / sr)))
        x_old = np.linspace(0.0, 1.0, mono.size, endpoint=False)
        x_new = np.linspace(0.0, 1.0, n, endpoint=False)
        mono = np.interp(x_new, x_old, mono).astype(np.float32)

    mono = mono[: int(SR * MAX_SAMPLE_SECONDS)].copy()

    peak = float(np.abs(mono).max())
    if peak > 0:
        mono *= 0.9 / peak

    fade = min(mono.size, int(SR * 0.005))
    if fade > 0:
        mono[-fade:] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)
    return mono.astype(np.float32)


def load_audio_clip(path, max_seconds=MAX_CLIP_SECONDS):
    """Load a (long) loop for the playlist: mono, 44.1 kHz, peak-normalised, not truncated at
    MAX_SAMPLE_SECONDS like the one-shot samples are."""
    info = sf.info(path)
    frames = int(info.samplerate * max_seconds)
    data, sr = sf.read(path, frames=frames, dtype="float32", always_2d=True)
    mono = data.mean(axis=1)
    if mono.size == 0:
        raise ValueError("The audio file is empty.")
    if sr != SR:
        n = max(1, int(round(mono.size * SR / sr)))
        x_old = np.linspace(0.0, 1.0, mono.size, endpoint=False)
        x_new = np.linspace(0.0, 1.0, n, endpoint=False)
        mono = np.interp(x_new, x_old, mono).astype(np.float32)
    mono = mono[: int(SR * max_seconds)].copy()
    peak = float(np.abs(mono).max())
    if peak > 0:
        mono *= 0.9 / peak
    return mono.astype(np.float32)


def time_stretch(x, ratio, frame=2048, tol=384):
    """Change the length of `x` by `ratio` (>1 = longer / slower) WITHOUT changing pitch.

    WSOLA: overlap-add windowed frames, nudging each frame (+-tol samples) to the spot that
    best continues the previous one so the seams don't phase-cancel."""
    x = np.asarray(x, dtype=np.float32)
    n_in = x.size
    n_out = max(1, int(round(n_in * ratio)))
    if n_in < frame * 2 or abs(ratio - 1.0) < 1e-4:
        if n_in == 0 or abs(ratio - 1.0) < 1e-4:
            return x.copy()
        xs = np.linspace(0.0, n_in - 1, n_out)        # tiny sample: plain resample
        return np.interp(xs, np.arange(n_in), x).astype(np.float32)

    hop_s = frame // 4
    hop_a = hop_s / float(ratio)
    win = np.hanning(frame).astype(np.float32)
    xp = np.concatenate([np.zeros(tol, np.float32), x,
                         np.zeros(frame + 2 * tol + hop_s, np.float32)])
    D = 4                                              # correlate on a 1/4-rate copy (fast)
    xd = np.ascontiguousarray(xp[::D])
    wins = np.lib.stride_tricks.sliding_window_view(xd, frame // D)
    n_frames = int(math.ceil(n_out / float(hop_s))) + 1
    out = np.zeros((n_frames - 1) * hop_s + frame, np.float32)
    wsum = np.zeros_like(out)
    prev = None
    for k in range(n_frames):
        c = int(k * hop_a) + tol
        s = c
        if prev is not None:
            t0 = (prev + hop_s) // D
            tgt = xd[t0:t0 + frame // D]
            if tgt.size == frame // D:
                lo = max(0, (c - tol) // D)
                hi = min(wins.shape[0] - 1, (c + tol) // D)
                if hi >= lo:
                    s = (lo + int(np.argmax(wins[lo:hi + 1] @ tgt))) * D
        seg = xp[s:s + frame]
        if seg.size < frame:
            seg = np.pad(seg, (0, frame - seg.size))
        o = k * hop_s
        out[o:o + frame] += seg * win
        wsum[o:o + frame] += win
        prev = s
    out = np.where(wsum > 1e-3, out / np.maximum(wsum, 1e-3), 0.0).astype(np.float32)
    return out[:n_out]


class AudioClip:
    """A sample loop placed in the playlist: starts at bar `start`, fills `bars` bars
    (the sample repeats from its start when it is shorter than the clip).

    sync / src_bpm: when `sync` is on, the loop is time-stretched (pitch kept) from its own
    tempo `src_bpm` to the project tempo."""

    def __init__(self, path, start, bars):
        self.path = os.path.abspath(path)
        self.start = int(start)
        self.bars = max(1, int(bars))
        self.alive = True
        self.sync = False
        self.src_bpm = None

    @property
    def end(self):
        return self.start + self.bars


class AudioLane:
    """One playlist row of audio clips (clips in a lane never overlap)."""

    def __init__(self, name, color_index=0):
        self.name = name
        self.color_index = color_index
        self.volume = 0.8
        self.mute = False
        self.clips = []            # AudioClip, sorted by start (always replaced, never mutated)
        self.last_path = None      # sample used for the next click-to-place
        self.alive = True
        self.solo = False
        self.peak = 0.0            # loudest sample since the mixer last looked


class Track:
    def __init__(self, name, default_sample):
        self.name = name
        self.default_sample = default_sample
        self.sample = default_sample
        self.sample_path = None
        self.volume = 0.8
        self.mute = False
        self.effects = []                  # list of Effect
        self._pitch_cache = {}
        self.solo = False
        self.peak = 0.0                    # loudest sample since the mixer last looked

    @property
    def sample_label(self):
        return os.path.basename(self.sample_path) if self.sample_path else "built-in"


class Pattern:
    def __init__(self, name="A", color_index=0):
        self.name = name
        self.color_index = color_index
        self.steps = []
        self._used_cache = None    # cached number of bars that hold notes (None = recompute)

    def invalidate(self):
        self._used_cache = None

    def used_bars(self):
        """Bars needed to hold every note (note tails included); 0 for an empty pattern."""
        if self._used_cache is None:
            end = 0
            for row in self.steps:
                for i, e in enumerate(row):
                    if e:
                        longest = 1
                        if isinstance(e, (list, tuple)):
                            for n in e:
                                if isinstance(n, (list, tuple)) and len(n) > 2:
                                    try:
                                        longest = max(longest, int(n[2]))
                                    except (ValueError, TypeError):
                                        pass
                        end = max(end, i + longest)
            self._used_cache = min(MAX_PATTERN_BARS, -(-end // STEPS_PER_BAR))
        return self._used_cache

    @property
    def play_bars(self):
        """Length the pattern loops over in the playlist (at least one bar)."""
        return max(1, self.used_bars())

    @property
    def view_bars(self):
        """Bars the rack / piano roll show: min 4, one spare bar after the last note, max 64."""
        return max(MIN_PATTERN_BARS, min(MAX_PATTERN_BARS, self.used_bars() + 1))


class Engine:
    xruns = 0                      # count of audio dropouts reported by the driver

    def __init__(self):
        self.tracks = [
            Track("Kick", make_kick()),
            Track("Snare", make_snare()),
            Track("Hi-Hat", make_hat()),
            Track("Closed Hat", make_closed_hat()),
            Track("Open Hat", make_open_hat()),
            Track("Clap", make_clap()),
            Track("Rimshot", make_rimshot()),
            Track("Percussion", make_perc()),
        ]
        self.patterns = [Pattern("A", 0), Pattern("B", 1),
                         Pattern("C", 2), Pattern("D", 3)]
        self._ensure_pattern_rows()
        self.active_pattern = 0

        self.bar_count = PLAYLIST_BARS
        self.playlist = [[] for _ in range(self.bar_count)]

        self.bpm = 120
        self.master = 0.8
        self.playing = False
        self.current_step = -1
        self.current_bar = -1

        self._bar = 0
        self._step = 0
        self._until_next = 0.0
        self._epoch = 0
        self._voices = []
        self._pending = deque()
        self.stream = None

        self.lanes = []                # AudioLane list (playlist audio rows)
        self._audio_cache = {}         # abs path -> mono float32 data
        self._durations = {}           # abs path -> seconds (read from the header)
        self._peaks = {}               # abs path -> waveform peaks
        self._clip_voices = []         # playing clips: [data, index, samples left, lane, clip]
        self._stretch_cache = {}       # (path, src bpm, project bpm) -> time-stretched loop
        self._preview = None           # clip preview voice: [data, index] (loops until stopped)
        self.master_peak = 0.0         # loudest output sample since the mixer last looked
        self._any_solo = False         # set once per audio block

        self.load_default_pattern()

    # ---------- structure ----------
    def _ensure_pattern_rows(self):
        n = len(self.tracks)
        for p in self.patterns:
            rows = []
            for i in range(n):
                row = p.steps[i] if i < len(p.steps) else None
                if row is None:
                    row = [False] * MAX_STEPS
                row = list(row)[:MAX_STEPS] + [False] * max(0, MAX_STEPS - len(row))
                rows.append(row)
            p.steps = rows
            p.invalidate()

    def add_track(self, name=None):
        n = len(self.tracks) + 1
        tr = Track(name or f"Track {n}", MAKERS[(n - 1) % len(MAKERS)]())
        self.tracks.append(tr)
        self._ensure_pattern_rows()
        return tr

    def add_pattern(self, name=None):
        letters = "ABCDEFGH"
        n = len(self.patterns)
        nm = name or (letters[n] if n < len(letters) else f"P{n + 1}")
        p = Pattern(nm, n % 8)
        self.patterns.append(p)
        self._ensure_pattern_rows()
        return n

    def set_active_pattern(self, index):
        if 0 <= index < len(self.patterns):
            self.active_pattern = index

    def _pattern(self, pattern=None):
        idx = self.active_pattern if pattern is None else pattern
        if 0 <= idx < len(self.patterns):
            return self.patterns[idx]
        return self.patterns[0] if self.patterns else None

    def get_step(self, track_index, step, pattern=None):
        p = self._pattern(pattern)
        if p is None:
            return False
        if 0 <= track_index < len(p.steps) and 0 <= step < MAX_STEPS:
            return p.steps[track_index][step]
        return False

    def iter_notes(self, track_index, pattern=None):
        """Yield (step, entry) for every non-empty step of a track (fast; skips empties)."""
        p = self._pattern(pattern)
        if p is None or not (0 <= track_index < len(p.steps)):
            return
        for i, e in enumerate(p.steps[track_index]):
            if e:
                yield i, e

    def pattern_view_bars(self, pattern=None):
        p = self._pattern(pattern)
        return p.view_bars if p is not None else MIN_PATTERN_BARS

    def pattern_play_bars(self, pattern=None):
        p = self._pattern(pattern)
        return p.play_bars if p is not None else 1

    def _segment(self, bar, pidx):
        """Which bar of pattern `pidx` plays at playlist bar `bar`: a run of consecutive
        playlist bars holding the pattern plays its bars in order, then loops."""
        pat = self.patterns[pidx]
        n = pat.play_bars
        if n <= 1:
            return 0
        start = bar
        while start > 0 and pidx in self.playlist[start - 1]:
            start -= 1
        return (bar - start) % n

    def playhead_pattern_step(self, pattern=None):
        """Playhead position inside a pattern (absolute step), or -1 when stopped."""
        if not self.playing or self.current_step < 0:
            return -1
        idx = self.active_pattern if pattern is None else pattern
        bar = self.current_bar
        if 0 <= bar < len(self.playlist) and idx in self.playlist[bar] \
                and 0 <= idx < len(self.patterns):
            return self._segment(bar, idx) * STEPS_PER_BAR + self.current_step
        return self.current_step

    def set_step(self, track_index, step, value, pattern=None):
        p = self._pattern(pattern)
        if p is None:
            return
        if 0 <= track_index < len(p.steps) and 0 <= step < MAX_STEPS:
            p.steps[track_index][step] = value
            p.invalidate()
            if value and value is not False:
                for semis, vel in step_notes(value):
                    self.warm_pitch(track_index, semis)

    # ---------- playlist ----------
    def is_in_playlist(self, bar, pattern):
        if 0 <= bar < len(self.playlist) and 0 <= pattern < len(self.patterns):
            return pattern in self.playlist[bar]
        return False

    def ensure_bars(self, n):
        """Make sure the playlist has at least n bars (grows on demand, capped at MAX_PLAYLIST_BARS)."""
        n = min(int(n), MAX_PLAYLIST_BARS)
        while len(self.playlist) < n:
            self.playlist.append([])
        self.bar_count = len(self.playlist)

    @property
    def loop_bars(self):
        """Length of the arrangement: up to the last bar that has a pattern (min 4)."""
        last = -1
        for i, bar in enumerate(self.playlist):
            if bar:
                last = i
        for lane in self.lanes:
            for clip in lane.clips:
                last = max(last, clip.end - 1)
        return min(MAX_PLAYLIST_BARS, max(PLAYLIST_BARS, last + 1))

    def toggle_playlist(self, bar, pattern):
        if bar < 0 or bar >= MAX_PLAYLIST_BARS:
            return False
        self.ensure_bars(bar + 1)
        if not (0 <= pattern < len(self.patterns)):
            return False
        bar_list = self.playlist[bar]
        if pattern in bar_list:
            bar_list.remove(pattern)
            return False
        bar_list.append(pattern)
        bar_list.sort()
        return True

    def clear_bar(self, bar):
        if 0 <= bar < len(self.playlist):
            self.playlist[bar] = []

    def clear_playlist(self):
        self.bar_count = PLAYLIST_BARS
        self.playlist = [[] for _ in range(self.bar_count)]
        self.lanes = []
        self._clip_voices = []
        self._audio_cache = {}
        self._peaks = {}

    # ---------- audio lanes / clips ----------
    def audio_data(self, path):
        """Decoded loop for `path` (cached). Raises if the file can't be read."""
        path = os.path.abspath(path)
        data = self._audio_cache.get(path)
        if data is None:
            data = load_audio_clip(path)
            self._audio_cache[path] = data
            self._durations[path] = data.size / float(SR)
        return data

    def audio_seconds(self, path):
        """Length of the loop in seconds (reads only the file header until it's loaded)."""
        path = os.path.abspath(path)
        data = self._audio_cache.get(path)
        if data is not None:
            return data.size / float(SR)
        secs = self._durations.get(path)
        if secs is None:
            secs = min(MAX_CLIP_SECONDS, float(sf.info(path).duration))
            self._durations[path] = secs
        return secs

    def audio_peaks(self, path):
        """Waveform peaks (PEAKS_PER_SEC per second) for a loaded loop, else None."""
        path = os.path.abspath(path)
        pk = self._peaks.get(path)
        if pk is None:
            data = self._audio_cache.get(path)
            if data is None or data.size == 0:
                return None
            w = max(1, SR // PEAKS_PER_SEC)
            n = -(-data.size // w)
            pad = np.zeros(n * w, dtype=np.float32)
            pad[:data.size] = np.abs(data)
            pk = pad.reshape(n, w).max(axis=1)
            self._peaks[path] = pk
        return pk

    def solo_active(self):
        """True while any track or audio row is soloed (everything else is silent)."""
        return any(t.solo for t in self.tracks) or any(l.solo for l in self.lanes)

    # ---------- tempo sync ----------
    def guess_bpm(self, path):
        """Guess a loop's tempo from its length, assuming it is a whole number of 4/4 bars."""
        dur = self.audio_seconds(path)
        if dur <= 0:
            return 120.0
        best, best_d = 120.0, None
        for bars in (1, 2, 4, 8, 16, 32):
            bpm = bars * 240.0 / dur
            if 80.0 <= bpm <= 160.0:
                d = abs(math.log(bpm / 120.0))
                if best_d is None or d < best_d:
                    best, best_d = bpm, d
        return round(best, 2)

    def clip_ratio(self, clip):
        """Length factor applied to the clip's loop (1.0 when not synced)."""
        if clip.sync and clip.src_bpm and self.bpm > 0:
            return float(clip.src_bpm) / float(self.bpm)
        return 1.0

    def clip_seconds(self, clip):
        """Length of one pass of the clip's loop, after tempo sync."""
        return self.audio_seconds(clip.path) * self.clip_ratio(clip)

    def _stretch_key(self, clip):
        return (clip.path, round(float(clip.src_bpm), 3), int(self.bpm))

    def prepare_clip(self, clip):
        """Loop data for a clip, time-stretching (and caching) it if sync is on. Main thread
        only: the audio thread just looks the result up with clip_data()."""
        raw = self.audio_data(clip.path)
        ratio = self.clip_ratio(clip)
        if abs(ratio - 1.0) < 0.002:
            return raw
        key = self._stretch_key(clip)
        data = self._stretch_cache.get(key)
        if data is None:
            data = time_stretch(raw, ratio)
            while len(self._stretch_cache) >= 6:          # loops can be big: keep a few
                self._stretch_cache.pop(next(iter(self._stretch_cache)))
            self._stretch_cache[key] = data
        return data

    def clip_data(self, clip):
        """Cache-only lookup for the audio thread (never computes). Falls back to the
        unstretched loop until prepare_clip() has run for the current tempo."""
        raw = self._audio_cache.get(clip.path)
        if raw is None or abs(self.clip_ratio(clip) - 1.0) < 0.002:
            return raw
        return self._stretch_cache.get(self._stretch_key(clip), raw)

    # ---------- clip preview ----------
    def start_clip_preview(self, clip):
        """Audition a clip's loop (with its sync setting) on repeat until stopped."""
        data = self.prepare_clip(clip)
        self._preview = [data, 0] if data.size else None

    def stop_clip_preview(self):
        self._preview = None

    def clip_preview_pos(self):
        """Preview playhead as 0..1 of the loop, or None when not previewing."""
        pv = self._preview
        if pv is None or pv[0].size == 0:
            return None
        return pv[1] / float(pv[0].size)

    def _render_preview(self, out):
        pv = self._preview
        if pv is None:
            return
        data, idx = pv
        w = 0
        n = out.size
        while w < n:
            c = min(n - w, data.size - idx)
            out[w:w + c] += data[idx:idx + c] * 0.8
            w += c
            idx += c
            if idx >= data.size:
                idx = 0
        pv[1] = idx

    def default_clip_bars(self, path):
        """Bars a freshly placed loop fills: its natural length at the current tempo."""
        bar_seconds = 240.0 / max(1, self.bpm)
        nat = self.audio_seconds(path) / bar_seconds
        return max(1, min(MAX_PLAYLIST_BARS, int(math.ceil(nat - 0.05))))

    def _prune_audio_cache(self):
        used = {c.path for lane in self.lanes for c in lane.clips}
        for k in list(self._audio_cache):
            if k not in used:
                del self._audio_cache[k]
        for k in list(self._peaks):
            if k not in used:
                del self._peaks[k]

    def add_lane(self, name=None):
        n = len(self.lanes)
        lane = AudioLane(name or f"Audio {n + 1}", (n + 4) % 8)
        self.lanes = self.lanes + [lane]
        return n

    def remove_lane(self, lane_index):
        if not (0 <= lane_index < len(self.lanes)):
            return
        lane = self.lanes[lane_index]
        lane.alive = False
        self.lanes = [l for l in self.lanes if l is not lane]
        self._prune_audio_cache()

    def lane_clip_at(self, lane_index, bar):
        if 0 <= lane_index < len(self.lanes):
            for c in self.lanes[lane_index].clips:
                if c.start <= bar < c.end:
                    return c
        return None

    def lane_room(self, lane_index, start, exclude=None):
        """Bars a clip starting at `start` can span before it hits another clip (0 if blocked)."""
        if not (0 <= lane_index < len(self.lanes)) or start < 0 or start >= MAX_PLAYLIST_BARS:
            return 0
        limit = MAX_PLAYLIST_BARS
        for c in self.lanes[lane_index].clips:
            if c is exclude:
                continue
            if c.start <= start < c.end:
                return 0
            if c.start > start:
                limit = min(limit, c.start)
        return limit - start

    def add_clip(self, lane_index, path, start, bars=None):
        """Place a loop in a lane. Returns the clip, or None if the spot is taken.
        Raises if the audio file can't be loaded."""
        if not (0 <= lane_index < len(self.lanes)):
            return None
        self.audio_data(path)
        room = self.lane_room(lane_index, start)
        if room <= 0:
            self._prune_audio_cache()
            return None
        if bars is None:
            bars = self.default_clip_bars(path)
        clip = AudioClip(path, start, max(1, min(int(bars), room)))
        lane = self.lanes[lane_index]
        lane.clips = sorted(lane.clips + [clip], key=lambda c: c.start)
        lane.last_path = clip.path
        self.ensure_bars(clip.end)
        return clip

    def remove_clip(self, lane_index, clip):
        if not (0 <= lane_index < len(self.lanes)):
            return
        lane = self.lanes[lane_index]
        clip.alive = False
        lane.clips = [c for c in lane.clips if c is not clip]
        self._prune_audio_cache()

    def move_clip(self, clip, from_lane, to_lane, start):
        """Move a clip to another bar / lane. False (and nothing changes) if it doesn't fit."""
        n = len(self.lanes)
        if not (0 <= from_lane < n and 0 <= to_lane < n) or start < 0 \
                or start + clip.bars > MAX_PLAYLIST_BARS:
            return False
        for c in self.lanes[to_lane].clips:
            if c is not clip and start < c.end and c.start < start + clip.bars:
                return False
        if from_lane != to_lane:
            src = self.lanes[from_lane]
            src.clips = [c for c in src.clips if c is not clip]
            dst = self.lanes[to_lane]
            clip.start = start
            dst.clips = sorted(dst.clips + [clip], key=lambda c: c.start)
        else:
            clip.start = start
            lane = self.lanes[to_lane]
            lane.clips = sorted(lane.clips, key=lambda c: c.start)
        self.ensure_bars(clip.end)
        return True

    def resize_clip(self, lane_index, clip, bars):
        """Set a clip's length in bars (clamped so it never runs into the next clip)."""
        room = self.lane_room(lane_index, clip.start, exclude=clip)
        bars = max(1, min(int(bars), room if room > 0 else clip.bars))
        if bars == clip.bars:
            return False
        clip.bars = bars
        self.ensure_bars(clip.end)
        return True

    @staticmethod
    def _tile(data, n):
        """`n` samples of the loop repeated end to end, with a short fade-out at the cut."""
        reps = -(-n // data.size)
        out = np.tile(data, reps)[:n].copy() if reps > 1 else data[:n].copy()
        fade = min(n, int(SR * 0.008))
        if fade > 0:
            out[-fade:] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)
        return out

    # ---------- samples ----------
    def set_sample(self, track_index, path):
        tr = self.tracks[track_index]
        data = load_sample_file(path)
        tr.sample = data
        tr.sample_path = os.path.abspath(path)
        tr._pitch_cache.clear()
        self._warm_track_pitches(tr)

    def reset_sample(self, track_index):
        tr = self.tracks[track_index]
        tr.sample = tr.default_sample
        tr.sample_path = None
        tr._pitch_cache.clear()
        self._warm_track_pitches(tr)

    def _warm_track_pitches(self, tr):
        try:
            for p in self.patterns:
                for row in p.steps:
                    for entry in row:
                        for semis, vel in step_notes(entry):
                            if semis != 0:
                                self._pitched_sample(tr, semis)
        except Exception:
            pass

    def warm_pattern_pitches(self):
        for tr in self.tracks:
            self._warm_track_pitches(tr)

    def warm_pitch(self, track_index, semitones):
        if 0 <= track_index < len(self.tracks):
            try:
                self._pitched_sample(self.tracks[track_index], int(semitones))
            except Exception:
                pass

    def _pitched_sample(self, tr, semitones):
        semis = int(semitones)
        if semis == 0:
            return tr.sample
        cached = tr._pitch_cache.get(semis)
        if cached is not None:
            return cached
        data = tr.sample
        if data.size == 0:
            return data
        ratio = 2.0 ** (semis / 12.0)
        n = max(1, int(round(data.size / ratio)))
        n = min(n, int(SR * MAX_SAMPLE_SECONDS))
        x_old = np.arange(data.size, dtype=np.float64)
        x_new = np.linspace(0.0, max(0, data.size - 1), n)
        resampled = np.interp(x_new, x_old, data).astype(np.float32)
        if len(tr._pitch_cache) > 96:
            tr._pitch_cache.clear()
        tr._pitch_cache[semis] = resampled
        return resampled

    # ---------- pattern helpers ----------
    def load_default_pattern(self):
        for p in self.patterns:
            for row in p.steps:
                for s in range(MAX_STEPS):
                    row[s] = False
            p.invalidate()
        p = self.patterns[0]
        for i in (0, 4, 8, 12):
            p.steps[0][i] = True
        for i in (4, 12):
            p.steps[1][i] = True
        for i in range(0, STEPS, 2):
            p.steps[2][i] = True
        self.active_pattern = 0
        self.bar_count = PLAYLIST_BARS
        self.playlist = [[] for _ in range(self.bar_count)]
        for b in range(min(4, self.bar_count)):
            self.playlist[b] = [0]
        self.lanes = []
        self._clip_voices = []
        self._audio_cache = {}
        self._peaks = {}

    def clear_pattern(self):
        p = self._pattern()
        if p is None:
            return
        for row in p.steps:
            for s in range(MAX_STEPS):
                row[s] = False
        p.invalidate()

    # ---------- serialize ----------
    def to_dict(self):
        n = self.loop_bars
        playlist = [list(bar) for bar in self.playlist[:n]]
        while len(playlist) < n:
            playlist.append([])
        return {
            "bpm": self.bpm,
            "master": self.master,
            "active_pattern": self.active_pattern,
            "bar_count": n,
            "playlist": playlist,
            "audio_lanes": [
                {
                    "name": lane.name,
                    "color": lane.color_index,
                    "volume": lane.volume,
                    "mute": lane.mute,
                    "clips": [{"path": c.path, "start": c.start, "bars": c.bars,
                               "sync": bool(c.sync), "src_bpm": c.src_bpm}
                              for c in lane.clips],
                }
                for lane in self.lanes
            ],
            "patterns": [
                {
                    "name": p.name,
                    "color": p.color_index,
                    "steps": [[_serialize_step(e) for e in row[:max(1, p.used_bars()) * STEPS_PER_BAR]]
                              for row in p.steps],
                }
                for p in self.patterns
            ],
            "tracks": [
                {
                    "name": tr.name,
                    "volume": tr.volume,
                    "mute": tr.mute,
                    "sample": tr.sample_path,
                    "effects": [fx.to_dict() for fx in tr.effects],
                }
                for tr in self.tracks
            ],
        }

    @staticmethod
    def _normalize_bar_entry(v, n_patterns):
        out = []
        if isinstance(v, (list, tuple)):
            for x in v:
                try:
                    xi = int(x)
                except (ValueError, TypeError):
                    continue
                if 0 <= xi < n_patterns and xi not in out:
                    out.append(xi)
        elif isinstance(v, int) and not isinstance(v, bool):
            if 0 <= v < n_patterns:
                out.append(v)
        out.sort()
        return out

    @staticmethod
    def _load_effects(info, warnings, tr_name):
        effects = []
        for ed in info.get("effects", []) or []:
            try:
                fx = effect_from_dict(ed)
                if fx is not None:
                    effects.append(fx)
            except Exception as exc:
                warnings.append(f"{tr_name}: effect failed ({exc}). Skipped.")
        return effects

    def from_dict(self, data):
        warnings = []
        self.bpm = int(data.get("bpm", self.bpm))
        self.master = float(data.get("master", self.master))
        self.lanes = []
        self._clip_voices = []
        self._audio_cache = {}
        self._peaks = {}

        tracks_data = data.get("tracks")

        if isinstance(tracks_data, dict):
            # legacy single-pattern project
            new_tracks = []
            for name, info in tracks_data.items():
                idx = len(new_tracks)
                tr = Track(name, MAKERS[idx % len(MAKERS)]())
                tr.volume = float(info.get("volume", tr.volume))
                tr.mute = bool(info.get("mute", False))
                tr.effects = self._load_effects(info, warnings, name)
                path = info.get("sample")
                if path:
                    try:
                        tr.sample = load_sample_file(path)
                        tr.sample_path = os.path.abspath(path)
                    except Exception as exc:
                        warnings.append(
                            f"{tr.name}: could not load '{path}' ({exc}). Using built-in.")
                new_tracks.append(tr)
            self.tracks = new_tracks
            self.patterns = [Pattern("A", 0)]
            self._ensure_pattern_rows()
            self.active_pattern = 0
            self.bar_count = PLAYLIST_BARS
            self.playlist = [[] for _ in range(self.bar_count)]
            for b in range(min(4, self.bar_count)):
                self.playlist[b] = [0]
            for ti, (name, info) in enumerate(tracks_data.items()):
                steps = list(info.get("steps", []))[:MAX_STEPS]
                for s in range(len(steps)):
                    raw = steps[s]
                    self.patterns[0].steps[ti][s] = _sanitize_step(raw)
            self.patterns[0].invalidate()
            self.warm_pattern_pitches()
            return warnings

        # new format
        if isinstance(tracks_data, list):
            new_tracks = []
            for i, info in enumerate(tracks_data):
                tr = Track(info.get("name", f"Track {i + 1}"), MAKERS[i % len(MAKERS)]())
                tr.volume = float(info.get("volume", tr.volume))
                tr.mute = bool(info.get("mute", False))
                tr.effects = self._load_effects(info, warnings, tr.name)
                path = info.get("sample")
                if path:
                    try:
                        tr.sample = load_sample_file(path)
                        tr.sample_path = os.path.abspath(path)
                    except Exception as exc:
                        warnings.append(
                            f"{tr.name}: could not load '{path}' ({exc}). Using built-in.")
                new_tracks.append(tr)
            if new_tracks:
                self.tracks = new_tracks

        pats = []
        for i, pinfo in enumerate(data.get("patterns", [])):
            p = Pattern(pinfo.get("name", f"P{i + 1}"), int(pinfo.get("color", i)))
            rows_raw = pinfo.get("steps", [])
            rows = []
            for ti in range(len(self.tracks)):
                raw_row = rows_raw[ti] if ti < len(rows_raw) else []
                raw_row = list(raw_row)[:MAX_STEPS]
                row = [_sanitize_step(e) for e in raw_row] + [False] * max(0, MAX_STEPS - len(raw_row))
                rows.append(row)
            p.steps = rows
            pats.append(p)
        if pats:
            self.patterns = pats
        self._ensure_pattern_rows()

        self.bar_count = min(MAX_PLAYLIST_BARS,
                             max(PLAYLIST_BARS, int(data.get("bar_count", PLAYLIST_BARS))))
        raw_pl = data.get("playlist", None)
        if raw_pl is None:
            raw_pl = [0 if b < 4 else None for b in range(self.bar_count)]
        pl = []
        for b in range(self.bar_count):
            v = raw_pl[b] if b < len(raw_pl) else None
            pl.append(self._normalize_bar_entry(v, len(self.patterns)))
        self.playlist = pl

        for li, ld in enumerate(data.get("audio_lanes", []) or []):
            try:
                lane_i = self.add_lane(str(ld.get("name", f"Audio {li + 1}")))
                lane = self.lanes[lane_i]
                lane.color_index = int(ld.get("color", lane.color_index))
                lane.volume = float(ld.get("volume", lane.volume))
                lane.mute = bool(ld.get("mute", False))
            except (ValueError, TypeError, AttributeError):
                continue
            for cd in ld.get("clips", []) or []:
                path = cd.get("path") if isinstance(cd, dict) else None
                if not path:
                    continue
                try:
                    clip = self.add_clip(lane_i, path, int(cd.get("start", 0)),
                                         int(cd.get("bars", 1)))
                    if clip is not None and cd.get("sync") and cd.get("src_bpm"):
                        clip.sync = True
                        clip.src_bpm = float(cd["src_bpm"])
                        self.prepare_clip(clip)
                except Exception as exc:
                    warnings.append(f"{lane.name}: could not load '{path}' ({exc}). Skipped.")

        self.active_pattern = 0
        self.set_active_pattern(int(data.get("active_pattern", 0)))
        self.warm_pattern_pitches()
        return warnings

    # ---------- transport ----------
    @property
    def samples_per_step(self):
        return SR * 60.0 / self.bpm / 4.0

    @property
    def step_progress(self):
        if not self.playing:
            return 0.0
        sp = self.samples_per_step
        if sp <= 0:
            return 0.0
        return float(min(1.0, max(0.0, 1.0 - self._until_next / sp)))

    @property
    def epoch(self):
        return self._epoch

    def start(self):
        if self.stream is None:
            self.stream = sd.OutputStream(
                samplerate=SR, channels=2, dtype="float32",
                blocksize=BLOCK_SIZE, latency=LATENCY,
                callback=self._callback,
            )
            self.stream.start()

    def shutdown(self):
        if self.stream is not None:
            self.stream.stop()
            self.stream.close()
            self.stream = None

    def _reset_effects(self):
        for tr in self.tracks:
            for fx in tr.effects:
                try:
                    fx.reset()
                except Exception:
                    pass

    def play(self):
        self._bar = 0
        self._step = 0
        self._until_next = 0.0
        self._epoch += 1
        self._clip_voices = []
        self.playing = True

    def stop(self):
        self.playing = False
        self._clip_voices = []         # loops cut off immediately; drum tails still ring out
        self.current_step = -1
        self.current_bar = -1

    def rewind(self):
        self._bar = 0
        self._step = 0
        self._until_next = 0.0
        self._epoch += 1
        self._clip_voices = []
        self.current_step = -1
        self.current_bar = -1

    def preview(self, track_index):
        if 0 <= track_index < len(self.tracks):
            tr = self.tracks[track_index]
            self._pending.append((tr.sample, tr.volume, track_index))

    def preview_pitched(self, track_index, semitones):
        if not (0 <= track_index < len(self.tracks)):
            return
        tr = self.tracks[track_index]
        try:
            data = self._pitched_sample(tr, semitones)
        except Exception:
            data = tr.sample
        self._pending.append((data, tr.volume, track_index))

    # ---------- offline render ----------
    def _process_effect_chain(self, buf, tr):
        if not tr.effects:
            return buf
        out = buf
        for fx in tr.effects:
            if not getattr(fx, "enabled", True):
                continue
            out = fx.process(out)
        return out

    def render_to_wav(self, path, bars=None, tail_seconds=1.0):
        loops = self.loop_bars
        if bars is None:
            bars = loops
        bars = max(1, int(bars))
        sps = SR * 60.0 / max(1, self.bpm) / 4.0
        total_steps = bars * STEPS
        total_samples = int(round(total_steps * sps)) + int(SR * tail_seconds)
        if total_samples <= 0:
            raise ValueError("Nothing to render.")

        n_tracks = len(self.tracks)
        track_dry = [np.zeros(total_samples, dtype=np.float32)
                     for _ in range(n_tracks)]
        clip_mix = np.zeros(total_samples, dtype=np.float32)
        solo = self.solo_active()

        for b in range(bars):
            bar_idx = b % loops
            for lane in self.lanes:                       # audio clips starting on this bar
                if lane.mute or (solo and not lane.solo):
                    continue
                for clip in lane.clips:
                    if clip.start != bar_idx:
                        continue
                    try:
                        data = self.prepare_clip(clip)
                    except Exception:
                        continue
                    pos = int(round(b * STEPS * sps))
                    n = min(int(round(clip.bars * STEPS * sps)), total_samples - pos)
                    if n > 0 and data.size:
                        clip_mix[pos:pos + n] += self._tile(data, n) * lane.volume
            p_indices = self.playlist[bar_idx] if bar_idx < len(self.playlist) else []
            if not p_indices:
                continue
            for s in range(STEPS):
                pos = int(round((b * STEPS + s) * sps))
                if pos >= total_samples:
                    break
                for pidx in p_indices:
                    if not (0 <= pidx < len(self.patterns)):
                        continue
                    pat = self.patterns[pidx]
                    abs_s = self._segment(bar_idx, pidx) * STEPS_PER_BAR + s
                    for ti, tr in enumerate(self.tracks):
                        if tr.mute or (solo and not tr.solo) or ti >= len(pat.steps):
                            continue
                        for semis, vel, length in step_notes_ex(pat.steps[ti][abs_s]):
                            try:
                                data = self._pitched_sample(tr, semis)
                            except Exception:
                                data = tr.sample
                            if data.size == 0:
                                continue
                            data = self._gate(data, length, sps)
                            gain = tr.volume * vel
                            end = min(total_samples, pos + data.size)
                            if end > pos:
                                track_dry[ti][pos:end] += data[:end - pos] * gain

        # Render with private copies of the effects so the live audio thread's
        # effect state is never touched (sharing it caused glitches while exporting)
        out = np.zeros(total_samples, dtype=np.float32)
        chunk = 1024
        for ti, tr in enumerate(self.tracks):
            buf = track_dry[ti]
            chain = [copy.deepcopy(fx) for fx in tr.effects
                     if getattr(fx, "enabled", True)]
            if chain:
                for fx in chain:
                    fx.reset()
                processed = np.empty_like(buf)
                for i in range(0, total_samples, chunk):
                    seg = buf[i:i + chunk]
                    for fx in chain:
                        seg = fx.process(seg)
                    processed[i:i + len(seg)] = seg
                buf = processed
            out += buf
        out += clip_mix

        out = np.tanh(out * self.master).astype(np.float32)
        sf.write(path, out, SR)
        return total_samples / float(SR)

    # ---------- note length ----------
    def _gate(self, data, length, sps=None):
        """Cut a sample off after `length` steps (length 1 = play it all)."""
        if length <= 1:
            return data
        if sps is None:
            sps = self.samples_per_step
        n = int(length * sps)
        if n >= data.size:
            return data
        out = data[:n].copy()
        fade = min(n, int(SR * 0.008))
        if fade > 0:
            out[-fade:] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)
        return out

    # ---------- audio thread ----------
    def _callback(self, outdata, frames, time_info, status):
        if status:
            self.xruns += 1
            if self.xruns <= 10:
                print(f"[audio] {status} (block of {frames} frames)", flush=True)
        n_tracks = len(self.tracks)
        track_out = [np.zeros(frames, dtype=np.float32) for _ in range(n_tracks)]
        clip_out = np.zeros(frames, dtype=np.float32)
        self._any_solo = self.solo_active()

        while self._pending:
            data, gain, ti = self._pending.popleft()
            if 0 <= ti < n_tracks:
                self._voices.append([data, 0, gain, ti])

        pos = 0
        while pos < frames:
            if self.playing:
                if self._until_next <= 0:
                    self._trigger(self._bar, self._step)
                    self.current_bar = self._bar
                    self.current_step = self._step
                    self._step += 1
                    if self._step >= STEPS:
                        self._step = 0
                        self._bar = (self._bar + 1) % self.loop_bars
                    self._until_next += self.samples_per_step
                n = max(1, min(frames - pos, int(np.ceil(self._until_next))))
            else:
                n = frames - pos
            self._render_tracks(track_out, pos, n)
            self._render_clips(clip_out, pos, n)
            if self.playing:
                self._until_next -= n
            pos += n

        self._render_preview(clip_out)
        out = clip_out
        any_solo = self._any_solo
        for ti in range(n_tracks):
            buf = track_out[ti]
            tr = self.tracks[ti]
            if tr.effects:
                for fx in tr.effects:
                    if getattr(fx, "enabled", True):
                        buf = fx.process(buf)
            if any_solo and not tr.solo:       # effects still ran, so their tails stay in step
                continue
            pk = float(np.abs(buf).max()) if buf.size else 0.0
            if pk > tr.peak:
                tr.peak = pk
            out += buf

        out = np.tanh(out * self.master)
        pk = float(np.abs(out).max()) if out.size else 0.0
        if pk > self.master_peak:
            self.master_peak = pk
        outdata[:] = out[:, None]

    def _trigger_clips(self, bar):
        """Start every audio clip that begins on this bar."""
        for lane in self.lanes:
            for clip in lane.clips:
                if clip.start != bar:
                    continue
                data = self.clip_data(clip)                  # loaded when the clip was placed
                if data is None or data.size == 0:
                    continue
                total = int(clip.bars * STEPS * self.samples_per_step)
                self._clip_voices.append([data, 0, total, lane, clip])

    def _render_clips(self, out, pos, n):
        """Mix the playing loops into out[pos:pos+n]; a loop restarts when the sample ends."""
        if not self._clip_voices:
            return
        fade_len = int(SR * 0.008)
        alive = []
        for v in self._clip_voices:
            data, idx, left, lane, clip = v
            if not (lane.alive and clip.alive):
                continue
            gain = 0.0 if (lane.mute or (self._any_solo and not lane.solo)) else lane.volume
            take = min(n, left)
            w = 0
            while w < take:
                c = min(take - w, data.size - idx)
                if gain > 0.0:
                    seg = data[idx:idx + c] * gain
                    pk = float(np.abs(seg).max()) if seg.size else 0.0
                    if pk > lane.peak:
                        lane.peak = pk
                    rem = left - w                         # samples left when this chunk starts
                    if rem - c < fade_len:                 # cut at the clip's end: tiny fade
                        ramp = (rem - np.arange(c, dtype=np.float32)) / float(fade_len)
                        seg = seg * np.minimum(1.0, ramp).astype(np.float32)
                    out[pos + w: pos + w + c] += seg
                w += c
                idx += c
                if idx >= data.size:
                    idx = 0
            v[1] = idx
            v[2] = left - take
            if v[2] > 0:
                alive.append(v)
        self._clip_voices = alive

    def _trigger(self, bar, step):
        if step == 0:
            self._trigger_clips(bar)
        if not (0 <= bar < self.bar_count):
            return
        for pidx in self.playlist[bar]:
            if not (0 <= pidx < len(self.patterns)):
                continue
            pat = self.patterns[pidx]
            abs_step = self._segment(bar, pidx) * STEPS_PER_BAR + step
            for ti, tr in enumerate(self.tracks):
                if tr.mute or ti >= len(pat.steps):
                    continue
                for semis, vel, length in step_notes_ex(pat.steps[ti][abs_step]):
                    try:
                        data = self._pitched_sample(tr, semis)
                    except Exception:
                        data = tr.sample
                    if data.size == 0:
                        continue
                    data = self._gate(data, length)
                    self._voices.append([data, 0, tr.volume * vel, ti])

    def _render_tracks(self, track_out, pos, n):
        alive = []
        n_tracks = len(track_out)
        for voice in self._voices:
            data, idx, gain, ti = voice
            chunk = data[idx: idx + n]
            if 0 <= ti < n_tracks:
                dest = track_out[ti]
                end = min(dest.size, pos + chunk.size)
                if end > pos:
                    dest[pos:end] += chunk[:end - pos] * gain
            voice[1] = idx + n
            if voice[1] < data.size:
                alive.append(voice)
        self._voices = alive