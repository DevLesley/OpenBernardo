"""Bernardo local brain: routes direct PC commands and streaming local GGUF inference."""

from __future__ import annotations

import atexit
import json
import logging
import os
import platform
import re
import socket
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Iterator

from ultron.server import pc_control

_ROOT = Path(__file__).resolve().parents[3]
_MODELS_DIR = _ROOT / "models"
_DEFAULT_LLAMA_PORT = int(os.environ.get("LLAMA_PORT", "11436"))
_DEFAULT_ENGINE_URL = os.environ.get("LLAMA_SERVER_URL", f"http://127.0.0.1:{_DEFAULT_LLAMA_PORT}")
_OLLAMA_FALLBACK_URL = "http://127.0.0.1:11435"
_IS_WINDOWS = platform.system() == "Windows"
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

_llama_lock = threading.Lock()
_managed_proc: subprocess.Popen[bytes] | None = None
_managed_log: Any = None
_managed_model: Path | None = None

_OPEN_APP_RE = re.compile(
    r"^\s*(?:por favor\s+)?(?:abr[ae]|abrir|inicia|iniciar|execute|executar|open)\s+"
    r"(?:o\s+|a\s+|os\s+|as\s+)?(?:aplicativo\s+|app\s+|programa\s+)?(.+?)\s*[.!]*$",
    re.IGNORECASE,
)
_OPEN_SITE_RE = re.compile(
    r"^\s*(?:por favor\s+)?(?:abr[ae]|abrir|acesse|acessar|open)\s+"
    r"(?:o\s+site\s+|site\s+)?((?:https?://)?[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/\S*)?)\s*[.!]*$",
    re.IGNORECASE,
)
_SCREENSHOT_RE = re.compile(
    r"\b(print|screenshot|captura(?:r)?(?:\s+a)?\s+tela|tira(?:r)?\s+(?:um\s+)?print)\b",
    re.IGNORECASE,
)
_STOP_RE = re.compile(
    r"^\s*(?:pare|parar|para\s+tudo|pare\s+tudo|stop|cancelar)\s*[.!]*$",
    re.IGNORECASE,
)


def _log_dir() -> Path:
    if _IS_WINDOWS:
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    out = base / "Bernardo"
    out.mkdir(parents=True, exist_ok=True)
    return out


def _port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.4):
            return True
    except OSError:
        return False


def find_gguf_models() -> list[Path]:
    if not _MODELS_DIR.exists():
        return []
    return [p for p in sorted(_MODELS_DIR.rglob("*.gguf")) if p.is_file()]


def find_llama_exe() -> Path | None:
    exe_name = "llama-server.exe" if _IS_WINDOWS else "llama-server"
    candidate = _ROOT / "llama" / exe_name
    return candidate if candidate.is_file() else None


def resolve_gguf_path(requested: str | None) -> Path | None:
    models = find_gguf_models()
    if not models:
        return None
    if not requested:
        return models[0]
    req = requested.strip()
    if not req or req in {"ultron-free", "qwen3.5:2b", "local"}:
        return models[0]
    req_low = req.lower()
    models_root = _MODELS_DIR.resolve()
    for p in models:
        try:
            rel = p.relative_to(models_root).as_posix().lower()
        except ValueError:
            rel = p.name.lower()
        if req_low in {rel, p.name.lower(), p.stem.lower()}:
            return p
    return None


def _cleanup_managed_llama() -> None:
    global _managed_proc, _managed_log, _managed_model
    if _managed_proc is not None and _managed_proc.poll() is None:
        logging.info("Encerrando llama-server gerenciado...")
        _managed_proc.terminate()
        try:
            _managed_proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            _managed_proc.kill()
    _managed_proc = None
    _managed_model = None
    if _managed_log is not None:
        try:
            _managed_log.close()
        except Exception:
            pass
        _managed_log = None


atexit.register(_cleanup_managed_llama)


def get_managed_llama_proc() -> subprocess.Popen[bytes] | None:
    return _managed_proc


