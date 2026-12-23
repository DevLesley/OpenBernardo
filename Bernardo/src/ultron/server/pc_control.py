"""Safe local PC control for Bernardo (Windows-native via ctypes + PIL).

Provides opening apps and websites, mouse/keyboard actions, screenshots, and
an in-memory audit log for the HUD activity drawer. No ``shell=True`` calls
are ever used.
"""

from __future__ import annotations

import base64
import ctypes
import io
import os
import platform
import shutil
import subprocess
import threading
import time
import urllib.parse
import webbrowser
from collections import deque
from pathlib import Path
from typing import Any

_IS_WINDOWS = platform.system() == "Windows"
_LOCK = threading.RLock()
_ACTIONS: deque[dict[str, Any]] = deque(maxlen=500)
_PILOT_ON = False
_PILOT_STATUS = "ready"
_STOP_EVENT = threading.Event()
_STOP_AT = 0.0

# Known desktop apps mapped to safe executable names / Windows shell targets.
_APP_ALIASES: dict[str, tuple[str, ...]] = {
    "bloco de notas": ("notepad.exe", "notepad"),
    "notepad": ("notepad.exe", "notepad"),
    "calculadora": ("calc.exe", "calc", "gnome-calculator"),
    "calc": ("calc.exe", "calc", "gnome-calculator"),
    "calculator": ("calc.exe", "calc", "gnome-calculator"),
    "explorador": ("explorer.exe", "explorer", "xdg-open"),
    "explorador de arquivos": ("explorer.exe", "explorer"),
    "arquivos": ("explorer.exe", "nautilus"),
    "explorer": ("explorer.exe", "explorer"),
    "chrome": ("chrome.exe", "google-chrome", "chromium"),
    "google chrome": ("chrome.exe", "google-chrome", "chromium"),
    "edge": ("msedge.exe", "microsoft-edge"),
    "microsoft edge": ("msedge.exe", "microsoft-edge"),
    "firefox": ("firefox.exe", "firefox"),
    "vscode": ("code.cmd", "code.exe", "code"),
    "vs code": ("code.cmd", "code.exe", "code"),
    "code": ("code.cmd", "code.exe", "code"),
    "paint": ("mspaint.exe", "mspaint"),
    "cmd": ("cmd.exe",),
    "terminal": ("wt.exe", "powershell.exe", "cmd.exe", "x-terminal-emulator"),
    "powershell": ("powershell.exe", "pwsh.exe", "pwsh"),
    "configuracoes": ("ms-settings:",),
    "configurações": ("ms-settings:",),
    "settings": ("ms-settings:",),
    "gerenciador de tarefas": ("taskmgr.exe",),
    "task manager": ("taskmgr.exe",),
    "discord": ("discord.exe", "discord"),
    "spotify": ("spotify.exe", "spotify"),
}

_COMMON_SITES: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "github": "https://github.com",
    "whatsapp": "https://web.whatsapp.com",
    "chatgpt": "https://chatgpt.com",
}

_VK_CODES: dict[str, int] = {
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "tab": 0x09,
    "space": 0x20,
    "espaco": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "shift": 0x10,
    "win": 0x5B,
    "super": 0x5B,
    "f1": 0x70,
    "f2": 0x71,
    "f3": 0x72,
    "f4": 0x73,
    "f5": 0x74,
    "f6": 0x75,
    "f7": 0x76,
    "f8": 0x77,
    "f9": 0x78,
    "f10": 0x79,
    "f11": 0x7A,
    "f12": 0x7B,
}

# Win32 SendInput constants
_INPUT_KEYBOARD = 1
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_MOUSEEVENTF_RIGHTDOWN = 0x0008
_MOUSEEVENTF_RIGHTUP = 0x0010
_MOUSEEVENTF_MIDDLEDOWN = 0x0020
_MOUSEEVENTF_MIDDLEUP = 0x0040
_MOUSEEVENTF_WHEEL = 0x0800


def record_action(channel: str, tool: str, args: str, result: str) -> dict[str, Any]:
    entry = {
        "ts": time.time(),
        "channel": channel,
        "tool": tool,
        "args": args[:400],
        "result": result[:400],
    }
    with _LOCK:
        _ACTIONS.append(entry)
    return entry


def get_actions(limit: int = 150) -> list[dict[str, Any]]:
    cap = max(1, min(int(limit), 500))
    with _LOCK:
        items = list(_ACTIONS)
    items.reverse()
    return items[:cap]


def set_pilot(on: bool, status: str = "ready") -> dict[str, Any]:
    global _PILOT_ON, _PILOT_STATUS
    with _LOCK:
        _PILOT_ON = bool(on)
        _PILOT_STATUS = status if _PILOT_ON else ""
        if _PILOT_ON:
            _STOP_EVENT.clear()
        return {"on": _PILOT_ON, "status": _PILOT_STATUS}


