"""Leitor de numeração por imagem: detector, riscado, reconhecedor e integração (T14–T17)."""

from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
import yaml
from numpy.typing import NDArray

from qa_engine.adapters.numbering import SidecarNumberingReader
from qa_engine.application.numbering_image import (
    LONE_STRUCK,
    ImageNumberingReader,
    split_box,
)
from qa_engine.application.profile import Profile, profile_from_dict
from qa_engine.application.review import renumber, report_marks
from qa_engine.application.serialize import analysis_json
from qa_engine.application.services import run_analysis
from qa_engine.detectors.features import BoxKind, InkCheck
from qa_engine.detectors.strike import strike_score
from qa_engine.domain.sequencing import (
    NumberingMode,
    PageCandidates,
    SequenceParams,
    resolve,
)
from qa_engine.ports import TextBox, TextReading

REPO = Path(__file__).resolve().parents[2]
MODELS = REPO / "models"
HAS_MODELS = all(
    (MODELS / name).is_dir() for name in ("PP-OCRv5_mobile_det_onnx", "PP-OCRv5_mobile_rec_onnx")
)
needs_models = pytest.mark.skipif(not HAS_MODELS, reason="modelos não baixados")
sys.path.insert(0, str(REPO / "tools" / "synth"))

import numbering as handwriting  # noqa: E402


