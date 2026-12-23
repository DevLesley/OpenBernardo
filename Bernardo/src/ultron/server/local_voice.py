"""Offline-first local voice engine: selectable voices (Piper/Kokoro/SAPI5) + selectable FX (jarvis/ultron/radio/clean)."""

from __future__ import annotations

import array
import io
import json
import logging
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
import zipfile
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[3]
_VOICES_DIR = _ROOT / "voices"
_PIPER_BIN_DIR = _VOICES_DIR / "piper"
_IS_WINDOWS = platform.system() == "Windows"
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

_HF_PIPER_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main/"
_HF_CATALOG_URL = _HF_PIPER_BASE + "voices.json"
_PIPER_WIN_ZIP_FALLBACK = "https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_windows_amd64.zip"
_VOICE_ID_RE = re.compile(r"^[A-Za-z0-9_.\-]{3,90}$")
_SAFE_REL_PATH_RE = re.compile(r"^[A-Za-z0-9_.\-/]+$")

_CATALOG_CACHE: dict[str, Any] = {"ts": 0.0, "entries": None, "online": False}
_CATALOG_LOCK = threading.Lock()
_INSTALL_LOCK = threading.Lock()

# Curated free, redistributable Piper voices (prioritizing pt-BR).
CURATED_PIPER_VOICES: list[dict[str, Any]] = [
    {
        "id": "pt_BR-faber-medium",
        "name": "Faber (Masculino · Brasil)",
        "lang": "pt_BR",
        "lang_label": "Português (Brasil)",
        "quality": "medium",
        "gender": "Male",
        "size_mb": 63,
        "license": "CC0",
        "onnx_rel": "pt/pt_BR/faber/medium/pt_BR-faber-medium.onnx",
        "json_rel": "pt/pt_BR/faber/medium/pt_BR-faber-medium.onnx.json",
    },
    {
        "id": "pt_BR-cadu-medium",
        "name": "Cadu (Masculino · Brasil)",
        "lang": "pt_BR",
        "lang_label": "Português (Brasil)",
        "quality": "medium",
        "gender": "Male",
        "size_mb": 63,
        "license": "CC0",
        "onnx_rel": "pt/pt_BR/cadu/medium/pt_BR-cadu-medium.onnx",
        "json_rel": "pt/pt_BR/cadu/medium/pt_BR-cadu-medium.onnx.json",
    },
    {
        "id": "pt_BR-jeff-medium",
        "name": "Jeff (Masculino · Brasil)",
        "lang": "pt_BR",
        "lang_label": "Português (Brasil)",
        "quality": "medium",
        "gender": "Male",
        "size_mb": 63,
        "license": "CC0",
        "onnx_rel": "pt/pt_BR/jeff/medium/pt_BR-jeff-medium.onnx",
        "json_rel": "pt/pt_BR/jeff/medium/pt_BR-jeff-medium.onnx.json",
    },
    {
        "id": "en_GB-alan-medium",
        "name": "Alan (Masculino · Britânico / estilo Jarvis)",
        "lang": "en_GB",
        "lang_label": "Inglês (Reino Unido)",
        "quality": "medium",
        "gender": "Male",
        "size_mb": 63,
        "license": "CC0",
        "onnx_rel": "en/en_GB/alan/medium/en_GB-alan-medium.onnx",
        "json_rel": "en/en_GB/alan/medium/en_GB-alan-medium.onnx.json",
    },
    {
        "id": "en_GB-northern_english_male-medium",
        "name": "Northern Male (Grave · Britânico)",
        "lang": "en_GB",
        "lang_label": "Inglês (Reino Unido)",
        "quality": "medium",
        "gender": "Male",
        "size_mb": 63,
        "license": "CC0",
        "onnx_rel": "en/en_GB/northern_english_male/medium/en_GB-northern_english_male-medium.onnx",
        "json_rel": "en/en_GB/northern_english_male/medium/en_GB-northern_english_male-medium.onnx.json",
    },
    {
        "id": "en_US-ryan-medium",
        "name": "Ryan (Masculino · Americano)",
        "lang": "en_US",
        "lang_label": "Inglês (EUA)",
        "quality": "medium",
        "gender": "Male",
        "size_mb": 63,
        "license": "CC0",
        "onnx_rel": "en/en_US/ryan/medium/en_US-ryan-medium.onnx",
        "json_rel": "en/en_US/ryan/medium/en_US-ryan-medium.onnx.json",
    },
    {
        "id": "en_US-joe-medium",
        "name": "Joe (Masculino grave · Americano)",
        "lang": "en_US",
        "lang_label": "Inglês (EUA)",
        "quality": "medium",
        "gender": "Male",
        "size_mb": 63,
        "license": "CC0",
        "onnx_rel": "en/en_US/joe/medium/en_US-joe-medium.onnx",
        "json_rel": "en/en_US/joe/medium/en_US-joe-medium.onnx.json",
    },
    {
        "id": "en_US-lessac-medium",
        "name": "Lessac (Feminino · Americano)",
        "lang": "en_US",
        "lang_label": "Inglês (EUA)",
        "quality": "medium",
        "gender": "Female",
        "size_mb": 63,
        "license": "CC0",
        "onnx_rel": "en/en_US/lessac/medium/en_US-lessac-medium.onnx",
        "json_rel": "en/en_US/lessac/medium/en_US-lessac-medium.onnx.json",
    },
]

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

_kokoro_pipelines: dict[str, Any] = {}
_kokoro_failed = False
_kokoro_lock = threading.Lock()

_win_voices_cache: dict[str, Any] = {"ts": 0.0, "winrt": None, "sapi": None}
_sapi_cache_lock = threading.Lock()