def start_llama_server(
    model_path: Path | None = None,
    *,
    force_restart: bool = False,
    log_dir: Path | None = None,
    port: int | None = None,
) -> tuple[bool, str]:
    """Start (or restart) the local llama-server binary for a GGUF in models/."""
    global _managed_proc, _managed_log, _managed_model
    target_port = port or _DEFAULT_LLAMA_PORT
    with _llama_lock:
        exe = find_llama_exe()
        if exe is None:
            return False, "llama-server não encontrado na pasta llama/."

        selected = model_path or (find_gguf_models()[0] if find_gguf_models() else None)
        if selected is None:
            return False, "Nenhum arquivo .gguf encontrado na pasta models/."

        # Security: strictly require the model file to stay inside models/.
        resolved_models = _MODELS_DIR.resolve()
        resolved_target = selected.resolve()
        if not str(resolved_target).startswith(str(resolved_models)):
            return False, "Caminho de modelo inválido (fora da pasta models/)."

        if not force_restart and _port_open("127.0.0.1", target_port):
            return True, f"llama-server já está ativo na porta {target_port}."

        if force_restart:
            _cleanup_managed_llama()

        target_log_dir = log_dir or _log_dir()
        log_file = open(target_log_dir / "llama-server.log", "ab")
        cmd = [
            str(exe),
            "-m",
            str(resolved_target),
            "--host",
            "127.0.0.1",
            "--port",
            str(target_port),
            "-c",
            "4096",
            "--alias",
            resolved_target.stem,
        ]
        kwargs: dict[str, Any] = {
            "cwd": str(exe.parent),
            "stdout": log_file,
            "stderr": subprocess.STDOUT,
            "stdin": subprocess.DEVNULL,
            "shell": False,
        }
        if _IS_WINDOWS:
            kwargs["creationflags"] = _CREATE_NO_WINDOW

        logging.info(
            "Iniciando llama-server com %s (alias=%s) na porta %d...",
            resolved_target.name,
            resolved_target.stem,
            target_port,
        )
        try:
            proc = subprocess.Popen(cmd, **kwargs)
        except OSError as exc:
            logging.exception("Falha ao iniciar llama-server.")
            log_file.close()
            return False, f"Falha ao iniciar llama-server: {exc}"

        _managed_proc = proc
        _managed_log = log_file
        _managed_model = resolved_target
        return True, f"Iniciando modelo local {resolved_target.name}..."


def _status_frame(event: dict[str, Any]) -> str:
    return f"\x1e{json.dumps(event, ensure_ascii=False)}\x1f"


def _last_user_text(messages: list[dict[str, Any]]) -> str:
    for msg in reversed(messages):
        if msg.get("role") == "user":
            content = msg.get("content", "")
            if isinstance(content, str):
                return content.strip()
            if isinstance(content, list):
                parts = [p.get("text", "") for p in content if isinstance(p, dict)]
                return " ".join(parts).strip()
    return ""


def _try_direct_pc_command(text: str, channel: str) -> tuple[str, str] | None:
    if not text:
        return None
    if _STOP_RE.match(text):
        pc_control.trigger_stop()
        pc_control.record_action(channel, "stop", text, "Tudo parado. O modo piloto foi desativado.")
        return ("stop", "Tudo parado. O modo piloto foi desativado.")

    if _SCREENSHOT_RE.search(text):
        res = pc_control.take_screenshot(channel=channel, include_image=False)
        return ("desktop_screenshot", res.get("message") or res.get("error", "Erro na captura."))

    site_match = _OPEN_SITE_RE.match(text)
    if site_match:
        target = site_match.group(1)
        res = pc_control.open_website(target, channel=channel)
        return ("open_website", res.get("message") or res.get("error", "Não consegui abrir o site."))

    app_match = _OPEN_APP_RE.match(text)
    if app_match:
        target = app_match.group(1).strip()
        if target.lower() in pc_control._COMMON_SITES:
            res = pc_control.open_website(target, channel=channel)
            return ("open_website", res.get("message") or res.get("error", "Não consegui abrir o site."))
        if target.lower() in pc_control._APP_ALIASES:
            res = pc_control.open_app(target, channel=channel)
            return ("open_app", res.get("message") or res.get("error", "Não consegui abrir o app."))

    return None


def _engine_base_url() -> str:
    raw = (
        os.environ.get("OPENJARVIS_ENGINE_URL")
        or os.environ.get("LLAMA_SERVER_URL")
        or _DEFAULT_ENGINE_URL
    ).rstrip("/")
    if raw.endswith("/v1"):
        raw = raw[:-3]
    return raw