def digit_patch(text: str, struck: bool = False, h: int = 40) -> NDArray[np.uint8]:
    patch = np.full((h + 30, h * len(text) + 30), 235, np.uint8)
    cv2.putText(patch, text, (12, h + 12), cv2.FONT_HERSHEY_SIMPLEX, h / 28, 30, 3)
    if struck:
        cv2.line(patch, (6, patch.shape[0] // 2), (patch.shape[1] - 6, patch.shape[0] // 2), 30, 4)
    return patch


# Peças, sem modelos ---------------------------------------------------------------


def test_split_box_separates_two_numbers_written_side_by_side() -> None:
    gray = np.full((80, 260), 235, np.uint8)
    cv2.putText(gray, "3", (10, 60), cv2.FONT_HERSHEY_SIMPLEX, 1.6, 20, 4)
    cv2.putText(gray, "8", (160, 60), cv2.FONT_HERSHEY_SIMPLEX, 1.6, 20, 4)
    parts = split_box(gray, TextBox(0, 10, 260, 60, 0.9))
    assert len(parts) == 2 and parts[0].x < parts[1].x
    single = np.full((80, 120), 235, np.uint8)
    cv2.putText(single, "38", (10, 60), cv2.FONT_HERSHEY_SIMPLEX, 1.6, 20, 4)
    assert len(split_box(single, TextBox(0, 10, 120, 60, 0.9))) == 1


def test_strike_score_separates_struck_from_clean() -> None:
    assert strike_score(digit_patch("7", struck=True)) >= 0.6
    assert strike_score(digit_patch("7")) < 0.6
    assert strike_score(np.full((40, 40), 235, np.uint8)) == 0.0


class Boxes:
    """Detector falso: devolve as caixas dadas."""

    def __init__(self, boxes: Sequence[TextBox]) -> None:
        self.boxes = list(boxes)

    def detect(self, gray: NDArray[np.uint8]) -> list[TextBox]:
        return list(self.boxes)


class Texts:
    """Reconhecedor falso: lê os textos dados, um por chamada."""

    name = "falso"

    def __init__(self, *texts: str) -> None:
        self.texts = list(texts)

    def read(self, gray: NDArray[np.uint8]) -> list[TextReading]:
        return [TextReading(self.texts.pop(0), 0.9)]


def page_with(*items: tuple[str, bool]) -> tuple[NDArray[np.uint8], list[TextBox]]:
    """Página 150 dpi com escritos no canto superior direito e as caixas deles."""
    gray = np.full((1240, 874), 235, np.uint8)
    boxes = []
    x = 560
    for text, struck in items:
        patch = digit_patch(text, struck)
        h, w = patch.shape
        gray[40 : 40 + h, x : x + w] = patch
        boxes.append(TextBox(x - int(0.60 * 874) + 8, 48, w - 16, h - 16, 0.9))
        x += w + 30
    return gray, boxes


def test_reader_marks_struck_only_next_to_another_number() -> None:
    gray, boxes = page_with(("7", True), ("3", False))
    read = ImageNumberingReader(Boxes(boxes), Texts("7", "3")).read(gray, 150)
    assert [(m.top.text, m.struck) for m in read.marks] == [("7", True), ("3", False)]
    assert read.written and read.crop_png and read.crop_png.startswith(b"\x89PNG")


def test_lone_number_needs_the_maximum_strike_score() -> None:
    gray, boxes = page_with(("4", False))
    read = ImageNumberingReader(Boxes(boxes), Texts("4")).read(gray, 150)
    assert [(m.top.text, m.struck) for m in read.marks] == [("4", False)]
    assert LONE_STRUCK > 0.9


def test_words_and_tiny_or_wide_boxes_are_not_folios() -> None:
    gray, boxes = page_with(("12", False))
    wide = TextBox(0, 150, 300, 20, 0.9)  # linha de texto impresso
    tiny = TextBox(10, 10, 6, 6, 0.9)  # sujeira
    reader = ImageNumberingReader(Boxes([*boxes, wide, tiny]), Texts("Processo"))
    read = reader.read(gray, 150)
    assert read.marks == () and read.written  # escrito há, número de folha não


def test_empty_region_is_not_written() -> None:
    gray = np.full((1240, 874), 235, np.uint8)
    read = ImageNumberingReader(Boxes([]), Texts()).read(gray, 150)
    assert read.marks == () and not read.written and read.crop_png


def faint_patch(contrast: int, paper: int = 235) -> NDArray[np.uint8]:
    """Escrito com o traço ``contrast`` níveis abaixo do papel."""
    patch = np.full((70, 70), paper, np.uint8)
    cv2.putText(patch, "8", (12, 52), cv2.FONT_HERSHEY_SIMPLEX, 1.6, paper - contrast, 4)
    return patch


def test_ink_check_separates_ink_faint_trace_and_background() -> None:
    """ADR-0025: só a caixa com tinta conta como escrito."""
    check = InkCheck(paper=235)
    assert check.classify(faint_patch(200)) is BoxKind.WRITING
    assert check.classify(faint_patch(30)) is BoxKind.FAINT  # lápis claro
    assert check.classify(faint_patch(14)) is BoxKind.BACKGROUND  # transparência do verso
    assert check.classify(np.zeros((0, 0), np.uint8)) is BoxKind.BACKGROUND


def test_reader_ignores_boxes_without_ink() -> None:
    """A transparência do verso não vira escrito nem chega ao reconhecedor."""
    gray = np.full((1240, 874), 235, np.uint8)
    gray[40:110, 600:670] = faint_patch(14)
    box = TextBox(600 - int(0.60 * 874), 40, 70, 70, 0.9)
    reader = ImageNumberingReader(Boxes([box]), Texts())  # Texts() vazio: ler seria erro
    read = reader.read(gray, 150, ink=InkCheck(paper=235))
    assert not read.written and not read.faint and read.marks == ()
    gray[40:110, 600:670] = faint_patch(30)
    faint = reader.read(gray, 150, ink=InkCheck(paper=235))
    assert not faint.written and faint.faint and faint.marks == ()
    assert reader.corner_writing(gray, 150, InkCheck(paper=235)) == (False, True)
    old = ImageNumberingReader(Boxes([box]), Texts("8")).read(gray, 150)
    assert old.written  # sem a conferência, toda caixa é escrito, como antes


def test_fallback_detector_does_not_return_the_background() -> None:
    """Gradiente de luz no recorte não vira uma caixa do tamanho da região (R2)."""
    from qa_engine.adapters.text_detection import OpenCvTextDetector

    h, w = 297, 512
    gradient = np.tile(np.linspace(200, 245, w, dtype=np.float32), (h, 1))
    gray = gradient.astype(np.uint8)
    assert OpenCvTextDetector().detect(gray) == []
    cv2.putText(gray, "27", (300, 120), cv2.FONT_HERSHEY_SIMPLEX, 2.0, 30, 5)
    boxes = OpenCvTextDetector().detect(gray)
    assert boxes and all(b.w * b.h < 0.5 * w * h for b in boxes)


def test_reader_ignores_boxes_on_the_page_edge() -> None:
    """Caixa encostada na borda da página é sombra do digitalizador, também na região."""
    gray, boxes = page_with(("12", False))
    edge_box = TextBox(boxes[0].x, 0, boxes[0].w, boxes[0].h, 0.9)
    read = ImageNumberingReader(Boxes([edge_box]), Texts()).read(gray, 150)
    assert not read.written and read.marks == ()


def test_profile_numbering_reader_settings(full_profile_path: Path) -> None:
    data = yaml.safe_load(full_profile_path.read_text("utf-8"))
    profile = profile_from_dict(
        {
            **data,
            "numbering": {
                **data["numbering"],
                "regions": [[0.5, 0.0, 1.0, 0.2], [0.0, 0.0, 0.5, 0.2]],
                "struck_threshold": 0.7,
                "recognizer": "trocr-small-handwritten",
                "min_height_mm": 2.5,
                "read_from_image": False,
            },
        }
    )
    reader = profile.numbering_reader
    assert reader.regions == ((0.5, 0.0, 1.0, 0.2), (0.0, 0.0, 0.5, 0.2))
    assert (reader.struck_threshold, reader.recognizer, reader.min_height_mm) == (
        0.7,
        "trocr-small-handwritten",
        2.5,
    )
    assert not reader.enabled


def test_rereading_uses_the_marks_recorded_in_the_report(tmp_path: Path) -> None:
    def page(i: int, readings: list[str]) -> dict[str, Any]:
        return {
            "id": f"p{i}",
            "numbering": {
                "state": "read",
                "source": "image",
                "marks": [
                    {"readings": [{"text": t, "confidence": 0.9}], "struck": False}
                    for t in readings
                ],
            },
        }

    marks, sources = report_marks([page(1, ["1"]), page(2, ["3", "8"]), {"id": "p3"}])
    assert [m.top.text for m in marks["p2"]] == ["3", "8"]
    assert sources == {"p1": "image", "p2": "image"} and "p3" not in marks


# Com os modelos: os oito cenários -------------------------------------------------


@pytest.fixture(scope="module")
def scenario_batch(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, Any]]:
    root = tmp_path_factory.mktemp("numeracao") / "lote"
    return root, handwriting.build_batch(root)


@pytest.fixture(scope="module")
def reader() -> ImageNumberingReader:
    from qa_engine.adapters.text_detection import OpenCvTextDetector, PaddleTextDetector
    from qa_engine.adapters.text_recognition import recognizer_by_name

    return ImageNumberingReader(
        PaddleTextDetector(MODELS),
        recognizer_by_name(MODELS, "ppocrv5-mobile-rec"),
        fallback=OpenCvTextDetector(),
    )


def resolved(
    root: Path, key: dict[str, Any], name: str, reader: ImageNumberingReader
) -> tuple[Any, list[Any]]:
    from qa_engine.adapters.images import FileImageSource

    doc = key["documents"][name]
    cands = []
    seen = []
    for i, page in enumerate(doc["pages"]):
        gray = FileImageSource().load(root / page["file"], 0, 150).gray
        read = reader.read(gray, 150)
        cands.append(PageCandidates(f"p{i}", read.marks))
        seen.append(
            (
                [(r.text, round(r.confidence, 3)) for m in read.marks for r in m.readings],
                [(b.x, b.y, b.w, b.h) for b in read.boxes],
            )
        )
    result = resolve(cands, SequenceParams(mode=NumberingMode(doc["mode"])))
    return result, seen


@needs_models
@pytest.mark.parametrize(
    ("name", "check"),
    [
        ("01-normal", lambda r: [str(p.value) for p in r.pages] == ["1", "2", "3", "4", "5"]),
        ("02-faltando", lambda r: [[str(f) for f in g.missing] for g in r.gaps] == [["3"]]),
        ("03-fora-de-ordem", lambda r: r.reordered and r.order == ("p0", "p2", "p1", "p3", "p4")),
        ("04-riscado", lambda r: str(r.pages[2].value) == "3" and not r.gaps),
        ("05-dois-numeros", lambda r: r.pages[2].state.value in {"ambiguous", "inferred"}),
        ("06-frente-e-verso", lambda r: not r.gaps and str(r.pages[2].value) == "2"),
        ("07-intercalacao", lambda r: str(r.pages[2].value) == "12-A" and not r.gaps),
        ("08-sem-numero", lambda r: r.pages[2].state.value in {"absent", "inferred"}),
    ],
)
def test_scenarios_through_the_image_reader(
    scenario_batch: tuple[Path, dict[str, Any]],
    reader: ImageNumberingReader,
    name: str,
    check: Any,
) -> None:
    root, key = scenario_batch
    result, seen = resolved(root, key, name, reader)
    assert check(result), ([(p.state.value, str(p.value)) for p in result.pages], seen)


@needs_models
def test_analysis_reads_from_the_image_and_records_marks_and_crops(
    tmp_path: Path, test_profile: Profile
) -> None:
    root = tmp_path / "lote"
    handwriting.build_batch(root, seed=7)
    for extra in list(root.iterdir()):
        if extra.is_dir() and extra.name not in {"01-normal", "04-riscado"}:
            for f in extra.iterdir():
                f.unlink()
            extra.rmdir()
    (root / "gabarito.json").unlink()
    analysis = run_analysis(root, test_profile, workers=1, models_dir=MODELS)
    assert analysis.numbering_source == "image"
    report = analysis_json(analysis)
    pages = {p["source_file"]: p for p in report["pages"]}
    struck = pages["04-riscado/0003.tif"]["numbering"]
    assert struck["source"] == "image"
    assert [m["struck"] for m in struck["marks"]] == [True, False]
    assert len(analysis.numbering_crops) == len(report["pages"])
    # Re-resolução com a numeração digitada: o resto continua vindo das marcas gravadas.
    first = pages["01-normal/0001.tif"]["id"]
    again = renumber(
        report, test_profile, root, {first: "1"}, numbering_reader=SidecarNumberingReader()
    )
    by_id = {p["id"]: p["numbering"] for p in again["pages"]}
    assert by_id[first]["typed"] == "1" and by_id[first]["source"] == "image"
    assert by_id[pages["04-riscado/0003.tif"]["id"]]["source"] == "image"


def test_sidecar_has_priority_over_the_image(small_batch: Path, test_profile: Profile) -> None:
    (small_batch / "numbering.json").write_text(json.dumps({}), encoding="utf-8")
    analysis = run_analysis(small_batch, test_profile, workers=1, models_dir=MODELS)
    assert analysis.numbering_source == "sidecar" and not analysis.numbering_crops


# Folha em branco depende da numeração (T21) ----------------------------------------


@needs_models
def test_blank_page_considers_the_numbering(tmp_path: Path, test_profile: Profile) -> None:
    root = tmp_path / "brancas"
    handwriting.build_blank_cases(root)
    analysis = run_analysis(root, test_profile, workers=1, models_dir=MODELS)
    report = analysis_json(analysis)
    folder = {p["id"]: p["source_file"].split("/")[0] for p in report["pages"]}
    flags = {
        folder[f["target"]["id"]]: f["correction"]["action"]
        for f in report["findings"]
        if f["rule"] == "blank_page"
    }
    # A vazia e a de verso transparente são brancas (removidas da cópia). O carimbo continua
    # "quase branca" e o lápis claro é branca para revisão: nunca removidos. As folhas com
    # número não são sinalizadas.
    assert flags == {
        "vazia": "remove_page",
        "verso-transparente": "remove_page",
        "so-carimbo": "human_review",
        "lapis-claro": "human_review",
    }, flags


def test_numbering_from_the_sidecar_also_keeps_the_page(
    tmp_path: Path, test_profile: Profile
) -> None:
    from conftest import blank_150, save

    root = tmp_path / "lote"
    save(root / "DOC/0001.tif", blank_150(1))
    save(root / "DOC/0002.tif", blank_150(2))
    marks = {"DOC/0001.tif#0": [{"readings": [{"text": "7", "confidence": 0.9}]}]}
    (root / "numbering.json").write_text(json.dumps({"pages": marks}), encoding="utf-8")
    report = analysis_json(run_analysis(root, test_profile, workers=1))
    by_file = {p["id"]: p["source_file"] for p in report["pages"]}
    blank = {by_file[f["target"]["id"]] for f in report["findings"] if f["rule"] == "blank_page"}
    assert blank == {"DOC/0002.tif"}


def test_confusable_alternative_lets_the_sequence_decide() -> None:
    from qa_engine.application.numbering_image import with_confusions
    from qa_engine.domain.sequencing import Mark, Reading

    # Leitura com certeza do dígito errado: as alternativas entram com confiança menor.
    readings = with_confusions([Reading("72-A", 0.73)])
    assert [(r.text, round(r.confidence, 3)) for r in readings] == [
        ("72-A", 0.73),
        ("79-A", 0.365),  # empate: o dígito mais à direita primeiro
        ("12-A", 0.365),
        ("92-A", 0.365),
    ]
    assert [r.text for r in with_confusions([Reading("17", 0.9)])] == ["17", "11", "19", "77"]
    assert with_confusions([]) == ()
    # Só 1↔7, como antes da tabela configurável.
    only_17 = (("1", "7", 0.5), ("7", "1", 0.5))
    assert [r.text for r in with_confusions([Reading("17", 0.9)], only_17)] == ["17", "11", "77"]

    def page(pid: str, *texts: tuple[str, float]) -> PageCandidates:
        return PageCandidates(pid, (Mark(with_confusions([Reading(t, c) for t, c in texts])),))

    fixed = resolve(
        [
            page("p0", ("11", 0.98)),
            page("p1", ("12", 0.99)),
            page("p2", ("72-A", 0.73)),
            page("p3", ("13", 0.77)),
        ],
        SequenceParams(),
    )
    assert [str(p.value) for p in fixed.pages] == ["11", "12", "12-A", "13"] and not fixed.repeated
    kept = resolve(
        [page("a", ("71", 0.9)), page("b", ("72", 0.9)), page("c", ("73", 0.9))], SequenceParams()
    )
    assert [str(p.value) for p in kept.pages] == ["71", "72", "73"]


def test_recognizer_readings_come_first_and_the_table_fills_the_rest() -> None:
    """P3 do relatório de testes: "1990" no lugar de "1920" e o certo fora das leituras."""
    from qa_engine.application.numbering_image import (
        MAX_READINGS,
        candidate_readings,
        with_confusions,
    )
    from qa_engine.domain.sequencing import Reading

    # Segunda e terceira leituras do reconhecedor ficam, mesmo abaixo de 0,3.
    readings = candidate_readings([("1905", 0.6), ("1903", 0.12), ("1908", 0.05), ("x", 0.2)])
    texts = [r.text for r in readings]
    assert texts[0] == "1905" and {"1903", "1908"} <= set(texts)
    assert len(texts) == MAX_READINGS and "x" not in texts
    # A melhor abaixo de 0,3: não vira marca.
    assert candidate_readings([("12", 0.29), ("13", 0.2)]) == ()
    # O 2 com laço lido como 9: a troca no dígito da direita vem antes.
    alternatives = [r.text for r in with_confusions([Reading("1990", 0.97)])]
    assert alternatives == ["1990", "1999", "1996", "1920", "1900"]
    # Tabela vazia: só as leituras do reconhecedor.
    assert [r.text for r in with_confusions([Reading("12", 0.9)], ())] == ["12"]


def test_profile_reads_the_confusion_table(repo: Path) -> None:
    from qa_engine.application.numbering_image import DEFAULT_CONFUSIONS
    from qa_engine.application.profile import load_profile

    profile = load_profile(repo / "profiles" / "sos-piloto.yaml")
    assert profile.numbering_reader.confusions == DEFAULT_CONFUSIONS