_whisper_model: Any = None
_whisper_model_name: str | None = None
_whisper_failed = False
_whisper_lock = threading.Lock()

_LIST_WINRT_POWERSHELL = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[void][Windows.Media.SpeechSynthesis.SpeechSynthesizer, Windows.Media.SpeechSynthesis, ContentType=WindowsRuntime]
$list = @([Windows.Media.SpeechSynthesis.SpeechSynthesizer]::AllVoices | ForEach-Object {
  @{
    id = $_.Id
    name = $_.DisplayName
    culture = $_.Language
    gender = $_.Gender.ToString()
  }
})
if ($list.Count -eq 0) {
  '[]'
} else {
  ConvertTo-Json -InputObject $list -Compress
}
"""

_WINRT_TTS_POWERSHELL = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[void][Windows.Media.SpeechSynthesis.SpeechSynthesizer, Windows.Media.SpeechSynthesis, ContentType=WindowsRuntime]
[void][Windows.Media.SpeechSynthesis.SpeechSynthesisStream, Windows.Media.SpeechSynthesis, ContentType=WindowsRuntime]
[void][Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Invoke-WinRtAwait($WinRtTask, $ResultType) {
  $netTask = $asTaskGeneric.MakeGenericMethod($ResultType).Invoke($null, @($WinRtTask))
  $netTask.GetAwaiter().GetResult()
}

$text = [System.IO.File]::ReadAllText($env:BERNARDO_TTS_IN, [System.Text.Encoding]::UTF8)
$synth = New-Object Windows.Media.SpeechSynthesis.SpeechSynthesizer
try {
  $voices = [Windows.Media.SpeechSynthesis.SpeechSynthesizer]::AllVoices
  $pref = $env:BERNARDO_TTS_VOICE
  $chosen = $null
  if ($pref) {
    $chosen = $voices | Where-Object { $_.Id -eq $pref -or $_.DisplayName -eq $pref } | Select-Object -First 1
    if (-not $chosen) {
      $chosen = $voices | Where-Object { $_.DisplayName.IndexOf($pref, [System.StringComparison]::OrdinalIgnoreCase) -ge 0 } | Select-Object -First 1
    }
    if (-not $chosen) {
      exit 4
    }
  }
  if (-not $chosen) {
    $ptBrMale = $voices | Where-Object { $_.Language -eq 'pt-BR' -and $_.Gender.ToString() -eq 'Male' } | Select-Object -First 1
    $ptMale   = $voices | Where-Object { $_.Language -like 'pt*' -and $_.Gender.ToString() -eq 'Male' } | Select-Object -First 1
    $ptBrAny  = $voices | Where-Object { $_.Language -eq 'pt-BR' } | Select-Object -First 1
    $ptAny    = $voices | Where-Object { $_.Language -like 'pt*' } | Select-Object -First 1
    $chosen = @($ptBrMale, $ptMale, $ptBrAny, $ptAny) | Where-Object { $_ -ne $null } | Select-Object -First 1
    if (-not $chosen -and $env:BERNARDO_TTS_REQUIRE_PT -eq '1') {
      exit 3
    }
  }
  if ($chosen) {
    $synth.Voice = $chosen
    Write-Output ($chosen.Gender.ToString())
  } else {
    Write-Output ($synth.Voice.Gender.ToString())
  }
  $sr = 1.0
  if ($env:BERNARDO_TTS_SPEAKING_RATE) {
    [void][double]::TryParse(
      $env:BERNARDO_TTS_SPEAKING_RATE,
      [System.Globalization.NumberStyles]::Float,
      [System.Globalization.CultureInfo]::InvariantCulture,
      [ref]$sr
    )
  }
  try {
    $synth.Options.SpeakingRate = [Math]::Max(0.5, [Math]::Min(6.0, $sr))
  } catch {}
  $op = $synth.SynthesizeTextToStreamAsync($text)
  $stream = Invoke-WinRtAwait $op ([Windows.Media.SpeechSynthesis.SpeechSynthesisStream])
  $netStream = [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($stream)
  $fs = [System.IO.File]::Create($env:BERNARDO_TTS_OUT)
  try {
    $netStream.CopyTo($fs)
  } finally {
    $fs.Dispose()
    $netStream.Dispose()
    $stream.Dispose()
  }
} finally {
  $synth.Dispose()
}
"""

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
  if ($list.Count -eq 0) {
    '[]'
  } else {
    ConvertTo-Json -InputObject $list -Compress
  }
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
      $chosen = $voices | Where-Object { $_.VoiceInfo.Name.IndexOf($pref, [System.StringComparison]::OrdinalIgnoreCase) -ge 0 } | Select-Object -First 1
    }
    if (-not $chosen) {
      exit 4
    }
  }
  if (-not $chosen) {
    $ptBrMale = $voices | Where-Object { $_.VoiceInfo.Culture.Name -eq 'pt-BR' -and $_.VoiceInfo.Gender -eq 'Male' } | Select-Object -First 1
    $ptMale   = $voices | Where-Object { $_.VoiceInfo.Culture.Name -like 'pt*' -and $_.VoiceInfo.Gender -eq 'Male' } | Select-Object -First 1
    $ptBrAny  = $voices | Where-Object { $_.VoiceInfo.Culture.Name -eq 'pt-BR' } | Select-Object -First 1
    $ptAny    = $voices | Where-Object { $_.VoiceInfo.Culture.Name -like 'pt*' } | Select-Object -First 1
    $chosen = @($ptBrMale, $ptMale, $ptBrAny, $ptAny) | Where-Object { $_ -ne $null } | Select-Object -First 1
    if (-not $chosen -and $env:BERNARDO_TTS_REQUIRE_PT -eq '1') {
      exit 3
    }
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


def find_piper_voice_model(
    preferred_stem: str | None = None,
    *,
    pt_only: bool = False,
) -> Path | None:
    """Find a specific or best local offline Piper .onnx voice in Bernardo/voices/."""
    valid = _list_piper_models()
    if not valid:
        return None
    if preferred_stem:
        target = preferred_stem.strip().lower()
        for p in valid:
            if p.stem.lower() == target or p.name.lower() == target:
                return p
        return None
    for pref in _PREFERRED_PIPER_VOICES:
        for p in valid:
            if pref.lower() in p.stem.lower():
                return p
    for p in valid:
        low = p.stem.lower()
        if "pt_br" in low or "pt-br" in low or low.startswith(("pt_", "pt-")):
            return p
    if pt_only:
        return None
    return valid[0]


def _run_powershell_voice_list(script: str, *, backend: str, id_prefix: str, label_tag: str) -> list[dict[str, str]]:
    try:
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                script,
            ],
            capture_output=True,
            text=True,
            timeout=10,
            shell=False,
            creationflags=_CREATE_NO_WINDOW,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            data = json.loads(proc.stdout.strip())
            if isinstance(data, dict):
                data = [data]
            if not isinstance(data, list):
                return []
            out: list[dict[str, str]] = []
            seen_names: set[str] = set()
            for item in data:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "").strip()
                if not name:
                    continue
                culture = str(item.get("culture") or "")
                gender = str(item.get("gender") or "")
                dedupe_key = f"{name.lower()}|{culture.lower()}"
                if dedupe_key in seen_names:
                    continue
                seen_names.add(dedupe_key)
                short = name.replace("Microsoft ", "").replace(" Desktop", "")
                lang_note = culture or "?"
                gender_pt = "Masc." if gender.lower() == "male" else ("Fem." if gender.lower() == "female" else gender)
                out.append(
                    {
                        "id": f"{id_prefix}:{name}",
                        "label": f"{short} · {label_tag} ({lang_note}{', ' + gender_pt if gender_pt else ''})",
                        "backend": backend,
                        "lang": culture,
                        "gender": gender,
                    }
                )
            return out
    except Exception as exc:
        logging.warning("Falha ao listar vozes %s: %s", label_tag, exc)
    return []


