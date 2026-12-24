"""Montagem padrão dos adaptadores (raiz de composição).

É o único módulo de ``application`` que conhece ``adapters`` (``tests/test_architecture.py``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from qa_engine import __version__
from qa_engine.adapters.images import FileImageSource
from qa_engine.adapters.metadata import PillowMetadataReader
from qa_engine.adapters.numbering import SidecarNumberingReader
from qa_engine.adapters.orientation import PaddleOrientationClassifier
from qa_engine.adapters.system import ProcessPoolExecutor, SerialExecutor, SystemClock
from qa_engine.adapters.text_detection import OpenCvTextDetector, PaddleTextDetector
from qa_engine.adapters.text_recognition import recognizer_by_name
from qa_engine.application.analyze import (
    BatchAnalysis,
    DocumentCallback,
    PageFailureCallback,
    ProgressCallback,
    analyze_batch,
)
from qa_engine.application.numbering_image import DEFAULT_CONFUSIONS, ImageNumberingReader
from qa_engine.application.profile import NumberingImageConfig, Profile
from qa_engine.ports import Clock, ImageSource, OrientationClassifier

_CLASSIFIERS: dict[Path, OrientationClassifier] = {}
_READERS: dict[
    tuple[Path, str, float, float, tuple[tuple[str, str, float], ...]], ImageNumberingReader
] = {}


@dataclass(frozen=True, slots=True)
class DefaultPageTools:
    """``PageTools`` com Pillow, PDFium e os modelos ONNX embarcados.

    Não guarda modelo nenhum: eles ficam no módulo, carregados uma vez por processo, e o
    objeto que vai para cada processo de análise continua leve.
    """

    images: ImageSource = field(default_factory=FileImageSource)

    def classifier(self, models_dir: Path) -> OrientationClassifier:
        """Classificador de orientação do processo (carregado uma vez por processo)."""
        key = models_dir.resolve()
        if key not in _CLASSIFIERS:
            _CLASSIFIERS[key] = PaddleOrientationClassifier(key)
        return _CLASSIFIERS[key]

    def numbering(self, models_dir: Path, config: NumberingImageConfig) -> ImageNumberingReader:
        """Leitor de numeração do processo (modelos carregados uma vez por processo)."""
        key = (
            models_dir.resolve(),
            config.recognizer,
            config.struck_threshold,
            config.min_height_mm,
            config.confusions,
        )
        if key not in _READERS:
            _READERS[key] = ImageNumberingReader(
                PaddleTextDetector(key[0]),
                recognizer_by_name(key[0], config.recognizer),
                struck_threshold=config.struck_threshold,
                min_height_mm=config.min_height_mm,
                fallback=OpenCvTextDetector(),
                confusions=config.confusions or DEFAULT_CONFUSIONS,
            )
        return _READERS[key]


PAGE_TOOLS = DefaultPageTools()
"""Ferramentas padrão da análise de uma página."""


def run_analysis(
    root: Path,
    profile: Profile,
    *,
    workers: int | None = None,
    clock: Clock | None = None,
    name: str | None = None,
    batch_id: str | None = None,
    progress: ProgressCallback | None = None,
    fallback_station: str | None = None,
    models_dir: Path | None = None,
    on_document: DocumentCallback | None = None,
    on_page_failure: PageFailureCallback | None = None,
) -> BatchAnalysis:
    """Analisa um lote com os adaptadores de referência.

    Args:
        root: pasta do lote.
        profile: perfil do cliente.
        workers: processos; ``1`` executa em série (útil em testes).
        clock: relógio (padrão: do sistema).
        name: nome do lote.
        batch_id: identificador explícito do lote.
        progress: callback de progresso.
        fallback_station: estação das páginas cujo arquivo não identifica a digitalizadora.
        models_dir: modelos embarcados (orientação); sem eles, a orientação não é classificada.
        on_document: liberação por processo (relatório parcial a cada liberação).
        on_page_failure: página cuja análise falhou (registro no diagnóstico).
    """
    executor = SerialExecutor() if workers == 1 else ProcessPoolExecutor(workers)
    return analyze_batch(
        root,
        profile,
        image_source=FileImageSource(),
        metadata_reader=PillowMetadataReader(),
        numbering_reader=SidecarNumberingReader(),
        page_tools=PAGE_TOOLS,
        executor=executor,
        clock=clock or SystemClock(),
        name=name,
        batch_id=batch_id,
        progress=progress,
        engine_version=__version__,
        fallback_station=fallback_station,
        models_dir=models_dir,
        on_document=on_document,
        on_page_failure=on_page_failure,
    )
