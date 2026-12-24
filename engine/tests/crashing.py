"""Função que mata o próprio processo, para os testes de queda (``test_resilience.py``).

Fica num módulo sem dependências porque cada processo novo o importa.
"""

from __future__ import annotations

import os
from pathlib import Path


def square(n: int, killers: frozenset[int] = frozenset(), once: str | None = None) -> int:
    """Quadrado de ``n``; os itens de ``killers`` matam o processo (com ``once``, só uma vez)."""
    if n in killers:
        if once is None:
            os._exit(1)
        flag = Path(once) / str(n)
        if not flag.exists():
            flag.touch()
            os._exit(1)
    return n * n
