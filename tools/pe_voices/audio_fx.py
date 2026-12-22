"""Pure-Python / NumPy audio DSP post-processing and WAV encoding (PCM16 + IMA ADPCM).

Zero external binaries (no ffmpeg required). All outputs are standard RIFF WAV files
natively decoded by SDL3's SDL_LoadWAV_IO inside pe_voices.
"""
from __future__ import annotations

import io
import math
import struct
import wave
from typing import Tuple

import numpy as np


def to_mono_float32(samples: np.ndarray) -> np.ndarray:
    arr = np.asarray(samples)
    if arr.ndim == 2:
        arr = arr.mean(axis=1)
    if np.issubdtype(arr.dtype, np.integer):
        arr = arr.astype(np.float32) / 32768.0
    else:
        arr = arr.astype(np.float32)
    return np.clip(arr, -1.0, 1.0)


def read_wav_bytes(data: bytes) -> Tuple[np.ndarray, int]:
    with wave.open(io.BytesIO(data), "rb") as w:
        sr = w.getframerate()
        ch = w.getnchannels()
        sw = w.getsampwidth()
        raw = w.readframes(w.getnframes())
    if sw == 2:
        pcm = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif sw == 1:
        pcm = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise ValueError(f"Unsupported WAV sample width: {sw}")
    if ch > 1:
        pcm = pcm.reshape(-1, ch).mean(axis=1)
    return pcm, sr


def trim_silence(x: np.ndarray, sr: int, threshold: float = 0.002, pad_ms: float = 100.0) -> np.ndarray:
    if x.size == 0:
        return x
    above = np.flatnonzero(np.abs(x) > threshold)
    if above.size == 0:
        return x
    pad = int(sr * pad_ms / 1000.0)
    start = max(0, int(above[0]) - pad)
    end = min(x.size, int(above[-1]) + pad + 1)
    return x[start:end]


def _biquad(x: np.ndarray, b0: float, b1: float, b2: float, a1: float, a2: float) -> np.ndarray:
    """Direct-Form II transposed biquad filter (pure NumPy fallback if scipy absent)."""
    try:
        from scipy.signal import lfilter  # type: ignore
        return lfilter([b0, b1, b2], [1.0, a1, a2], x).astype(np.float32)
    except Exception:
        out = np.empty_like(x, dtype=np.float32)
        z1 = 0.0
        z2 = 0.0
        for i in range(x.size):
            xi = float(x[i])
            yi = b0 * xi + z1
            z1 = b1 * xi - a1 * yi + z2
            z2 = b2 * xi - a2 * yi
            out[i] = yi
        return out


def _highpass(x: np.ndarray, sr: int, fc: float, q: float = 0.707) -> np.ndarray:
    w0 = 2.0 * math.pi * fc / sr
    c = math.cos(w0)
    alpha = math.sin(w0) / (2.0 * q)
    a0 = 1.0 + alpha
    return _biquad(x, ((1.0 + c) / 2.0) / a0, (-(1.0 + c)) / a0, ((1.0 + c) / 2.0) / a0, (-2.0 * c) / a0, (1.0 - alpha) / a0)


def _lowpass(x: np.ndarray, sr: int, fc: float, q: float = 0.707) -> np.ndarray:
    w0 = 2.0 * math.pi * fc / sr
    c = math.cos(w0)
    alpha = math.sin(w0) / (2.0 * q)
    a0 = 1.0 + alpha
    return _biquad(x, ((1.0 - c) / 2.0) / a0, (1.0 - c) / a0, ((1.0 - c) / 2.0) / a0, (-2.0 * c) / a0, (1.0 - alpha) / a0)