def _list_windows_voices() -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    if not _IS_WINDOWS:
        return [], []
    now = time.time()
    with _sapi_cache_lock:
        if (
            _win_voices_cache["winrt"] is not None
            and _win_voices_cache["sapi"] is not None
            and (now - float(_win_voices_cache["ts"])) < 60.0
        ):
            return _win_voices_cache["winrt"], _win_voices_cache["sapi"]
        winrt = _run_powershell_voice_list(
            _LIST_WINRT_POWERSHELL,
            backend="winrt",
            id_prefix="winrt",
            label_tag="Windows",
        )
        sapi = _run_powershell_voice_list(
            _LIST_SAPI_POWERSHELL,
            backend="sapi5",
            id_prefix="sapi",
            label_tag="Windows SAPI",
        )
        _win_voices_cache["ts"] = now
        _win_voices_cache["winrt"] = winrt
        _win_voices_cache["sapi"] = sapi
        return winrt, sapi


def _list_sapi_voices() -> list[dict[str, str]]:
    _, sapi = _list_windows_voices()
    return sapi


def has_windows_ptbr_voice() -> bool:
    winrt, sapi = _list_windows_voices()
    return any("pt" in (v.get("lang") or "").lower() for v in (*winrt, *sapi))


def _find_piper_binary() -> Path | None:
    exe_name = "piper.exe" if _IS_WINDOWS else "piper"
    candidates = [
        _VOICES_DIR / "piper" / exe_name,
        _VOICES_DIR / "piper" / "piper" / exe_name,
    ]
    for c in candidates:
        if c.is_file():
            return c
    found = shutil.which(exe_name)
    return Path(found) if found else None


def piper_engine_status() -> dict[str, Any]:
    binary = _find_piper_binary()
    if binary is not None:
        return {"ready": True, "backend": "binary", "path": str(binary)}
    try:
        import piper  # noqa: F401  # type: ignore[import-not-found]
        return {"ready": True, "backend": "python", "path": ""}
    except ImportError:
        return {"ready": False, "backend": "missing", "path": ""}


def _lang_label_from_code(code: str) -> str:
    c = (code or "").replace("-", "_")
    low = c.lower()
    if low == "pt_br":
        return "Português (Brasil)"
    if low == "pt_pt":
        return "Português (Portugal)"
    if low.startswith("pt"):
        return f"Português ({c})"
    if low == "en_gb":
        return "Inglês (Reino Unido)"
    if low == "en_us":
        return "Inglês (EUA)"
    if low.startswith("en"):
        return f"Inglês ({c})"
    if low.startswith("es"):
        return f"Espanhol ({c})"
    return c or "Outro"


def _guess_gender(name: str) -> str:
    low = name.lower()
    if any(k in low for k in ("faber", "cadu", "jeff", "edresson", "alan", "ryan", "joe", "george", "alex", "santa", "male", "adam", "michael", "daniel", "antonio", "ricardo", "tug")):
        return "Male"
    if any(k in low for k in ("lessac", "emma", "isabella", "bella", "dora", "maria", "female", "amy", "alba", "cori", "jenny", "kristin")):
        return "Female"
    return "Unknown"


