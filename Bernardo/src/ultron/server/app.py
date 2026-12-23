"""FastAPI local server for Bernardo (serves the HUD, model discovery, and PC control)."""

from __future__ import annotations

import asyncio
import json
import os
import platform
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ultron.server import local_voice, pc_control, ultron_brain

_ROOT = Path(__file__).resolve().parents[3]
_STATIC_DIR = Path(__file__).resolve().parent / "static"
_MODELS_DIR = _ROOT / "models"
_ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"}
_START_TS = time.time()

_API_VERSION = 8
_LOOK = "orb"
_VISION_ON = False
_VISION_AT = 0.0
_VISION_MINI = False
_SENTINEL_ON = False
_LAST_HUD_PING = 0.0
_HISTORY: list[dict[str, Any]] = []

app = FastAPI(title="Bernardo Local API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:8000",
        "http://localhost:8000",
        "http://127.0.0.1:3000",
        "http://localhost:3000",
        "http://127.0.0.1:5173",
        "http://localhost:5173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _check_localhost(request: Request) -> None:
    """Block cross-site / DNS-rebinding requests from controlling the local PC."""
    host = (request.headers.get("host") or "").split(":", 1)[0].strip().lower()
    if host and host not in _ALLOWED_HOSTS:
        raise HTTPException(status_code=403, detail="Host não permitido.")
    origin = request.headers.get("origin")
    if origin:
        from urllib.parse import urlparse

        origin_host = (urlparse(origin).hostname or "").lower()
        if origin_host not in _ALLOWED_HOSTS:
            raise HTTPException(status_code=403, detail="Origem não permitida.")


def _discover_gguf_models() -> list[dict[str, Any]]:
    valid, _ = ultron_brain.inspect_gguf_models()
    models: list[dict[str, Any]] = []
    for entry in valid:
        models.append(
            {
                "id": entry["id"],
                "object": "model",
                "created": entry["mtime"],
                "owned_by": "llamacpp",
                "size_bytes": entry["size_bytes"],
                "size_mb": entry["size_mb"],
                "stem": entry["stem"],
            }
        )
    return models


def _probe_engine_models(url: str, owner: str) -> list[dict[str, Any]]:
    try:
        req = urllib.request.Request(f"{url.rstrip('/')}/v1/models", method="GET")
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        out = []
        for item in data.get("data", []):
            mid = item.get("id")
            if mid:
                out.append(
                    {
                        "id": mid,
                        "object": "model",
                        "created": item.get("created", int(_START_TS)),
                        "owned_by": owner,
                    }
                )
        return out
    except (urllib.error.URLError, TimeoutError, ValueError):
        return []


# ---------------------------------------------------------------------------
# Health, info, models, dashboard stubs
# ---------------------------------------------------------------------------


@app.get("/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "bernardo",
        "api_version": _API_VERSION,
        "platform": platform.system(),
        "uptime_seconds": round(time.time() - _START_TS, 1),
    }


@app.get("/v1/info")
def info() -> dict[str, Any]:
    gguf = _discover_gguf_models()
    status = ultron_brain.get_engine_status()
    return {
        "name": "Bernardo",
        "version": "1.0.0",
        "api_version": _API_VERSION,
        "engine": "llamacpp",
        "model": status.get("model") or (gguf[0]["id"] if gguf else ""),
        "host": "127.0.0.1",
        "port": int(os.environ.get("ULTRON_PORT", "8000")),
        "models_count": len(gguf),
        "pc_control": True,
    }


@app.get("/v1/models")
def list_models() -> dict[str, Any]:
    loaded_llama = _probe_engine_models(
        os.environ.get("LLAMA_SERVER_URL", "http://127.0.0.1:11436"), "llamacpp"
    )
    loaded_stems = {Path(m["id"]).stem.lower() for m in loaded_llama}
    loaded_ollama = _probe_engine_models("http://127.0.0.1:11435", "ollama")

    items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_stems: set[str] = set()

    for m in _discover_gguf_models():
        is_loaded = m["stem"].lower() in loaded_stems
        items.append({**m, "loaded": is_loaded, "status": "ready" if is_loaded else "available"})
        seen_ids.add(m["id"])
        seen_stems.add(m["stem"].lower())

    for m in loaded_llama:
        stem = Path(m["id"]).stem.lower()
        if m["id"] not in seen_ids and stem not in seen_stems:
            items.append({**m, "loaded": True, "status": "ready"})
            seen_ids.add(m["id"])
            seen_stems.add(stem)

    for m in loaded_ollama:
        if m["id"] not in seen_ids:
            items.append({**m, "loaded": True, "status": "ready"})
            seen_ids.add(m["id"])

    return {"object": "list", "data": items}


@app.get("/v1/recommended-model")
def recommended_model() -> dict[str, str]:
    gguf = _discover_gguf_models()
    if gguf:
        return {"model": gguf[0]["id"], "reason": "Modelo local encontrado em models/."}
    return {"model": "", "reason": "Coloque um arquivo .gguf na pasta models/."}


@app.get("/v1/savings")
def savings() -> dict[str, Any]:
    return {
        "total_calls": 0,
        "total_tokens": 0,
        "per_provider": [],
        "token_counting_version": 1,
    }


@app.get("/v1/telemetry/energy")
def telemetry_energy() -> dict[str, Any]:
    return {"samples": [], "total_energy_wh": 0}


@app.get("/v1/telemetry/stats")
def telemetry_stats() -> dict[str, Any]:
    return {"total_calls": 0, "total_tokens": 0, "avg_latency_ms": 0}


@app.get("/v1/traces")
def traces() -> dict[str, Any]:
    return {"traces": []}


@app.get("/v1/approvals/pending")
def pending_approvals() -> dict[str, Any]:
    return {"actions": []}


@app.get("/v1/managed-agents")
def managed_agents() -> dict[str, Any]:
    return {"agents": []}


@app.get("/v1/templates")
def templates() -> dict[str, Any]:
    return {"templates": []}


@app.get("/v1/connectors")
def connectors() -> dict[str, Any]:
    return {"connectors": []}


@app.get("/v1/tools")
def tools() -> dict[str, Any]:
    return {
        "tools": [
            {
                "name": "open_app",
                "description": "Abrir aplicativos instalados no PC",
                "category": "pc",
                "source": "tool",
                "requires_credentials": False,
                "credential_keys": [],
                "configured": True,
            },
            {
                "name": "open_website",
                "description": "Abrir sites (http/https) no navegador padrão",
                "category": "pc",
                "source": "tool",
                "requires_credentials": False,
                "credential_keys": [],
                "configured": True,
            },
            {
                "name": "desktop_control",
                "description": "Mover mouse, clicar, digitar texto, rolar e usar atalhos",
                "category": "pc",
                "source": "tool",
                "requires_credentials": False,
                "credential_keys": [],
                "configured": True,
            },
            {
                "name": "desktop_screenshot",
                "description": "Capturar a tela atual",
                "category": "pc",
                "source": "tool",
                "requires_credentials": False,
                "credential_keys": [],
                "configured": True,
            },
        ]
    }


@app.get("/v1/memory/config")
def memory_config() -> dict[str, Any]:
    return {
        "backend": "none",
        "available": False,
        "detail": "Memória opcional não configurada neste perfil leve.",
        "context_from_memory": False,
        "context_top_k": 5,
        "context_min_score": 0.5,
        "context_max_tokens": 512,
    }


@app.get("/v1/memory/stats")
def memory_stats() -> dict[str, Any]:
    return {"entries": 0, "backend": "none", "status": "not_configured"}


@app.get("/v1/speech/health")
def speech_health() -> dict[str, Any]:
    return local_voice.stt_health()


@app.get("/v1/speech/tts/health")
def tts_health() -> dict[str, Any]:
    return local_voice.tts_health()


class SpeechSynthesizeRequest(BaseModel):
    text: str
    voice_id: str | None = None
    speed: float = 1.05
    effect: str | None = None


class VoiceInstallRequest(BaseModel):
    voice_id: str


@app.get("/v1/ultron/voices")
def ultron_voices_list() -> dict[str, Any]:
    voices = local_voice.list_available_voices()
    eng = local_voice.piper_engine_status()
    pt_br_installed = any(
        v.get("backend") == "piper" and "pt" in (v.get("lang") or "").lower()
        for v in voices
    )
    windows_ptbr = local_voice.has_windows_ptbr_voice()
    any_ptbr = (pt_br_installed and bool(eng["ready"])) or windows_ptbr
    return {
        "voices": voices,
        "effects": local_voice.VOICE_EFFECTS,
        "piper_ready": bool(eng["ready"]),
        "piper_backend": eng["backend"],
        "pt_br_installed": pt_br_installed,
        "windows_ptbr": windows_ptbr,
        "any_ptbr": any_ptbr,
    }


@app.get("/v1/ultron/voices/catalog")
async def ultron_voices_catalog(
    request: Request,
    refresh: bool = False,
    lang: str = "pt_BR",
    q: str = "",
) -> dict[str, Any]:
    _check_localhost(request)
    return await asyncio.to_thread(
        local_voice.fetch_voice_catalog,
        refresh=refresh,
        lang=lang,
        q=q,
    )


@app.post("/v1/ultron/voices/install-engine")
async def ultron_voices_install_engine(request: Request) -> dict[str, Any]:
    _check_localhost(request)
    try:
        return await asyncio.to_thread(local_voice.install_piper_engine)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/v1/ultron/voices/install")
async def ultron_voices_install(
    request: Request,
    body: VoiceInstallRequest,
) -> dict[str, Any]:
    _check_localhost(request)
    try:
        return await asyncio.to_thread(local_voice.install_voice_from_catalog, body.voice_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.delete("/v1/ultron/voices/{voice_id}")
def ultron_voices_delete(request: Request, voice_id: str) -> dict[str, Any]:
    _check_localhost(request)
    try:
        return local_voice.delete_installed_voice(voice_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/v1/speech/synthesize")
def speech_synthesize(request: Request, body: SpeechSynthesizeRequest) -> Response:
    _check_localhost(request)
    try:
        audio_bytes, media_type = local_voice.synthesize(
            body.text,
            effect=body.effect or "clean",
            ultron_fx=False,
            voice_id=body.voice_id,
            speed=body.speed,
        )
        return Response(content=audio_bytes, media_type=media_type)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/v1/ultron/speak")
def ultron_speak(request: Request, body: SpeechSynthesizeRequest) -> Response:
    _check_localhost(request)
    try:
        audio_bytes, media_type = local_voice.synthesize(
            body.text,
            effect=body.effect or "jarvis",
            ultron_fx=True,
            voice_id=body.voice_id,
            speed=body.speed,
        )
        return Response(content=audio_bytes, media_type=media_type)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/v1/speech/transcribe")
async def speech_transcribe(request: Request, file: UploadFile = File(...)) -> dict[str, Any]:
    _check_localhost(request)
    audio_bytes = await file.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Áudio vazio.")
    try:
        return await asyncio.to_thread(
            local_voice.transcribe,
            audio_bytes,
            filename=file.filename or "recording.webm",
            language="pt",
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# Chat proxy (OpenAI-compatible, supports SSE streaming for local GGUF)
# ---------------------------------------------------------------------------


@app.post("/v1/chat/completions")
async def chat_completions(request: Request) -> Response:
    _check_localhost(request)
    body = await request.json()
    messages = body.get("messages") or []
    model = body.get("model") or "qwen3.5:2b"
    temperature = float(body.get("temperature", 0.4))
    max_tokens = int(body.get("max_tokens", 512))
    stream = bool(body.get("stream", False))
    created = int(time.time())
    cmpl_id = f"chatcmpl-{int(time.time() * 1000)}"

    if stream:
        def _sse_gen():
            for delta in ultron_brain.reply_stream(
                "chat",
                messages,
                events=False,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
            ):
                chunk = {
                    "id": cmpl_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"content": delta},
                            "finish_reason": None,
                        }
                    ],
                }
                yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
            done_chunk = {
                "id": cmpl_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
            yield f"data: {json.dumps(done_chunk, ensure_ascii=False)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(
            _sse_gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    text, _ = ultron_brain.reply(
        "chat",
        messages,
        model=model,
        temperature=temperature,
        max_tokens=max_tokens,
    )
    return JSONResponse(
        {
            "id": cmpl_id,
            "object": "chat.completion",
            "created": created,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": text},
                    "finish_reason": "stop",
                }
            ],
        }
    )


