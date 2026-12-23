"""Bernardo desktop launcher: starts llama-server (if present), FastAPI API, and opens the UI."""

from __future__ import annotations

import argparse
import logging
import os
import platform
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


def _setup_logging(log_path: Path) -> None:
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


def _monitor_llama(proc: subprocess.Popen[bytes], log_path: Path) -> None:
    time.sleep(1.5)
    code = proc.poll()
    if code is not None:
        logging.warning(
            "llama-server encerrou logo ao iniciar (codigo %s). Verifique %s",
            code,
            log_path,
        )
        return
    url = f"http://{_SERVER_HOST}:{_LLAMA_PORT}/health"
    for _ in range(120):
        if proc.poll() is not None:
            logging.warning("llama-server parou durante o carregamento (codigo %s).", proc.returncode)
            return
        try:
            with urllib.request.urlopen(url, timeout=0.75) as resp:
                if resp.status == 200:
                    logging.info("llama-server pronto na porta %d.", _LLAMA_PORT)
                    return
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(0.5)


def _start_llama_server(log_dir: Path) -> None:
    try:
        from ultron.server import ultron_brain

        model = _find_first_gguf()
        ok, msg = ultron_brain.start_llama_server(
            model, log_dir=log_dir, port=_LLAMA_PORT
        )
        if ok:
            logging.info("%s", msg)
            proc = ultron_brain.get_managed_llama_proc()
            if proc is not None:
                threading.Thread(
                    target=_monitor_llama,
                    args=(proc, log_dir / "llama-server.log"),
                    daemon=True,
                ).start()
        else:
            logging.info("%s (continuando sem motor local).", msg)
    except Exception:
        logging.exception("Falha ao iniciar llama-server (continuando sem motor local).")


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
    _setup_logging(log_dir / "desktop.log")
    logging.info("Iniciando Bernardo desktop (root=%s, host=%s, port=%d)", _ROOT, args.host, args.port)

    os.environ.setdefault("LLAMA_SERVER_URL", f"http://{_SERVER_HOST}:{_LLAMA_PORT}")
    os.environ.setdefault("ULTRON_PORT", str(args.port))

    url = f"http://{args.host}:{args.port}"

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

    _start_llama_server(log_dir)

    try:
        import uvicorn

        from ultron.server.app import app

        if args.open:
            threading.Thread(target=_wait_and_open, args=(url,), daemon=True).start()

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