def get_pilot() -> tuple[bool, str]:
    with _LOCK:
        return _PILOT_ON, _PILOT_STATUS


def trigger_stop() -> float:
    global _STOP_AT, _PILOT_ON, _PILOT_STATUS
    with _LOCK:
        _STOP_EVENT.set()
        _PILOT_ON = False
        _PILOT_STATUS = ""
        _STOP_AT = time.time()
        return _STOP_AT


def get_stop_at() -> float:
    with _LOCK:
        return _STOP_AT


def is_stopped() -> bool:
    return _STOP_EVENT.is_set()


def clear_stop() -> None:
    _STOP_EVENT.clear()


def _windows_start_menu_match(app_name: str) -> Path | None:
    if not _IS_WINDOWS:
        return None
    needle = app_name.strip().lower()
    if not needle:
        return None
    roots = [
        Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs",
        Path(os.environ.get("APPDATA", ""))
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs",
    ]
    best: Path | None = None
    for root in roots:
        if not root.exists():
            continue
        for lnk in root.rglob("*.lnk"):
            stem = lnk.stem.lower()
            if stem == needle:
                return lnk
            if needle in stem and best is None:
                best = lnk
    return best


def _windows_common_exe(candidate: str) -> str | None:
    if not _IS_WINDOWS:
        return None
    found = shutil.which(candidate)
    if found:
        return found
    base_dirs = [
        os.environ.get("ProgramFiles", ""),
        os.environ.get("ProgramFiles(x86)", ""),
        os.environ.get("LOCALAPPDATA", ""),
    ]
    known_subpaths = {
        "chrome.exe": [
            r"Google\Chrome\Application\chrome.exe",
        ],
        "msedge.exe": [
            r"Microsoft\Edge\Application\msedge.exe",
        ],
        "firefox.exe": [
            r"Mozilla Firefox\firefox.exe",
        ],
        "code.exe": [
            r"Programs\Microsoft VS Code\Code.exe",
        ],
        "spotify.exe": [
            r"Microsoft\WindowsApps\Spotify.exe",
        ],
        "discord.exe": [
            r"Discord\Update.exe",
        ],
    }
    for sub in known_subpaths.get(candidate.lower(), []):
        for root in base_dirs:
            if not root:
                continue
            p = Path(root) / sub
            if p.is_file():
                return str(p)
    return None


def _safe_popen(args: list[str]) -> None:
    kwargs: dict[str, Any] = {
        "shell": False,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if _IS_WINDOWS:
        kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
        )
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(args, **kwargs)


def open_app(name: str, channel: str = "pc") -> dict[str, Any]:
    """Open a desktop application safely without shell=True."""
    raw = (name or "").strip()
    if not raw:
        return {"ok": False, "error": "Nome do aplicativo vazio."}
    if any(ch in raw for ch in ("\r", "\n", "\x00")):
        return {"ok": False, "error": "Nome do aplicativo inválido."}

    key = raw.lower()
    candidates = _APP_ALIASES.get(key, (raw,))

    try:
        for cand in candidates:
            if _IS_WINDOWS and cand == "ms-settings:":
                os.startfile(cand)  # type: ignore[attr-defined]
                msg = f"Abri {raw}."
                record_action(channel, "open_app", raw, msg)
                return {"ok": True, "message": msg, "target": cand}

            if _IS_WINDOWS:
                resolved = _windows_common_exe(cand)
                if resolved:
                    _safe_popen([resolved])
                    msg = f"Abri {raw}."
                    record_action(channel, "open_app", raw, msg)
                    return {"ok": True, "message": msg, "target": resolved}
                # Try Start Menu shortcut resolution
                shortcut = _windows_start_menu_match(raw)
                if shortcut:
                    os.startfile(str(shortcut))  # type: ignore[attr-defined]
                    msg = f"Abri {shortcut.stem}."
                    record_action(channel, "open_app", raw, msg)
                    return {"ok": True, "message": msg, "target": str(shortcut)}
            else:
                resolved = shutil.which(cand)
                if resolved:
                    _safe_popen([resolved])
                    msg = f"Abri {raw}."
                    record_action(channel, "open_app", raw, msg)
                    return {"ok": True, "message": msg, "target": resolved}

        # Fallback: Windows-only built-in app lookup via Start Menu one last time
        if _IS_WINDOWS:
            shortcut = _windows_start_menu_match(raw)
            if shortcut:
                os.startfile(str(shortcut))  # type: ignore[attr-defined]
                msg = f"Abri {shortcut.stem}."
                record_action(channel, "open_app", raw, msg)
                return {"ok": True, "message": msg, "target": str(shortcut)}

        msg = f"Aplicativo não encontrado: {raw}"
        record_action(channel, "open_app", raw, msg)
        return {"ok": False, "error": msg}
    except OSError as exc:
        msg = f"Falha ao abrir {raw}: {exc}"
        record_action(channel, "open_app", raw, msg)
        return {"ok": False, "error": msg}


