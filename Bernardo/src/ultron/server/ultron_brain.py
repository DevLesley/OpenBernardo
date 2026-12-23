"""Bernardo local brain: routes direct PC commands and OpenAI-compatible chat."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from typing import Any, Iterator

from ultron.server import pc_control

_DEFAULT_ENGINE_URL = os.environ.get("LLAMA_SERVER_URL", "http://127.0.0.1:11436")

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


def _engine_chat_url() -> str:
    base = (
        os.environ.get("OPENJARVIS_ENGINE_URL")
        or os.environ.get("LLAMA_SERVER_URL")
        or _DEFAULT_ENGINE_URL
    ).rstrip("/")
    if base.endswith("/v1"):
        return f"{base}/chat/completions"
    return f"{base}/v1/chat/completions"


def _call_local_llm(messages: list[dict[str, Any]], model: str = "qwen3.5:2b") -> str:
    payload = json.dumps(
        {
            "model": model,
            "messages": messages,
            "temperature": 0.3,
            "max_tokens": 512,
            "stream": False,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        _engine_chat_url(),
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data["choices"][0]["message"]["content"]
    except (urllib.error.URLError, TimeoutError, KeyError, ValueError) as exc:
        return (
            "O motor de IA local (llama-server na porta 11436) não está respondendo ainda. "
            f"Coloque um modelo .gguf na pasta models/ e tente novamente. ({exc})"
        )


def reply(channel: str, messages: list[dict[str, Any]], model: str = "qwen3.5:2b") -> tuple[str, list[dict[str, Any]]]:
    """Handle one turn synchronously (used by UltronAgent and channels)."""
    user_text = _last_user_text(messages)
    direct = _try_direct_pc_command(user_text, channel)
    if direct:
        tool, answer = direct
        return answer, [{"type": "tool", "name": tool, "phase": "end"}]
    return _call_local_llm(messages, model=model), []


def reply_stream(
    channel: str,
    messages: list[dict[str, Any]],
    *,
    events: bool = False,
    model: str = "qwen3.5:2b",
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

    answer = _call_local_llm(messages, model=model)
    yield answer
