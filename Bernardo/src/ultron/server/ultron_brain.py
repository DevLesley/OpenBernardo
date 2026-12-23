"""Bernardo local brain: direct PC commands, bulletproof GGUF models/ manager, and SSE streaming."""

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
import time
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

_MIN_GGUF_BYTES = 1024 * 1024  # 1 MB minimum to filter empty/partial/HTML files
_SPLIT_SHARD_RE = re.compile(r"-(\d{5})-of-(\d{5})\.gguf$", re.IGNORECASE)
_GENERIC_ALIASES = {"", "ultron-free", "qwen3.5:2b", "local", "default"}

_llama_lock = threading.Lock()
_managed_proc: subprocess.Popen[bytes] | None = None
_managed_log: Any = None
_managed_log_path: Path | None = None
_managed_log_offset: int = 0
_managed_model: Path | None = None
_last_engine_error: str = ""
_last_reply_ms: int = 0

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


def _is_valid_gguf_header(path: Path) -> tuple[bool, str]:
    """Verify the file looks like a real GGUF model (magic bytes + sane size)."""
    try:
        size = path.stat().st_size
    except OSError as exc:
        return False, f"Erro ao ler arquivo: {exc}"
    if size < _MIN_GGUF_BYTES:
        return False, f"Arquivo pequeno demais ({size} bytes) — download incompleto?"
    try:
        with open(path, "rb") as fh:
            magic = fh.read(4)
    except OSError as exc:
        return False, f"Não foi possível abrir o arquivo: {exc}"
    if magic != b"GGUF":
        return False, "Cabeçalho inválido (não é um arquivo GGUF válido)."
    return True, ""


def _is_non_chat_gguf(name: str) -> bool:
    low = name.lower()
    if "mmproj" in low or "projector" in low:
        return True
    m = _SPLIT_SHARD_RE.search(low)
    if m and m.group(1) != "00001":
        return True
    return False