def open_website(url_or_name: str, channel: str = "pc") -> dict[str, Any]:
    """Open an http/https URL safely in the default browser."""
    raw = (url_or_name or "").strip()
    if not raw:
        return {"ok": False, "error": "URL vazia."}
    low = raw.lower()
    if low in _COMMON_SITES:
        url = _COMMON_SITES[low]
    elif "://" not in raw:
        url = f"https://{raw}"
    else:
        url = raw

    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        msg = f"URL bloqueada por segurança (use http/https): {raw}"
        record_action(channel, "open_website", raw, msg)
        return {"ok": False, "error": msg}

    try:
        if _IS_WINDOWS:
            os.startfile(url)  # type: ignore[attr-defined]
        else:
            webbrowser.open(url, new=2)
        msg = f"Abri {url}."
        record_action(channel, "open_website", url, msg)
        return {"ok": True, "message": msg, "url": url}
    except OSError as exc:
        msg = f"Falha ao abrir site {url}: {exc}"
        record_action(channel, "open_website", url, msg)
        return {"ok": False, "error": msg}


def _check_not_stopped() -> None:
    if is_stopped():
        raise RuntimeError("Ação interrompida pelo usuário (PARAR).")


def _win32_send_unicode_char(ch: str) -> None:
    user32 = ctypes.windll.user32

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", ctypes.c_ushort),
            ("wScan", ctypes.c_ushort),
            ("dwFlags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
        ]

    class INPUT_UNION(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", ctypes.c_ulong), ("union", INPUT_UNION)]

    code = ord(ch)
    down = INPUT(
        type=_INPUT_KEYBOARD,
        union=INPUT_UNION(
            ki=KEYBDINPUT(0, code, _KEYEVENTF_UNICODE, 0, None)
        ),
    )
    up = INPUT(
        type=_INPUT_KEYBOARD,
        union=INPUT_UNION(
            ki=KEYBDINPUT(0, code, _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP, 0, None)
        ),
    )
    arr = (INPUT * 2)(down, up)
    user32.SendInput(2, arr, ctypes.sizeof(INPUT))


def mouse_move(x: int, y: int, channel: str = "pc") -> dict[str, Any]:
    try:
        _check_not_stopped()
        xi, yi = int(x), int(y)
        if _IS_WINDOWS:
            ctypes.windll.user32.SetCursorPos(xi, yi)
        else:
            import pyautogui  # type: ignore[import-not-found]

            pyautogui.moveTo(xi, yi)
        msg = f"Mouse movido para ({xi}, {yi})."
        record_action(channel, "desktop_move", f"{xi},{yi}", msg)
        return {"ok": True, "message": msg, "x": xi, "y": yi}
    except Exception as exc:
        msg = f"Falha ao mover mouse: {exc}"
        record_action(channel, "desktop_move", f"{x},{y}", msg)
        return {"ok": False, "error": msg}


def mouse_click(
    x: int | None = None,
    y: int | None = None,
    button: str = "left",
    double: bool = False,
    channel: str = "pc",
) -> dict[str, Any]:
    try:
        _check_not_stopped()
        btn = button.lower().strip()
        if btn not in ("left", "right", "middle"):
            return {"ok": False, "error": f"Botão inválido: {button}"}

        if _IS_WINDOWS:
            user32 = ctypes.windll.user32
            if x is not None and y is not None:
                user32.SetCursorPos(int(x), int(y))
            down_flag, up_flag = {
                "left": (_MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP),
                "right": (_MOUSEEVENTF_RIGHTDOWN, _MOUSEEVENTF_RIGHTUP),
                "middle": (_MOUSEEVENTF_MIDDLEDOWN, _MOUSEEVENTF_MIDDLEUP),
            }[btn]
            clicks = 2 if double else 1
            for _ in range(clicks):
                _check_not_stopped()
                user32.mouse_event(down_flag, 0, 0, 0, 0)
                time.sleep(0.03)
                user32.mouse_event(up_flag, 0, 0, 0, 0)
                if clicks == 2:
                    time.sleep(0.06)
        else:
            import pyautogui  # type: ignore[import-not-found]

            if x is not None and y is not None:
                pyautogui.click(int(x), int(y), clicks=2 if double else 1, button=btn)
            else:
                pyautogui.click(clicks=2 if double else 1, button=btn)

        target = f"({x}, {y})" if x is not None and y is not None else "posição atual"
        msg = f"Clique {btn}{' duplo' if double else ''} em {target}."
        record_action(channel, "desktop_click", f"{btn} {target}", msg)
        return {"ok": True, "message": msg}
    except Exception as exc:
        msg = f"Falha ao clicar: {exc}"
        record_action(channel, "desktop_click", f"{button} {x},{y}", msg)
        return {"ok": False, "error": msg}


def scroll(amount: int, channel: str = "pc") -> dict[str, Any]:
    try:
        _check_not_stopped()
        delta = int(amount)
        if _IS_WINDOWS:
            ctypes.windll.user32.mouse_event(_MOUSEEVENTF_WHEEL, 0, 0, delta * 120, 0)
        else:
            import pyautogui  # type: ignore[import-not-found]

            pyautogui.scroll(delta)
        msg = f"Rolagem executada ({delta})."
        record_action(channel, "desktop_scroll", str(delta), msg)
        return {"ok": True, "message": msg}
    except Exception as exc:
        msg = f"Falha ao rolar: {exc}"
        record_action(channel, "desktop_scroll", str(amount), msg)
        return {"ok": False, "error": msg}


def type_text(text: str, channel: str = "pc") -> dict[str, Any]:
    try:
        _check_not_stopped()
        s = str(text)
        if len(s) > 4000:
            return {"ok": False, "error": "Texto longo demais (máximo 4000 caracteres)."}
        if _IS_WINDOWS:
            for ch in s:
                _check_not_stopped()
                if ch == "\n":
                    ctypes.windll.user32.keybd_event(0x0D, 0, 0, 0)
                    ctypes.windll.user32.keybd_event(0x0D, 0, _KEYEVENTF_KEYUP, 0)
                else:
                    _win32_send_unicode_char(ch)
                time.sleep(0.008)
        else:
            import pyautogui  # type: ignore[import-not-found]

            pyautogui.write(s, interval=0.01)
        msg = f"Texto digitado ({len(s)} caracteres)."
        record_action(channel, "desktop_type", f"<{len(s)} chars>", msg)
        return {"ok": True, "message": msg}
    except Exception as exc:
        msg = f"Falha ao digitar: {exc}"
        record_action(channel, "desktop_type", f"<{len(text)} chars>", msg)
        return {"ok": False, "error": msg}


def _resolve_vk(key: str) -> int | None:
    k = key.strip().lower()
    if k in _VK_CODES:
        return _VK_CODES[k]
    if len(k) == 1 and k.isascii() and (k.isalnum()):
        return ord(k.upper())
    return None


def hotkey(keys: list[str], channel: str = "pc") -> dict[str, Any]:
    try:
        _check_not_stopped()
        cleaned = [k.strip().lower() for k in keys if k and k.strip()]
        if not cleaned or len(cleaned) > 4:
            return {"ok": False, "error": "Informe entre 1 e 4 teclas."}

        if _IS_WINDOWS:
            user32 = ctypes.windll.user32
            vks = [_resolve_vk(k) for k in cleaned]
            if any(v is None for v in vks):
                return {"ok": False, "error": f"Tecla não suportada em: {cleaned}"}
            for vk in vks:
                user32.keybd_event(vk, 0, 0, 0)
                time.sleep(0.02)
            for vk in reversed(vks):
                user32.keybd_event(vk, 0, _KEYEVENTF_KEYUP, 0)
                time.sleep(0.02)
        else:
            import pyautogui  # type: ignore[import-not-found]

            pyautogui.hotkey(*cleaned)

        combo = "+".join(cleaned)
        msg = f"Atalho enviado: {combo}."
        record_action(channel, "desktop_hotkey", combo, msg)
        return {"ok": True, "message": msg}
    except Exception as exc:
        msg = f"Falha ao enviar atalho: {exc}"
        record_action(channel, "desktop_hotkey", "+".join(keys), msg)
        return {"ok": False, "error": msg}


def take_screenshot(channel: str = "pc", include_image: bool = False) -> dict[str, Any]:
    """Capture the current screen via Pillow (already included in ultron-desktop)."""
    try:
        _check_not_stopped()
        from PIL import ImageGrab

        img = ImageGrab.grab()
        width, height = img.size
        result: dict[str, Any] = {
            "ok": True,
            "width": width,
            "height": height,
            "message": f"Captura de tela realizada ({width}x{height}).",
        }
        if include_image:
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=80)
            result["image"] = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode(
                "ascii"
            )
        record_action(channel, "desktop_screenshot", f"{width}x{height}", result["message"])
        return result
    except Exception as exc:
        msg = f"Falha ao capturar tela: {exc}"
        record_action(channel, "desktop_screenshot", "", msg)
        return {"ok": False, "error": msg}
