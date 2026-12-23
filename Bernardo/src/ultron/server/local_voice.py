"""Offline-first local voice engine: Piper (CC0 pt-BR) / Kokoro / SAPI5 + Jarvis metallic DSP."""

from __future__ import annotations

import array
import io
import logging
import math
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
import wave
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[3]
_VOICES_DIR = _ROOT / "voices"
_IS_WINDOWS = platform.system() == "Windows"
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

# Preferred free, redistributable (CC0) Brazilian Portuguese male Piper voices.
_PREFERRED_PIPER_VOICES = (
    "pt_BR-faber-medium",
    "pt_BR-cadu-medium",
    "pt_BR-jeff-medium",
    "pt_BR-edresson-medium",
    "pt_BR-edresson-low",
)

_piper_voice: Any = None
_piper_model_path: Path | None = None
_piper_failed = False
_piper_lock = threading.Lock()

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
    $ptMale   = $voices | Where-Object { $_.VoiceInfo.Culture.Name -like 'pt*' -and $_.VoiceInfo.Gender -eq 'Male' } | Select-Object -First 1
    $ptBrAny  = $voices | Where-Object { $_.VoiceInfo.Culture.Name -eq 'pt-BR' } | Select-Object -First 1
    $ptAny    = $voices | Where-Object { $_.VoiceInfo.Culture.Name -like 'pt*' } | Select-Object -First 1
    $chosen = @($ptBrMale, $ptMale, $ptBrAny, $ptAny) | Where-Object { $_ -ne $null } | Select-Object -First 1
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


def find_piper_voice_model() -> Path | None:
    """Find the best local offline Piper .onnx voice in Bernardo/voices/."""
    if not _VOICES_DIR.exists():
        return None
    candidates = [p for p in sorted(_VOICES_DIR.rglob("*.onnx")) if p.is_file()]
    if not candidates:
        return None

    # Ensure matching .onnx.json config exists alongside the model.
    valid = [p for p in candidates if Path(f"{p}.json").is_file()]
    if not valid:
        return None

    for pref in _PREFERRED_PIPER_VOICES:
        for p in valid:
            if pref.lower() in p.stem.lower():
                return p
    for p in valid:
        if "pt_br" in p.stem.lower() or "pt-br" in p.stem.lower():
            return p
    return valid[0]