def list_available_voices() -> list[dict[str, str]]:
    """Return every selectable offline voice installed on this machine, pt-BR first."""
    voices: list[dict[str, str]] = []
    for p in _list_piper_models():
        low = p.stem.lower()
        lang = (
            "pt-BR"
            if "pt_br" in low or "pt-br" in low
            else ("pt-PT" if "pt_pt" in low or "pt-pt" in low else ("en-GB" if "en_gb" in low else ("en-US" if "en_us" in low else "")))
        )
        voices.append(
            {
                "id": f"piper:{p.stem}",
                "label": f"{p.stem} · Piper offline" + (f" ({lang})" if lang else ""),
                "backend": "piper",
                "lang": lang,
                "gender": _guess_gender(p.stem),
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

    winrt_voices, sapi_voices = _list_windows_voices()
    voices.extend(winrt_voices)
    voices.extend(sapi_voices)

    def _voice_sort_key(v: dict[str, str]) -> tuple[int, int, int, str]:
        lang = (v.get("lang") or "").lower().replace("_", "-")
        lang_rank = (
            0 if lang == "pt-br"
            else 1 if lang.startswith("pt")
            else 2 if lang == "en-gb"
            else 3 if lang.startswith("en")
            else 4
        )
        backend_order = {"piper": 0, "winrt": 1, "kokoro": 2, "sapi5": 3}
        backend_rank = backend_order.get(v.get("backend") or "", 9)
        g = (v.get("gender") or "").lower()
        gender_rank = 0 if g == "male" else (1 if g != "female" else 2)
        return (lang_rank, backend_rank, gender_rank, (v.get("label") or "").lower())

    voices.sort(key=_voice_sort_key)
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


def _run_piper_binary(
    piper_bin: Path,
    model_path: Path,
    text: str,
    speed: float,
) -> tuple[bytes, str] | None:
    out_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f_out:
            out_path = Path(f_out.name)
        length_scale = max(0.75, min(1.35, 1.0 / max(speed, 0.5)))
        cmd = [
            str(piper_bin),
            "--model",
            str(model_path),
            "--config",
            f"{model_path}.json",
            "--length_scale",
            f"{length_scale:.2f}",
            "--output_file",
            str(out_path),
        ]
        # Important on Windows: run from piper.exe's directory so espeak-ng-data & DLLs are found.
        proc = subprocess.run(
            cmd,
            input=text.encode("utf-8"),
            capture_output=True,
            timeout=30,
            cwd=str(piper_bin.parent),
            shell=False,
            creationflags=_CREATE_NO_WINDOW if _IS_WINDOWS else 0,
        )
        if proc.returncode == 0:
            wav_bytes = out_path.read_bytes()
            if len(wav_bytes) > 64:
                return wav_bytes, _guess_gender(model_path.stem)
        err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
        logging.warning("piper CLI falhou (código %s): %s", proc.returncode, err[:240])
    except (OSError, subprocess.TimeoutExpired) as exc:
        logging.warning("Erro ao executar piper CLI: %s", exc)
    finally:
        if out_path is not None:
            try:
                out_path.unlink(missing_ok=True)
            except OSError:
                pass
    return None


def _try_piper(
    text: str,
    speed: float,
    preferred_stem: str | None = None,
    *,
    pt_only: bool = False,
) -> tuple[bytes, str] | None:
    global _piper_voice, _piper_model_path, _piper_failed
    model_path = find_piper_voice_model(preferred_stem, pt_only=pt_only)
    if model_path is None:
        return None

    # Prefer the standalone piper.exe binary first (zero Python 3.12 wheel issues on Windows).
    piper_bin = _find_piper_binary()
    if piper_bin is not None:
        res = _run_piper_binary(piper_bin, model_path, text, speed)
        if res is not None:
            return res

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
                        return wav_bytes, _guess_gender(model_path.stem)
                except ImportError:
                    _piper_failed = True
                except Exception as exc:
                    logging.warning("Piper Python TTS falhou (%s); tentando fallback.", exc)

    return None


def _reset_piper_cache() -> None:
    global _piper_voice, _piper_model_path, _piper_failed
    with _piper_lock:
        _piper_voice = None
        _piper_model_path = None
        _piper_failed = False


def _validate_safe_rel_path(rel: str) -> str:
    clean = (rel or "").strip().lstrip("/")
    if not clean or ".." in clean.split("/") or not _SAFE_REL_PATH_RE.match(clean):
        raise ValueError(f"Caminho inválido no catálogo de vozes: {rel}")
    return clean


def _download_to_file(url: str, dest: Path, *, timeout_s: int = 180, allowed_hosts: set[str]) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or (parsed.hostname or "").lower() not in allowed_hosts:
        raise ValueError(f"Host não permitido para download: {parsed.hostname}")

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest.with_suffix(dest.suffix + ".tmp")
    req = urllib.request.Request(url, headers={"User-Agent": "Bernardo-Voice-Installer/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp, open(tmp_path, "wb") as out:
            shutil.copyfileobj(resp, out, length=256 * 1024)
        os.replace(tmp_path, dest)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _load_full_catalog(refresh: bool = False) -> tuple[list[dict[str, Any]], bool]:
    """Return (entries, online_ok) merging curated voices with live rhasspy/piper-voices catalog."""
    now = time.time()
    with _CATALOG_LOCK:
        if not refresh and _CATALOG_CACHE["entries"] is not None and (now - _CATALOG_CACHE["ts"]) < 900:
            return _CATALOG_CACHE["entries"], bool(_CATALOG_CACHE["online"])

    by_id: dict[str, dict[str, Any]] = {v["id"]: dict(v, curated=True) for v in CURATED_PIPER_VOICES}
    online_ok = False
    try:
        req = urllib.request.Request(_HF_CATALOG_URL, headers={"User-Agent": "Bernardo-Voice-Catalog/1.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        if isinstance(raw, dict):
            online_ok = True
            for key, meta in raw.items():
                if not isinstance(key, str) or not _VOICE_ID_RE.match(key) or not isinstance(meta, dict):
                    continue
                files = meta.get("files") or {}
                if not isinstance(files, dict):
                    continue
                onnx_rel = ""
                json_rel = ""
                size_bytes = 0
                for rel, finfo in files.items():
                    if not isinstance(rel, str):
                        continue
                    if rel.endswith(".onnx") and not rel.endswith(".onnx.json"):
                        onnx_rel = rel
                        if isinstance(finfo, dict):
                            size_bytes = int(finfo.get("size_bytes") or 0)
                    elif rel.endswith(".onnx.json"):
                        json_rel = rel
                if not onnx_rel or not json_rel:
                    continue
                try:
                    onnx_rel = _validate_safe_rel_path(onnx_rel)
                    json_rel = _validate_safe_rel_path(json_rel)
                except ValueError:
                    continue

                lang_meta = meta.get("language") or {}
                lang_code = str(lang_meta.get("code") or key.split("-", 1)[0]).replace("-", "_")
                lang_native = str(lang_meta.get("name_native") or "")
                speaker_name = str(meta.get("name") or key).replace("_", " ").title()
                quality = str(meta.get("quality") or "medium")
                size_mb = max(1, round(size_bytes / (1024 * 1024))) if size_bytes > 0 else 63
                existing = by_id.get(key)
                by_id[key] = {
                    "id": key,
                    "name": existing["name"] if existing else f"{speaker_name} ({_guess_gender(key) if _guess_gender(key) != 'Unknown' else lang_native or lang_code})",
                    "lang": lang_code,
                    "lang_label": _lang_label_from_code(lang_code),
                    "quality": quality,
                    "gender": existing["gender"] if existing else _guess_gender(key),
                    "size_mb": size_mb,
                    "license": "CC0 / Livre",
                    "curated": bool(existing),
                    "onnx_rel": onnx_rel,
                    "json_rel": json_rel,
                }
    except Exception as exc:
        logging.warning("Falha ao buscar catálogo online de vozes Piper: %s", exc)

    entries = list(by_id.values())

    def _sort_key(item: dict[str, Any]) -> tuple[int, int, str, str]:
        lang = str(item.get("lang") or "").lower()
        lang_rank = 0 if lang == "pt_br" else (1 if lang.startswith("pt") else (2 if lang == "en_gb" else (3 if lang.startswith("en") else 4)))
        curated_rank = 0 if item.get("curated") else 1
        return (lang_rank, curated_rank, str(item.get("name") or "").lower(), str(item.get("id") or ""))

    entries.sort(key=_sort_key)
    with _CATALOG_LOCK:
        _CATALOG_CACHE["ts"] = now
        _CATALOG_CACHE["entries"] = entries
        _CATALOG_CACHE["online"] = online_ok
    return entries, online_ok


def fetch_voice_catalog(refresh: bool = False, lang: str = "", q: str = "") -> dict[str, Any]:
    entries, online_ok = _load_full_catalog(refresh=refresh)
    installed_stems = {p.stem for p in _list_piper_models()}

    lang_f = (lang or "").strip().lower().replace("-", "_")
    q_f = (q or "").strip().lower()

    out: list[dict[str, Any]] = []
    for item in entries:
        il = str(item.get("lang") or "").lower().replace("-", "_")
        if lang_f and lang_f != "all":
            if lang_f == "pt":
                if not il.startswith("pt"):
                    continue
            elif lang_f == "en":
                if not il.startswith("en"):
                    continue
            elif il != lang_f:
                continue
        if q_f:
            hay = f"{item['id']} {item['name']} {item['lang']} {item['lang_label']} {item['quality']}".lower()
            if q_f not in hay:
                continue
        out.append(
            {
                "id": item["id"],
                "name": item["name"],
                "lang": item["lang"],
                "lang_label": item["lang_label"],
                "quality": item["quality"],
                "gender": item["gender"],
                "size_mb": item["size_mb"],
                "license": item["license"],
                "curated": bool(item.get("curated")),
                "installed": item["id"] in installed_stems,
            }
        )

    eng = piper_engine_status()
    return {
        "voices": out[:120],
        "total": len(out),
        "online": online_ok,
        "piper_ready": bool(eng["ready"]),
        "piper_backend": eng["backend"],
    }


def _safe_extract_zip(zip_path: Path, dest_dir: Path) -> None:
    """Safely extract zip contents, blocking Zip Slip path traversal."""
    dest_resolved = dest_dir.resolve()
    dest_prefix = str(dest_resolved) + os.sep
    dest_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            target = (dest_resolved / member.filename).resolve()
            if str(target) != str(dest_resolved) and not str(target).startswith(dest_prefix):
                raise ValueError(f"Arquivo ZIP contém caminho inválido: {member.filename}")
        zf.extractall(dest_resolved)


def install_piper_engine() -> dict[str, Any]:
    """Download and extract the standalone official Piper binary (fixes Windows Python 3.12 pip errors)."""
    current = piper_engine_status()
    if current["ready"]:
        return {"ok": True, "already_installed": True, **current}
    if not _IS_WINDOWS:
        raise RuntimeError(
            "Instalação automática do binário está configurada para Windows. No Linux/macOS, instale `piper-tts` no ambiente Python."
        )

    with _INSTALL_LOCK:
        current = piper_engine_status()
        if current["ready"]:
            return {"ok": True, "already_installed": True, **current}

        zip_url = _PIPER_WIN_ZIP_FALLBACK
        try:
            req = urllib.request.Request(
                "https://api.github.com/repos/rhasspy/piper/releases/latest",
                headers={"User-Agent": "Bernardo-Voice-Installer/1.0"},
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                rel = json.loads(resp.read().decode("utf-8"))
            for asset in rel.get("assets") or []:
                name = str(asset.get("name") or "")
                url = str(asset.get("browser_download_url") or "")
                if name.lower() == "piper_windows_amd64.zip" and url.startswith("https://github.com/"):
                    zip_url = url
                    break
        except Exception as exc:
            logging.info("Usando link padrão do Piper Windows (%s).", exc)

        tmp_zip: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tf:
                tmp_zip = Path(tf.name)
            _download_to_file(
                zip_url,
                tmp_zip,
                timeout_s=240,
                allowed_hosts={"github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"},
            )
            _PIPER_BIN_DIR.mkdir(parents=True, exist_ok=True)
            _safe_extract_zip(tmp_zip, _PIPER_BIN_DIR)
            # Flatten nested piper/piper.exe if archive includes a top-level piper/ folder.
            nested = _PIPER_BIN_DIR / "piper" / "piper.exe"
            top = _PIPER_BIN_DIR / "piper.exe"
            if nested.is_file() and not top.is_file():
                for child in nested.parent.iterdir():
                    target = _PIPER_BIN_DIR / child.name
                    if target.exists():
                        if target.is_dir():
                            shutil.rmtree(target)
                        else:
                            target.unlink()
                    shutil.move(str(child), str(target))
                try:
                    nested.parent.rmdir()
                except OSError:
                    pass
        except Exception as exc:
            raise RuntimeError(f"Falha ao baixar o motor Piper portátil: {exc}") from exc
        finally:
            if tmp_zip is not None:
                try:
                    tmp_zip.unlink(missing_ok=True)
                except OSError:
                    pass

        _reset_piper_cache()
        status = piper_engine_status()
        if not status["ready"]:
            raise RuntimeError("Download do Piper concluído, mas piper.exe não foi encontrado em voices/piper/.")
        return {"ok": True, "already_installed": False, **status}


def install_voice_from_catalog(voice_id: str) -> dict[str, Any]:
    """Download a voice from the verified rhasspy/piper-voices catalog into Bernardo/voices/."""
    vid = (voice_id or "").strip()
    if not _VOICE_ID_RE.match(vid):
        raise ValueError("Identificador de voz inválido.")

    entries, _ = _load_full_catalog(refresh=False)
    match = next((e for e in entries if e["id"] == vid), None)
    if match is None:
        # Refresh once in case the user picked a newly added voice.
        entries, _ = _load_full_catalog(refresh=True)
        match = next((e for e in entries if e["id"] == vid), None)
    if match is None:
        raise ValueError(f"Voz não encontrada no catálogo oficial: {vid}")

    onnx_rel = _validate_safe_rel_path(match["onnx_rel"])
    json_rel = _validate_safe_rel_path(match["json_rel"])

    voices_root = _VOICES_DIR.resolve()
    voices_root.mkdir(parents=True, exist_ok=True)
    onnx_dest = (voices_root / f"{vid}.onnx").resolve()
    json_dest = (voices_root / f"{vid}.onnx.json").resolve()
    if onnx_dest.parent != voices_root or json_dest.parent != voices_root:
        raise ValueError("Destino de instalação fora da pasta voices/.")

    onnx_url = _HF_PIPER_BASE + urllib.parse.quote(onnx_rel, safe="/") + "?download=true"
    json_url = _HF_PIPER_BASE + urllib.parse.quote(json_rel, safe="/") + "?download=true"
    hf_hosts = {
        "huggingface.co",
        "cdn-lfs.huggingface.co",
        "cdn-lfs-us-1.huggingface.co",
        "cdn-lfs-eu-1.huggingface.co",
        "cas-bridge.xethub.hf.co",
    }

    with _INSTALL_LOCK:
        # Also auto-install standalone piper.exe on Windows if missing so the voice works immediately.
        engine_msg = ""
        if _IS_WINDOWS and not piper_engine_status()["ready"]:
            try:
                install_piper_engine()
            except Exception as exc:
                engine_msg = str(exc)

        try:
            _download_to_file(onnx_url, onnx_dest, timeout_s=300, allowed_hosts=hf_hosts)
            _download_to_file(json_url, json_dest, timeout_s=60, allowed_hosts=hf_hosts)
            if onnx_dest.stat().st_size < 1_000_000:
                raise RuntimeError("Arquivo .onnx baixado veio incompleto.")
            json.loads(json_dest.read_text(encoding="utf-8"))
        except Exception as exc:
            for p in (onnx_dest, json_dest):
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass
            raise RuntimeError(f"Falha ao baixar a voz {vid}: {exc}") from exc

    _reset_piper_cache()
    eng = piper_engine_status()
    return {
        "ok": True,
        "installed": True,
        "voice_id": f"piper:{vid}",
        "id": vid,
        "name": match["name"],
        "lang": match["lang"],
        "piper_ready": bool(eng["ready"]),
        "piper_backend": eng["backend"],
        "engine_warning": engine_msg,
    }


def delete_installed_voice(voice_id: str) -> dict[str, Any]:
    raw = (voice_id or "").strip()
    if raw.startswith("piper:"):
        raw = raw[6:].strip()
    if not _VOICE_ID_RE.match(raw):
        raise ValueError("Identificador de voz inválido.")
    voices_root = _VOICES_DIR.resolve()
    onnx_path = (voices_root / f"{raw}.onnx").resolve()
    json_path = (voices_root / f"{raw}.onnx.json").resolve()
    if onnx_path.parent != voices_root or json_path.parent != voices_root:
        raise ValueError("Caminho de voz inválido.")
    removed = False
    for p in (onnx_path, json_path):
        if p.is_file():
            p.unlink()
            removed = True
    _reset_piper_cache()
    return {"ok": True, "removed": removed, "id": raw}


def _try_kokoro(text: str, voice_id: str | None, speed: float) -> tuple[bytes, str] | None:
    global _kokoro_failed
    if _kokoro_failed:
        return None
    with _kokoro_lock:
        if _kokoro_failed:
            return None
        try:
            import numpy as np  # type: ignore[import-not-found]
            raw_voice = (voice_id or "").strip()
            voice = raw_voice if raw_voice.startswith(("pm_", "pf_", "bm_", "bf_", "am_", "af_")) else "pm_alex"
            lang_code = "b" if voice.startswith(("bm_", "bf_")) else ("a" if voice.startswith(("am_", "af_")) else "p")
            pipeline = _kokoro_pipelines.get(lang_code)
            if pipeline is None:
                from kokoro import KPipeline  # type: ignore[import-not-found]
                pipeline = KPipeline(lang_code=lang_code)
                _kokoro_pipelines[lang_code] = pipeline
            gender = "Female" if ("f_" in voice[:3]) else "Male"
            chunks = []
            for _, _, audio in pipeline(text, voice=voice, speed=speed):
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


def _run_windows_ps_tts(
    script: str,
    text: str,
    *,
    voice_hint: str = "",
    rate: int = 0,
    speaking_rate: float = 1.0,
    require_pt: bool = False,
    label: str = "Windows TTS",
) -> tuple[bytes, str]:
    if not _IS_WINDOWS:
        raise RuntimeError(f"TTS local ({label}) disponível apenas no Windows.")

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
        env["BERNARDO_TTS_SPEAKING_RATE"] = f"{max(0.5, min(2.0, float(speaking_rate))):.2f}"
        env["BERNARDO_TTS_VOICE"] = voice_hint
        env["BERNARDO_TTS_REQUIRE_PT"] = "1" if require_pt else "0"

        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                script,
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            shell=False,
            creationflags=_CREATE_NO_WINDOW,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
            raise RuntimeError(f"{label} falhou ({proc.returncode}): {detail[:240]}")

        wav_bytes = out_path.read_bytes()
        if len(wav_bytes) < 64:
            raise RuntimeError(f"{label} gerou um arquivo de áudio vazio.")
        gender = (proc.stdout.strip().splitlines() or ["Unknown"])[-1].strip()
        return wav_bytes, gender
    finally:
        for p in (in_path, out_path):
            if p is not None:
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass


def _synthesize_winrt(
    text: str,
    *,
    speed: float = 1.0,
    voice_hint: str = "",
    require_pt: bool = False,
) -> tuple[bytes, str]:
    return _run_windows_ps_tts(
        _WINRT_TTS_POWERSHELL,
        text,
        voice_hint=voice_hint,
        speaking_rate=speed,
        require_pt=require_pt,
        label="Windows OneCore",
    )


def _synthesize_sapi5(
    text: str,
    *,
    rate: int = 0,
    voice_hint: str = "",
    require_pt: bool = False,
) -> tuple[bytes, str]:
    return _run_windows_ps_tts(
        _TTS_POWERSHELL_SCRIPT,
        text,
        voice_hint=voice_hint,
        rate=rate,
        require_pt=require_pt,
        label="SAPI5",
    )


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


def _try_windows_ptbr(cleaned: str, *, speed: float, rate: int) -> tuple[bytes, str] | None:
    if not _IS_WINDOWS:
        return None
    try:
        return _synthesize_winrt(cleaned, speed=speed, require_pt=True)
    except Exception as exc:
        logging.debug("WinRT pt-BR indisponível (%s); tentando SAPI5 pt-BR.", exc)
    try:
        return _synthesize_sapi5(cleaned, rate=rate, require_pt=True)
    except Exception as exc:
        logging.debug("SAPI5 pt-BR indisponível (%s).", exc)
    return None


def _windows_fallback(cleaned: str, *, speed: float, rate: int, voice_hint: str = "") -> tuple[bytes, str]:
    last_err: Exception | None = None
    try:
        return _synthesize_winrt(cleaned, speed=speed, voice_hint=voice_hint, require_pt=False)
    except Exception as exc:
        last_err = exc
        logging.debug("WinRT fallback falhou (%s); tentando SAPI5.", exc)
    try:
        return _synthesize_sapi5(cleaned, rate=rate, voice_hint=voice_hint, require_pt=False)
    except Exception as exc:
        raise exc from last_err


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

    rate = _speed_to_sapi_rate(speed, fx_id)

    # 1. Explicit voice selection prefixes ("piper:", "winrt:", "sapi:", "kokoro:").
    if raw_vid.startswith("piper:"):
        stem = raw_vid[6:].strip()
        piper_res = _try_piper(cleaned, speed=speed, preferred_stem=stem)
        if piper_res is not None:
            wav_bytes, gender = piper_res
            return apply_voice_effect(wav_bytes, effect=fx_id, gender=gender), "audio/wav"
        logging.warning("Voz Piper selecionada '%s' indisponível; usando pt-BR local de reserva.", stem)
        pt_win = _try_windows_ptbr(cleaned, speed=speed, rate=rate)
        if pt_win is not None:
            wav_bytes, gender = pt_win
            return apply_voice_effect(wav_bytes, effect=fx_id, gender=gender), "audio/wav"
        wav_bytes, gender = _windows_fallback(cleaned, speed=speed, rate=rate)
        return apply_voice_effect(wav_bytes, effect=fx_id, gender=gender), "audio/wav"

    if raw_vid.startswith("winrt:"):
        wname = raw_vid[6:].strip()
        try:
            wav_bytes, gender = _synthesize_winrt(cleaned, speed=speed, voice_hint=wname)
            return apply_voice_effect(wav_bytes, effect=fx_id, gender=gender), "audio/wav"
        except Exception as exc:
            logging.warning("WinRT '%s' falhou (%s); tentando SAPI5.", wname, exc)
            wav_bytes, gender = _windows_fallback(cleaned, speed=speed, rate=rate, voice_hint=wname)
            return apply_voice_effect(wav_bytes, effect=fx_id, gender=gender), "audio/wav"

    if raw_vid.startswith("sapi:"):
        sname = raw_vid[5:].strip()
        try:
            wav_bytes, gender = _synthesize_sapi5(cleaned, rate=rate, voice_hint=sname)
            return apply_voice_effect(wav_bytes, effect=fx_id, gender=gender), "audio/wav"
        except Exception as exc:
            logging.warning("SAPI5 '%s' falhou (%s); tentando WinRT.", sname, exc)
            wav_bytes, gender = _synthesize_winrt(cleaned, speed=speed, voice_hint=sname)
            return apply_voice_effect(wav_bytes, effect=fx_id, gender=gender), "audio/wav"

    if raw_vid.startswith("kokoro:"):
        kid = raw_vid[7:].strip()
        kokoro_res = _try_kokoro(cleaned, voice_id=kid, speed=speed)
        if kokoro_res is not None:
            wav_bytes, gender = kokoro_res
            return apply_voice_effect(wav_bytes, effect=fx_id, gender=gender), "audio/wav"
        pt_win = _try_windows_ptbr(cleaned, speed=speed, rate=rate)
        if pt_win is not None:
            wav_bytes, gender = pt_win
            return apply_voice_effect(wav_bytes, effect=fx_id, gender=gender), "audio/wav"
        wav_bytes, gender = _windows_fallback(cleaned, speed=speed, rate=rate)
        return apply_voice_effect(wav_bytes, effect=fx_id, gender=gender), "audio/wav"

    # Unprefixed explicit voice hint (e.g. "Daniel" or "Faber"): match across engines before Auto.
    if raw_vid:
        if raw_vid.startswith(("bm_", "bf_", "am_", "af_", "pm_", "pf_")):
            kokoro_res = _try_kokoro(cleaned, voice_id=raw_vid, speed=speed)
            if kokoro_res is not None:
                wav_bytes, gender = kokoro_res
                return apply_voice_effect(wav_bytes, effect=fx_id, gender=gender), "audio/wav"
        piper_exact = _try_piper(cleaned, speed=speed, preferred_stem=raw_vid)
        if piper_exact is not None:
            wav_bytes, gender = piper_exact
            return apply_voice_effect(wav_bytes, effect=fx_id, gender=gender), "audio/wav"
        if _IS_WINDOWS:
            try:
                wav_bytes, gender = _synthesize_winrt(cleaned, speed=speed, voice_hint=raw_vid)
                return apply_voice_effect(wav_bytes, effect=fx_id, gender=gender), "audio/wav"
            except Exception:
                try:
                    wav_bytes, gender = _synthesize_sapi5(cleaned, rate=rate, voice_hint=raw_vid)
                    return apply_voice_effect(wav_bytes, effect=fx_id, gender=gender), "audio/wav"
                except Exception:
                    pass

    # 2. Automatic best-available offline voice order (strictly pt-BR first!).
    online_mp3 = _try_optional_online_edge_tts(cleaned)
    if online_mp3:
        return online_mp3, "audio/mpeg"

    piper_pt = _try_piper(cleaned, speed=speed, pt_only=True)
    if piper_pt is not None:
        wav_bytes, gender = piper_pt
        return apply_voice_effect(wav_bytes, effect=fx_id, gender=gender), "audio/wav"

    win_pt = _try_windows_ptbr(cleaned, speed=speed, rate=rate)
    if win_pt is not None:
        wav_bytes, gender = win_pt
        return apply_voice_effect(wav_bytes, effect=fx_id, gender=gender), "audio/wav"

    kokoro_pt = _try_kokoro(cleaned, voice_id="pm_alex", speed=speed)
    if kokoro_pt is not None:
        wav_bytes, gender = kokoro_pt
        return apply_voice_effect(wav_bytes, effect=fx_id, gender=gender), "audio/wav"

    # Non-pt fallback only when no Portuguese voice exists anywhere on this machine.
    piper_any = _try_piper(cleaned, speed=speed, pt_only=False)
    if piper_any is not None:
        wav_bytes, gender = piper_any
        return apply_voice_effect(wav_bytes, effect=fx_id, gender=gender), "audio/wav"

    wav_bytes, gender = _windows_fallback(cleaned, speed=speed, rate=rate)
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
    piper_model = find_piper_voice_model(pt_only=True)
    if piper_model is not None and piper_engine_status()["ready"]:
        return {
            "available": True,
            "backend": "piper+jarvis-fx",
            "voice_id": f"piper:{piper_model.stem}",
            "speed": 1.05,
        }
    if _IS_WINDOWS:
        winrt, _ = _list_windows_voices()
        pt_win = next((v for v in winrt if "pt" in (v.get("lang") or "").lower()), None)
        return {
            "available": True,
            "backend": "winrt+jarvis-fx" if pt_win else "windows+jarvis-fx",
            "voice_id": pt_win["id"] if pt_win else "",
            "speed": 1.05,
        }
    piper_any = find_piper_voice_model(pt_only=False)
    if piper_any is not None and piper_engine_status()["ready"]:
        return {
            "available": True,
            "backend": "piper+jarvis-fx",
            "voice_id": f"piper:{piper_any.stem}",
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