def _probe_loaded_models(base_url: str, timeout: float = 1.5) -> list[str] | None:
    """Return loaded model IDs if the OpenAI-compatible server responds, else None."""
    try:
        req = urllib.request.Request(f"{base_url}/v1/models", method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        ids = [str(item["id"]) for item in data.get("data", []) if item.get("id")]
        return ids
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        return None


def _resolve_model(requested: str, loaded_ids: list[str]) -> str:
    """Match requested model against what llama-server/Ollama actually loaded."""
    if not loaded_ids:
        return requested or "qwen3.5:2b"
    req = (requested or "").strip()
    if req in loaded_ids:
        return req
    req_stem = Path(req).stem.lower() if req else ""
    for mid in loaded_ids:
        if req_stem and Path(mid).stem.lower() == req_stem:
            return mid
        if req and mid.lower() == req.lower():
            return mid
    return loaded_ids[0]


def _pick_engine() -> tuple[str | None, list[str]]:
    primary = _engine_base_url()
    models = _probe_loaded_models(primary)
    if models is not None:
        return primary, models

    if primary != _OLLAMA_FALLBACK_URL:
        ollama_models = _probe_loaded_models(_OLLAMA_FALLBACK_URL)
        if ollama_models is not None:
            return _OLLAMA_FALLBACK_URL, ollama_models
    return None, []


def parse_sse_line(line: str) -> str | None:
    """Extract a content delta from a single OpenAI-compatible SSE line."""
    text = line.strip()
    if not text.startswith("data:"):
        return None
    payload = text[5:].strip()
    if not payload or payload == "[DONE]":
        return None
    try:
        obj = json.loads(payload)
    except ValueError:
        return None
    choices = obj.get("choices") or []
    if not choices:
        return None
    delta = choices[0].get("delta") or {}
    content = delta.get("content")
    if isinstance(content, str) and content:
        return content
    message = choices[0].get("message") or {}
    msg_content = message.get("content")
    if isinstance(msg_content, str) and msg_content:
        return msg_content
    return None


def stream_local_llm(
    messages: list[dict[str, Any]],
    model: str = "qwen3.5:2b",
    *,
    temperature: float = 0.4,
    max_tokens: int = 512,
) -> Iterator[str]:
    """Stream tokens from local llama-server (or Ollama), starting llama-server on demand."""
    base_url, loaded_ids = _pick_engine()
    if base_url is None:
        gguf = resolve_gguf_path(model)
        if gguf is not None:
            ok, msg = start_llama_server(gguf)
            if ok:
                yield (
                    f"Iniciei o motor local com {gguf.name}. "
                    "O modelo está carregando na memória — aguarde alguns segundos e envie novamente."
                )
            else:
                yield f"Não consegui iniciar o modelo local: {msg}"
            return
        yield (
            "Nenhum modelo .gguf está ativo na pasta models/. "
            "Coloque um arquivo .gguf em models/ e abra o Bernardo novamente."
        )
        return

    resolved_model = _resolve_model(model, loaded_ids)
    payload = json.dumps(
        {
            "model": resolved_model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}/v1/chat/completions",
        data=payload,
        headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "event-stream" in ctype:
                for raw_line in resp:
                    delta = parse_sse_line(raw_line.decode("utf-8", errors="replace"))
                    if delta:
                        yield delta
                return
            data = json.loads(resp.read().decode("utf-8"))
            content = data["choices"][0]["message"]["content"]
            if content:
                yield content
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        if exc.code == 503 or "loading model" in body.lower():
            yield "O modelo local ainda está carregando na memória. Aguarde alguns segundos e tente novamente."
            return
        yield (
            f"O motor local retornou erro HTTP {exc.code} ao usar o modelo {resolved_model}. "
            "Verifique o arquivo llama-server.log em %LOCALAPPDATA%\\Bernardo."
        )
    except (urllib.error.URLError, TimeoutError, KeyError, ValueError) as exc:
        yield (
            "O motor de IA local não respondeu a tempo. "
            f"Confirme se o arquivo .gguf em models/ é válido e tente novamente. ({exc})"
        )


def _call_local_llm(
    messages: list[dict[str, Any]],
    model: str = "qwen3.5:2b",
    *,
    temperature: float = 0.4,
    max_tokens: int = 512,
) -> str:
    return "".join(
        stream_local_llm(messages, model=model, temperature=temperature, max_tokens=max_tokens)
    )


def reply(
    channel: str,
    messages: list[dict[str, Any]],
    model: str = "qwen3.5:2b",
    *,
    temperature: float = 0.4,
    max_tokens: int = 512,
) -> tuple[str, list[dict[str, Any]]]:
    """Handle one turn synchronously (used by UltronAgent, ChatPage, and channels)."""
    user_text = _last_user_text(messages)
    direct = _try_direct_pc_command(user_text, channel)
    if direct:
        tool, answer = direct
        return answer, [{"type": "tool", "name": tool, "phase": "end"}]
    return _call_local_llm(messages, model=model, temperature=temperature, max_tokens=max_tokens), []


def reply_stream(
    channel: str,
    messages: list[dict[str, Any]],
    *,
    events: bool = False,
    model: str = "qwen3.5:2b",
    temperature: float = 0.4,
    max_tokens: int = 512,
) -> Iterator[str]:
    """Yield streamed text (and optional orb status frames) for /v1/ultron/reply/stream."""
    user_text = _last_user_text(messages)
    direct = _try_direct_pc_command(user_text, channel)
    if direct:
        tool, answer = direct
        if events:
            yield _status_frame({"type": "tool", "name": tool, "phase": "start"})
        yield answer
        if events:
            yield _status_frame({"type": "tool", "name": tool, "phase": "end"})
        return

    yield from stream_local_llm(
        messages,
        model=model,
        temperature=temperature,
        max_tokens=max_tokens,
    )