def _ola_time_stretch(x: np.ndarray, rate: float, sr: int) -> np.ndarray:
    """Simple Hann overlap-add time stretch (rate > 1 = shorter, rate < 1 = longer)."""
    if abs(rate - 1.0) < 1e-3 or x.size < 256:
        return x
    win = max(256, int(sr * 0.032))
    if win % 2:
        win += 1
    hop_s = win // 4
    hop_a = max(1, int(round(hop_s * rate)))
    window = np.hanning(win).astype(np.float32)

    n_frames = max(1, (x.size - win) // hop_a + 1)
    out_len = (n_frames - 1) * hop_s + win
    out = np.zeros(out_len, dtype=np.float32)
    norm = np.zeros(out_len, dtype=np.float32)
    for k in range(n_frames):
        src_i = k * hop_a
        dst_i = k * hop_s
        frame = x[src_i:src_i + win]
        if frame.size < win:
            frame = np.pad(frame, (0, win - frame.size))
        out[dst_i:dst_i + win] += frame * window
        norm[dst_i:dst_i + win] += window * window
    mask = norm > 1e-6
    out[mask] /= norm[mask]
    return out


def pitch_shift(x: np.ndarray, sr: int, semitones: float) -> np.ndarray:
    """Shift pitch by `semitones` while approximately preserving duration."""
    if abs(semitones) < 0.05 or x.size < 512:
        return x
    factor = 2.0 ** (semitones / 12.0)
    # Time-stretch first, then resample back to original length
    stretched = _ola_time_stretch(x, 1.0 / factor, sr)
    n_out = max(1, int(round(stretched.size / factor)))
    idx = np.linspace(0.0, stretched.size - 1, n_out, dtype=np.float32)
    return np.interp(idx, np.arange(stretched.size, dtype=np.float32), stretched).astype(np.float32)


def _add_warm_reverb(x: np.ndarray, sr: int, taps: list[tuple[float, float]], lp_hz: float = 2800.0, tail_ms: float = 350.0) -> np.ndarray:
    """Apply warm, low-pass damped reverb tails so ambience never sounds metallic."""
    tail = int(sr * tail_ms / 1000.0)
    wet_src = _lowpass(x, sr, lp_hz)
    out = np.zeros(x.size + tail, dtype=np.float32)
    out[:x.size] += x
    for delay_ms, gain in taps:
        d = int(sr * delay_ms / 1000.0)
        if 0 < d < out.size:
            end = min(out.size, d + wet_src.size)
            out[d:end] += wet_src[:end - d] * gain
    return out


def compress_pauses(x: np.ndarray, sr: int, threshold: float = 0.014, max_pause_ms: float = 55.0) -> np.ndarray:
    """Losslessly shorten long internal silent pauses with smooth crossfades (zero pitch/timbre distortion)."""
    if x.size < sr * 0.3:
        return x
    win = max(64, int(sr * 0.010))
    n_frames = x.size // win
    if n_frames < 8:
        return x
    rms = np.sqrt(np.mean(x[:n_frames * win].reshape(n_frames, win) ** 2, axis=1))
    silent = rms < threshold
    max_keep = max(2, int(round(max_pause_ms / 10.0)))
    fade = min(win, int(sr * 0.008))

    chunks: list[np.ndarray] = []
    i = 0
    while i < n_frames:
        if not silent[i]:
            j = i
            while j < n_frames and not silent[j]:
                j += 1
            chunks.append(x[i * win:j * win])
            i = j
        else:
            j = i
            while j < n_frames and silent[j]:
                j += 1
            run = j - i
            if run <= max_keep:
                chunks.append(x[i * win:j * win])
            else:
                half = max_keep // 2
                left = x[i * win:(i + half) * win]
                right = x[(j - (max_keep - half)) * win:j * win]
                if left.size >= fade and right.size >= fade and fade > 1:
                    ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
                    joined = np.concatenate([
                        left[:-fade],
                        left[-fade:] * (1.0 - ramp) + right[:fade] * ramp,
                        right[fade:],
                    ])
                    chunks.append(joined)
                else:
                    chunks.append(np.concatenate([left, right]))
            i = j
    if n_frames * win < x.size:
        chunks.append(x[n_frames * win:])
    return np.concatenate(chunks).astype(np.float32) if chunks else x


def wsola_speedup(x: np.ndarray, sr: int, rate: float) -> np.ndarray:
    """Phase-locked WSOLA time-scale modification (rate > 1.0 speeds up while preserving pitch cleanly)."""
    if rate <= 1.02 or x.size < 1024:
        return x
    win = max(256, int(sr * 0.028))  # 28ms window (~2-4 vocal pitch periods)
    if win % 2:
        win += 1
    hop_s = win // 2
    hop_a = int(round(hop_s * rate))
    search = max(32, int(sr * 0.009))  # ±9ms phase-lock search radius
    window = np.hanning(win).astype(np.float32)

    out_est = int(math.ceil(x.size / rate)) + win * 2
    out = np.zeros(out_est, dtype=np.float32)
    norm = np.zeros(out_est, dtype=np.float32)

    # First frame at 0
    out[:win] += x[:win] * window
    norm[:win] += window
    prev_src = 0
    dst = hop_s
    k = 1

    while True:
        target_src = int(round(k * hop_a))
        if target_src + win >= x.size:
            break
        # Reference continuation from previous frame's natural successor
        ref_start = prev_src + hop_s
        ref_end = min(x.size, ref_start + hop_s)
        ref = x[ref_start:ref_end]
        best_src = target_src
        if ref.size >= 64:
            lo = max(0, target_src - search)
            hi = min(x.size - win, target_src + search)
            if hi > lo:
                r_norm = float(np.linalg.norm(ref)) + 1e-8
                best_corr = -1e9
                # Stride by 2 samples for fast, smooth phase alignment
                for cand in range(lo, hi + 1, 2):
                    seg = x[cand:cand + ref.size]
                    c_val = float(np.dot(ref, seg)) / (r_norm * (float(np.linalg.norm(seg)) + 1e-8))
                    if c_val > best_corr:
                        best_corr = c_val
                        best_src = cand
        if dst + win > out.size:
            pad_extra = dst + win - out.size + win
            out = np.pad(out, (0, pad_extra))
            norm = np.pad(norm, (0, pad_extra))
        out[dst:dst + win] += x[best_src:best_src + win] * window
        norm[dst:dst + win] += window
        prev_src = best_src
        dst += hop_s
        k += 1

    end = dst + hop_s
    out = out[:end]
    norm = norm[:end]
    mask = norm > 1e-5
    out[mask] /= norm[mask]
    return out.astype(np.float32)


def fit_to_duration(x: np.ndarray, sr: int, max_sec: float) -> np.ndarray:
    """Fit an auto-timed cutscene clip into `max_sec` cleanly: first compress dead pauses,
    then apply gentle pitch-preserving WSOLA speedup only if still needed."""
    if max_sec <= 0.3 or x.size == 0:
        return x
    target_sec = max(0.35, max_sec - 0.08)
    y = trim_silence(x, sr, threshold=0.004, pad_ms=25.0)
    if y.size / sr <= target_sec:
        return y
    y = compress_pauses(y, sr, threshold=0.015, max_pause_ms=45.0)
    cur_sec = y.size / sr
    if cur_sec <= target_sec:
        return y
    rate = min(1.65, cur_sec / target_sec)
    y = wsola_speedup(y, sr, rate)
    return trim_silence(y, sr, threshold=0.003, pad_ms=25.0)


def apply_fx(x: np.ndarray, sr: int, fx: str, pitch_semitones: float = 0.0, max_duration_sec: float | None = None) -> np.ndarray:
    y = to_mono_float32(x)
    # Note: Naive time-domain pitch shifting creates robotic comb-filtering, so we only
    # apply subtle resampling when pitch_semitones is explicitly large (e.g., Parrot).
    if abs(pitch_semitones) >= 2.5:
        y = pitch_shift(y, sr, pitch_semitones)

    if max_duration_sec and max_duration_sec > 0:
        y = fit_to_duration(y, sr, float(max_duration_sec))

    fx = (fx or "none").lower()
    if fx == "phone":
        y = _highpass(y, sr, 300.0)
        y = _lowpass(y, sr, 3400.0)
        y = np.tanh(y * 1.2) / 1.08
    elif fx == "radio":
        y = _highpass(y, sr, 420.0)
        y = _lowpass(y, sr, 3000.0)
        rng = np.random.default_rng(1998)
        noise = rng.normal(0.0, 0.004, size=y.size).astype(np.float32)
        y = np.tanh((y + noise) * 1.35) / 1.15
    elif fx == "ethereal":
        # Warm, subtle cathedral sheen for Eve (low-pass damped, never metallic)
        taps = [(37.0, 0.14), (79.0, 0.11), (139.0, 0.08), (223.0, 0.05)]
        y = _add_warm_reverb(y, sr, taps, lp_hz=2400.0, tail_ms=180.0 if max_duration_sec else 340.0)
    elif fx == "ghost":
        # Soft distant whisper echo for Maya
        y = _highpass(y, sr, 180.0)
        taps = [(53.0, 0.18), (137.0, 0.13), (241.0, 0.08)]
        y = _add_warm_reverb(y, sr, taps, lp_hz=2000.0, tail_ms=200.0 if max_duration_sec else 380.0)
    elif fx == "hall":
        # Subtle warm Carnegie Hall stage ambience
        taps = [(43.0, 0.11), (97.0, 0.08), (173.0, 0.05)]
        y = _add_warm_reverb(y, sr, taps, lp_hz=2600.0, tail_ms=140.0 if max_duration_sec else 280.0)
    elif fx == "precinct":
        taps = [(19.0, 0.06), (41.0, 0.035)]
        y = _add_warm_reverb(y, sr, taps, lp_hz=2600.0, tail_ms=100.0 if max_duration_sec else 140.0)
    elif fx == "hospital":
        taps = [(23.0, 0.09), (53.0, 0.06), (97.0, 0.035)]
        y = _add_warm_reverb(y, sr, taps, lp_hz=3100.0, tail_ms=140.0 if max_duration_sec else 200.0)
    elif fx == "sewer":
        taps = [(31.0, 0.13), (73.0, 0.095), (137.0, 0.065), (229.0, 0.04)]
        y = _add_warm_reverb(y, sr, taps, lp_hz=2000.0, tail_ms=180.0 if max_duration_sec else 320.0)
    elif fx == "museum":
        taps = [(43.0, 0.11), (97.0, 0.08), (167.0, 0.055), (251.0, 0.035)]
        y = _add_warm_reverb(y, sr, taps, lp_hz=2300.0, tail_ms=180.0 if max_duration_sec else 340.0)
    elif fx == "tower":
        taps = [(47.0, 0.12), (107.0, 0.085), (181.0, 0.06), (271.0, 0.035)]
        y = _add_warm_reverb(y, sr, taps, lp_hz=2200.0, tail_ms=200.0 if max_duration_sec else 360.0)

    if not max_duration_sec:
        y = trim_silence(y, sr)
    return normalize(y)


def normalize(x: np.ndarray, target_rms: float = 0.16, peak_limit: float = 0.92) -> np.ndarray:
    if x.size == 0:
        return x
    rms = float(np.sqrt(np.mean(x * x)))
    if rms > 1e-5:
        gain = min(target_rms / rms, 4.0)
        x = x * gain
    peak = float(np.max(np.abs(x)))
    if peak > peak_limit:
        x = x * (peak_limit / peak)
    return np.clip(x, -1.0, 1.0).astype(np.float32)


def encode_pcm16_wav(samples: np.ndarray, sr: int) -> bytes:
    pcm16 = np.clip(np.round(samples * 32767.0), -32768, 32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm16.tobytes())
    return buf.getvalue()


# Standard IMA ADPCM tables (RIFF WAVE_FORMAT_DVI_ADPCM, format tag 0x0011)
_IMA_INDEX_TABLE = (-1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8)
_IMA_STEP_TABLE = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31,
    34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143,
    157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544,
    598, 658, 724, 796, 876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878,
    2066, 2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358, 5894,
    6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818,
    18500, 20350, 22385, 24623, 27086, 29794, 32767,
)


