"""Bernardo desktop launcher: starts llama-server (if present), FastAPI API, and opens the UI."""

from __future__ import annotations

import argparse
import atexit
import logging
import os
import platform
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_SERVER_HOST = "127.0.0.1"
_SERVER_PORT = int(os.environ.get("ULTRON_PORT", "8000"))
_LLAMA_PORT = int(os.environ.get("LLAMA_PORT", "11436"))
_IS_WINDOWS = platform.system() == "Windows"


def _log_dir() -> Path:
    if _IS_WINDOWS:
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    out = base / "Bernardo"
    out.mkdir(parents=True, exist_ok=True)
    return out


def _setup_logging(log_dir: Path) -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[
            logging.FileHandler(log_dir / "desktop.log", encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
    )


def _port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


def _find_first_gguf() -> Path | None:
    models_dir = _ROOT / "models"
    if not models_dir.exists():
        return None
    for path in sorted(models_dir.rglob("*.gguf")):
        if path.is_file():
            return path
    return None


def _start_llama_server(log_dir: Path) -> subprocess.Popen[bytes] | None:
    if _port_open(_SERVER_HOST, _LLAMA_PORT):
        logging.info("llama-server já está ativo na porta %d.", _LLAMA_PORT)
        return None
    exe_name = "llama-server.exe" if _IS_WINDOWS else "llama-server"
    llama_exe = _ROOT / "llama" / exe_name
    model = _find_first_gguf()
    if not llama_exe.is_file():
        logging.info("llama-server não encontrado em %s (continuando sem motor local).", llama_exe)
        return None
    if model is None:
        logging.info("Nenhum modelo .gguf em models/ (continuando sem motor local).")
        return None

    log_file = open(log_dir / "llama-server.log", "ab")
    cmd = [
        str(llama_exe),
        "-m",
        str(model),
        "--host",
        _SERVER_HOST,
        "--port",
        str(_LLAMA_PORT),
        "-c",
        "4096",
    ]
    kwargs: dict = {
        "cwd": str(llama_exe.parent),
        "stdout": log_file,
        "stderr": subprocess.STDOUT,
        "stdin": subprocess.DEVNULL,
        "shell": False,
    }
    if _IS_WINDOWS:
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

    logging.info("Iniciando llama-server com %s na porta %d...", model.name, _LLAMA_PORT)
    proc = subprocess.Popen(cmd, **kwargs)
    return proc


def _wait_and_open(url: str) -> None:
    for _ in range(40):
        try:
            with urllib.request.urlopen(f"{url}/health", timeout=0.5) as resp:
                if resp.status == 200:
                    logging.info("Abrindo interface em %s", url)
                    webbrowser.open(url, new=2)
                    return
        except (urllib.error.URLError, OSError):
            time.sleep(0.25)
    logging.warning("Tempo esgotado aguardando %s/health.", url)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bernardo Desktop Launcher")
    parser.add_argument("--open", action="store_true", help="Abre a interface no navegador.")
    parser.add_argument("--host", default=_SERVER_HOST)
    parser.add_argument("--port", type=int, default=_SERVER_PORT)
    args = parser.parse_args(argv)

    log_dir = _log_dir()
    _setup_logging(log_dir)
    os.environ.setdefault("LLAMA_SERVER_URL", f"http://{_SERVER_HOST}:{_LLAMA_PORT}")
    os.environ.setdefault("ULTRON_PORT", str(args.port))

    llama_proc = _start_llama_server(log_dir)

    def _cleanup() -> None:
        if llama_proc is not None and llama_proc.poll() is None:
            logging.info("Encerrando llama-server...")
            llama_proc.terminate()
            try:
                llama_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                llama_proc.kill()

    atexit.register(_cleanup)

    url = f"http://{args.host}:{args.port}"
    if args.open:
        threading.Thread(target=_wait_and_open, args=(url,), daemon=True).start()

    import uvicorn

    from ultron.server.app import app

    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
