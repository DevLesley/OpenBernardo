"""Offline-first local voice engine: selectable voices (Piper/Kokoro/SAPI5) + selectable FX (jarvis/ultron/radio/clean)."""

from __future__ import annotations

import array
import io
import json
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
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[3]
_VOICES_DIR = _ROOT / "voices"
_IS_WINDOWS = platform.system() == "Windows"
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

_PREFERRED_PIPER_VOICES = (
    "pt_BR-faber-medium",
    "pt_BR-cadu-medium",
    "pt_BR-jeff-medium",
    "pt_BR-edresson-medium",
    "pt_BR-edresson-low",
)

VOICE_EFFECTS: list[dict[str, str]] = [
    {"id": "jarvis", "label": "J.A.R.V.I.S. (grave metálico, Homem de Ferro)"},
    {"id": "ultron", "label": "Ultron (mais grave, metálico intenso)"},
    {"id": "radio", "label": "Rádio / Armadura (HUD metálico leve)"},
    {"id": "clean", "label": "Natural (sem efeito metálico)"},
]
_VALID_EFFECTS = {e["id"] for e in VOICE_EFFECTS}

_piper_voice: Any = None
_piper_model_path: Path | None = None
_piper_failed = False
_piper_lock = threading.Lock()

_kokoro_pipeline: Any = None
_kokoro_failed = False
_kokoro_lock = threading.Lock()

_sapi_voices_cache: list[dict[str, str]] | None = None
_sapi_cache_lock = threading.Lock()

_whisper_model: Any = None
_whisper_model_name: str | None = None
_whisper_failed = False
_whisper_lock = threading.Lock()