def encode_ima_adpcm_wav(samples: np.ndarray, sr: int, block_align: int = 256) -> bytes:
    """Encode mono float32 audio as standard Microsoft 4-bit IMA ADPCM WAV (~4x smaller).
    Natively decoded by SDL3's SDL_LoadWAV_IO."""
    pcm = np.clip(np.round(samples * 32767.0), -32768, 32767).astype(np.int32)
    samples_per_block = (block_align - 4) * 2 + 1
    total_samples = int(pcm.size)
    if total_samples == 0:
        return encode_pcm16_wav(samples, sr)

    pad = (-total_samples) % samples_per_block
    if pad:
        pcm = np.pad(pcm, (0, pad), mode="constant")

    out = bytearray()
    step_idx = 0
    for start in range(0, pcm.size, samples_per_block):
        block = pcm[start:start + samples_per_block]
        predictor = int(block[0])
        out.extend(struct.pack("<hBB", predictor, step_idx, 0))
        nibbles = bytearray()
        for k in range(1, samples_per_block):
            s = int(block[k])
            diff = s - predictor
            sign = 8 if diff < 0 else 0
            if diff < 0:
                diff = -diff
            step = _IMA_STEP_TABLE[step_idx]
            delta = 0
            vpdiff = step >> 3
            if diff >= step:
                delta |= 4
                diff -= step
                vpdiff += step
            step >>= 1
            if diff >= step:
                delta |= 2
                diff -= step
                vpdiff += step
            step >>= 1
            if diff >= step:
                delta |= 1
                vpdiff += step
            if sign:
                predictor -= vpdiff
            else:
                predictor += vpdiff
            if predictor > 32767:
                predictor = 32767
            elif predictor < -32768:
                predictor = -32768
            code = delta | sign
            step_idx += _IMA_INDEX_TABLE[code]
            if step_idx < 0:
                step_idx = 0
            elif step_idx > 88:
                step_idx = 88
            nibbles.append(code)
        for j in range(0, len(nibbles), 2):
            out.append((nibbles[j] & 0x0F) | ((nibbles[j + 1] & 0x0F) << 4))

    data_bytes = bytes(out)
    bytes_per_sec = int(round(sr * block_align / samples_per_block))
    fmt_chunk = struct.pack(
        "<HHIIHHHH",
        0x0011,             # WAVE_FORMAT_DVI_ADPCM
        1,                  # mono
        sr,
        bytes_per_sec,
        block_align,
        4,                  # bits per sample
        2,                  # cbSize
        samples_per_block,
    )
    fact_chunk = struct.pack("<I", total_samples)
    riff_size = 4 + (8 + len(fmt_chunk)) + (8 + len(fact_chunk)) + (8 + len(data_bytes))
    header = (
        b"RIFF" + struct.pack("<I", riff_size) + b"WAVE"
        + b"fmt " + struct.pack("<I", len(fmt_chunk)) + fmt_chunk
        + b"fact" + struct.pack("<I", len(fact_chunk)) + fact_chunk
        + b"data" + struct.pack("<I", len(data_bytes))
    )
    return header + data_bytes


def encode_wav(samples: np.ndarray, sr: int, codec: str = "pcm16") -> bytes:
    if codec == "adpcm":
        return encode_ima_adpcm_wav(samples, sr)
    return encode_pcm16_wav(samples, sr)