def inspect_gguf_models() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Inspect models/ returning (valid_models, invalid_files)."""
    valid: list[dict[str, Any]] = []
    invalid: list[dict[str, Any]] = []
    if not _MODELS_DIR.exists():
        return valid, invalid

    root_resolved = _MODELS_DIR.resolve()
    for path in sorted(_MODELS_DIR.rglob("*.gguf")):
        if not path.is_file():
            continue
        if _is_non_chat_gguf(path.name):
            continue
        try:
            rel = path.resolve().relative_to(root_resolved).as_posix()
        except ValueError:
            rel = path.name
        ok, reason = _is_valid_gguf_header(path)
        if not ok:
            invalid.append({"id": rel, "name": path.name, "reason": reason})
            continue
        stat = path.stat()
        valid.append(
            {
                "id": rel,
                "name": path.name,
                "stem": path.stem,
                "path": path,
                "size_bytes": stat.st_size,
                "size_mb": round(stat.st_size / (1024 * 1024), 1),
                "mtime": int(stat.st_mtime),
            }
        )
    return valid, invalid


def find_gguf_models() -> list[Path]:
    valid, _ = inspect_gguf_models()
    return [entry["path"] for entry in valid]


def find_llama_exe() -> Path | None:
    exe_name = "llama-server.exe" if _IS_WINDOWS else "llama-server"
    candidate = _ROOT / "llama" / exe_name
    return candidate if candidate.is_file() else None


def resolve_gguf_path(requested: str | None) -> Path | None:
    valid, _ = inspect_gguf_models()
    if not valid:
        return None
    req = (requested or "").strip()
    if req.lower() in _GENERIC_ALIASES:
        return valid[0]["path"]
    req_low = req.lower().replace("\\", "/")
    req_stem = Path(req).stem.lower()
    for entry in valid:
        if req_low in {entry["id"].lower(), entry["name"].lower(), entry["stem"].lower()}:
            return entry["path"]
    for entry in valid:
        if req_stem and entry["stem"].lower() == req_stem:
            return entry["path"]
    return None


def _read_log_tail(log_path: Path | None, offset: int = 0, max_chars: int = 400) -> str:
    if log_path is None or not log_path.is_file():
        return ""
    try:
        with open(log_path, "rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            start = min(offset, size) if offset > 0 else max(0, size - 2048)
            fh.seek(start)
            text = fh.read().decode("utf-8", errors="replace").strip()
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        snippet = " | ".join(lines[-4:])
        return snippet[-max_chars:]
    except OSError:
        return ""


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


def _spawn_llama_attempt(
    exe: Path,
    cmd: list[str],
    llama_log_path: Path,
) -> tuple[subprocess.Popen[bytes] | None, Any, int, str]:
    offset = llama_log_path.stat().st_size if llama_log_path.exists() else 0
    log_file = open(llama_log_path, "ab")
    kwargs: dict[str, Any] = {
        "cwd": str(exe.parent),
        "stdout": log_file,
        "stderr": subprocess.STDOUT,
        "stdin": subprocess.DEVNULL,
        "shell": False,
    }
    if _IS_WINDOWS:
        kwargs["creationflags"] = _CREATE_NO_WINDOW

    try:
        proc = subprocess.Popen(cmd, **kwargs)
        return proc, log_file, offset, ""
    except OSError as exc:
        log_file.close()
        return None, None, offset, str(exc)


def start_llama_server(
    model_path: Path | None = None,
    *,
    force_restart: bool = False,
    log_dir: Path | None = None,
    port: int | None = None,
) -> tuple[bool, str]:
    """Start (or restart) llama-server for a valid GGUF, with automatic CPU-safe fallback."""
    global _managed_proc, _managed_log, _managed_log_path, _managed_log_offset
    global _managed_model, _last_engine_error

    target_port = port or _DEFAULT_LLAMA_PORT
    with _llama_lock:
        exe = find_llama_exe()
        if exe is None:
            _last_engine_error = "llama-server não encontrado na pasta llama/."
            return False, _last_engine_error

        valid, invalid = inspect_gguf_models()
        selected = model_path or (valid[0]["path"] if valid else None)
        if selected is None:
            if invalid:
                bad = invalid[0]
                _last_engine_error = f"Modelo inválido em models/: {bad['name']} ({bad['reason']})"
            else:
                _last_engine_error = "Nenhum arquivo .gguf válido encontrado na pasta models/."
            return False, _last_engine_error

        resolved_models = _MODELS_DIR.resolve()
        resolved_target = selected.resolve()
        if not str(resolved_target).startswith(str(resolved_models)):
            _last_engine_error = "Caminho de modelo inválido (fora da pasta models/)."
            return False, _last_engine_error

        ok_hdr, hdr_reason = _is_valid_gguf_header(resolved_target)
        if not ok_hdr:
            _last_engine_error = f"{resolved_target.name}: {hdr_reason}"
            return False, _last_engine_error

        if not force_restart and _port_open("127.0.0.1", target_port):
            if _managed_model is None:
                _managed_model = resolved_target
            _last_engine_error = ""
            return True, f"llama-server já está ativo na porta {target_port}."

        if force_restart:
            _cleanup_managed_llama()

        target_log_dir = log_dir or _log_dir()
        llama_log_path = target_log_dir / "llama-server.log"

        attempts = [
            (
                "padrão",
                [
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
                ],
            ),
            (
                "CPU seguro",
                [
                    str(exe),
                    "-m",
                    str(resolved_target),
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(target_port),
                    "-c",
                    "2048",
                    "-ngl",
                    "0",
                ],
            ),
        ]

        last_err = ""
        for mode_label, cmd in attempts:
            logging.info(
                "Iniciando llama-server [%s] com %s na porta %d...",
                mode_label,
                resolved_target.name,
                target_port,
            )
            proc, log_file, offset, spawn_err = _spawn_llama_attempt(exe, cmd, llama_log_path)
            if proc is None:
                last_err = f"Falha ao executar llama-server: {spawn_err}"
                logging.error("%s", last_err)
                break

            # Quick early-crash detection so GPU/Vulkan/flag errors trigger CPU-safe retry immediately.
            crashed = False
            for _ in range(10):
                if proc.poll() is not None:
                    crashed = True
                    break
                if _port_open("127.0.0.1", target_port):
                    break
                time.sleep(0.25)

            if not crashed:
                _managed_proc = proc
                _managed_log = log_file
                _managed_log_path = llama_log_path
                _managed_log_offset = offset
                _managed_model = resolved_target
                _last_engine_error = ""
                return True, f"Modelo local {resolved_target.name} iniciado ({mode_label})."

            log_file.close()
            tail = _read_log_tail(llama_log_path, offset)
            last_err = f"llama-server saiu (código {proc.returncode}) no modo {mode_label}. {tail}".strip()
            logging.warning("%s", last_err)

        _last_engine_error = last_err or "Não foi possível iniciar o llama-server."
        return False, _last_engine_error


def _wait_for_engine_ready(base_url: str, timeout_s: float = 45.0) -> tuple[bool, str]:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        proc = _managed_proc
        if proc is not None and proc.poll() is not None:
            tail = _read_log_tail(_managed_log_path, _managed_log_offset)
            msg = f"O motor local encerrou ao carregar o modelo (código {proc.returncode}). {tail}".strip()
            return False, msg
        try:
            with urllib.request.urlopen(f"{base_url}/health", timeout=1.0) as resp:
                if resp.status == 200:
                    return True, ""
        except urllib.error.HTTPError as exc:
            # 503 means llama-server is alive and still loading the GGUF weights.
            if exc.code != 503:
                pass
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(0.5)
    return False, "Tempo esgotado aguardando o modelo local terminar de carregar."


def get_engine_status() -> dict[str, Any]:
    """Return live status of the local GGUF inference engine for the HUD."""
    valid, invalid = inspect_gguf_models()
    base_url = _engine_base_url()
    ready = False
    loading = False
    loaded_model = ""
    try:
        with urllib.request.urlopen(f"{base_url}/health", timeout=0.6) as resp:
            ready = resp.status == 200
    except urllib.error.HTTPError as exc:
        loading = exc.code == 503
    except (urllib.error.URLError, OSError):
        pass

    if ready:
        models = _probe_loaded_models(base_url, timeout=0.6) or []
        if models:
            loaded_model = models[0]
    if not loaded_model and _managed_model is not None:
        loaded_model = _managed_model.stem

    return {
        "ready": ready,
        "loading": loading,
        "model": loaded_model,
        "model_file": _managed_model.name if _managed_model else "",
        "error": "" if ready else _last_engine_error,
        "port": _DEFAULT_LLAMA_PORT,
        "gguf_count": len(valid),
        "invalid_files": invalid,
        "reply_ms": _last_reply_ms,
    }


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


def parse_sse_event(line: str) -> tuple[str | None, str | None]:
    """Return (content_delta, reasoning_delta) from one OpenAI-compatible SSE line."""
    text = line.strip()
    if not text.startswith("data:"):
        return None, None
    payload = text[5:].strip()
    if not payload or payload == "[DONE]":
        return None, None
    try:
        obj = json.loads(payload)
    except ValueError:
        return None, None
    choices = obj.get("choices") or []
    if not choices:
        return None, None
    delta = choices[0].get("delta") or {}
    content = delta.get("content")
    reasoning = delta.get("reasoning_content")
    if isinstance(content, str) and content:
        return content, None
    if isinstance(reasoning, str) and reasoning:
        return None, reasoning
    message = choices[0].get("message") or {}
    msg_content = message.get("content")
    if isinstance(msg_content, str) and msg_content:
        return msg_content, None
    return None, None


def parse_sse_line(line: str) -> str | None:
    """Extract a content delta from a single OpenAI-compatible SSE line."""
    content, _ = parse_sse_event(line)
    return content


def _ensure_engine_for_model(model: str) -> tuple[str | None, list[str], str]:
    """Ensure llama-server is running and ready for the requested GGUF model."""
    req = (model or "").strip()
    target_gguf = resolve_gguf_path(req)
    is_explicit = bool(req) and req.lower() not in _GENERIC_ALIASES

    # If user explicitly picked another GGUF in models/, restart llama-server onto it.
    if (
        is_explicit
        and target_gguf is not None
        and _managed_model is not None
        and target_gguf.resolve() != _managed_model.resolve()
    ):
        ok, msg = start_llama_server(target_gguf, force_restart=True)
        if not ok:
            return None, [], msg
        ready, wait_err = _wait_for_engine_ready(_engine_base_url(), timeout_s=45.0)
        if not ready:
            return None, [], wait_err

    base_url, loaded_ids = _pick_engine()
    if base_url is None:
        if target_gguf is None:
            valid, invalid = inspect_gguf_models()
            if invalid:
                bad = invalid[0]
                return None, [], f"O arquivo {bad['name']} em models/ parece inválido: {bad['reason']}"
            if not valid:
                return (
                    None,
                    [],
                    "Nenhum modelo .gguf válido encontrado na pasta models/. "
                    "Coloque um arquivo .gguf lá e envie a mensagem novamente.",
                )
            target_gguf = valid[0]["path"]

        ok, msg = start_llama_server(target_gguf)
        if not ok:
            return None, [], f"Não consegui iniciar o modelo local: {msg}"

        ready, wait_err = _wait_for_engine_ready(_engine_base_url(), timeout_s=45.0)
        if not ready:
            return None, [], wait_err
        base_url, loaded_ids = _pick_engine()
        if base_url is None:
            return None, [], "O motor local iniciou, mas não respondeu na porta 11436."

    return base_url, loaded_ids, ""


def stream_local_llm(
    messages: list[dict[str, Any]],
    model: str = "qwen3.5:2b",
    *,
    temperature: float = 0.4,
    max_tokens: int = 512,
) -> Iterator[str]:
    """Stream tokens from local llama-server (or Ollama), auto-starting/switching models/ GGUFs."""
    global _last_reply_ms
    t0 = time.time()
    base_url, loaded_ids, err = _ensure_engine_for_model(model)
    if base_url is None:
        yield err
        return

    resolved_model = _resolve_model(model, loaded_ids)
    # Give thinking/reasoning GGUF models enough headroom so they don't stop before the answer.
    effective_max_tokens = max(int(max_tokens or 512), 768)
    payload = json.dumps(
        {
            "model": resolved_model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": effective_max_tokens,
            "stream": True,
            "chat_template_kwargs": {"enable_thinking": False},
        }
    ).encode("utf-8")

    # Wait briefly if llama-server is returning 503 ("Loading model").
    for attempt in range(2):
        req = urllib.request.Request(
            f"{base_url}/v1/chat/completions",
            data=payload,
            headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=180) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "event-stream" in ctype:
                    emitted = False
                    reasoning_buf: list[str] = []
                    for raw_line in resp:
                        content, reasoning = parse_sse_event(raw_line.decode("utf-8", errors="replace"))
                        if content:
                            if not emitted:
                                _last_reply_ms = int((time.time() - t0) * 1000)
                            emitted = True
                            yield content
                        elif reasoning:
                            reasoning_buf.append(reasoning)
                    if not emitted and reasoning_buf:
                        fallback = "".join(reasoning_buf).strip()
                        if fallback:
                            _last_reply_ms = int((time.time() - t0) * 1000)
                            yield fallback
                    elif not emitted:
                        yield "O modelo não gerou texto nesta resposta. Tente reformular ou escolha outro modelo em models/."
                    return

                data = json.loads(resp.read().decode("utf-8"))
                msg_obj = data["choices"][0]["message"]
                content = msg_obj.get("content") or msg_obj.get("reasoning_content") or ""
                if content:
                    _last_reply_ms = int((time.time() - t0) * 1000)
                    yield content
                else:
                    yield "O modelo retornou uma resposta vazia."
                return
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            if (exc.code == 503 or "loading model" in body.lower()) and attempt == 0:
                ready, wait_err = _wait_for_engine_ready(base_url, timeout_s=45.0)
                if ready:
                    continue
                yield wait_err
                return
            yield (
                f"O motor local retornou erro HTTP {exc.code} ao usar {resolved_model}. "
                f"Detalhes: {(body[:220] or _read_log_tail(_managed_log_path, _managed_log_offset))}"
            )
            return
        except (urllib.error.URLError, TimeoutError, KeyError, ValueError) as exc:
            yield (
                "O motor de IA local não respondeu a tempo. "
                f"Confirme se o arquivo .gguf em models/ é válido. ({exc})"
            )
            return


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