def apply_ultron_fx(wav_bytes: bytes, *, gender: str = "Male") -> bytes:
    """Apply a deep, resonant, metallic J.A.R.V.I.S. / Ultron DSP chain (pure stdlib).

    Signal chain:
    1. Smooth pitch drop via linear resampling (deeper authoritative baritone).
    2. Tight high-pass (~75 Hz) + warm chest low-band boost (~160 Hz).
    3. Dual parallel metallic comb resonators with feedback + slow micro-flanger LFO
       (the unmistakable holographic/armored AI ring while keeping speech crisp).
    4. Subtle acoustic chamber slapback (36 ms & 62 ms).
    5. Crisp presence lift (~2.8 kHz+) so Portuguese consonants stay razor-clear.
    6. Gentle harmonic saturation + soft limiter normalized to ~-1.2 dBFS.
    """
    samples, rate = _read_pcm16_mono(wav_bytes)
    n = len(samples)
    if n < 32 or rate <= 0:
        return wav_bytes

    g = gender.strip().lower()
    if g == "male":
        pitch = 0.89
        comb_wet_a, comb_wet_b = 0.30, 0.22
    elif g == "female":
        pitch = 0.80
        comb_wet_a, comb_wet_b = 0.28, 0.20
    else:
        pitch = 0.86
        comb_wet_a, comb_wet_b = 0.29, 0.21

    # 1. Pitch drop via linear interpolation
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

    # 2. High-pass (~75 Hz) + warm chest boost (~160 Hz)
    hp_a = math.exp(-2.0 * math.pi * 75.0 / rate)
    lp_chest_a = 1.0 - math.exp(-2.0 * math.pi * 175.0 / rate)
    eq = [0.0] * out_len
    hp_prev_x = 0.0
    hp_prev_y = 0.0
    chest_lp = 0.0
    for i in range(out_len):
        x = pitched[i]
        y_hp = hp_a * (hp_prev_y + x - hp_prev_x)
        hp_prev_x = x
        hp_prev_y = y_hp
        chest_lp += lp_chest_a * (y_hp - chest_lp)
        # Boost chest warmth while keeping crisp mids intact
        eq[i] = y_hp + 0.48 * chest_lp

    # 3. Dual metallic comb resonators + slow subtle micro-flanger LFO
    tail_pad = int(rate * 0.14)
    total_len = out_len + tail_pad

    d1_base = max(8, int(rate * 0.0068))  # ~6.8 ms (~147 Hz metallic harmonic ring)
    d2_base = max(16, int(rate * 0.0117))  # ~11.7 ms (~85 Hz deep cavity ring)
    lfo_depth = max(1.0, rate * 0.00045)  # ±0.45 ms shimmering AI flanger sheen
    lfo_inc = 2.0 * math.pi * 0.55 / rate

    comb1_buf = [0.0] * (d1_base + int(lfo_depth) + 8)
    comb2_buf = [0.0] * (d2_base + 8)
    c1_len = len(comb1_buf)
    c2_len = len(comb2_buf)
    c1_pos = 0
    c2_pos = 0
    c1_fb = 0.37
    c2_fb = 0.31
    c1_damp = 0.0
    c2_damp = 0.0

    # 4. Subtle chamber reflections
    slap1 = max(1, int(rate * 0.036))
    slap2 = max(2, int(rate * 0.062))

    dry_plus_comb = [0.0] * total_len
    phase = 0.0
    for i in range(total_len):
        dry = eq[i] if i < out_len else 0.0

        # Modulated read index for metallic comb 1
        d1 = d1_base + math.sin(phase) * lfo_depth
        phase += lfo_inc
        read1 = c1_pos - d1
        while read1 < 0:
            read1 += c1_len
        r_idx = int(read1)
        r_frac = read1 - r_idx
        r_next = (r_idx + 1) % c1_len
        c1_out = comb1_buf[r_idx] + (comb1_buf[r_next] - comb1_buf[r_idx]) * r_frac
        c1_damp = 0.78 * c1_out + 0.22 * c1_damp
        comb1_buf[c1_pos] = dry + c1_damp * c1_fb
        c1_pos = (c1_pos + 1) % c1_len

        # Fixed deep cavity comb 2
        r2 = (c2_pos - d2_base) % c2_len
        c2_out = comb2_buf[r2]
        c2_damp = 0.72 * c2_out + 0.28 * c2_damp
        comb2_buf[c2_pos] = dry + c2_damp * c2_fb
        c2_pos = (c2_pos + 1) % c2_len

        # Mild high-pass shimmer on the wet metallic layer so it sparkles without mud
        metallic = c1_out * comb_wet_a + c2_out * comb_wet_b
        dry_plus_comb[i] = dry * 0.74 + metallic

    # Add subtle room slapback + 5. vocal presence lift
    fx = [0.0] * total_len
    prev_s = 0.0
    for i in range(total_len):
        cur = dry_plus_comb[i]
        s1 = dry_plus_comb[i - slap1] if i >= slap1 else 0.0
        s2 = dry_plus_comb[i - slap2] if i >= slap2 else 0.0
        high = cur - prev_s
        prev_s = cur
        fx[i] = cur + 0.14 * s1 - 0.07 * s2 + 0.18 * high

    # 6. Warm soft saturation + normalize to ~ -1.2 dBFS
    peak = max((abs(x) for x in fx), default=0.0)
    if peak < 1e-4:
        return wav_bytes
    drive = 1.38 / max(peak, 0.30)
    norm = 0.87 / math.tanh(1.38)
    out = array.array("h", [0] * total_len)
    for i, x in enumerate(fx):
        y = math.tanh(x * drive) * norm
        iv = int(round(y * 32767.0))
        if iv > 32767:
            iv = 32767
        elif iv < -32768:
            iv = -32768
        out[i] = iv

    return _write_pcm16_mono(out, rate)


