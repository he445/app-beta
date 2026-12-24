r"""Forma de mostrar caminhos: o prefixo ``\\?\`` do Windows é detalhe interno."""

from __future__ import annotations

EXTENDED = "\\\\?\\"
"""Prefixo que libera caminhos com mais de 260 caracteres no Windows."""
EXTENDED_UNC = "\\\\?\\UNC\\"
"""O mesmo prefixo para pastas de rede."""


def display_path(path: str) -> str:
    r"""Caminho para mostrar à pessoa, sem o prefixo ``\\?\``."""
    if path.startswith(EXTENDED_UNC):
        return "\\\\" + path[len(EXTENDED_UNC) :]
    if path.startswith(EXTENDED):
        return path[len(EXTENDED) :]
    return path
