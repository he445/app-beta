"""Máscara de caminhos absolutos: o log e o diagnóstico não levam nome de usuário (LGPD)."""

from __future__ import annotations

import re

_SEGMENT = r"[^\\/:*?\"<>|\r\n]*[^\\/:*?\"<>|\s]"  # pasta: pode ter espaço, não no fim
_LAST = r"[^\\/:*?\"<>|\s]*"
_ABSOLUTE = re.compile(
    # Windows: C:\..., \\?\C:\..., \\servidor\pasta\... Pastas podem ter espaço; o último
    # trecho (arquivo) termina no primeiro espaço. Mascarar demais é seguro; de menos, não.
    rf"(?:\\\\\?\\(?:UNC\\)?|[A-Za-z]:\\|\\\\)(?:{_SEGMENT}\\)*{_LAST}"
    r"|(?<![\w.])/(?:home|Users|mnt|media|srv|root|tmp)/[^\s'\"<>|]+"  # /home/..., /Users/...
)


def mask_paths(text: str) -> str:
    """Troca caminhos absolutos por ``<caminho>``: nome de usuário e de pasta não vão ao log."""
    return _ABSOLUTE.sub("<caminho>", text)
