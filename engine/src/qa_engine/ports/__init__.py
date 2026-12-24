"""Portas: interfaces que a aplicação usa e os adaptadores implementam (ADR-0003)."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol, TypeVar

import numpy as np
from numpy.typing import NDArray

from qa_engine.domain.model import ColorMode
from qa_engine.domain.sequencing import Mark
from qa_engine.domain.settings import ResolvedSettings

T = TypeVar("T")
R = TypeVar("R")


def as_u8(array: Any) -> NDArray[np.uint8]:
    """Tipa como ``uint8`` o retorno das bibliotecas de imagem (sem copiar se já for)."""
    return np.asarray(array, dtype=np.uint8)


class LoadError(Exception):
    """Falha ao decodificar um arquivo ou uma página (vira ``corrupted_file``)."""


MAX_ENLARGED_PIXELS = 100_000_000
"""Teto da imagem de análise quando ela é **ampliada** (cerca de 2 x 1,4 m a 150 dpi).

Uma tira de 3000 x 5 pixels sem DPI é tomada por uma folha A4 de 5 pixels de largura: a
ampliação daria 744.000 x 1.240 pixels e quase 10 GB de memória.
"""


class PageTooLargeError(Exception):
    """A página, na escala de análise, não cabe na memória.

    Não é :class:`LoadError`: o arquivo abre; quem não consegue medir é o programa.
    """


@dataclass(frozen=True, slots=True)
class LoadedPage:
    """Página decodificada, já reduzida para análise."""

    gray: NDArray[np.uint8]
    scale: float
    """Pixels de análise por pixel original."""
    width_px: int
    height_px: int
    dpi: float | None
    color_mode: ColorMode | None
    mean_saturation: float | None


class ImageSource(Protocol):
    """Lê páginas de arquivos TIFF, JPG, PNG e PDF."""

    def page_count(self, path: Path) -> int:
        """Número de páginas do arquivo. Levanta :class:`LoadError` se ilegível."""
        ...

    def load(self, path: Path, page_in_file: int, analysis_dpi: float) -> LoadedPage:
        """Decodifica uma página e a reduz a ``analysis_dpi``."""
        ...

    def load_original(self, path: Path, page_in_file: int) -> NDArray[np.uint8]:
        """Decodifica uma página em resolução original (cinza ou RGB)."""
        ...


@dataclass(frozen=True, slots=True)
class FileMetadata:
    """Metadados técnicos e de captura lidos de um arquivo."""

    format: str
    size_bytes: int
    sha256: str
    page_count: int
    tags: Mapping[str, Any] = field(default_factory=dict)
    """Tags normalizadas: ``datetime``, ``make``, ``model``, ``software``, ``artist``,
    ``serial``, ``compression``, ``bits``, ``dpi``, ``width_px``, ``height_px``."""
    modified_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class PreservedTags:
    """Tags do arquivo original que vão para a página do lote corrigido.

    ``main`` são as tags do diretório principal do TIFF (número → (tipo TIFF, valor)),
    sem as estruturais (tamanho, compressão, faixas), que o gravador refaz. ``exif`` são
    valores da sub-IFD EXIF (data original, número de série), levados no XMP.
    """

    main: Mapping[int, tuple[int, Any]] = field(default_factory=dict)
    exif: Mapping[str, str] = field(default_factory=dict)
    xmp: bytes | None = None
    """XMP que o original já tinha: é mantido como veio."""


class MetadataReader(Protocol):
    """Lê metadados técnicos de um arquivo."""

    def read(self, path: Path) -> FileMetadata:
        """Metadados do arquivo. Não levanta exceção por tag ausente."""
        ...

    def preserved(self, path: Path, page_in_file: int) -> PreservedTags:
        """Tags a preservar de uma página (vazio para formatos sem tags ou ilegíveis)."""
        ...


class NumberingReader(Protocol):
    """Lê as marcas de numeração de folhas de cada página."""

    def read(self, batch_root: Path, page_keys: Sequence[str]) -> Mapping[str, Sequence[Mark]]:
        """Marcas por chave de página (``caminho/relativo#n``)."""
        ...


class Clock(Protocol):
    """Fonte de tempo, para testes determinísticos."""

    def now(self) -> datetime:
        """Data e hora atual em UTC."""
        ...


class TooManyCrashesError(Exception):
    """Processos demais morreram numa execução: o problema é do computador, não dos itens."""


class Executor(Protocol):
    """Executa uma função sobre itens, possivelmente em paralelo, preservando a ordem."""

    def map(
        self,
        fn: Callable[[T], R],
        items: Iterable[T],
        on_crash: Callable[[T], R] | None = None,
    ) -> Iterator[R]:
        """Aplica ``fn`` a cada item e devolve os resultados na ordem de entrada.

        Args:
            fn: função aplicada a cada item.
            items: itens, na ordem dos resultados.
            on_crash: resultado do item que derruba o processo em que roda (sem isto, a
                queda interrompe a execução). Exceção comum de ``fn`` sempre propaga.

        Raises:
            TooManyCrashesError: quedas demais, com ``on_crash``.
        """
        ...


class ReviewStore(Protocol):
    """Persistência das decisões, do painel e das operações de correção em lote."""

    def get_report(self, batch_id: str) -> dict[str, Any] | None:
        """Relatório com as sinalizações e decisões vigentes."""
        ...

    def record_decisions(
        self,
        batch_id: str,
        findings: Sequence[Mapping[str, Any]],
        summary: Mapping[str, Any] | None,
    ) -> None:
        """Grava as sinalizações decididas e o histórico, numa transação."""
        ...

    def clear_decisions(
        self,
        batch_id: str,
        findings: Sequence[Mapping[str, Any]],
        reviewer: str,
        at: str,
        operation_id: str | None,
        summary: Mapping[str, Any] | None,
    ) -> None:
        """Grava as sinalizações sem decisão e registra ``undo`` no histórico."""
        ...

    def set_summary(self, batch_id: str, summary: Mapping[str, Any]) -> None:
        """Atualiza o painel do lote."""
        ...

    def create_operation(self, operation: Mapping[str, Any]) -> None:
        """Registra uma operação de correção em lote."""
        ...

    def update_operation(self, operation_id: str, **fields: Any) -> None:
        """Atualiza campos da operação (progresso, estado, resultado)."""
        ...

    def get_operation(self, operation_id: str) -> dict[str, Any] | None:
        """Operação no formato de ``bulk-correction.schema.json`` (sem ``summary``)."""
        ...

    def list_operations(self, batch_id: str) -> list[dict[str, Any]]:
        """Operações do lote, da mais recente à mais antiga."""
        ...

    def decision_log(self, batch_id: str) -> list[dict[str, Any]]:
        """Histórico de decisões do lote (inclusive ``undo``), na ordem em que foram gravadas."""
        ...

    def add_findings(self, batch_id: str, findings: Sequence[Mapping[str, Any]]) -> None:
        """Acrescenta sinalizações ao lote (ex.: rotação escolhida pelo revisor)."""
        ...

    def update_finding(self, finding: Mapping[str, Any]) -> None:
        """Regrava uma sinalização (ex.: rotação proposta trocada pelo revisor)."""
        ...


class PageVersionStore(Protocol):
    """Cópias corrigidas das páginas e o log só de inserção que as descreve."""

    def events(self) -> list[dict[str, Any]]:
        """Eventos do log, na ordem em que foram gravados."""
        ...

    def append(self, event: Mapping[str, Any]) -> dict[str, Any]:
        """Grava um evento (recebe ``seq``) e o devolve."""
        ...

    def save(self, page_id: str, image: NDArray[np.uint8], dpi: float | None) -> tuple[str, str]:
        """Grava uma versão corrigida; devolve ``(nome, sha256)``."""
        ...

    def load(self, name: str) -> NDArray[np.uint8] | None:
        """Lê uma versão gravada, ou ``None`` se não existir mais."""
        ...


class CorrectedBatchWriter(Protocol):
    """Escreve o lote corrigido: páginas em formato sem perda e arquivos de texto."""

    def add_page(
        self,
        path: str,
        image: NDArray[np.uint8],
        dpi: float | None,
        bilevel: bool,
        tags: Mapping[str, str],
        preserved: PreservedTags | None = None,
        xmp: bytes | None = None,
    ) -> str:
        """Grava uma página; devolve o SHA-256 do arquivo escrito.

        ``tags`` (software, data...) têm prioridade sobre as ``preserved`` do original;
        ``xmp`` só é gravado quando o original não tinha XMP.
        """
        ...

    def add_text(self, path: str, text: str) -> str:
        """Grava um arquivo de texto (manifesto); devolve o SHA-256 do que foi escrito."""
        ...

    def close(self) -> tuple[Path, str, int]:
        """Finaliza; devolve ``(caminho, sha256, tamanho em bytes)``."""
        ...

    def abort(self) -> None:
        """Descarta o que foi escrito."""
        ...


class SettingsSource(Protocol):
    """Configuração deste computador, vinda de uma ou mais camadas."""

    def load(self) -> ResolvedSettings:
        """Configuração efetiva, com a origem de cada valor.

        Levanta ``SettingsError`` se alguma camada for inválida.
        """
        ...

    def save_user(self, changes: Mapping[str, Any], reset: Sequence[str] = ()) -> ResolvedSettings:
        """Grava mudanças na camada do usuário e devolve a configuração resultante."""
        ...


@dataclass(frozen=True, slots=True)
class FileStamp:
    """Tamanho e data de modificação de um arquivo, para saber se ele mudou."""

    size: int
    mtime_ns: int


class BatchFolder(Protocol):
    """Pasta de lote lida no lugar, local ou de rede (nunca alterada)."""

    def resolve(self, path: str) -> Path:
        """Caminho absoluto, no formato que o sistema abre sem limite de tamanho.

        Levanta ``FileNotFoundError`` se não existe e ``NotADirectoryError`` se não é pasta.
        """
        ...

    def listing(self, root: Path) -> dict[str, FileStamp]:
        """Arquivos do lote (caminho relativo com ``/``), sem ocultos; ilegíveis ficam de fora."""
        ...

    def sha256(self, path: Path) -> str | None:
        """SHA-256 do arquivo, ou ``None`` se ele não pôde ser lido (bloqueado, sem permissão)."""
        ...


@dataclass(frozen=True, slots=True)
class OrientationPrediction:
    """Orientação do conteúdo de uma página.

    ``angle`` é o giro horário que a página sofreu na digitalização (0, 90, 180 ou 270);
    para endireitar, gira-se ``(360 - angle) % 360`` no sentido horário.
    """

    angle: int
    probability: float
    probabilities: Mapping[int, float] = field(default_factory=dict)


class OrientationClassifier(Protocol):
    """Classifica a orientação de uma página (0°, 90°, 180° ou 270°)."""

    def classify(self, gray: NDArray[np.uint8]) -> OrientationPrediction:
        """Orientação mais provável e a probabilidade de cada ângulo."""
        ...


@dataclass(frozen=True, slots=True)
class TextBox:
    """Um escrito encontrado numa imagem: retângulo em pixels e a confiança do detector."""

    x: int
    y: int
    w: int
    h: int
    score: float = 1.0


class TextRegionDetector(Protocol):
    """Acha cada escrito (palavra ou número) numa imagem em cinza."""

    def detect(self, gray: NDArray[np.uint8]) -> list[TextBox]:
        """Escritos encontrados, de cima para baixo e da esquerda para a direita."""
        ...


@dataclass(frozen=True, slots=True)
class TextReading:
    """Uma leitura possível de um escrito."""

    text: str
    confidence: float


class TextRecognizer(Protocol):
    """Lê um escrito recortado: até três leituras, da mais à menos provável."""

    name: str

    def read(self, gray: NDArray[np.uint8]) -> list[TextReading]:
        """Leituras com confiança de 0 a 1."""
        ...


@dataclass(frozen=True, slots=True)
class FeedbackExample:
    """Uma confirmação do revisor guardada como exemplo rotulado (coleta do beta).

    ``label`` é o que o revisor decidiu; ``model``, o que o modelo tinha dito. A imagem
    (recorte da numeração ou miniatura da página) fica só nesta máquina.
    """

    kind: str
    """``numbering`` ou ``orientation``."""
    batch_id: str
    page_id: str
    reviewer: str
    created_at: str
    expires_at: str
    label: Mapping[str, Any]
    model: Mapping[str, Any]
    image_png: bytes | None = None


class FeedbackStore(Protocol):
    """Onde ficam os exemplos rotulados do beta (um por tipo e página)."""

    def add(self, example: FeedbackExample) -> None:
        """Grava o exemplo; uma nova confirmação da mesma página substitui a anterior."""
        ...

    def remove(self, kind: str, page_id: str) -> None:
        """Apaga o exemplo de uma página (o revisor desfez a confirmação)."""
        ...

    def examples(
        self, kind: str | None = None, since: str | None = None, until: str | None = None
    ) -> list[dict[str, Any]]:
        """Exemplos com ``label``, ``model`` e ``image_path`` (ou ``None``)."""
        ...

    def purge(self, now_iso: str) -> int:
        """Apaga os vencidos; devolve quantos."""
        ...


@dataclass(frozen=True, slots=True)
class BoxLock:
    """Trava de uma caixa: quem está conferindo, em qual máquina e desde quando.

    ``renewed_at`` é renovado a cada minuto enquanto a caixa está aberta; parado há mais
    de dez minutos, a trava é considerada abandonada (o programa fechou ou caiu).
    """

    box: str
    reviewer: str
    machine: str
    since: str
    renewed_at: str
    batch_id: str
    program_version: str = ""
    taken_over_from: Mapping[str, Any] | None = None
    """Trava abandonada que esta assumiu (quem, onde, desde quando e última renovação)."""


class BoxLockStore(Protocol):
    """Onde ficam as travas das caixas: pasta compartilhada da rede ou deste computador."""

    shared: bool
    """Verdadeiro na pasta compartilhada (vale para todas as máquinas)."""

    def read(self, box: str) -> BoxLock | None:
        """Trava atual da caixa, ou ``None`` se não há (arquivo ilegível também é ``None``).

        Levanta ``OSError`` se a pasta não está acessível.
        """
        ...

    def create(self, lock: BoxLock) -> bool:
        """Cria a trava só se não existir nenhuma (falso se outra já existe)."""
        ...

    def write(self, lock: BoxLock) -> None:
        """Grava por cima (renovar a própria trava ou assumir uma abandonada)."""
        ...

    def remove(self, box: str) -> None:
        """Apaga a trava (caixa concluída)."""
        ...

    def log(self, event: Mapping[str, Any]) -> None:
        """Acrescenta um fato ao histórico de travas da pasta (trava assumida)."""
        ...
