"""Desenha com o mouse de verdade dentro de uma janela (ex.: Paint)."""

from __future__ import annotations

import ctypes
import math
import time
import unicodedata
from ctypes import wintypes

from ultron.server import stop_flag


def _ring(cx: float, cy: float, r: float, n: int = 40) -> list:
    return [
        (cx + r * math.cos(2 * math.pi * i / n), cy + r * math.sin(2 * math.pi * i / n))
        for i in range(n + 1)
    ]


def _star() -> list:
    pts = []
    for i in range(11):
        a, r = math.pi * i / 5 - math.pi / 2, 50 if i % 2 == 0 else 20
        pts.append((50 + r * math.cos(a), 50 + r * math.sin(a)))
    return [pts]


def _heart() -> list:
    pts = []
    for i in range(41):
        t = 2 * math.pi * i / 40
        x = 16 * math.sin(t) ** 3
        y = 13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t)
        pts.append((50 + x * 3, 45 - y * 3))
    return [pts]


def _rect(x1: float, y1: float, x2: float, y2: float) -> list:
    return [(x1, y1), (x2, y1), (x2, y2), (x1, y2), (x1, y1)]


# Coordenadas de 0 a 100 dentro da área de desenho.
SHAPES = {
    "circulo": [_ring(50, 50, 45)],
    "quadrado": [_rect(10, 10, 90, 90)],
    "retangulo": [_rect(0, 20, 100, 80)],
    "triangulo": [[(50, 5), (95, 90), (5, 90), (50, 5)]],
    "estrela": _star(),
    "coracao": _heart(),
    "casa": [
        _rect(20, 45, 80, 95),
        [(10, 45), (50, 10), (90, 45), (10, 45)],
        _rect(43, 68, 57, 95),
        _rect(26, 55, 38, 67),
        _rect(62, 55, 74, 67),
    ],
    "sol": [_ring(50, 50, 22)]
    + [
        [
            (50 + 30 * math.cos(i * math.pi / 4), 50 + 30 * math.sin(i * math.pi / 4)),
            (50 + 48 * math.cos(i * math.pi / 4), 50 + 48 * math.sin(i * math.pi / 4)),
        ]
        for i in range(8)
    ],
    "arvore": [_rect(43, 65, 57, 100), _ring(50, 38, 28)],
    "boneco": [
        _ring(50, 18, 14),
        [(50, 32), (50, 68)],
        [(25, 45), (50, 40), (75, 45)],
        [(30, 98), (50, 68), (70, 98)],
    ],
    "carro": [
        [(5, 70), (5, 50), (22, 48), (35, 30), (68, 30), (80, 48), (95, 52), (95, 70), (5, 70)],
        _ring(25, 72, 10),
        _ring(75, 72, 10),
    ],
    "flor": [_ring(50, 35, 9)]
    + [
        _ring(50 + 18 * math.cos(i * math.pi / 3), 35 + 18 * math.sin(i * math.pi / 3), 9)
        for i in range(6)
    ]
    + [[(50, 62), (50, 100)]],
}


def shape_name(text: str) -> str | None:
    """'um Coração' -> 'coracao'."""
    plain = unicodedata.normalize("NFD", text.lower()).encode("ascii", "ignore").decode()
    for word in plain.split():
        for name in SHAPES:
            if word.rstrip("s") == name or word == name:
                return name
    return None


def parse_strokes(raw) -> list:
    """Traços vindos do modelo: [[[x,y],[x,y]], ...], limitados à área."""
    strokes = []
    for stroke in list(raw or [])[:60]:
        pts = []
        for p in list(stroke)[:200]:
            try:
                x, y = float(p[0]), float(p[1])
            except (TypeError, ValueError, IndexError, KeyError):
                continue
            pts.append((min(max(x, 0), 100), min(max(y, 0), 100)))
        if len(pts) > 1:
            strokes.append(pts)
    return strokes


def draw(hwnd: int, strokes: list) -> str:
    user32 = ctypes.windll.user32
    user32.ShowWindow(hwnd, 3)  # maximizada: o centro cai dentro da tela de pintura
    time.sleep(0.8)
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    w, h = rect.right - rect.left, rect.bottom - rect.top
    side = min(w * 0.45, h * 0.45)
    left, top = rect.left + w / 2 - side / 2, rect.top + h * 0.55 - side / 2
    started = stop_flag.COUNT

    def move(x: float, y: float) -> None:
        user32.SetCursorPos(int(x), int(y))
        user32.mouse_event(0x0001, 0, 0, 0, 0)

    def abort() -> str:
        if stop_flag.COUNT != started:
            return "Parei o desenho."
        if user32.GetAsyncKeyState(0x1B) & 0x8000:
            return "Parei o desenho porque você apertou Esc."
        if user32.GetForegroundWindow() != hwnd:
            return "Parei o desenho porque outra janela ficou na frente."
        return ""

    for stroke in strokes:
        pts = [(left + x * side / 100, top + y * side / 100) for x, y in stroke]
        if why := abort():
            return why
        move(*pts[0])
        user32.mouse_event(0x0002, 0, 0, 0, 0)  # botão esquerdo abaixado
        try:
            for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
                steps = max(int(math.hypot(x2 - x1, y2 - y1) // 8), 1)
                for i in range(1, steps + 1):
                    if why := abort():
                        return why
                    move(x1 + (x2 - x1) * i / steps, y1 + (y2 - y1) * i / steps)
                    time.sleep(0.008)
        finally:
            user32.mouse_event(0x0004, 0, 0, 0, 0)  # sempre solta o botão
        time.sleep(0.05)
    return "Desenho pronto."
