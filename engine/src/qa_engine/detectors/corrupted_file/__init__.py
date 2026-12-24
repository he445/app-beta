"""Arquivo corrompido (``docs/especificacoes/detectors/corrupted_file.md``).

Não analisa pixels: a aplicação chama :func:`flag_load_error` quando a
porta ``ImageSource`` não consegue decodificar um arquivo ou uma página.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from qa_engine.detectors.base import Flag
from qa_engine.domain.model import Correction, CorrectionAction, CorrectionClass, Severity

ID = "corrupted_file"


INACCESSIBLE_PREFIX = "arquivo inacessível"
ANALYSIS_FAILED = "a análise falhou nesta página"
"""Motivo quando quem falhou foi o programa: o arquivo não é acusado de nada (ADR-0036)."""


def is_analysis_failure(finding: Mapping[str, Any]) -> bool:
    """Se a sinalização (em JSON) é de página que o programa não conseguiu analisar.

    Não é arquivo ilegível: não pede redigitalização nem conta como página ilegível.
    """
    params = finding["correction"].get("params") or {}
    return finding["rule"] == ID and bool(params.get("analysis_failed"))


def flag_load_error(reason: str) -> Flag:
    """Sinalização crítica para falha de leitura ou de decodificação.

    Arquivo inacessível (bloqueado por outro programa, sem permissão, rede fora) não
    é defeito do arquivo: a correção é tentar de novo, não redigitalizar. Falha do
    programa (:data:`ANALYSIS_FAILED`) também não: alguém confere a página a olho.

    Args:
        reason: descrição curta da falha (ex.: ``"arquivo vazio"``).
    """
    if reason == ANALYSIS_FAILED:
        return Flag(
            severity=Severity.CRITICAL,
            measure=1.0,
            threshold=0.0,
            confidence=1.0,
            correction=Correction(
                CorrectionClass.ESCALATE,
                CorrectionAction.HUMAN_REVIEW,
                "Conferir a página a olho: o programa não conseguiu verificá-la. O arquivo "
                "pode estar bom.",
                {"analysis_failed": True},
            ),
            message=f"Página não verificada: {reason}.",
        )
    if reason.startswith(INACCESSIBLE_PREFIX):
        return Flag(
            severity=Severity.CRITICAL,
            measure=1.0,
            threshold=0.0,
            confidence=1.0,
            correction=Correction(
                CorrectionClass.ESCALATE,
                CorrectionAction.HUMAN_REVIEW,
                "Fechar o programa que está usando o arquivo (ou conferir a rede e a "
                "permissão) e abrir o lote de novo.",
            ),
            message=f"Página não verificada: {reason}.",
        )
    return Flag(
        severity=Severity.CRITICAL,
        measure=1.0,
        threshold=0.0,
        confidence=1.0,
        correction=Correction(
            CorrectionClass.PHYSICAL,
            CorrectionAction.REGENERATE,
            "Regerar o arquivo no software de captura ou redigitalizar.",
        ),
        message=f"Arquivo ilegível: {reason}.",
    )
