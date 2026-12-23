"""Pluggable AI TTS backend interface for PE Enhancements Voice Packs.

Default backend: `kokoro` (local open-source kokoro-onnx, runs fast on CPU / AMD systems,
supports weighted voice blending so all 47+ characters have distinct voices).

Additional backends:
  - `piper`: local Piper ONNX CLI
  - `openai`: OpenAI Audio Speech API (`gpt-4o-mini-tts` with personality instructions)
  - `gemini`: Google Gemini TTS API (with personality & emotion acting prompts)
  - `elevenlabs`: ElevenLabs API
  - `sapi`: built-in Windows SAPI5 (zero downloads; useful for instant offline smoke tests)
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Tuple

import numpy as np

from audio_fx import read_wav_bytes

KOKORO_MODEL_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx"
KOKORO_VOICES_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin"

EMOTION_SPEED_MULT = {
    "urgent_shouting": 1.08,
    "shocked_questioning": 1.05,
    "urgent": 1.04,
    "questioning": 1.01,
    "hesitant": 0.91,
    "neutral": 1.00,
}

EMOTION_ACTING_NOTE = {
    "urgent_shouting": "Deliver with urgent, alarmed intensity.",
    "shocked_questioning": "Deliver with startled disbelief and rising tension.",
    "urgent": "Deliver with quick, tense urgency.",
    "questioning": "Deliver with curious or skeptical questioning inflection.",
    "hesitant": "Deliver with hesitant, thoughtful pauses.",
    "neutral": "Deliver naturally in character.",
}


class TTSBackend(ABC):
    name: str = "base"

    @abstractmethod
    def synthesize(self, text: str, profile: dict, emotion: str = "neutral") -> Tuple[np.ndarray, int]:
        """Return (mono float32 samples in [-1, 1], sample_rate)."""


def _download_with_progress(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    print(f"[kokoro] Downloading {dest.name} from {url} ...")
    req = urllib.request.Request(url, headers={"User-Agent": "pe-voices/1.0"})
    with urllib.request.urlopen(req, timeout=120) as resp, tmp.open("wb") as out:
        total = int(resp.headers.get("Content-Length", "0") or "0")
        got = 0
        while True:
            chunk = resp.read(1024 * 256)
            if not chunk:
                break
            out.write(chunk)
            got += len(chunk)
            if total:
                pct = got * 100.0 / total
                print(f"\r  {dest.name}: {got / (1024 * 1024):.1f} / {total / (1024 * 1024):.1f} MB ({pct:.0f}%)", end="", flush=True)
    print()
    tmp.replace(dest)


class KokoroBackend(TTSBackend):
    name = "kokoro"

    def __init__(self, model_dir: Path | None = None):
        try:
            from kokoro_onnx import Kokoro  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "kokoro-onnx is not installed. Run: pip install kokoro-onnx onnxruntime numpy"
            ) from exc

        cache_dir = model_dir or (Path.home() / ".cache" / "pe-voices" / "kokoro")
        model_path = cache_dir / "kokoro-v1.0.onnx"
        voices_path = cache_dir / "voices-v1.0.bin"
        if not model_path.exists():
            _download_with_progress(KOKORO_MODEL_URL, model_path)
        if not voices_path.exists():
            _download_with_progress(KOKORO_VOICES_URL, voices_path)

        self._kokoro = Kokoro(str(model_path), str(voices_path))
        self._blend_cache: dict[str, np.ndarray] = {}

    def _resolve_voice(self, spec: str):
        if "+" not in spec and "*" not in spec:
            return spec.strip()
        if spec in self._blend_cache:
            return self._blend_cache[spec]
        total_w = 0.0
        blended = None
        for part in spec.split("+"):
            part = part.strip()
            if "*" in part:
                w_str, vname = part.split("*", 1)
                w = float(w_str.strip())
                vname = vname.strip()
            else:
                w = 1.0
                vname = part
            vec = self._kokoro.get_voice_style(vname)
            blended = vec * w if blended is None else blended + vec * w
            total_w += w
        if blended is not None and total_w > 0:
            blended = blended / total_w
        self._blend_cache[spec] = blended
        return blended

    def synthesize(self, text: str, profile: dict, emotion: str = "neutral") -> Tuple[np.ndarray, int]:
        voice_spec = profile.get("kokoro_voice", "am_michael")
        voice = self._resolve_voice(voice_spec)
        base_speed = float(profile.get("speed", 1.0))
        speed = max(0.65, min(1.45, base_speed * EMOTION_SPEED_MULT.get(emotion, 1.0)))
        samples, sr = self._kokoro.create(text, voice=voice, speed=speed, lang="en-us")
        return np.asarray(samples, dtype=np.float32), int(sr)


class PiperBackend(TTSBackend):
    name = "piper"

    def __init__(self, model_dir: Path | None = None):
        self.exe = shutil.which("piper")
        if not self.exe:
            raise RuntimeError("piper CLI not found on PATH. Install piper-tts or use --backend kokoro.")
        self.model_dir = model_dir or (Path.home() / ".cache" / "pe-voices" / "piper")

    def synthesize(self, text: str, profile: dict, emotion: str = "neutral") -> Tuple[np.ndarray, int]:
        voice_name = profile.get("piper_voice", "en_US-amy-medium")
        onnx = self.model_dir / f"{voice_name}.onnx"
        if not onnx.exists():
            raise FileNotFoundError(f"Piper voice model not found: {onnx}")
        speed = float(profile.get("speed", 1.0)) * EMOTION_SPEED_MULT.get(emotion, 1.0)
        length_scale = max(0.6, min(1.5, 1.0 / speed))
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
            wav_path = Path(tf.name)
        try:
            subprocess.run(
                [self.exe, "--model", str(onnx), "--length-scale", f"{length_scale:.2f}", "--output_file", str(wav_path)],
                input=text.encode("utf-8"),
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return read_wav_bytes(wav_path.read_bytes())
        finally:
            wav_path.unlink(missing_ok=True)


class OpenAIBackend(TTSBackend):
    name = "openai"

    def __init__(self, model: str = "gpt-4o-mini-tts"):
        self.api_key = os.environ.get("OPENAI_API_KEY", "").strip()
        if not self.api_key:
            raise RuntimeError("Set OPENAI_API_KEY environment variable to use --backend openai.")
        self.model = model

    def synthesize(self, text: str, profile: dict, emotion: str = "neutral") -> Tuple[np.ndarray, int]:
        style_base = profile.get("resolved_style") or profile.get("personality", "")
        instructions = f"{style_base} {EMOTION_ACTING_NOTE.get(emotion, '')}".strip()
        payload = json.dumps({
            "model": self.model,
            "voice": profile.get("openai_voice", "alloy"),
            "input": text,
            "instructions": instructions,
            "response_format": "wav",
            "speed": float(profile.get("speed", 1.0)),
        }).encode("utf-8")
        req = urllib.request.Request(
            "https://api.openai.com/v1/audio/speech",
            data=payload,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            return read_wav_bytes(resp.read())


def _load_env_key(*names: str) -> str:
    for n in names:
        val = os.environ.get(n, "").strip()
        if val:
            return val
    # Also check optional local .env files beside the script or in scratch/pe-voice-pack
    for candidate in (
        Path.cwd() / ".env",
        Path(__file__).resolve().parent / ".env",
        Path.home() / ".gemini" / "antigravity" / "scratch" / "pe-voice-pack" / ".env",
    ):
        if candidate.is_file():
            for raw in candidate.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k.strip() in names:
                    val = v.strip().strip('"').strip("'")
                    if val:
                        return val
    return ""


class GeminiBackend(TTSBackend):
    name = "gemini"

    def __init__(self, model: str = "gemini-3.8-flash-tts"):
        self.api_key = _load_env_key("GEMINI_API_KEY", "GOOGLE_API_KEY")
        if not self.api_key:
            raise RuntimeError(
                "No Gemini API key found. Set GEMINI_API_KEY (or put GEMINI_API_KEY=... in "
                "C:\\Users\\angel\\.gemini\\antigravity\\scratch\\pe-voice-pack\\.env)."
            )
        self.model = os.environ.get("PE_GEMINI_TTS_MODEL", model).strip() or model
        self.min_interval = float(os.environ.get("PE_GEMINI_INTERVAL", "0.4"))
        self._last_call = 0.0

    def synthesize(self, text: str, profile: dict, emotion: str = "neutral") -> Tuple[np.ndarray, int]:
        # Gemini 3.8 TTS Interactions API treats `text` strictly as a verbatim transcript
        # and reads acting/personality direction from `annotations[0].style` (speech_metadata).
        emotion_map = {
            "urgent_shouting": "urgently and loudly",
            "shocked_questioning": "with startled disbelief",
            "urgent": "with tense urgency",
            "questioning": "with questioning inflection",
            "hesitant": "hesitantly with natural pauses",
            "neutral": "naturally in character",
        }
        persona = (profile.get("resolved_style") or profile.get("personality") or "natural video-game voice actor").rstrip(".")
        timed_sec = profile.get("timed_sec")
        pacing = f"; brisk crisp pacing with no long pauses to fit within {timed_sec:.1f} seconds" if timed_sec else ""
        scene_style = (profile.get("scene_style") or "").strip().rstrip(".")
        if scene_style:
            style = f"{persona}; {scene_style}{pacing}"
        else:
            mood = emotion_map.get(emotion, "naturally in character")
            style = f"{persona}; delivered {mood}{pacing}"
        voice_name = profile.get("gemini_voice", "Kore")

        url = "https://generativelanguage.googleapis.com/v1beta/interactions"
        payload = json.dumps({
            "model": self.model,
            "store": False,
            "input": [{
                "type": "user_input",
                "content": [{
                    "type": "text",
                    "text": text,
                    "annotations": [{
                        "type": "speech_metadata",
                        "style": style,
                    }],
                }],
            }],
            "response_format": {"type": "audio"},
            "generation_config": {
                "speech_config": [{"voice": voice_name}],
            },
        }).encode("utf-8")

        wait = self.min_interval - (time.monotonic() - self._last_call)
        if wait > 0:
            time.sleep(wait)

        last_err: Exception | None = None
        for attempt in range(5):
            req = urllib.request.Request(
                url,
                data=payload,
                headers={
                    "x-goog-api-key": self.api_key,
                    "Content-Type": "application/json",
                },
            )
            try:
                self._last_call = time.monotonic()
                with urllib.request.urlopen(req, timeout=90) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as err:
                last_err = err
                if err.code in (429, 500, 503) and attempt < 4:
                    backoff = 4.0 * (2 ** attempt)
                    print(f"\n[gemini] HTTP {err.code}, retrying in {backoff:.0f}s...")
                    time.sleep(backoff)
                    continue
                detail = err.read().decode("utf-8", errors="replace")[:300]
                raise RuntimeError(f"Gemini API HTTP {err.code}: {detail}") from err
        else:
            raise RuntimeError(f"Gemini API failed after retries: {last_err}")

        # Extract base64 audio from Interactions API steps[].content[] (or fallback output_audio)
        audio_part = None
        for step in body.get("steps", []):
            if step.get("type") == "model_output":
                for item in step.get("content", []):
                    if item.get("type") == "audio" and item.get("data"):
                        audio_part = item
                        break
        if audio_part is None and isinstance(body.get("output_audio"), dict):
            audio_part = body["output_audio"]
        if not audio_part or not audio_part.get("data"):
            raise RuntimeError(f"Gemini Interactions response contained no audio: {str(body)[:300]}")

        raw = base64.b64decode(audio_part["data"])
        mime = (audio_part.get("mime_type") or "").lower()
        if "wav" in mime or raw[:4] == b"RIFF":
            return read_wav_bytes(raw)
        pcm = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        return pcm, 24000


class ElevenLabsBackend(TTSBackend):
    name = "elevenlabs"

    def __init__(self, model: str = "eleven_multilingual_v2"):
        self.api_key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
        if not self.api_key:
            raise RuntimeError("Set ELEVENLABS_API_KEY environment variable to use --backend elevenlabs.")
        self.model = model

    def synthesize(self, text: str, profile: dict, emotion: str = "neutral") -> Tuple[np.ndarray, int]:
        voice_id = profile.get("elevenlabs_voice", "EXAVITQu4vr4xnSDxMaL")
        url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}?output_format=pcm_24000"
        stability = 0.35 if emotion in ("urgent_shouting", "shocked_questioning") else 0.5
        payload = json.dumps({
            "text": text,
            "model_id": self.model,
            "voice_settings": {"stability": stability, "similarity_boost": 0.78},
        }).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"xi-api-key": self.api_key, "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read()
        pcm = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        return pcm, 24000


class WindowsSAPIBackend(TTSBackend):
    """Zero-dependency offline fallback using built-in Windows Speech Synthesis."""
    name = "sapi"

    def synthesize(self, text: str, profile: dict, emotion: str = "neutral") -> Tuple[np.ndarray, int]:
        speed = float(profile.get("speed", 1.0)) * EMOTION_SPEED_MULT.get(emotion, 1.0)
        rate = max(-6, min(6, int(round((speed - 1.0) * 10))))
        female = any(k in profile.get("kokoro_voice", "") for k in ("af_", "bf_"))
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
            wav_path = Path(tf.name)
        ps = (
            "Add-Type -AssemblyName System.Speech;"
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
            f"$want = '{'Female' if female else 'Male'}';"
            "$v = $s.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Gender -eq $want } | Select-Object -First 1;"
            "if ($v) { $s.SelectVoice($v.VoiceInfo.Name) };"
            f"$s.Rate = {rate};"
            f"$s.SetOutputToWaveFile('{str(wav_path)}');"
            "$s.Speak($env:PE_TTS_TEXT);"
            "$s.Dispose();"
        )
        env = os.environ.copy()
        env["PE_TTS_TEXT"] = text
        try:
            subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True, env=env)
            return read_wav_bytes(wav_path.read_bytes())
        finally:
            wav_path.unlink(missing_ok=True)


class EdgeTTSBackend(TTSBackend):
    """Free Microsoft Multilingual Neural voices via edge-tts + soundfile MP3 decoding."""
    name = "edge"

    def __init__(self):
        try:
            import edge_tts  # type: ignore  # noqa: F401
            import soundfile  # type: ignore  # noqa: F401
        except ImportError as exc:
            raise RuntimeError("Install edge-tts and soundfile: pip install edge-tts soundfile") from exc

    async def _fetch_mp3(self, text: str, voice: str, rate: str) -> bytes:
        import edge_tts  # type: ignore
        comm = edge_tts.Communicate(text, voice=voice, rate=rate)
        chunks = bytearray()
        async for chunk in comm.stream():
            if chunk.get("type") == "audio":
                chunks.extend(chunk["data"])
        return bytes(chunks)

    def synthesize(self, text: str, profile: dict, emotion: str = "neutral") -> Tuple[np.ndarray, int]:
        import soundfile as sf  # type: ignore
        voice = profile.get("edge_voice", "en-US-AndrewMultilingualNeural")
        speed = float(profile.get("speed", 1.0)) * EMOTION_SPEED_MULT.get(emotion, 1.0)
        pct = max(-35, min(40, int(round((speed - 1.0) * 100))))
        rate = f"{pct:+d}%"
        mp3_bytes = asyncio.run(self._fetch_mp3(text, voice, rate))
        if not mp3_bytes:
            raise RuntimeError(f"edge-tts returned empty audio for voice {voice}")
        samples, sr = sf.read(io.BytesIO(mp3_bytes), dtype="float32")
        if samples.ndim > 1:
            samples = samples.mean(axis=1)
        return np.asarray(samples, dtype=np.float32), int(sr)


def create_backend(name: str, model_dir: Path | None = None) -> TTSBackend:
    n = name.lower().strip()
    if n == "kokoro":
        return KokoroBackend(model_dir=model_dir)
    if n == "edge":
        return EdgeTTSBackend()
    if n == "piper":
        return PiperBackend(model_dir=model_dir)
    if n == "openai":
        return OpenAIBackend()
    if n == "gemini":
        return GeminiBackend()
    if n == "elevenlabs":
        return ElevenLabsBackend()
    if n == "sapi":
        return WindowsSAPIBackend()
    raise ValueError(f"Unknown TTS backend: {name!r}")
