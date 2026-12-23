"""Sinal de PARAR compartilhado por tudo que executa tarefas no servidor."""

from __future__ import annotations

import time

COUNT = 0  # cresce a cada pedido de parada
AT = 0.0  # quando foi o último (para os clientes saberem)


def request() -> float:
    global COUNT, AT
    COUNT, AT = COUNT + 1, time.time()
    return AT
