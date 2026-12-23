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
_SRC_DIR = _ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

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


def _redirect_stdio_if_missing(log_path: Path) -> None:
    """Under pythonw.exe on Windows, sys.stdout and sys.stderr are None.

    Uvicorn and logging handlers crash with AttributeError: 'NoneType' object
    has no attribute 'isatty' if stdout/stderr stay None.
    """
    if sys.stdout is None or sys.stderr is None:
        stream = open(log_path, "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = stream
        if sys.stderr is None:
            sys.stderr = stream


def _setup_logging(log_dir: Path) -> Path:
    log_path = log_dir / "desktop.log"
    _redirect_stdio_if_missing(log_path)
    handlers: list[logging.Handler] = [
        logging.FileHandler(log_path, encoding="utf-8"),
    ]
    if sys.stdout is not None and not getattr(sys.stdout, "name", "").endswith("desktop.log"):
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=handlers,
        force=True,
    )
    return log_path


def _port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


def _health_ok(url: str, timeout: float = 0.75) -> bool:
    try:
        with urllib.request.urlopen(f"{url}/health", timeout=timeout) as resp:
            return resp.status == 200
    except (urllib.error.URLError, OSError):
        return False


def _find_first_gguf() -> Path | None:
    models_dir = _ROOT / "models"
    if not models_dir.exists():
        return None
    for path in sorted(models_dir.rglob("*.gguf")):
        if path.is_file():
            return path
    return None


def _start_llama_server(log_dir: Path) -> tuple[subprocess.Popen[bytes] | None, object | None]:
    if _port_open(_SERVER_HOST, _LLAMA_PORT):
        logging.info("llama-server já está ativo na porta %d.", _LLAMA_PORT)
        return None, None
    exe_name = "llama-server.exe" if _IS_WINDOWS else "llama-server"
    llama_exe = _ROOT / "llama" / exe_name
    model = _find_first_gguf()
    if not llama_exe.is_file():
        logging.info("llama-server não encontrado em %s (continuando sem motor local).", llama_exe)
        return None, None
    if model is None:
        logging.info("Nenhum modelo .gguf em models/ (continuando sem motor local).")
        return None, None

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
    try:
        proc = subprocess.Popen(cmd, **kwargs)
        return proc, log_file
    except OSError:
        logging.exception("Falha ao iniciar llama-server (continuando sem motor local).")
        log_file.close()
        return None, None


def _wait_and_open(url: str) -> None:
    for _ in range(120):
        if _health_ok(url, timeout=0.5):
            logging.info("Abrindo interface em %s", url)
            try:
                if _IS_WINDOWS:
                    os.startfile(url)  # type: ignore[attr-defined]
                else:
                    webbrowser.open(url, new=2)
            except OSError:
                webbrowser.open(url, new=2)
            return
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
    logging.info("Iniciando Bernardo desktop (root=%s, host=%s, port=%d)", _ROOT, args.host, args.port)

    os.environ.setdefault("LLAMA_SERVER_URL", f"http://{_SERVER_HOST}:{_LLAMA_PORT}")
    os.environ.setdefault("ULTRON_PORT", str(args.port))

    url = f"http://{args.host}:{args.port}"

    # Se outra instância do Bernardo já estiver rodando e saudável, apenas abre a interface.
    if _health_ok(url, timeout=0.75):
        logging.info("Bernardo já está ativo em %s.", url)
        if args.open:
            try:
                if _IS_WINDOWS:
                    os.startfile(url)  # type: ignore[attr-defined]
                else:
                    webbrowser.open(url, new=2)
            except OSError:
                webbrowser.open(url, new=2)
        return 0

    static_index = _ROOT / "src" / "ultron" / "server" / "static" / "index.html"
    if not static_index.is_file():
        logging.warning("Interface compilada ausente em %s", static_index)

    llama_proc, llama_log = _start_llama_server(log_dir)

    def _cleanup() -> None:
        if llama_proc is not None and llama_proc.poll() is None:
            logging.info("Encerrando llama-server...")
            llama_proc.terminate()
            try:
                llama_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                llama_proc.kill()
        if llama_log is not None:
            try:
                llama_log.close()
            except Exception:
                pass

    atexit.register(_cleanup)

    try:
        import uvicorn

        from ultron.server.app import app

        if args.open:
            threading.Thread(target=_wait_and_open, args=(url,), daemon=True).start()

        # log_config=None evita que o uvicorn tente usar isatty() em stdout/stderr nulos (pythonw.exe).
        uvicorn.run(
            app,
            host=args.host,
            port=args.port,
            log_level="info",
            log_config=None,
            access_log=False,
        )
        return 0
    except Exception:
        logging.exception("Erro fatal ao iniciar o servidor do Bernardo.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
