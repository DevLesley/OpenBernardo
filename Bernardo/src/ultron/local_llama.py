"""Motor local: roda o llama-server (llama.cpp) com um GGUF da pasta models/."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[2]
MODELS_DIR = ROOT / "models"
EXE = ROOT / "llama" / ("llama-server.exe" if os.name == "nt" else "llama-server")
PORT = 11436  # fora da 11434/11435, usadas pelo Ollama
URL = f"http://127.0.0.1:{PORT}"
# O Bernardo ainda pede o modelo por este nome antigo; o servidor responde pelos dois.
ALIASES = "local,qwen3.5:2b"


def find_models() -> list[Path]:
    """GGUFs utilizáveis em models/ (ignora projetores e partes 2+ de modelos divididos)."""
    found = []
    for path in sorted(MODELS_DIR.rglob("*")):
        name = path.name.lower()
        if not (path.is_file() and name.endswith(".gguf")) or "mmproj" in name:
            continue
        if "-of-" in name and "-00001-of-" not in name:
            continue
        found.append(path)
    return found


def stop() -> None:
    """Encerra o llama-server desta pasta, inclusive um que tenha sobrado de antes."""
    for proc in psutil.process_iter(["exe"]):
        try:
            if proc.info["exe"] and Path(proc.info["exe"]) == EXE:
                proc.terminate()
                proc.wait(10)
        except psutil.Error:
            pass


def start(model: Path, log_file, ctx: str, gpu: bool = True) -> subprocess.Popen:
    """Troca o modelo em execução. O carregamento continua em segundo plano."""
    stop()
    return subprocess.Popen(
        [
            str(EXE),
            # relativo: não depende de acentos no caminho da pasta do usuário
            *("--model", os.path.relpath(model, EXE.parent)),
            *("--alias", ALIASES),
            *("--host", "127.0.0.1", "--port", str(PORT)),
            *("--ctx-size", ctx),
            *("--reasoning", "off"),  # sem "pensar": resposta bem mais rápida
            "--jinja",  # necessário para as ferramentas do assistente
            "--offline",
            # sem "--device none" o llama-server usa a placa de vídeo (Vulkan), se houver
            *(() if gpu and not os.environ.get("ULTRON_NO_GPU") else ("--device", "none")),
        ],
        cwd=EXE.parent,
        stdout=log_file,
        stderr=log_file,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
