"""Formatos de arquivo que o lote aceita (``docs/especificacoes/batch-layout.md``)."""

from __future__ import annotations

IMAGE_SUFFIXES = frozenset({".tif", ".tiff", ".jpg", ".jpeg", ".png"})
"""Extensões das imagens, em minúsculas."""
PDF_SUFFIXES = frozenset({".pdf"})
"""Extensões de documento PDF, em minúsculas."""
SUPPORTED_SUFFIXES = IMAGE_SUFFIXES | PDF_SUFFIXES
"""Toda extensão que vira página do lote; o resto da pasta é ignorado."""
LOSSY_COMPRESSIONS = frozenset({"jpeg"})
"""Compressões com perda, como aparecem nas tags do arquivo."""
SIDECAR_NAME = "numbering.json"
"""Arquivo de numeração que pode acompanhar o lote."""