# ---------------------------------------------------------------------------
# Ultron HUD & PC Control routes
# ---------------------------------------------------------------------------


@app.get("/v1/ultron/events")
def ultron_events(client: str = "hud", listening: int = 0) -> dict[str, Any]:
    global _LAST_HUD_PING
    if client == "hud":
        _LAST_HUD_PING = time.time()
    pilot_on, pilot_status = pc_control.get_pilot()
    return {
        "look": _LOOK,
        "pilot_on": pilot_on,
        "pilot_status": pilot_status,
        "stop_at": pc_control.get_stop_at(),
        "voice_setup_at": 0,
        "vision_at": _VISION_AT,
        "vision_on": _VISION_ON,
        "events": [],
    }


@app.get("/v1/ultron/presence")
def ultron_presence() -> dict[str, Any]:
    return {"state": "idle", "look": _LOOK, "sentinel": _SENTINEL_ON}


@app.get("/v1/ultron/actions")
def ultron_actions(limit: int = 150) -> dict[str, Any]:
    return {"actions": pc_control.get_actions(limit)}


@app.post("/v1/ultron/pilot")
def ultron_pilot(request: Request, on: bool = False) -> dict[str, Any]:
    _check_localhost(request)
    res = pc_control.set_pilot(on)
    say = (
        "Modo piloto ativado. Pode me dizer o que abrir ou fazer no PC."
        if res["on"]
        else "Modo piloto desativado."
    )
    pc_control.record_action("hud", "pilot", str(on), say)
    return {**res, "say": say}