def _try_piper(text: str, speed: float) -> tuple[bytes, str] | None:
    """Synthesize offline using a free CC0 pt-BR Piper voice in Bernardo/voices/."""
    global _piper_voice, _piper_model_path, _piper_failed
    model_path = find_piper_voice_model()
    if model_path is None:
        return None

    # 1. Try piper-tts Python library (fastest — keeps ONNX model warm in RAM).
    if not _piper_failed:
        with _piper_lock:
            if not _piper_failed:
                try:
                    from piper import PiperVoice  # type: ignore[import-not-found]
                    try:
                        from piper.config import SynthesisConfig  # type: ignore[import-not-found]
                    except ImportError:
                        SynthesisConfig = None  # type: ignore[assignment]

                    if _piper_voice is None or _piper_model_path != model_path:
                        logging.info("Carregando voz Piper offline: %s", model_path.name)
                        _piper_voice = PiperVoice.load(str(model_path))
                        _piper_model_path = model_path

                    buf = io.BytesIO()
                    with wave.open(buf, "wb") as wf:
                        if SynthesisConfig is not None:
                            length_scale = max(0.75, min(1.35, 1.0 / max(speed, 0.5)))
                            cfg = SynthesisConfig(length_scale=length_scale)
                            _piper_voice.synthesize_wav(text, wf, syn_config=cfg)
                        else:
                            _piper_voice.synthesize_wav(text, wf)
                    wav_bytes = buf.getvalue()
                    if len(wav_bytes) > 64:
                        return wav_bytes, "Male"
                except ImportError:
                    _piper_failed = True
                except Exception as exc:
                    logging.warning("Piper Python TTS falhou (%s); tentando CLI/fallback.", exc)

    # 2. Try standalone piper.exe / piper binary in voices/piper/ or PATH.
    exe_name = "piper.exe" if _IS_WINDOWS else "piper"
    local_bin = _VOICES_DIR / "piper" / exe_name
    piper_bin = str(local_bin) if local_bin.is_file() else shutil.which(exe_name)
    if not piper_bin:
        return None

    out_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f_out:
            out_path = Path(f_out.name)
        length_scale = max(0.75, min(1.35, 1.0 / max(speed, 0.5)))
        proc = subprocess.run(
            [
                piper_bin,
                "--model",
                str(model_path),
                "--length_scale",
                f"{length_scale:.2f}",
                "--output_file",
                str(out_path),
            ],
            input=text.encode("utf-8"),
            capture_output=True,
            timeout=30,
            shell=False,
            creationflags=_CREATE_NO_WINDOW if _IS_WINDOWS else 0,
        )
        if proc.returncode == 0:
            wav_bytes = out_path.read_bytes()
            if len(wav_bytes) > 64:
                return wav_bytes, "Male"
        logging.warning("piper CLI falhou (código %s).", proc.returncode)
    except (OSError, subprocess.TimeoutExpired) as exc:
        logging.warning("Erro ao executar piper CLI: %s", exc)
    finally:
        if out_path is not None:
            try:
                out_path.unlink(missing_ok=True)
            except OSError:
                pass
    return None


def _try_kokoro(text: str, voice_id: str | None, speed: float) -> tuple[bytes, str] | None:
    """Use local Kokoro neural TTS (Apache 2.0, pt-BR pm_alex/pm_santa) if installed."""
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
                _kokoro_pipeline = KPipeline(lang_code="p")
            voice = voice_id if voice_id and voice_id.startswith(("pm_", "pf_")) else "pm_alex"
            gender = "Female" if voice.startswith("pf_") else "Male"
            chunks = []
            for _, _, audio in _kokoro_pipeline(text, voice=voice, speed=speed):
                if audio is not None and len(audio) > 0:
                    chunks.append(np.asarray(audio, dtype=np.float32))
            if not chunks:
                return None
            pcm = np.clip(np.concatenate(chunks), -1.0, 1.0)
            arr = array.array("h", (pcm * 32767.0).astype(np.int16).tolist())
            return _write_pcm16_mono(arr, 24000), gender
        except Exception as exc:
            logging.info("Kokoro TTS local indisponível (%s); usando próximo motor.", exc)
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
    # Compensate slightly for the pitch-drop resample so Jarvis keeps crisp pacing.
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

    # 1. Free CC0 pt-BR male neural voice (Piper in Bernardo/voices/)
    piper_res = _try_piper(cleaned, speed=speed)
    if piper_res is not None:
        wav_bytes, gender = piper_res
        if ultron_fx:
            wav_bytes = apply_ultron_fx(wav_bytes, gender=gender)
        return wav_bytes, "audio/wav"

    # 2. Optional local Kokoro (Apache 2.0, pt-BR pm_alex/pm_santa)
    kokoro_res = _try_kokoro(cleaned, voice_id=voice_id, speed=speed)
    if kokoro_res is not None:
        wav_bytes, gender = kokoro_res
        if ultron_fx:
            wav_bytes = apply_ultron_fx(wav_bytes, gender=gender)
        return wav_bytes, "audio/wav"

    # 3. Windows SAPI5 fallback (always installed offline) + Jarvis metallic FX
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
    piper_model = find_piper_voice_model()
    if piper_model is not None:
        return {
            "available": True,
            "backend": "piper+jarvis-fx",
            "voice_id": piper_model.stem,
            "speed": 1.05,
        }
    if _IS_WINDOWS:
        return {
            "available": True,
            "backend": "sapi5+jarvis-fx" if _kokoro_pipeline is None else "kokoro+jarvis-fx",
            "voice_id": "pt-BR",
            "speed": 1.05,
        }
    try:
        import kokoro  # noqa: F401  # type: ignore[import-not-found]
        return {"available": True, "backend": "kokoro+jarvis-fx", "voice_id": "pm_alex", "speed": 1.0}
    except ImportError:
        return {"available": False, "reason": "Coloque uma voz Piper .onnx em voices/ ou use no Windows."}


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