_LIST_SAPI_POWERSHELL = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
  $list = @($synth.GetInstalledVoices() | Where-Object { $_.Enabled } | ForEach-Object {
    @{
      name = $_.VoiceInfo.Name
      culture = $_.VoiceInfo.Culture.Name
      gender = $_.VoiceInfo.Gender.ToString()
    }
  })
  $list | ConvertTo-Json -Compress
} finally {
  $synth.Dispose()
}
"""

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
    $chosen = $voices | Where-Object { $_.VoiceInfo.Name -eq $pref } | Select-Object -First 1
    if (-not $chosen) {
      $chosen = $voices | Where-Object { $_.VoiceInfo.Name -like "*$pref*" } | Select-Object -First 1
    }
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


def _list_piper_models() -> list[Path]:
    if not _VOICES_DIR.exists():
        return []
    candidates = [p for p in sorted(_VOICES_DIR.rglob("*.onnx")) if p.is_file()]
    valid = [p for p in candidates if Path(f"{p}.json").is_file()]
    return valid


def find_piper_voice_model(preferred_stem: str | None = None) -> Path | None:
    """Find a specific or best local offline Piper .onnx voice in Bernardo/voices/."""
    valid = _list_piper_models()
    if not valid:
        return None
    if preferred_stem:
        target = preferred_stem.strip().lower()
        for p in valid:
            if p.stem.lower() == target or p.name.lower() == target:
                return p
    for pref in _PREFERRED_PIPER_VOICES:
        for p in valid:
            if pref.lower() in p.stem.lower():
                return p
    for p in valid:
        if "pt_br" in p.stem.lower() or "pt-br" in p.stem.lower():
            return p
    return valid[0]


def _list_sapi_voices() -> list[dict[str, str]]:
    global _sapi_voices_cache
    if not _IS_WINDOWS:
        return []
    with _sapi_cache_lock:
        if _sapi_voices_cache is not None:
            return _sapi_voices_cache
        try:
            proc = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-Command",
                    _LIST_SAPI_POWERSHELL,
                ],
                capture_output=True,
                text=True,
                timeout=8,
                shell=False,
                creationflags=_CREATE_NO_WINDOW,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                data = json.loads(proc.stdout.strip())
                if isinstance(data, dict):
                    data = [data]
                out = []
                for item in data:
                    name = str(item.get("name") or "").strip()
                    if not name:
                        continue
                    culture = str(item.get("culture") or "")
                    gender = str(item.get("gender") or "")
                    short = name.replace("Microsoft ", "").replace(" Desktop", "")
                    out.append(
                        {
                            "id": f"sapi:{name}",
                            "label": f"{short} · Windows ({culture}, {gender})",
                            "backend": "sapi5",
                            "lang": culture,
                            "gender": gender,
                        }
                    )
                _sapi_voices_cache = out
                return out
        except Exception as exc:
            logging.warning("Falha ao listar vozes SAPI5: %s", exc)
        _sapi_voices_cache = []
        return []


def list_available_voices() -> list[dict[str, str]]:
    """Return every selectable offline voice installed on this machine."""
    voices: list[dict[str, str]] = []
    for p in _list_piper_models():
        voices.append(
            {
                "id": f"piper:{p.stem}",
                "label": f"{p.stem} · Piper offline",
                "backend": "piper",
                "lang": "pt-BR" if "pt_br" in p.stem.lower() else "",
                "gender": "Male" if any(k in p.stem.lower() for k in ("faber", "cadu", "jeff", "edresson")) else "Unknown",
            }
        )

    try:
        import kokoro  # noqa: F401  # type: ignore[import-not-found]
        for kid, klabel, kgender in (
            ("pm_alex", "Alex · Kokoro pt-BR (Masculino)", "Male"),
            ("pm_santa", "Santa · Kokoro pt-BR (Masculino)", "Male"),
            ("pf_dora", "Dora · Kokoro pt-BR (Feminino)", "Female"),
            ("bm_george", "George · Kokoro EN-GB (Masculino)", "Male"),
            ("bm_fable", "Fable · Kokoro EN-GB (Masculino)", "Male"),
        ):
            voices.append(
                {
                    "id": f"kokoro:{kid}",
                    "label": klabel,
                    "backend": "kokoro",
                    "lang": "pt-BR" if kid.startswith("p") else "en-GB",
                    "gender": kgender,
                }
            )
    except ImportError:
        pass

    voices.extend(_list_sapi_voices())
    return voices


def apply_voice_effect(
    wav_bytes: bytes,
    *,
    effect: str = "jarvis",
    gender: str = "Male",
) -> bytes:
    """Apply the selected DSP effect (jarvis | ultron | radio | clean) to 16-bit PCM WAV."""
    fx_id = (effect or "jarvis").strip().lower()
    if fx_id in {"clean", "none", "natural"}:
        return wav_bytes
    if fx_id not in _VALID_EFFECTS:
        fx_id = "jarvis"

    samples, rate = _read_pcm16_mono(wav_bytes)
    n = len(samples)
    if n < 32 or rate <= 0:
        return wav_bytes

    g = gender.strip().lower()
    if fx_id == "ultron":
        pitch = 0.84 if g == "male" else (0.76 if g == "female" else 0.81)
        chest_gain = 0.62
        comb_wet_a, comb_wet_b = 0.36, 0.28
        c1_fb, c2_fb = 0.44, 0.38
        d1_ms, d2_ms = 0.0078, 0.0135
        lfo_ms = 0.00060
        drive_amt = 1.55
        presence_gain = 0.16
        slap1_gain, slap2_gain = 0.18, -0.10
        hp_hz = 65.0
    elif fx_id == "radio":
        pitch = 0.96 if g == "male" else (0.90 if g == "female" else 0.94)
        chest_gain = 0.05
        comb_wet_a, comb_wet_b = 0.22, 0.14
        c1_fb, c2_fb = 0.30, 0.22
        d1_ms, d2_ms = 0.0052, 0.0094
        lfo_ms = 0.00025
        drive_amt = 1.65
        presence_gain = 0.32
        slap1_gain, slap2_gain = 0.09, -0.05
        hp_hz = 280.0
    else:  # "jarvis" (default)
        pitch = 0.89 if g == "male" else (0.80 if g == "female" else 0.86)
        chest_gain = 0.48
        comb_wet_a, comb_wet_b = 0.30, 0.22
        c1_fb, c2_fb = 0.37, 0.31
        d1_ms, d2_ms = 0.0068, 0.0117
        lfo_ms = 0.00045
        drive_amt = 1.38
        presence_gain = 0.18
        slap1_gain, slap2_gain = 0.14, -0.07
        hp_hz = 75.0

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

    # 2. High-pass + optional chest warmth / radio bandpass
    hp_a = math.exp(-2.0 * math.pi * hp_hz / rate)
    lp_chest_a = 1.0 - math.exp(-2.0 * math.pi * 175.0 / rate)
    lp_radio_a = 1.0 - math.exp(-2.0 * math.pi * 3200.0 / rate)
    eq = [0.0] * out_len
    hp_prev_x = 0.0
    hp_prev_y = 0.0
    chest_lp = 0.0
    radio_lp = 0.0
    for i in range(out_len):
        x = pitched[i]
        y_hp = hp_a * (hp_prev_y + x - hp_prev_x)
        hp_prev_x = x
        hp_prev_y = y_hp
        if fx_id == "radio":
            radio_lp += lp_radio_a * (y_hp - radio_lp)
            eq[i] = radio_lp
        else:
            chest_lp += lp_chest_a * (y_hp - chest_lp)
            eq[i] = y_hp + chest_gain * chest_lp

    # 3. Dual metallic comb resonators + micro-flanger LFO
    tail_pad = int(rate * 0.14)
    total_len = out_len + tail_pad

    d1_base = max(8, int(rate * d1_ms))
    d2_base = max(16, int(rate * d2_ms))
    lfo_depth = max(1.0, rate * lfo_ms)
    lfo_inc = 2.0 * math.pi * 0.55 / rate

    comb1_buf = [0.0] * (d1_base + int(lfo_depth) + 8)
    comb2_buf = [0.0] * (d2_base + 8)
    c1_len = len(comb1_buf)
    c2_len = len(comb2_buf)
    c1_pos = 0
    c2_pos = 0
    c1_damp = 0.0
    c2_damp = 0.0

    slap1 = max(1, int(rate * 0.036))
    slap2 = max(2, int(rate * 0.062))

    dry_plus_comb = [0.0] * total_len
    phase = 0.0
    for i in range(total_len):
        dry = eq[i] if i < out_len else 0.0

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

        r2 = (c2_pos - d2_base) % c2_len
        c2_out = comb2_buf[r2]
        c2_damp = 0.72 * c2_out + 0.28 * c2_damp
        comb2_buf[c2_pos] = dry + c2_damp * c2_fb
        c2_pos = (c2_pos + 1) % c2_len

        metallic = c1_out * comb_wet_a + c2_out * comb_wet_b
        dry_plus_comb[i] = dry * 0.74 + metallic

    # 4. Acoustic reflections + presence lift
    fx = [0.0] * total_len
    prev_s = 0.0
    for i in range(total_len):
        cur = dry_plus_comb[i]
        s1 = dry_plus_comb[i - slap1] if i >= slap1 else 0.0
        s2 = dry_plus_comb[i - slap2] if i >= slap2 else 0.0
        high = cur - prev_s
        prev_s = cur
        fx[i] = cur + slap1_gain * s1 + slap2_gain * s2 + presence_gain * high

    # 5. Soft saturation + limiter normalized to ~ -1.2 dBFS
    peak = max((abs(x) for x in fx), default=0.0)
    if peak < 1e-4:
        return wav_bytes
    drive = drive_amt / max(peak, 0.30)
    norm = 0.87 / math.tanh(drive_amt)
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


def apply_ultron_fx(wav_bytes: bytes, *, gender: str = "Male") -> bytes:
    """Backwards-compatible alias for the default J.A.R.V.I.S. metallic effect."""
    return apply_voice_effect(wav_bytes, effect="jarvis", gender=gender)


def _try_piper(
    text: str,
    speed: float,
    preferred_stem: str | None = None,
) -> tuple[bytes, str] | None:
    global _piper_voice, _piper_model_path, _piper_failed
    model_path = find_piper_voice_model(preferred_stem)
    if model_path is None:
        return None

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
            raw_voice = (voice_id or "").strip()
            voice = raw_voice if raw_voice.startswith(("pm_", "pf_", "bm_", "bf_", "am_", "af_")) else "pm_alex"
            gender = "Female" if ("f_" in voice[:3]) else "Male"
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


def _speed_to_sapi_rate(speed: float, fx_id: str) -> int:
    base = 1 if fx_id in {"jarvis", "ultron"} else 0
    delta = round((speed - 1.0) * 5.0)
    return max(-6, min(6, base + delta))


def _try_optional_online_edge_tts(text: str) -> bytes | None:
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
    effect: str | None = None,
    ultron_fx: bool = True,
    voice_id: str | None = None,
    speed: float = 1.05,
) -> tuple[bytes, str]:
    """Synthesize speech using the chosen voice and chosen DSP effect (100% offline)."""
    cleaned = " ".join((text or "").split())[:1500]
    if not cleaned:
        raise ValueError("Texto vazio para síntese de voz.")

    fx_id = (effect or ("jarvis" if ultron_fx else "clean")).strip().lower()
    if fx_id not in _VALID_EFFECTS:
        fx_id = "jarvis" if ultron_fx else "clean"

    raw_vid = (voice_id or "").strip()
    if raw_vid.lower() in {"auto", "default"}:
        raw_vid = ""

    # Respect explicit voice selection prefixes ("piper:", "kokoro:", "sapi:").
    if raw_vid.startswith("piper:"):
        stem = raw_vid[6:].strip()
        piper_res = _try_piper(cleaned, speed=speed, preferred_stem=stem)
        if piper_res is not None:
            wav_bytes, gender = piper_res
            return apply_voice_effect(wav_bytes, effect=fx_id, gender=gender), "audio/wav"

    elif raw_vid.startswith("kokoro:"):
        kid = raw_vid[7:].strip()
        kokoro_res = _try_kokoro(cleaned, voice_id=kid, speed=speed)
        if kokoro_res is not None:
            wav_bytes, gender = kokoro_res
            return apply_voice_effect(wav_bytes, effect=fx_id, gender=gender), "audio/wav"

    elif raw_vid.startswith("sapi:"):
        sname = raw_vid[5:].strip()
        rate = _speed_to_sapi_rate(speed, fx_id)
        wav_bytes, gender = _synthesize_sapi5(cleaned, rate=rate, voice_hint=sname)
        return apply_voice_effect(wav_bytes, effect=fx_id, gender=gender), "audio/wav"

    # Automatic best-available offline voice order.
    online_mp3 = _try_optional_online_edge_tts(cleaned)
    if online_mp3:
        return online_mp3, "audio/mpeg"

    piper_res = _try_piper(cleaned, speed=speed)
    if piper_res is not None:
        wav_bytes, gender = piper_res
        return apply_voice_effect(wav_bytes, effect=fx_id, gender=gender), "audio/wav"

    kokoro_res = _try_kokoro(cleaned, voice_id=raw_vid or None, speed=speed)
    if kokoro_res is not None:
        wav_bytes, gender = kokoro_res
        return apply_voice_effect(wav_bytes, effect=fx_id, gender=gender), "audio/wav"

    rate = _speed_to_sapi_rate(speed, fx_id)
    voice_hint = ""
    if raw_vid and not raw_vid.startswith(("bm_", "bf_", "am_", "af_", "pm_", "pf_")):
        voice_hint = raw_vid
    wav_bytes, gender = _synthesize_sapi5(cleaned, rate=rate, voice_hint=voice_hint)
    return apply_voice_effect(wav_bytes, effect=fx_id, gender=gender), "audio/wav"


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
        threads = max(1, min(4, os.cpu_count() or 2))
        for name in candidates:
            try:
                _whisper_model = WhisperModel(
                    name,
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=threads,
                    local_files_only=True,
                )
                _whisper_model_name = name
                logging.info("Whisper offline carregado: %s (threads=%d)", name, threads)
                return _whisper_model
            except Exception as exc:
                logging.warning("Falha ao carregar Whisper '%s' offline: %s", name, exc)
                continue
        logging.warning("Nenhum modelo faster-whisper local encontrado em cache.")
        return None


def _run_whisper_sync(
    model: Any,
    audio_path: str,
    language: str | None,
) -> dict[str, Any]:
    segments, info = model.transcribe(
        audio_path,
        language=language or "pt",
        vad_filter=False,
        condition_on_previous_text=False,
        beam_size=1,
        temperature=0.0,
    )
    text = " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()
    return {
        "text": text,
        "language": getattr(info, "language", language),
        "confidence": getattr(info, "language_probability", None),
        "duration_seconds": float(getattr(info, "duration", 0.0) or 0.0),
    }


def transcribe(
    audio_bytes: bytes,
    filename: str = "recording.webm",
    language: str | None = "pt",
    timeout_s: float = 25.0,
) -> dict[str, Any]:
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

        executor = ThreadPoolExecutor(max_workers=1)
        try:
            future = executor.submit(_run_whisper_sync, model, str(tmp_path), language)
            return future.result(timeout=timeout_s)
        except FuturesTimeoutError as exc:
            logging.warning("Whisper excedeu o tempo limite de %.1fs.", timeout_s)
            raise RuntimeError(
                "A transcrição local demorou demais e foi cancelada. Tente falar uma frase mais curta."
            ) from exc
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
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
            "voice_id": f"piper:{piper_model.stem}",
            "speed": 1.05,
        }
    if _IS_WINDOWS:
        return {
            "available": True,
            "backend": "sapi5+jarvis-fx" if _kokoro_pipeline is None else "kokoro+jarvis-fx",
            "voice_id": "",
            "speed": 1.05,
        }
    try:
        import kokoro  # noqa: F401  # type: ignore[import-not-found]
        return {"available": True, "backend": "kokoro+jarvis-fx", "voice_id": "kokoro:pm_alex", "speed": 1.0}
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