@app.post("/v1/ultron/stop")
def ultron_stop(request: Request) -> dict[str, Any]:
    _check_localhost(request)
    stop_at = pc_control.trigger_stop()
    pc_control.record_action("hud", "stop", "", "Execução interrompida.")
    return {"ok": True, "stop_at": stop_at}


@app.post("/v1/ultron/vision")
def ultron_vision(request: Request, on: bool = False, mini: bool = False) -> dict[str, Any]:
    global _VISION_ON, _VISION_MINI, _VISION_AT
    _check_localhost(request)
    _VISION_ON = bool(on)
    _VISION_MINI = bool(mini)
    _VISION_AT = time.time()
    return {"on": _VISION_ON, "mini": _VISION_MINI}


@app.post("/v1/ultron/sentinel")
def ultron_sentinel(request: Request, on: bool = False) -> dict[str, Any]:
    global _SENTINEL_ON, _LOOK
    _check_localhost(request)
    _SENTINEL_ON = bool(on)
    _LOOK = "humanoid" if _SENTINEL_ON else "orb"
    return {"on": _SENTINEL_ON, "look": _LOOK}


@app.get("/v1/ultron/voice")
def ultron_voice_get() -> dict[str, Any]:
    return {"enrolled": False}


@app.delete("/v1/ultron/voice")
def ultron_voice_delete(request: Request) -> dict[str, Any]:
    _check_localhost(request)
    return {"ok": True, "enrolled": False}


