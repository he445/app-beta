"""Liberação por processo (T25, ADR-0018)."""

from __future__ import annotations

import itertools
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import cv2
import pytest
import yaml
from fastapi.testclient import TestClient

from conftest import page_150, save
from qa_engine.adapters.numbering import SidecarNumberingReader
from qa_engine.application.analyze import BatchAnalysis, release_due
from qa_engine.application.contracts import validate
from qa_engine.application.profile import Profile
from qa_engine.application.release import merge_release
from qa_engine.application.serialize import analysis_json
from qa_engine.application.services import run_analysis
from qa_engine.entrypoints.http import app as http_app
from qa_engine.entrypoints.http.app import create_app
from qa_engine.entrypoints.http.settings import Settings

TOKEN = "segredo-de-teste"
SIDECAR = SidecarNumberingReader()
AUTH = {"Authorization": f"Bearer {TOKEN}"}
DECIDED = {"action": "approve", "reviewer": "g1", "decided_at": "2026-12-01T10:00:00+00:00"}


@pytest.fixture
def two_processes(tmp_path: Path) -> Path:
    """DOC1 com 3 páginas e DOC2 com 2; a 3 do DOC1 é cópia (menos nítida) da 1 do DOC2."""
    root = tmp_path / "lote"
    for i in (1, 2):
        save(root / f"CX1/DOC1/{i:04d}.tif", page_150(10 + i, i))
    twin = page_150(99, 3)
    save(root / "CX1/DOC1/0003.tif", cv2.GaussianBlur(twin, (0, 0), 0.7))
    save(root / "CX1/DOC2/0001.tif", twin)
    save(root / "CX1/DOC2/0002.tif", page_150(21, 2))
    return root


def test_first_process_is_released_without_cross_process_rules(
    two_processes: Path, test_profile: Profile
) -> None:
    partials: list[tuple[BatchAnalysis, str]] = []
    final = run_analysis(
        two_processes, test_profile, workers=1, on_document=lambda a, d: partials.append((a, d))
    )
    assert len(partials) == 1  # o último processo sai na passada final
    partial, doc_id = partials[0]
    assert not partial.final and [d.name for d in partial.documents] == ["CX1/DOC1"]
    assert doc_id == partial.documents[0].id
    assert [name for _, name in partial.pending_documents] == ["CX1/DOC2"]
    assert len(partial.pages) == 3
    assert not any(f.rule == "duplicate_page" for f in partial.findings)
    assert final.final and any(f.rule == "duplicate_page" for f in final.findings)

    # O conferente decide tudo do DOC1 antes de a caixa terminar.
    previous = merge_release(
        None,
        analysis_json(partial),
        test_profile,
        two_processes,
        final=False,
        numbering_reader=SIDECAR,
    )
    for finding in previous["findings"]:
        finding["decision"] = dict(DECIDED)
    decided = {f["id"] for f in previous["findings"]}
    merged = merge_release(
        previous,
        analysis_json(final),
        test_profile,
        two_processes,
        final=True,
        numbering_reader=SIDECAR,
    )
    by_id = {f["id"]: f for f in merged["findings"]}
    assert all(by_id[fid].get("decision") == DECIDED for fid in decided)  # nada se perde
    duplicate = next(f for f in merged["findings"] if f["rule"] == "duplicate_page")
    doc1 = next(d for d in merged["documents"] if d["name"] == "CX1/DOC1")
    assert duplicate["target"]["id"] in doc1["page_ids"] and "decision" not in duplicate
    new_in_doc1 = [
        f["id"]
        for f in merged["findings"]
        if f["id"] not in decided and f["target"]["id"] in {doc1["id"], *doc1["page_ids"]}
    ]
    assert doc1["reevaluate"] == sorted(new_in_doc1) and duplicate["id"] in doc1["reevaluate"]
    doc2 = next(d for d in merged["documents"] if d["name"] == "CX1/DOC2")
    assert "reevaluate" not in doc2  # ninguém tinha conferido o DOC2


def test_releases_grow_with_the_box(tmp_path: Path, test_profile: Profile) -> None:
    """C6: o começo sai processo a processo; depois, a cada 10% a mais de páginas."""
    root = tmp_path / "lote"
    page = save(root / "CX1/P001/0001.tif", page_150(1, 1)).read_bytes()
    for i in range(2, 61):
        folder = root / f"CX1/P{i:03d}"
        folder.mkdir()
        (folder / "0001.tif").write_bytes(page)
    released: list[int] = []
    final = run_analysis(
        root, test_profile, workers=1, on_document=lambda a, _: released.append(len(a.documents))
    )
    assert len(final.documents) == 60
    assert released[:3] == [1, 2, 3]
    assert len(released) < 30
    assert released == sorted(set(released))
    gaps = [b - a for a, b in itertools.pairwise(released)]
    assert max(gaps) <= 6  # nunca segura mais que 10% da caixa


def test_first_releases_do_not_wait_for_a_big_first_process() -> None:
    assert release_due(1, 100, 0)
    assert release_due(2, 105, 100) and release_due(3, 109, 105)
    assert not release_due(4, 115, 109) and release_due(5, 120, 109)


