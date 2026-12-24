"""Resiliência (ADR-0036): uma falha não perde a caixa nem as decisões do conferente."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from functools import partial
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
import yaml
from fastapi.testclient import TestClient
from PIL import Image

from conftest import page_150, save
from crashing import square
from qa_engine.adapters.images import FileImageSource
from qa_engine.adapters.sqlite import SqliteRepository
from qa_engine.adapters.system import MAX_CRASHES, ProcessPoolExecutor
from qa_engine.application import analyze
from qa_engine.application.analyze import PageFailure
from qa_engine.application.box_report import build_box_report, pendencies_key, process_lines
from qa_engine.application.bulk import SkipCategory, needs_rescan, plan_bulk
from qa_engine.application.contracts import validate
from qa_engine.application.corrected_batch import NOT_ANALYZED_REASON, build_plan
from qa_engine.application.corrections import reanalyze
from qa_engine.application.diagnostics import record_from_page_failure
from qa_engine.application.profile import Profile
from qa_engine.application.serialize import analysis_json
from qa_engine.application.services import run_analysis
from qa_engine.entrypoints.http import app as http_app
from qa_engine.entrypoints.http.app import INTERRUPTED, create_app
from qa_engine.entrypoints.http.settings import Settings
from qa_engine.ports import LoadError, PageTooLargeError, TooManyCrashesError, as_u8

TOKEN = "segredo-de-teste"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
SECRET = "texto lido da folha: Fulano de Tal"


def strip_batch(root: Path) -> Path:
    """Três páginas boas e uma tira de 3000 x 5 pixels, sem DPI."""
    for i in (1, 2, 3):
        save(root / f"CX1/DOC1/{i:04d}.tif", page_150(i, i))
    Image.fromarray(np.full((5, 3000), 255, np.uint8)).save(root / "CX1/DOC1/0004.tif")
    return root


# C3: a falha de uma página fica na página --------------------------------------------


def test_page_that_breaks_the_analysis_does_not_lose_the_box(
    tmp_path: Path, test_profile: Profile
) -> None:
    failures: list[tuple[str, PageFailure]] = []
    result = run_analysis(
        strip_batch(tmp_path / "lote"),
        test_profile,
        workers=1,
        on_page_failure=lambda pid, failure: failures.append((pid, failure)),
    )
    assert len(result.pages) == 4
    report = analysis_json(result)
    validate(report, "analysis.schema.json")
    found = [f for f in report["findings"] if f["rule"] == "corrupted_file"]
    assert len(found) == 1
    strip = next(p for p in report["pages"] if p["source_file"].endswith("0004.tif"))
    assert found[0]["target"]["id"] == strip["id"]
    assert found[0]["severity"] == "critical"
    assert "a análise falhou nesta página" in found[0]["message"]
    assert found[0]["correction"]["action"] == "human_review"
    assert "digitaliz" not in found[0]["correction"]["description"]
    assert [(pid, failure.kind) for pid, failure in failures] == [
        (strip["id"], PageTooLargeError.__name__)
    ]

    # A imagem abre: a folha continua no lote corrigido e nada pede redigitalização.
    assert strip["loaded"] and (strip["width_px"], strip["height_px"]) == (3000, 5)
    plan = build_plan(report)
    item = next(i for d in plan["documents"] for i in d["pages"] if i["page_id"] == strip["id"])
    assert item["status"] == "exported" and item["needs_rescan"] == []
    assert not needs_rescan(found[0])
    skipped = {s["finding_id"]: s for s in plan_bulk(report, "batch", result.batch_id).skipped}
    assert skipped[found[0]["id"]]["category"] == SkipCategory.MANUAL


def test_unexpected_error_in_one_page_keeps_the_others_and_hides_the_message(
    tmp_path: Path, test_profile: Profile, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "lote"
    for i in (1, 2, 3):
        save(root / f"CX1/DOC1/{i:04d}.tif", page_150(i, i))
    real = analyze.analyze_page

    def broken(task: Any, tools: Any, classifier: Any = None) -> Any:
        if task.path.name == "0002.tif":
            raise RuntimeError(SECRET)
        return real(task, tools, classifier)

    monkeypatch.setattr(analyze, "analyze_page", broken)
    failures: list[tuple[str, PageFailure]] = []
    result = run_analysis(
        root, test_profile, workers=1, on_page_failure=lambda p, f: failures.append((p, f))
    )
    [(page_id, failure)] = failures
    page = next(p for p in result.pages if p.id == page_id)
    assert page.source_file.endswith("0002.tif")
    assert page.loaded and page.dpi == 150  # segue para a entrega com o DPI do arquivo
    assert [f.target.id for f in result.findings if f.rule == "corrupted_file"] == [page_id]

    record = record_from_page_failure(
        failure.kind,
        failure.location,
        failure.stack,
        version="1.3.1",
        user=None,
        batch_id=result.batch_id,
        page_id=page_id,
    )
    assert (record["kind"], record["page_id"]) == ("RuntimeError", page_id)
    assert SECRET not in str(record) and SECRET not in str(analysis_json(result))
    assert str(tmp_path) not in str(record)


def test_failed_page_whose_image_does_not_open_is_explained_in_the_plan(
    tmp_path: Path, test_profile: Profile, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = strip_batch(tmp_path / "lote")

    def closed(self: Any, path: Path, page_in_file: int) -> Any:
        raise MemoryError

    monkeypatch.setattr(FileImageSource, "load_original", closed)
    report = analysis_json(run_analysis(root, test_profile, workers=1))
    items = [i for d in build_plan(report)["documents"] for i in d["pages"]]
    assert [i["status"] for i in items].count("not_exported") == 1
    reason = next(i["reason"] for i in items if i["status"] == "not_exported")
    assert reason == NOT_ANALYZED_REASON and "redigitalizar" not in reason


def test_oversized_enlargement_is_refused_before_allocating(tmp_path: Path) -> None:
    root = strip_batch(tmp_path / "lote")
    with pytest.raises(PageTooLargeError) as caught:
        FileImageSource().load(root / "CX1/DOC1/0004.tif", 0, 150)
    assert not isinstance(caught.value, LoadError)


def test_rotating_an_oversized_page_does_not_enlarge_it_either(test_profile: Profile) -> None:
    assert reanalyze(np.full((3000, 5), 255, np.uint8), None, test_profile, {}) == ()


def test_page_not_analyzed_is_not_counted_as_illegible(
    tmp_path: Path, test_profile: Profile
) -> None:
    result = run_analysis(strip_batch(tmp_path / "lote"), test_profile, workers=1)
    report = analysis_json(result)

    def box_report(action: str) -> dict[str, Any]:
        for finding in report["findings"]:
            mine = finding["rule"] == "corrupted_file"
            finding["decision"] = {
                "action": action if mine else "approve",
                "reviewer": "g1",
                "decided_at": "2026-12-24T10:00:00+00:00",
            }
        built = build_box_report(
            report,
            "CX1",
            report["documents"],
            reviewer="g1",
            concluded_at="2026-12-24T12:00:00+00:00",
            machine="M1",
            program_version="1.3.1",
            version=1,
        )
        validate(built, "box-report.schema.json")
        return built

    confirmed = box_report("reject")
    assert confirmed["totals"]["illegible"] == 0
    assert confirmed["state"] == "pending"
    [line] = process_lines(confirmed["processes"][0])
    assert "não analisou" in line and "ilegíve" not in line
    approved = box_report("approve")
    assert approved["state"] == "clean"
    assert pendencies_key(confirmed) != pendencies_key(approved)


# C4: um processo que morre não leva a caixa -------------------------------------------


def test_item_that_kills_the_process_does_not_lose_the_others() -> None:
    lost: list[int] = []

    def on_crash(n: int) -> int:
        lost.append(n)
        return -1

    fn = partial(square, killers=frozenset({7}))
    got = list(ProcessPoolExecutor(3).map(fn, range(1, 21), on_crash))
    assert got == [-1 if n == 7 else n * n for n in range(1, 21)]
    assert lost == [7]


def test_crash_that_does_not_repeat_loses_nothing(tmp_path: Path) -> None:
    fn = partial(square, killers=frozenset({4, 20}), once=str(tmp_path))
    got = list(ProcessPoolExecutor(2).map(fn, range(1, 31), lambda _: -1))
    assert got == [n * n for n in range(1, 31)]


def test_too_many_crashes_stop_with_the_reason() -> None:
    fn = partial(square, killers=frozenset(range(100)))
    lost: list[int] = []

    def on_crash(n: int) -> int:
        lost.append(n)
        return -1

    with pytest.raises(TooManyCrashesError, match="memória"):
        list(ProcessPoolExecutor(4).map(fn, range(100), on_crash))
    assert len(lost) == MAX_CRASHES


def test_ordinary_error_still_propagates() -> None:
    with pytest.raises(TypeError):
        list(ProcessPoolExecutor(2).map(square, ["a", "b"], lambda _: -1))  # type: ignore[list-item]


def test_crashed_page_is_flagged_and_kept_out_of_the_delivery(
    tmp_path: Path, test_profile: Profile, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Crashing:
        """Executor em que a segunda página derruba o processo."""

        def map(self, fn: Any, items: Any, on_crash: Any = None) -> Any:
            return (on_crash(t) if t.path.name == "0002.tif" else fn(t) for t in items)

    root = tmp_path / "lote"
    for i in (1, 2, 3):
        save(root / f"CX1/DOC1/{i:04d}.tif", page_150(i, i))
    monkeypatch.setattr("qa_engine.application.services.SerialExecutor", Crashing)
    failures: list[str] = []
    result = run_analysis(
        root, test_profile, workers=1, on_page_failure=lambda _, f: failures.append(f.kind)
    )
    assert [p.loaded for p in result.pages] == [True, False, True]
    assert failures == ["ProcessCrash"]
    report = analysis_json(result)
    validate(report, "analysis.schema.json")
    [finding] = [f for f in report["findings"] if f["rule"] == "corrupted_file"]
    assert "a análise falhou nesta página" in finding["message"]


# C1: correção em lote interrompida ----------------------------------------------------


@pytest.fixture
def desktop(tmp_path: Path, full_profile_path: Path) -> Settings:
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    data = yaml.safe_load(full_profile_path.read_text("utf-8"))
    data.update({"id": "test", "resolution": {"min_dpi": 150}})
    (profiles / "test.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), "utf-8")
    return Settings(
        data_dir=tmp_path / "data",
        profiles_dir=profiles,
        api_token=TOKEN,
        cors_origins=(),
        retention_hours=24,
        max_upload_mb=50,
        workers=1,
        mode="desktop",
        output_dir=tmp_path / "saida",
        reports_dir=tmp_path / "rede",
        batch_settle_seconds=0,
    )


def ok(response: Any, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json()


def open_box(client: TestClient, root: Path) -> str:
    body = {"path": str(root), "profile_id": "test"}
    return str(ok(client.post("/local-batches", json=body, headers=AUTH), 202)["id"])


def until(client: TestClient, url: str, *statuses: str) -> dict[str, Any]:
    for _ in range(600):
        data: dict[str, Any] = client.get(url, headers=AUTH).json()
        if data["status"] in statuses:
            return data
        time.sleep(0.05)
    raise AssertionError(f"{url} não chegou a {statuses}: {data}")


def test_interrupted_bulk_correction_frees_the_box_on_reopen(
    desktop: Settings, correction_batch: Path
) -> None:
    app = create_app(desktop)
    with TestClient(app) as client:
        batch_id = open_box(client, correction_batch)
        until(client, f"/batches/{batch_id}", "analyzed")
        report = ok(client.get(f"/batches/{batch_id}/report", headers=AUTH))
        first = report["findings"][0]
        decision = {"action": "approve", "reviewer": "g1"}
        ok(client.post(f"/findings/{first['id']}/decision", json=decision, headers=AUTH))
        for op_id, state in (("op-1", "running"), ("op-2", "queued")):
            app.state.engine.repo.create_operation(
                {
                    "id": op_id,
                    "batch_id": batch_id,
                    "scope": {"kind": "batch", "id": batch_id},
                    "status": state,
                    "progress": {"done": 3, "total": 9, "current": "CX1/DOC1 · p. 4"},
                    "reviewer": "g1",
                    "started_at": "2026-12-24T10:00:00Z",
                }
            )
        body = {"scope": "batch", "reviewer": "g1"}
        url = f"/batches/{batch_id}/bulk-corrections"
        stuck = client.post(url, json=body, headers=AUTH)
        assert stuck.is_client_error and "em andamento" in stuck.text

    with TestClient(create_app(desktop)) as client:
        for op_id in ("op-1", "op-2"):
            op = ok(client.get(f"/bulk-corrections/{op_id}", headers=AUTH))
            validate(op, "bulk-correction.schema.json")
            assert (op["status"], op["error"]) == ("failed", INTERRUPTED)
            assert op["finished_at"]
        kept = ok(client.get(f"/batches/{batch_id}/report", headers=AUTH))["findings"]
        assert next(f for f in kept if f["id"] == first["id"])["decision"]["action"] == "approve"

        started = ok(client.post(url, json=body, headers=AUTH), 202)
        until(client, f"/bulk-corrections/{started['id']}", "applied")
        report = ok(client.get(f"/batches/{batch_id}/report", headers=AUTH))
        for finding in report["findings"]:
            if not finding.get("decision"):
                url = f"/findings/{finding['id']}/decision"
                ok(client.post(url, json=decision, headers=AUTH))
        saved = client.post(
            f"/batches/{batch_id}/corrected-batch", json={"reviewer": "g1"}, headers=AUTH
        )
        assert saved.status_code == 201, saved.text


# C2: análise interrompida -------------------------------------------------------------


@pytest.fixture
def box(tmp_path: Path) -> Path:
    """Cinco processos de duas páginas, a primeira de cada um inclinada (sinalizada)."""
    root = tmp_path / "Digitalização" / "CX0412"
    for doc in range(1, 6):
        for i in (1, 2):
            page = page_150(10 * doc + i, i)
            if i == 1:
                h, w = page.shape
                turn = cv2.getRotationMatrix2D((w / 2, h / 2), 5, 1)
                page = as_u8(cv2.warpAffine(page, turn, (w, h), borderValue=255.0))
            save(root / f"PROC-{doc}/{i:04d}.tif", page)
    return root


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> Iterator[threading.Event]:
    """A primeira análise para depois de liberar o terceiro processo, até o programa fechar."""
    gate = threading.Event()
    real = http_app.run_analysis
    first = [True]

    def slow(*args: Any, **kwargs: Any) -> Any:
        if not first:
            return real(*args, **kwargs)
        first.clear()
        release = kwargs["on_document"]

        def hold(partial_report: Any, doc: str) -> None:
            release(partial_report, doc)
            if len(partial_report.documents) == 3:
                assert gate.wait(60)

        return real(*args, **{**kwargs, "on_document": hold})

    monkeypatch.setattr(http_app, "run_analysis", slow)
    monkeypatch.setattr(http_app, "RESUME_WAIT_SECONDS", 0.0)
    yield gate
    gate.set()


def interrupted(settings: Settings, root: Path, gate: threading.Event) -> tuple[str, set[str]]:
    """Abre a caixa, decide em três processos e fecha o programa no meio da análise."""
    app = create_app(settings)
    with TestClient(app) as client:
        batch_id = open_box(client, root)
        for _ in range(600):
            status = ok(client.get(f"/batches/{batch_id}", headers=AUTH))
            if len(status.get("documents", {}).get("ready", [])) == 3:
                break
            time.sleep(0.05)
        assert status["status"] == "processing"
        report = ok(client.get(f"/batches/{batch_id}/report", headers=AUTH))
        doc_of = {pid: d["name"] for d in report["documents"] for pid in d["page_ids"]}
        chosen = [f for f in report["findings"] if f["target"]["id"] in doc_of]
        assert len({doc_of[f["target"]["id"]] for f in chosen}) >= 3
        for finding in chosen:
            body = {"action": "approve", "reviewer": "g1"}
            ok(client.post(f"/findings/{finding['id']}/decision", json=body, headers=AUTH))
        # O fechamento marca o programa como fechando e fecha o banco com a análise parada.
        timer = threading.Timer(0.2, gate.set)
        timer.start()
    app.state.engine.queue.shutdown(wait=True)  # no Windows, arquivo aberto prende a pasta
    return batch_id, {f["id"] for f in chosen}


def decided(report: dict[str, Any]) -> set[str]:
    return {f["id"] for f in report["findings"] if f.get("decision")}


def test_interrupted_analysis_finishes_alone_with_every_decision(
    desktop: Settings, box: Path, held: threading.Event, monkeypatch: pytest.MonkeyPatch
) -> None:
    batch_id, chosen = interrupted(desktop, box, held)
    snapshot = desktop.data_dir / "batches" / batch_id / "snapshot.json"
    before = snapshot.read_bytes()

    # Durante a retomada, nenhuma gravação tem menos processos nem menos decisões.
    seen: list[tuple[int, int]] = []
    real = SqliteRepository.save_report

    def spy(self: Any, batch: str, report: Any, **kwargs: Any) -> None:
        seen.append((len(report["documents"]), len(decided(report))))
        real(self, batch, report, **kwargs)

    monkeypatch.setattr(SqliteRepository, "save_report", spy)
    with TestClient(create_app(desktop)) as client:
        assert until(client, f"/batches/{batch_id}", "analyzed", "failed")["status"] == "analyzed"
        report = ok(client.get(f"/batches/{batch_id}/report", headers=AUTH))
        assert len(report["documents"]) == 5
        assert decided(report) == chosen
        assert len(ok(client.get("/batches", headers=AUTH))) == 1  # o mesmo lote, não outro
    assert seen and all(docs >= 3 and kept == len(chosen) for docs, kept in seen)
    assert snapshot.read_bytes() == before
    assert not list(snapshot.parent.glob("*.part"))

    # Aberto de novo sem nada pela metade: nada roda.
    seen.clear()
    with TestClient(create_app(desktop)) as client:
        assert ok(client.get(f"/batches/{batch_id}", headers=AUTH))["status"] == "analyzed"
    assert not seen


def test_resume_does_not_take_the_lock_back(
    desktop: Settings, box: Path, held: threading.Event
) -> None:
    batch_id, chosen = interrupted(desktop, box, held)
    [lock_file] = (desktop.reports_dir or box).rglob("*.lock")
    lock = json.loads(lock_file.read_text("utf-8"))
    lock.update({"reviewer": "beltrana", "machine": "MAQ-2", "batch_id": "outro-lote"})
    lock_file.write_text(json.dumps(lock), "utf-8")

    app = create_app(desktop)
    with TestClient(app) as client:
        until(client, f"/batches/{batch_id}", "analyzed")
        app.state.engine.renew_box_locks()
        status = ok(client.get(f"/batches/{batch_id}/box-locks", headers=AUTH))
        assert [b["state"] for b in status["boxes"]] == ["lost"]
        assert status["boxes"][0]["holder"]["reviewer"] == "beltrana"
        assert decided(ok(client.get(f"/batches/{batch_id}/report", headers=AUTH))) == chosen
    assert json.loads(lock_file.read_text("utf-8")) == lock


@pytest.mark.parametrize(
    ("lost", "reason"),
    [
        ("pasta", "não está acessível"),
        ("arquivo", "faltam 1 arquivo(s)"),
        ("perfil", "perfil"),
    ],
)
def test_analysis_that_cannot_resume_says_why_and_frees_the_box(
    desktop: Settings, box: Path, held: threading.Event, lost: str, reason: str
) -> None:
    batch_id, _ = interrupted(desktop, box, held)
    if lost == "pasta":
        box.rename(box.with_name("mudou de lugar"))
    elif lost == "arquivo":
        (box / "PROC-2/0002.tif").unlink()
    else:
        (desktop.data_dir / "batches" / batch_id / "profile.json").unlink()
        (desktop.profiles_dir / "test.yaml").unlink()
    with TestClient(create_app(desktop)) as client:
        status = until(client, f"/batches/{batch_id}", "failed", "analyzed")
        validate(status, "batch-status.schema.json")
        assert status["status"] == "failed" and reason in status["error"]
        for _ in range(100):
            if not list((desktop.reports_dir or box).rglob("*.lock")):
                break
            time.sleep(0.05)
        assert not list((desktop.reports_dir or box).rglob("*.lock"))


def test_half_written_snapshot_is_taken_again(
    desktop: Settings, box: Path, held: threading.Event
) -> None:
    batch_id, chosen = interrupted(desktop, box, held)
    snapshot = desktop.data_dir / "batches" / batch_id / "snapshot.json"
    whole = json.loads(snapshot.read_text("utf-8"))
    snapshot.write_text(snapshot.read_text("utf-8")[:40], "utf-8")
    with TestClient(create_app(desktop)) as client:
        assert until(client, f"/batches/{batch_id}", "analyzed", "failed")["status"] == "analyzed"
        assert decided(ok(client.get(f"/batches/{batch_id}/report", headers=AUTH))) == chosen
    assert json.loads(snapshot.read_text("utf-8")) == whole


def test_batches_resume_oldest_first_with_their_station(tmp_path: Path) -> None:
    repo = SqliteRepository(tmp_path / "qa.sqlite3")
    for name, at, station in (("b", "2026-12-24T11", "bra"), ("a", "2026-12-24T10", None)):
        repo.create_batch(name, name, "test", tmp_path, f"{at}:00:00Z", "local", station)
    repo.create_batch("c", "c", "test", tmp_path, "2026-12-24T09:00:00Z")
    repo.fail("c", "x")
    repo.set_progress("b", 3, 10)
    assert [(r.id, r.status, r.station_id) for r in repo.interrupted_batches()] == [
        ("a", "queued", None),
        ("b", "processing", "bra"),
    ]
    repo.close()