@app.post("/v1/ultron/voice/check")
def ultron_voice_check() -> dict[str, Any]:
    return {"owner": True, "score": None}


@app.post("/v1/ultron/owner")
def ultron_owner_post(request: Request) -> dict[str, Any]:
    _check_localhost(request)
    return {"ok": True}


@app.delete("/v1/ultron/owner")
def ultron_owner_delete(request: Request) -> dict[str, Any]:
    _check_localhost(request)
    return {"ok": True}


@app.get("/v1/ultron/bugbounty")
def ultron_bugbounty() -> dict[str, Any]:
    return {"enabled": False, "active": False, "findings": [], "targets": []}


@app.get("/v1/ultron/phone")
def ultron_phone_get() -> dict[str, Any]:
    return {"paired": False}


@app.post("/v1/ultron/phone")
def ultron_phone_post(request: Request) -> dict[str, Any]:
    _check_localhost(request)
    return {"paired": False, "detail": "Pareamento opcional não configurado neste perfil local."}


@app.delete("/v1/ultron/phone")
def ultron_phone_delete(request: Request) -> dict[str, Any]:
    _check_localhost(request)
    return {"ok": True, "paired": False}


@app.get("/v1/ultron/history")
def ultron_history_get(limit: int = 30) -> dict[str, Any]:
    safe_limit = max(1, min(limit, 400))
    return {"entries": _HISTORY[-safe_limit:]}