def run_to_end(client: TestClient, batch_id: str, body: dict[str, Any]) -> dict[str, Any]:
    r = client.post(f"/batches/{batch_id}/bulk-corrections", json=body, headers=AUTH)
    assert r.status_code == 202, r.text
    for _ in range(300):
        op: dict[str, Any] = client.get(f"/bulk-corrections/{r.json()['id']}", headers=AUTH).json()
        if op["status"] not in {"queued", "running"}:
            validate(op, "bulk-correction.schema.json")
            assert op["status"] == "applied", op
            return op
        time.sleep(0.05)
    raise AssertionError("operação em lote não terminou")


@pytest.fixture
def gated(monkeypatch: pytest.MonkeyPatch) -> Iterator[threading.Event]:
    """A análise para depois de liberar o primeiro processo até o teste deixar seguir."""
    gate = threading.Event()
    real = http_app.run_analysis

    def slow(*args: Any, **kwargs: Any) -> BatchAnalysis:
        release = kwargs["on_document"]

        def hold(partial: BatchAnalysis, doc: str) -> None:
            release(partial, doc)
            assert gate.wait(30), "o teste não liberou a análise"

        return real(*args, **{**kwargs, "on_document": hold})

    monkeypatch.setattr(http_app, "run_analysis", slow)
    yield gate
    gate.set()


def test_reviewer_opens_the_first_process_while_the_box_is_analyzed(
    tmp_path: Path, full_profile_path: Path, two_processes: Path, gated: threading.Event
) -> None:
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    data = yaml.safe_load(full_profile_path.read_text("utf-8"))
    data.update({"id": "test", "resolution": {"min_dpi": 150}})
    (profiles / "test.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), "utf-8")
    settings = Settings(
        data_dir=tmp_path / "data",
        profiles_dir=profiles,
        api_token=TOKEN,
        cors_origins=(),
        retention_hours=24,
        max_upload_mb=50,
        workers=1,
    )
    with TestClient(create_app(settings)) as client:
        files = [
            (
                "files",
                (f"lote/{p.relative_to(two_processes).as_posix()}", p.read_bytes(), "image/tiff"),
            )
            for p in sorted(two_processes.rglob("*.tif"))
        ]
        batch_id = client.post(
            "/batches", files=files, data={"profile_id": "test"}, headers=AUTH
        ).json()["id"]
        status: dict[str, Any] = {}
        for _ in range(300):
            status = client.get(f"/batches/{batch_id}", headers=AUTH).json()
            if status.get("documents", {}).get("ready"):
                break
            time.sleep(0.05)
        assert status["status"] == "processing"
        assert [d["name"] for d in status["documents"]["ready"]] == ["CX1/DOC1"]
        assert [d["name"] for d in status["documents"]["pending"]] == ["CX1/DOC2"]
        report = client.get(f"/batches/{batch_id}/report", headers=AUTH).json()
        assert [d["name"] for d in report["documents"]] == ["CX1/DOC1"]
        # Conferir já é possível; o que depende do lote inteiro espera a passada final.
        first = report["findings"][0]
        r = client.post(
            f"/findings/{first['id']}/decision",
            json={"action": "approve", "reviewer": "g1"},
            headers=AUTH,
        )
        assert r.status_code == 200, r.text
        assert (
            client.post(
                f"/batches/{batch_id}/box-reports", json={"reviewer": "g1"}, headers=AUTH
            ).status_code
            == 409
        )
        # Corrigir pasta e Decidir semelhantes já valem para o processo pronto (ADR-0024);
        # a pasta que ainda está em análise responde 409.
        doc1 = report["documents"][0]["id"]
        doc2 = status["documents"]["pending"][0]["id"]
        busy = client.post(
            f"/batches/{batch_id}/bulk-corrections",
            json={"scope": "document", "document_id": doc2, "reviewer": "g1"},
            headers=AUTH,
        )
        assert busy.status_code == 409
        similar = next(
            f for f in report["findings"] if f["id"] != first["id"] and f["rule"] != "missing_page"
        )
        same_rule = {
            f["id"]
            for f in report["findings"]
            if f["rule"] == similar["rule"] and f["id"] != first["id"]
        }
        op = run_to_end(
            client,
            batch_id,
            {
                "scope": "document",
                "document_id": doc1,
                "rule": similar["rule"],
                "action": "source_defect",
                "reviewer": "g1",
            },
        )
        assert op["result"]["applied_total"] == len(same_rule)
        assert "partial" not in op
        whole = run_to_end(client, batch_id, {"scope": "batch", "reviewer": "g1"})
        assert whole["partial"] is True

        gated.set()
        for _ in range(300):
            status = client.get(f"/batches/{batch_id}", headers=AUTH).json()
            if status["status"] == "analyzed":
                break
            time.sleep(0.05)
        assert status["status"] == "analyzed" and "documents" not in status
        final = client.get(f"/batches/{batch_id}/report", headers=AUTH).json()
        assert [d["name"] for d in final["documents"]] == ["CX1/DOC1", "CX1/DOC2"]
        kept = next(f for f in final["findings"] if f["id"] == first["id"])
        assert kept["decision"]["action"] == "approve"
        for f in final["findings"]:
            if f["id"] in same_rule:  # a decisão em lote também passa pela passada final
                assert f["decision"]["action"] == "source_defect"
                assert f["decision"]["operation_id"] == op["id"]
        events = client.get(f"/batches/{batch_id}/events", headers=AUTH).text
        assert "event: done" in events
