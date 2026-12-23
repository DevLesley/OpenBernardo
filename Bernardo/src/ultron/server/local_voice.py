"""Offline-first local voice engine (TTS with Ultron DSP + faster-whisper STT)."""

from __future__ import annotations

import array
import io
import logging
import math
import os
import platform
import subprocess
import sys
import tempfile
import threading
import wave
from pathlib import Path
from typing import Any

_IS_WINDOWS = platform.system() == "Windows"
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

_kokoro_pipeline: Any = None
_kokoro_failed = False
_kokoro_lock = threading.Lock()

_whisper_model: Any = None
_whisper_model_name: str | None = None
_whisper_failed = False
_whisper_lock = threading.Lock()

_TTS_POWERSHELL_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$text = [System.IO.File]::ReadAllText($env:BERNARDO_TTS_IN, [System.Text.Encoding]::UTF8)
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
  $voices = $synth.GetInstalledVoices() | Where-Object { $_.Enabled }
  $pref = $env:BERNARDO_TTS_VOICE
  $chosen = $null
  if ($pref) {
    $chosen = $voices | Where-Object { $_.VoiceInfo.Name -like "*$pref*" } | Select-Object -First 1
  }
  if (-not $chosen) {
    $ptBrMale = $voices | Where-Object { $_.VoiceInfo.Culture.Name -eq 'pt-BR' -and $_.VoiceInfo.Gender -eq 'Male' } | Select-Object -First 1
    $ptBrAny  = $voices | Where-Object { $_.VoiceInfo.Culture.Name -eq 'pt-BR' } | Select-Object -First 1
    $ptMale   = $voices | Where-Object { $_.VoiceInfo.Culture.Name -like 'pt*' -and $_.VoiceInfo.Gender -eq 'Male' } | Select-Object -First 1
    $ptAny    = $voices | Where-Object { $_.VoiceInfo.Culture.Name -like 'pt*' } | Select-Object -First 1
    $chosen = @($ptBrMale, $ptBrAny, $ptMale, $ptAny) | Where-Object { $_ -ne $null } | Select-Object -First 1
  }
  if ($chosen) {
    $synth.SelectVoice($chosen.VoiceInfo.Name)
    Write-Output ($chosen.VoiceInfo.Gender.ToString())
  } else {
    Write-Output "Unknown"
  }
  $rate = 0
  if ($env:BERNARDO_TTS_RATE) {
    [void][int]::TryParse($env:BERNARDO_TTS_RATE, [ref]$rate)
  }
  $synth.Rate = [Math]::Max(-10, [Math]::Min(10, $rate))
  $synth.Volume = 100
  $synth.SetOutputToWaveFile($env:BERNARDO_TTS_OUT)
  $synth.Speak($text)
} finally {
  $synth.Dispose()
}
"""


def _read_pcm16_mono(wav_bytes: bytes) -> tuple[array.array, int]:
    """Read a WAV buffer and return (mono 16-bit PCM array, sample_rate)."""
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        rate = wf.getframerate()
        raw = wf.readframes(wf.getnframes())

    if sampwidth != 2:
        raise ValueError(f"Unsupported WAV sample width: {sampwidth * 8}-bit")

    samples = array.array("h")
    samples.frombytes(raw)
    if sys.byteorder != "little":
        samples.byteswap()

    if channels == 1:
        return samples, rate

    mono = array.array("h", [0] * (len(samples) // channels))
    for i in range(len(mono)):
        total = 0
        base = i * channels
        for ch in range(channels):
            total += samples[base + ch]
        mono[i] = int(total / channels)
    return mono, rate


def _write_pcm16_mono(samples: array.array, rate: int) -> bytes:
    """Serialize mono 16-bit PCM samples to a standard WAV byte string."""
    out_samples = array.array("h", samples)
    if sys.byteorder != "little":
        out_samples.byteswap()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(out_samples.tobytes())
    return buf.getvalue()


def apply_ultron_fx(wav_bytes: bytes, *, gender: str = "Unknown") -> bytes:
    """Apply a clean, deep metallic Ultron filter to 16-bit PCM WAV bytes.

    Uses pure Python stdlib so it works 100% offline without ffmpeg or numpy:
    1. Smooth pitch lowering via linear resampling.
    2. Subtle dual-tap resonant metallic slapback (damped so consonants stay clear).
    3. Gentle body saturation + soft limiter to prevent clipping.
    """
    samples, rate = _read_pcm16_mono(wav_bytes)
    n = len(samples)
    if n < 16 or rate <= 0:
        return wav_bytes

    g = gender.strip().lower()
    if g == "male":
        pitch = 0.90
        wet_1, wet_2 = 0.19, -0.13
    elif g == "female":
        pitch = 0.82
        wet_1, wet_2 = 0.16, -0.11
    else:
        pitch = 0.87
        wet_1, wet_2 = 0.18, -0.12

    # 1. Pitch drop via linear interpolation (output length slightly longer)
    out_len = max(1, int(n / pitch))
    pitched = [0.0] * out_len
    last_idx = n - 1
    for i in range(out_len):
        src = i * pitch
        idx = int(src)
        if idx >= last_idx:
            pitched[i] = samples[last_idx] / 32768.0
        else:
            frac = src - idx
            s0 = samples[idx]
            s1 = samples[idx + 1]
            pitched[i] = (s0 + (s1 - s0) * frac) / 32768.0

    # 2. Dual-tap short metallic resonance + gentle damping
    d1 = max(1, int(rate * 0.013))  # ~13 ms
    d2 = max(2, int(rate * 0.029))  # ~29 ms
    tail_pad = int(rate * 0.06)
    total_len = out_len + tail_pad
    fx = [0.0] * total_len

    prev_fb = 0.0
    for i in range(total_len):
        dry = pitched[i] if i < out_len else 0.0
        tap1 = pitched[i - d1] if 0 <= i - d1 < out_len else 0.0
        tap2 = pitched[i - d2] if 0 <= i - d2 < out_len else 0.0
        # Slight low-pass on the echo taps so sibilants don't hiss
        echo = tap1 * wet_1 + tap2 * wet_2
        damped = 0.65 * echo + 0.35 * prev_fb
        prev_fb = damped
        fx[i] = dry * 0.88 + damped

    # 3. Gentle warm saturation + normalization to ~ -1.5 dBFS
    peak = max((abs(x) for x in fx), default=0.0)
    if peak < 1e-4:
        return wav_bytes
    drive = 1.25 / max(peak, 0.35)
    out = array.array("h", [0] * total_len)
    scale = 0.85 / math.tanh(1.25)
    for i, x in enumerate(fx):
        y = math.tanh(x * drive) * scale
        iv = int(round(y * 32767.0))
        if iv > 32767:
            iv = 32767
        elif iv < -32768:
            iv = -32768
        out[i] = iv

    return _write_pcm16_mono(out, rate)


def _try_kokoro(text: str, voice_id: str | None, speed: float) -> tuple[bytes, str] | None:
    """Use local Kokoro neural TTS if already installed (never downloads)."""
    global _kokoro_pipeline, _kokoro_failed
    if _kokoro_failed:
        return None
    with _kokoro_lock:
        if _kokoro_failed:
            return None
        try:
            import numpy as np  # type: ignore[import-not-found]
            if _kokoro_pipeline is None:
                from kokoro import KPipeline  # type: ignore[import-not-found]
                # 'p' = Brazilian Portuguese in Kokoro
                _kokoro_pipeline = KPipeline(lang_code="p")
            voice = voice_id or "pm_alex"
            chunks = []
            for _, _, audio in _kokoro_pipeline(text, voice=voice, speed=speed):
                if audio is not None and len(audio) > 0:
                    chunks.append(np.asarray(audio, dtype=np.float32))
            if not chunks:
                return None
            pcm = np.clip(np.concatenate(chunks), -1.0, 1.0)
            arr = array.array("h", (pcm * 32767.0).astype(np.int16).tolist())
            return _write_pcm16_mono(arr, 24000), "Unknown"
        except Exception as exc:
            logging.info("Kokoro TTS local indisponível (%s); usando SAPI5.", exc)
            _kokoro_failed = True
            return None


def _synthesize_sapi5(
    text: str,
    *,
    rate: int = 0,
    voice_hint: str = "",
) -> tuple[bytes, str]:
    """Synthesize speech offline via Windows System.Speech (SAPI5)."""
    if not _IS_WINDOWS:
        raise RuntimeError("TTS local (SAPI5) disponível apenas no Windows.")

    in_path: Path | None = None
    out_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", suffix=".txt", delete=False
        ) as f_in:
            f_in.write(text)
            in_path = Path(f_in.name)

        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f_out:
            out_path = Path(f_out.name)

        env = os.environ.copy()
        env["BERNARDO_TTS_IN"] = str(in_path)
        env["BERNARDO_TTS_OUT"] = str(out_path)
        env["BERNARDO_TTS_RATE"] = str(max(-10, min(10, int(rate))))
        env["BERNARDO_TTS_VOICE"] = voice_hint

        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                _TTS_POWERSHELL_SCRIPT,
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            shell=False,
            creationflags=_CREATE_NO_WINDOW,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"SAPI5 falhou: {detail[:240]}")

        wav_bytes = out_path.read_bytes()
        if len(wav_bytes) < 64:
            raise RuntimeError("SAPI5 gerou um arquivo de áudio vazio.")
        gender = (proc.stdout.strip().splitlines() or ["Unknown"])[-1].strip()
        return wav_bytes, gender
    finally:
        for p in (in_path, out_path):
            if p is not None:
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass


def _speed_to_sapi_rate(speed: float, ultron_fx: bool) -> int:
    # Compensate slightly for the 0.87x pitch-drop resample so Ultron keeps crisp pacing.
    base = 1 if ultron_fx else 0
    delta = round((speed - 1.0) * 5.0)
    return max(-6, min(6, base + delta))


def _try_optional_online_edge_tts(text: str) -> bytes | None:
    """Opt-in only (BERNARDO_ONLINE_TTS=1). Never called in default offline mode."""
    if os.environ.get("BERNARDO_ONLINE_TTS") != "1":
        return None
    try:
        import asyncio
        import edge_tts  # type: ignore[import-not-found]

        voice = os.environ.get("BERNARDO_EDGE_VOICE", "pt-BR-AntonioNeural")

        async def _run() -> bytes:
            communicate = edge_tts.Communicate(text, voice)
            buf = bytearray()
            async for chunk in communicate.stream():
                if chunk.get("type") == "audio":
                    buf.extend(chunk["data"])
            return bytes(buf)

        return asyncio.run(_run())
    except Exception as exc:
        logging.warning("edge-tts opcional falhou (%s); usando voz offline.", exc)
        return None


def synthesize(
    text: str,
    *,
    ultron_fx: bool = True,
    voice_id: str | None = None,
    speed: float = 1.05,
) -> tuple[bytes, str]:
    """Synthesize speech 100% offline. Returns (audio_bytes, media_type)."""
    cleaned = " ".join((text or "").split())[:1500]
    if not cleaned:
        raise ValueError("Texto vazio para síntese de voz.")

    online_mp3 = _try_optional_online_edge_tts(cleaned)
    if online_mp3:
        return online_mp3, "audio/mpeg"

    kokoro_res = _try_kokoro(cleaned, voice_id=voice_id, speed=speed)
    if kokoro_res is not None:
        wav_bytes, gender = kokoro_res
        if ultron_fx:
            wav_bytes = apply_ultron_fx(wav_bytes, gender=gender)
        return wav_bytes, "audio/wav"

    rate = _speed_to_sapi_rate(speed, ultron_fx=ultron_fx)
    voice_hint = ""
    if voice_id and not voice_id.startswith(("bm_", "bf_", "am_", "af_", "pm_", "pf_")):
        voice_hint = voice_id
    wav_bytes, gender = _synthesize_sapi5(cleaned, rate=rate, voice_hint=voice_hint)
    if ultron_fx:
        wav_bytes = apply_ultron_fx(wav_bytes, gender=gender)
    return wav_bytes, "audio/wav"


def _load_whisper() -> Any:
    global _whisper_model, _whisper_model_name, _whisper_failed
    if _whisper_failed:
        return None
    with _whisper_lock:
        if _whisper_model is not None:
            return _whisper_model
        if _whisper_failed:
            return None
        try:
            from faster_whisper import WhisperModel  # type: ignore[import-not-found]
        except ImportError:
            _whisper_failed = True
            return None

        preferred = os.environ.get("BERNARDO_WHISPER_MODEL", "").strip()
        candidates = [c for c in (preferred, "base", "tiny") if c]
        for name in candidates:
            try:
                _whisper_model = WhisperModel(
                    name, device="cpu", compute_type="int8", local_files_only=True
                )
                _whisper_model_name = name
                logging.info("Whisper offline carregado: %s", name)
                return _whisper_model
            except Exception:
                continue
        logging.info("Nenhum modelo faster-whisper local encontrado em cache.")
        return None


def transcribe(
    audio_bytes: bytes,
    filename: str = "recording.webm",
    language: str | None = "pt",
) -> dict[str, Any]:
    """Transcribe audio locally using cached faster-whisper (100% offline)."""
    model = _load_whisper()
    if model is None:
        raise RuntimeError(
            "Whisper local ainda não está disponível offline. Use o reconhecimento do navegador ou baixe os modelos uma vez."
        )
    suffix = Path(filename or "recording.webm").suffix.lower()
    if suffix not in {".webm", ".wav", ".ogg", ".mp3", ".m4a", ".mp4", ".flac"}:
        suffix = ".webm"

    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
            tmp.write(audio_bytes)
            tmp_path = Path(tmp.name)

        segments, info = model.transcribe(
            str(tmp_path),
            language=language or "pt",
            vad_filter=True,
            beam_size=1,
        )
        text = " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()
        return {
            "text": text,
            "language": getattr(info, "language", language),
            "confidence": getattr(info, "language_probability", None),
            "duration_seconds": float(getattr(info, "duration", 0.0) or 0.0),
        }
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def tts_health() -> dict[str, Any]:
    if _IS_WINDOWS:
        return {
            "available": True,
            "backend": "sapi5+ultron-fx" if _kokoro_pipeline is None else "kokoro+ultron-fx",
            "voice_id": "pt-BR",
            "speed": 1.05,
        }
    try:
        import kokoro  # noqa: F401  # type: ignore[import-not-found]
        return {"available": True, "backend": "kokoro", "voice_id": "pm_alex", "speed": 1.0}
    except ImportError:
        return {"available": False, "reason": "Voz local disponível apenas no Windows ou com Kokoro instalado."}


def stt_health() -> dict[str, Any]:
    try:
        import faster_whisper  # noqa: F401  # type: ignore[import-not-found]
        return {
            "available": True,
            "backend": "faster-whisper",
            "reason": f"Modelo local ({_whisper_model_name or 'base/tiny'}).",
        }
    except ImportError:
        return {"available": False, "reason": "Use o microfone do navegador ou instale faster-whisper."}