class HistoryPostRequest(BaseModel):
    entries: list[dict[str, Any]] = Field(default_factory=list)


@app.post("/v1/ultron/history")
def ultron_history_post(request: Request, body: HistoryPostRequest) -> dict[str, Any]:
    _check_localhost(request)
    seen = {str(e.get("id")) for e in _HISTORY if e.get("id")}
    for entry in body.entries:
        eid = str(entry.get("id") or "")
        if eid and eid in seen:
            continue
        _HISTORY.append(entry)
        if eid:
            seen.add(eid)
    if len(_HISTORY) > 400:
        del _HISTORY[:-400]
    return {"ok": True, "count": len(_HISTORY)}


@app.get("/v1/ultron/stats")
def ultron_stats() -> dict[str, Any]:
    cpu = 0.0
    ram_used = 0.0
    ram_total = 0.0
    try:
        import psutil  # type: ignore[import-not-found]

        cpu = float(psutil.cpu_percent(interval=None))
        vm = psutil.virtual_memory()
        ram_used = round(vm.used / (1024**3), 1)
        ram_total = round(vm.total / (1024**3), 1)
    except Exception:
        pass
    eng = ultron_brain.get_engine_status()
    return {
        "cpu": cpu,
        "ram_used": ram_used,
        "ram_total": ram_total,
        "model": eng.get("model") or eng.get("model_file") or "",
        "reply_ms": eng.get("reply_ms", 0),
        "uptime_s": int(time.time() - _START_TS),
        "engine_ready": eng.get("ready", False),
        "engine_loading": eng.get("loading", False),
        "engine_error": eng.get("error", ""),
        "gguf_count": eng.get("gguf_count", 0),
        "invalid_files": eng.get("invalid_files", []),
        "actions": pc_control.get_actions(20),
    }


@app.get("/v1/ultron/models/status")
def ultron_models_status() -> dict[str, Any]:
    return ultron_brain.get_engine_status()


class LoadModelRequest(BaseModel):
    model: str = ""


@app.post("/v1/ultron/models/load")
def ultron_load_model(request: Request, body: LoadModelRequest) -> dict[str, Any]:
    _check_localhost(request)
    target = ultron_brain.resolve_gguf_path(body.model or None)
    if target is None:
        raise HTTPException(status_code=404, detail="Modelo .gguf não encontrado na pasta models/.")
    ok, msg = ultron_brain.start_llama_server(target, force_restart=True)
    if not ok:
        raise HTTPException(status_code=500, detail=msg)
    return {"ok": True, "model": target.stem, "message": msg}


class ReplyStreamRequest(BaseModel):
    conversation_id: str = "voice"
    messages: list[dict[str, Any]] = Field(default_factory=list)
    events: bool = False
    model: str = "qwen3.5:2b"
    temperature: float = 0.4
    max_tokens: int = 512


@app.post("/v1/ultron/reply/stream")
def ultron_reply_stream(request: Request, body: ReplyStreamRequest) -> StreamingResponse:
    _check_localhost(request)
    return StreamingResponse(
        ultron_brain.reply_stream(
            body.conversation_id,
            body.messages,
            events=body.events,
            model=body.model,
            temperature=body.temperature,
            max_tokens=body.max_tokens,
        ),
        media_type="text/plain; charset=utf-8",
    )


class OpenAppRequest(BaseModel):
    name: str


class OpenWebsiteRequest(BaseModel):
    url: str


class PcActionRequest(BaseModel):
    action: str
    x: int | None = None
    y: int | None = None
    button: str = "left"
    double: bool = False
    text: str = ""
    keys: list[str] = Field(default_factory=list)
    amount: int = 0
    include_image: bool = False


@app.post("/v1/pc/open-app")
def pc_open_app(request: Request, body: OpenAppRequest) -> dict[str, Any]:
    _check_localhost(request)
    return pc_control.open_app(body.name, channel="api")


@app.post("/v1/pc/open-website")
def pc_open_website(request: Request, body: OpenWebsiteRequest) -> dict[str, Any]:
    _check_localhost(request)
    return pc_control.open_website(body.url, channel="api")


@app.post("/v1/pc/action")
def pc_action(request: Request, body: PcActionRequest) -> dict[str, Any]:
    _check_localhost(request)
    pc_control.clear_stop()
    act = body.action.strip().lower()
    if act == "move":
        if body.x is None or body.y is None:
            raise HTTPException(status_code=400, detail="x e y são obrigatórios para mover o mouse.")
        return pc_control.mouse_move(body.x, body.y, channel="api")
    if act == "click":
        return pc_control.mouse_click(
            body.x, body.y, button=body.button, double=body.double, channel="api"
        )
    if act == "type":
        return pc_control.type_text(body.text, channel="api")
    if act == "hotkey":
        return pc_control.hotkey(body.keys, channel="api")
    if act == "scroll":
        return pc_control.scroll(body.amount, channel="api")
    if act == "screenshot":
        return pc_control.take_screenshot(channel="api", include_image=body.include_image)
    raise HTTPException(status_code=400, detail=f"Ação desconhecida: {body.action}")


# ---------------------------------------------------------------------------
# Static frontend (built SPA)
# ---------------------------------------------------------------------------

if _STATIC_DIR.exists():
    assets_dir = _STATIC_DIR / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")


_NO_CACHE_HEADERS = {
    "Cache-Control": "no-cache, no-store, must-revalidate",
    "Pragma": "no-cache",
    "Expires": "0",
}
_NO_CACHE_FILES = {"index.html", "sw.js", "registerSW.js", "manifest.webmanifest"}


@app.get("/")
def serve_root() -> Any:
    index = _STATIC_DIR / "index.html"
    if index.is_file():
        return FileResponse(str(index), headers=_NO_CACHE_HEADERS)
    return JSONResponse(
        status_code=503,
        content={"error": "Interface ainda não compilada. Execute npm run build em Bernardo/frontend."},
    )


@app.get("/{full_path:path}")
def serve_spa(full_path: str) -> Any:
    if full_path.startswith(("v1/", "api/")):
        raise HTTPException(status_code=404, detail="Not found")
    if _STATIC_DIR.exists():
        candidate = (_STATIC_DIR / full_path).resolve()
        if str(candidate).startswith(str(_STATIC_DIR.resolve())) and candidate.is_file():
            headers = _NO_CACHE_HEADERS if candidate.name in _NO_CACHE_FILES else None
            return FileResponse(str(candidate), headers=headers)
        index = _STATIC_DIR / "index.html"
        if index.is_file():
            return FileResponse(str(index), headers=_NO_CACHE_HEADERS)
    raise HTTPException(status_code=404, detail="Frontend não compilado.")
