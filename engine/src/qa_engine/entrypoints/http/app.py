"""Aplicação FastAPI. Rotas e formatos seguem ``contracts/openapi.yaml``.

Corpos de requisição e de resposta são validados contra os JSON Schemas do
contrato (``application.contracts``), em vez de modelos escritos à mão.
"""

from __future__ import annotations

import asyncio
import getpass
import hashlib
import io
import json
import logging
import os
import platform
import secrets
import shutil
import sqlite3
import threading
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any

import cv2
import yaml
from fastapi import Body, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image

from qa_engine import __version__
from qa_engine.adapters.box_locks import LOCKS_FOLDER, FolderBoxLocks
from qa_engine.adapters.box_report_pdf import render_box_report_pdf
from qa_engine.adapters.corrected_folder import FolderTiffWriter
from qa_engine.adapters.corrected_zip import ZipTiffWriter
from qa_engine.adapters.database_backup import EVERY as BACKUP_EVERY
from qa_engine.adapters.database_backup import RETRY as BACKUP_RETRY
from qa_engine.adapters.database_backup import (
    backup_folder,
    list_backups,
    prepare_database,
    take_backup,
)
from qa_engine.adapters.feedback import SqliteFeedbackStore
from qa_engine.adapters.images import FileImageSource
from qa_engine.adapters.local_folder import LocalFolderSource, is_within
from qa_engine.adapters.metadata import PillowMetadataReader
from qa_engine.adapters.numbering import SidecarNumberingReader
from qa_engine.adapters.page_versions import FilePageVersionStore
from qa_engine.adapters.shared_diagnostics import SharedDiagnosticsFolder
from qa_engine.adapters.shared_reports import SharedReportsFolder
from qa_engine.adapters.sqlite import BatchRow, SqliteRepository
from qa_engine.adapters.system import SystemClock, total_memory_mb
from qa_engine.application.admin import AttemptLimiter, verify_token
from qa_engine.application.analyze import (
    BatchAnalysis,
    PageFailure,
    PageTask,
    analyze_page_safely,
    evaluate_page,
)
from qa_engine.application.beta import metrics_for
from qa_engine.application.box_lock import (
    RENEW_SECONDS,
    BoxLockedError,
    BoxLocks,
    boxes_of_files,
)
from qa_engine.application.box_report import (
    box_of,
    boxes,
    build_box_report,
    is_complete,
    pendencies_key,
)
from qa_engine.application.complements import (
    COMPLEMENTS_DIR,
    complement_source,
    insert_page,
    is_complement,
    marks_for_report,
    page_path,
    remove_page,
    suggest_position,
)
from qa_engine.application.config_history import changes as config_changes
from qa_engine.application.contracts import ContractError, validate
from qa_engine.application.correction_service import (
    CORRECTED_ZIP,
    BatchContext,
    ConflictError,
    CorrectionService,
    NotFoundError,
    SaveBlockedError,
    SourceChangedError,
)
from qa_engine.application.demo_batches import copy_demo_batch, list_demo_batches
from qa_engine.application.diagnostics import (
    export_package,
    filtered,
    groups,
    record_from_client,
    record_from_crash_file,
    record_from_exception,
    record_from_page_failure,
)
from qa_engine.application.diagnostics import summary as diagnostics_summary
from qa_engine.application.exports import findings_csv, metadata_csv, rework_csv
from qa_engine.application.feedback import numbering_example, orientation_example
from qa_engine.application.local_batch import (
    SNAPSHOT_FILE,
    LocalBatchError,
    compare_snapshot,
    open_local_batch,
    take_snapshot,
    wait_until_stable,
)
from qa_engine.application.management import management_view
from qa_engine.application.models import verify_models
from qa_engine.application.profile import Profile, load_profile, profile_from_dict
from qa_engine.application.release import merge_release, queue_of
from qa_engine.application.review import (
    SEQUENCE_RULES,
    ManualOrder,
    baselines_from_json,
    baselines_json,
    finding_from_json,
    recompute_summary,
    set_manual_numbering,
)
from qa_engine.application.serialize import analysis_json, finding_json, iso
from qa_engine.application.services import PAGE_TOOLS, run_analysis
from qa_engine.application.settings import ResolvedSettings, SettingsError, SettingsProblem
from qa_engine.detectors import duplicate_page
from qa_engine.detectors.registry import PAGE_DETECTORS
from qa_engine.domain import ids
from qa_engine.domain.model import DecisionAction
from qa_engine.domain.sequencing import parse_folio
from qa_engine.entrypoints.http.settings import Settings, normalize_origin, server_settings
from qa_engine.entrypoints.http.uploads import (
    UploadError,
    extract_zip,
    safe_relative,
    strip_common_root,
)
from qa_engine.ports import LoadError, SettingsSource

log = logging.getLogger("qa_engine.http")
API_PREFIXES = (
    "/batches",
    "/findings",
    "/bulk-corrections",
    "/pages",
    "/documents",
    "/profiles",
    "/demo-batches",
    "/local-batches",
    "/session",
    "/settings",
    "/diagnostics",
    "/admin",
)
"""Rotas que exigem token quando ``QA_API_TOKEN`` está definido. O resto (saúde,
documentação e a interface servida na mesma origem) é público."""
PUBLIC = {"/session/exchange"}
"""Rotas dentro dos prefixos protegidos que não exigem token (elas próprias conferem)."""
CODE_TTL_SECONDS = 120.0
"""Validade do código de uso único entregue no fragmento da URL."""
PROFILE_SNAPSHOT = "profile.json"
"""Cópia do perfil efetivo, gravada na pasta de trabalho de cada lote analisado."""
EXPORTS = {
    "report.json": "application/json",
    "findings.csv": "text/csv; charset=utf-8",
    "metadata.csv": "text/csv; charset=utf-8",
    "rework_order.csv": "text/csv; charset=utf-8",
    CORRECTED_ZIP: "application/zip",
}


def problem(status: int, title: str, detail: str | None = None) -> JSONResponse:
    """Resposta de erro no formato RFC 9457."""
    body: dict[str, Any] = {"title": title, "status": status}
    if detail:
        body["detail"] = detail
    return JSONResponse(body, status_code=status, media_type="application/problem+json")


class Engine:
    """Estado do serviço: repositório, perfis e fila de análise."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        db = settings.data_dir / "qa.sqlite3"
        # Versão nova que vai migrar o banco: copia antes (para poder voltar de versão).
        # Versão mais velha que o banco: DatabaseNewerError, sem mexer em nada.
        self.update_copy = prepare_database(db, __version__, datetime.now(tz=UTC))
        if self.update_copy is not None:
            log.info("banco copiado antes da atualização: %s", self.update_copy.name)
        self.repo = SqliteRepository(db)
        self.repo.record_program_version(__version__, iso(datetime.now(tz=UTC)))
        self.queue = ThreadPoolExecutor(max_workers=1, thread_name_prefix="analysis")
        self.corrections = ThreadPoolExecutor(max_workers=1, thread_name_prefix="corrections")
        self.images = FileImageSource()
        self.folder = LocalFolderSource()
        self.numbering = SidecarNumberingReader()
        self.feedback = SqliteFeedbackStore(self.repo, settings.data_dir)
        self.shared = (
            SharedDiagnosticsFolder(settings.diagnostics_dir) if settings.diagnostics_dir else None
        )
        self.admin_attempts = AttemptLimiter()
        self.models = verify_models(settings.models_dir)
        if not self.models.ok:
            log.error("modelos com problema: %s", "; ".join(self.models.problems))
        self.last_request = time.monotonic()
        self._codes: dict[str, float] = {}
        self._codes_lock = threading.Lock()
        self.service = CorrectionService(
            self.repo, self.images, PillowMetadataReader(), SystemClock(), __version__
        )
        self.box_locks: BoxLocks | None = None
        if settings.mode == "desktop":
            shared = (
                FolderBoxLocks(settings.reports_dir / LOCKS_FOLDER, shared=True)
                if settings.reports_dir is not None
                else None
            )
            self.box_locks = BoxLocks(
                shared,
                FolderBoxLocks(settings.data_dir / LOCKS_FOLDER, shared=False),
                self.repo,
                machine=platform.node() or "estação",
                reviewer=os_user(),
                program_version=__version__,
                now=lambda: self.now(),
            )
        self.closing = False
        """O programa está fechando (trabalhos de fundo param sem registrar erro)."""
        self._stop = threading.Event()
        self._maintenance: threading.Thread | None = None
        self.backups = settings.mode == "desktop"
        identity = (platform.node() or "estação", os_user())
        self.backup_folder = (
            backup_folder(settings.backup_dir, *identity) if settings.backup_dir else None
        )
        self.local_backup_folder = backup_folder(settings.data_dir / "backups", *identity)
        self._last_backup: datetime | None = None
        self._next_backup_try: datetime | None = None
        self._backup_lock = threading.Lock()
        self._last_heartbeat: datetime | None = None

    def recover_jobs(self) -> None:
        """Ao abrir: resolve o que o programa deixou pela metade quando fechou (ADR-0036).

        Nada aqui impede o programa de abrir: o que falhar vira registro no diagnóstico.
        """
        try:
            self._close_interrupted_operations()
            self._resume_interrupted_batches()
        except Exception as exc:
            log.exception("falha ao retomar os trabalhos interrompidos")
            self.record_error(exc, "startup", "retomada ao abrir", None, "critical")

    def _close_interrupted_operations(self) -> None:
        """Correção em lote interrompida vira falha, com o motivo; as decisões dela ficam."""
        for batch_id in self.repo.fail_interrupted_operations(iso(self.now()), INTERRUPTED):
            log.warning("correção em lote do lote %s interrompida: marcada como falha", batch_id)
            try:
                # O painel só era recalculado no fim da operação.
                report = self.repo.get_report(batch_id)
                row = self.repo.get_batch(batch_id)
                if report is not None and row is not None:
                    profile = self.batch_profile(batch_id, row.profile_id)
                    self.repo.set_summary(batch_id, recompute_summary(report, profile))
            except Exception as exc:
                log.exception("painel do lote %s não recalculado", batch_id)
                self.record_error(exc, "startup", "retomada ao abrir", batch_id, "warning")

    def _resume_interrupted_batches(self) -> None:
        """Põe de volta na fila, do mais antigo ao mais novo, as análises interrompidas.

        O trabalho roda na fila da análise: uma pasta de rede lenta não atrasa a abertura.
        """
        rows = self.repo.interrupted_batches()
        if rows and not self.models.ok:
            log.error("%d análise(s) à espera: modelos com problema", len(rows))
            return
        for row in rows:
            log.info("análise do lote %s retomada", row.id)
            self.repo.set_stage(row.id, None)
            self.queue.submit(self.resume, row)

    def resume(self, row: BatchRow) -> None:
        """Refaz a análise de um lote interrompido, com o mesmo identificador e perfil.

        Não pede a trava da caixa: se outra máquina a assumiu enquanto o programa estava
        fechado, ela continua dona, e a renovação mostra isso na tela.
        """
        try:
            self._wait_for_folder(row)
            try:
                profile = self.batch_profile(row.id, row.profile_id)
            except Exception as exc:
                raise ResumeError(
                    "o perfil com que esta caixa foi aberta não está mais disponível; "
                    "abra a caixa de novo"
                ) from exc
        except Exception as exc:
            if self.closing or self._stop.is_set():
                return  # fechou de novo antes de retomar: fica para a próxima abertura
            log.warning("análise do lote %s não retomada: %s", row.id, exc)
            self.record_error(exc, "startup", "retomada ao abrir", row.id, "warning")
            self.repo.fail(row.id, str(exc)[:500])
            self.release_box_locks(row.id)
            return
        self.analyze(
            row.id,
            row.root,
            profile,
            row.name,
            row.station_id,
            row.source == "local",
            resumed=True,
        )

    def _wait_for_folder(self, row: BatchRow) -> None:
        """Espera a pasta da caixa: depois de ligar o computador, a rede pode demorar.

        Pasta vazia ou com arquivo a menos também não serve: a análise terminaria sem esses
        processos e levaria junto as decisões já tomadas neles.

        Raises:
            ResumeError: a pasta não voltou como estava dentro do prazo.
        """
        snapshot = self.batch_dir(row.id) / SNAPSHOT_FILE
        before: set[str] = set()
        if snapshot.is_file():
            try:
                before = set(json.loads(snapshot.read_text("utf-8"))["files"])
            except (ValueError, KeyError, TypeError):
                # Retrato pela metade (a luz caiu enquanto era gravado): a análise tira outro.
                snapshot.unlink()
        deadline = time.monotonic() + RESUME_WAIT_SECONDS
        while True:
            try:
                now = set(self.folder.listing(row.root)) if row.root.is_dir() else set()
            except OSError:
                now = set()
            if now and before <= now:
                return
            if time.monotonic() >= deadline or self._stop.wait(RESUME_POLL_SECONDS):
                break
        if now:
            raise ResumeError(
                f"faltam {len(before - now)} arquivo(s) que estavam na pasta da caixa quando "
                "ela foi aberta; confira a pasta e abra a caixa de novo"
            )
        raise ResumeError(
            "a pasta da caixa não está acessível; confira a rede e abra a caixa de novo"
        )

    def start_maintenance(self) -> None:
        """A cada minuto: renova as travas das caixas e faz a cópia diária do banco.

        A primeira rodada é já: retoma as travas de antes e copia o banco se a última
        cópia tiver mais de um dia.
        """
        if (self.box_locks is None and not self.backups) or self._maintenance is not None:
            return

        def loop() -> None:
            while True:
                self.renew_box_locks()
                self.backup_if_due()
                self.announce_machine()
                if self._stop.wait(RENEW_SECONDS):
                    return

        self._maintenance = threading.Thread(target=loop, name="manutencao", daemon=True)
        self._maintenance.start()

    def stop_maintenance(self) -> None:
        """Para a manutenção e copia o banco ao fechar.

        As travas ficam: sem renovação, viram abandonadas em dez minutos.
        """
        self._stop.set()
        if self._maintenance is not None:
            self._maintenance.join(timeout=5)
            self._maintenance = None
        if self.backups:
            self.run_backup("ao fechar")

    def machine_info(self) -> dict[str, Any]:
        """Esta máquina para a Gestão: nome, versão do programa e última abertura."""
        return {
            "machine": platform.node() or "estação",
            "program_version": __version__,
            "last_seen_at": iso(self.now()),
        }

    def announce_machine(self) -> None:
        """Grava a versão desta máquina na pasta compartilhada (ao abrir e a cada hora)."""
        if self.settings.mode != "desktop" or self.settings.reports_dir is None:
            return
        now = self.now()
        if self._last_heartbeat is not None and now - self._last_heartbeat < HEARTBEAT_EVERY:
            return
        try:
            SharedReportsFolder(self.settings.reports_dir).write_machine(self.machine_info())
        except OSError as exc:
            log.warning("pasta compartilhada de relatórios indisponível: %s", exc)
            return
        self._last_heartbeat = now

    def backup_if_due(self) -> None:
        """Cópia diária: só se a última tiver mais de um dia (e sem repetir falha a cada minuto)."""
        if not self.backups:
            return
        now = self.now()
        if self._last_backup is None:
            newest = list_backups(self.backup_folder or self.local_backup_folder)
            self._last_backup = newest[0].taken_at if newest else datetime.min.replace(tzinfo=UTC)
        if now - self._last_backup < BACKUP_EVERY:
            return
        if self._next_backup_try is not None and now < self._next_backup_try:
            return
        self.run_backup("diária")

    def run_backup(self, reason: str) -> Path | None:
        """Copia o banco para ``backup_dir``; fora do ar, para ``data_dir/backups``."""
        with self._backup_lock:
            now = self.now()
            db = self.settings.data_dir / "qa.sqlite3"
            if self.backup_folder is not None:
                try:
                    target = take_backup(db, self.backup_folder, now)
                except (OSError, sqlite3.Error) as exc:
                    log.warning("cópia %s do banco na pasta compartilhada falhou: %s", reason, exc)
                    self.record_error(exc, "engine", "cópia do banco", None, "warning")
                    self._next_backup_try = now + BACKUP_RETRY
                else:
                    self._last_backup = now
                    self._next_backup_try = None
                    log.info("cópia %s do banco gravada", reason)
                    return target
            # Sem pasta compartilhada, ou com ela fora do ar: a cópia fica neste computador.
            newest = list_backups(self.local_backup_folder)
            if (
                self.backup_folder is not None
                and newest
                and now - newest[0].taken_at < BACKUP_EVERY
            ):
                return None
            try:
                target = take_backup(db, self.local_backup_folder, now)
            except (OSError, sqlite3.Error) as exc:
                log.warning("cópia %s do banco neste computador falhou: %s", reason, exc)
                self.record_error(exc, "engine", "cópia do banco", None, "warning")
                return None
            if self.backup_folder is None:
                self._last_backup = now
            return target

    def renew_box_locks(self) -> None:
        """Uma rodada de renovação (também chamada nos testes)."""
        if self.box_locks is None:
            return
        try:
            self.box_locks.renew()
        except Exception as exc:
            log.exception("falha ao renovar as travas das caixas")
            self.record_error(exc, "engine", "trava por caixa", None, "warning")

    def release_box_locks(self, batch_id: str, boxes_done: list[str] | None = None) -> None:
        """Solta as travas do lote (todas, ou só as das caixas concluídas)."""
        if self.box_locks is None:
            return
        try:
            self.box_locks.release(batch_id, boxes_done)
        except Exception as exc:
            log.exception("falha ao soltar as travas do lote %s", batch_id)
            self.record_error(exc, "engine", "trava por caixa", batch_id, "warning")

    def now(self) -> datetime:
        """Agora, em UTC."""
        return datetime.now(tz=UTC)

    def batch_dir(self, batch_id: str) -> Path:
        """Pasta de trabalho de um lote."""
        return self.settings.data_dir / "batches" / batch_id

    def profile(self, profile_id: str) -> Profile:
        """Perfil pelo identificador."""
        path = self.settings.profiles_dir / f"{profile_id}.yaml"
        if not path.is_file():
            raise HTTPException(404, f"perfil {profile_id!r} não encontrado")
        return load_profile(path)

    def batch_profile(self, batch_id: str, profile_id: str) -> Profile:
        """Perfil com que o lote foi analisado: a cópia gravada com ele, se houver.

        Assim o resultado continua explicável mesmo que o perfil mude depois.
        """
        snapshot = self.batch_dir(batch_id) / PROFILE_SNAPSHOT
        if snapshot.is_file():
            return profile_from_dict(json.loads(snapshot.read_text("utf-8")))
        return self.profile(profile_id)

    def record(self, record: dict[str, Any]) -> None:
        """Grava um registro de diagnóstico no banco e, se houver, na pasta compartilhada."""
        try:
            self.repo.add_diagnostic(record)
        except Exception:
            log.exception("falha ao gravar diagnóstico")
        if self.shared is not None:
            self.shared.append(record)

    def record_error(
        self,
        error: BaseException,
        origin: str,
        where: str | None,
        batch_id: str | None = None,
        severity: str = "error",
    ) -> None:
        """Registra uma exceção do motor ou de um processo de análise."""
        self.record(
            record_from_exception(
                error,
                origin=origin,
                severity=severity,
                where=where,
                version=__version__,
                user=os_user() if self.settings.mode == "desktop" else None,
                batch_id=batch_id,
            )
        )

    def record_page_failure(self, batch_id: str, page_id: str, failure: PageFailure) -> None:
        """Registra uma página que não foi analisada (tipo e ponto do erro, sem conteúdo)."""
        self.record(
            record_from_page_failure(
                failure.kind,
                failure.location,
                failure.stack,
                version=__version__,
                user=os_user() if self.settings.mode == "desktop" else None,
                batch_id=batch_id,
                page_id=page_id,
            )
        )

    def ingest_crashes(self) -> None:
        """Lê os arquivos de queda da abertura e os registra uma vez (o id vem do nome)."""
        folder = self.settings.data_dir / "logs"
        for path in sorted(folder.glob("crash-*.txt")) if folder.is_dir() else []:
            try:
                self.record(record_from_crash_file(path.read_text("utf-8"), path.name, __version__))
                path.rename(path.with_suffix(".registrado.txt"))
            except OSError:
                log.warning("arquivo de queda ilegível: %s", path.name)

    def all_diagnostics(self) -> list[dict[str, Any]]:
        """Registros deste computador e, se houver, os da pasta compartilhada (sem repetir)."""
        records = {r["id"]: r for r in self.repo.diagnostics()}
        if self.shared is not None:
            records.update({r["id"]: r for r in self.shared.read_all() if "id" in r})
        return sorted(records.values(), key=lambda r: r["at"])

    def issue_code(self) -> str:
        """Código de uso único para abrir a interface no navegador padrão (desktop)."""
        code = secrets.token_urlsafe(24)
        with self._codes_lock:
            self._codes[code] = time.monotonic() + CODE_TTL_SECONDS
        return code

    def redeem_code(self, code: str) -> bool:
        """Consome o código; verdadeiro se ele existia e não tinha vencido."""
        with self._codes_lock:
            expires = self._codes.pop(code, None)
            now = time.monotonic()
            self._codes = {c: t for c, t in self._codes.items() if t > now}
        return expires is not None and expires > now

    def source_changes(self, batch_id: str, root: Path) -> list[str]:
        """O que mudou na pasta original desde o retrato (lote local; senão, nada)."""
        snapshot = self.batch_dir(batch_id) / SNAPSHOT_FILE
        if not snapshot.is_file():
            return []
        return compare_snapshot(self.folder, root, json.loads(snapshot.read_text("utf-8")))

    def config_summary(self, profile: Profile) -> dict[str, Any]:
        """Resumo de configuração gravado com o lote: perfil, computador e histórico recente."""
        hidden = {"api_token", "admin_token_hash"}
        computer = {
            "mode": self.settings.mode,
            "default_station": self.settings.default_station,
            "workers": self.settings.workers,
            "models": self.models.checked,
            "program_version": __version__,
        }
        return {
            "generated_at": iso(self.now()),
            "profile": dict(profile.raw),
            "computer": {k: v for k, v in computer.items() if k not in hidden},
            "history": self.repo.config_history(50),
        }

    def release(self, batch_id: str, root: Path, profile: Profile, analysis: BatchAnalysis) -> None:
        """Grava um relatório parcial (processo pronto) ou o final, mesclando com o gravado.

        O conferente pode estar decidindo ou digitando numeração enquanto o resto da caixa
        é analisado: ler, mesclar e gravar acontecem com o banco seguro.

        Análise retomada recomeça do primeiro processo: a parcial que ainda não alcançou o
        que está gravado é ignorada, para não apagar processos já conferidos (ADR-0036).
        """
        if not analysis.final:
            row = self.repo.get_batch(batch_id)
            stored = {d["id"] for d in ((row.queue if row else None) or {}).get("ready", [])}
            if not stored <= {d.id for d in analysis.documents}:
                return
        if analysis.numbering_crops:
            crops = self.batch_dir(batch_id) / NUMBERING_CROPS
            crops.mkdir(parents=True, exist_ok=True)
            for page_id, png in analysis.numbering_crops.items():
                target = crops / f"{page_id}.png"
                if not target.exists():
                    target.write_bytes(png)
        fresh = analysis_json(analysis)
        with self.repo.locked():
            report = merge_release(
                self.repo.get_report(batch_id),
                fresh,
                profile,
                root,
                final=analysis.final,
                numbering_reader=self.numbering,
                overrides=self.repo.numbering_overrides(batch_id),
                manual_orders=_orders(self.repo.manual_orders(batch_id)),
            )
            validate(report, "analysis.schema.json")
            queue = None if analysis.final else queue_of(report, analysis.pending_documents)
            self.repo.save_report(batch_id, report, final=analysis.final, queue=queue)

    def beta_metrics(self, batch_id: str) -> dict[str, Any] | None:
        """Contagens do lote para o relatório do beta, conferindo o original quando dá."""
        row = self.repo.get_batch(batch_id)

        def changes() -> list[str] | None:
            if row is None or row.source != "local" or not row.root.is_dir():
                return None
            try:
                return self.source_changes(batch_id, row.root)
            except OSError:
                return None

        return metrics_for(self.repo, batch_id, changes)

    def generate_box_reports(self, batch_id: str, reviewer: str) -> list[dict[str, Any]]:
        """Relatório de cada caixa concluída; versão nova só quando as pendências mudaram.

        Só depois da passada final: antes dela um achado novo ainda pode aparecer.
        """
        row = self.repo.get_batch(batch_id)
        report = self.repo.get_report(batch_id)
        if row is None or report is None or row.status != "analyzed":
            raise HTTPException(409, "a caixa ainda está em análise")
        history: dict[str, list[dict[str, Any]]] = {}
        for item in self.repo.box_reports(batch_id):
            history.setdefault(item["report"]["box"], []).append(item)
        made: list[dict[str, Any]] = []
        concluded: list[str] = []
        for box, docs in boxes(report).items():
            if not is_complete(report, docs):
                continue
            concluded.append(box)
            previous = history.get(box, [])
            last = previous[-1] if previous else None
            built = build_box_report(
                report,
                box,
                docs,
                reviewer=reviewer,
                concluded_at=iso(self.now()),
                machine=platform.node() or "estação",
                program_version=__version__,
                version=(last["report"]["version"] + 1) if last else 1,
                previous_pending=bool(last and last["report"]["state"] == "pending"),
            )
            key = pendencies_key(built)
            if last is not None and last["pendencies"] == key:
                continue
            validate(built, "box-report.schema.json")
            report_id = str(uuid.uuid4())
            self.repo.add_box_report(report_id, built, key)
            self.write_box_report(built)
            made.append({"id": report_id, "report": built})
        if concluded:
            self.release_box_locks(batch_id, concluded)
        return made

    def write_box_report(self, built: Mapping[str, Any]) -> None:
        """Grava JSON e PDF na pasta de saída e, com ``reports_dir``, na pasta compartilhada."""
        if self.settings.mode == "cloud":
            return
        pdf = render_box_report_pdf(built)
        text = json.dumps(built, ensure_ascii=False, indent=2)
        box = safe_name(built["box"])
        local = self.settings.output_root / "Relatórios por caixa" / safe_name(built["batch_name"])
        targets = [(local, f"{box}-v{built['version']}")]
        if self.settings.reports_dir is not None:
            machine = safe_name(built["machine"])
            shared = self.settings.reports_dir / machine
            targets.append((shared, f"{box}-{built['batch_id'][:8]}-v{built['version']}"))
        for folder, stem in targets:
            try:
                folder.mkdir(parents=True, exist_ok=True)
                for suffix, data in ((".json", text.encode("utf-8")), (".pdf", pdf)):
                    part = folder / f"{stem}{suffix}.part"
                    part.write_bytes(data)
                    part.replace(folder / f"{stem}{suffix}")
            except OSError as exc:
                log.warning("não foi possível gravar o relatório da caixa em %s", folder)
                self.record_error(exc, "engine", "relatório por caixa", None, "warning")

    def insert_complement(
        self,
        batch_id: str,
        document_id: str,
        filename: str,
        data: bytes,
        position: int | None,
        reviewer: str,
    ) -> dict[str, Any]:
        """Folha que apareceu depois: guarda, analisa, encaixa e resolve a sequência de novo.

        A folha fica na área de complementos da pasta de trabalho, nunca na pasta original.
        """
        row = self.repo.get_batch(batch_id)
        if row is None:
            raise HTTPException(404, "lote não encontrado")
        if row.status != "analyzed":
            raise HTTPException(409, "espere a análise da caixa terminar")
        suffix = Path(filename).suffix.lower()
        if suffix not in {".tif", ".tiff", ".png", ".jpg", ".jpeg", ".pdf"}:
            raise HTTPException(422, "a folha precisa ser TIFF, PNG, JPEG ou PDF")
        if self.box_locks is not None and row.source == "local":
            analyzed = self.repo.get_report(batch_id) or {"documents": []}
            doc = next((d for d in analyzed["documents"] if d["id"] == document_id), None)
            if doc is not None:
                # A caixa reaberta volta a ser travada; travada por outra máquina, 409.
                self.box_locks.ensure(batch_id, box_of(doc["name"], row.name))
        ctx = self.context(batch_id)
        profile = ctx.profile
        folder = self.batch_dir(batch_id) / COMPLEMENTS_DIR
        folder.mkdir(parents=True, exist_ok=True)
        name = f"{uuid.uuid4().hex}{suffix}"
        path = folder / name
        path.write_bytes(data)
        try:
            count = self.images.page_count(path)
        except LoadError as exc:
            path.unlink(missing_ok=True)
            raise HTTPException(422, f"não foi possível ler a folha: {exc}") from exc
        if count != 1:
            path.unlink(missing_ok=True)
            raise HTTPException(422, "solte uma folha por vez (o arquivo tem mais de uma página)")
        station = profile.station(self.settings.default_station)
        station_id = station.id if station is not None else None
        rules = tuple(
            (d.id, profile.params(d.id, station_id))
            for d in PAGE_DETECTORS
            if profile.enabled(d.id, station_id)
        )
        models = self.settings.models_dir if self.models.checked else None
        reader = profile.numbering_reader if profile.numbering_enabled and models else None
        task = PageTask(
            path,
            0,
            rules,
            float(profile.params(duplicate_page.ID, station_id)["min_ink_coverage"]),
            models,
            reader,
            reader,
        )
        result = analyze_page_safely(task, PAGE_TOOLS)
        source_file = complement_source(name)
        page_id = ids.page_id(batch_id, source_file, 0)
        if result.failure is not None:
            self.record_page_failure(batch_id, page_id, result.failure)
        sha = hashlib.sha256(data).hexdigest()
        page = {
            "id": page_id,
            "document_id": document_id,
            "index": 0,
            "source_file": source_file,
            "page_in_file": 0,
            "width_px": result.width_px,
            "height_px": result.height_px,
            "dpi": result.dpi,
            "color_mode": result.color_mode.value if result.color_mode else None,
            "sha256": sha,
            "loaded": result.readable,
            "station": station.location if station is not None else "não identificada",
            "station_id": station_id,
        }
        found = [
            finding_json(f)
            for f in evaluate_page(
                batch_id,
                page_id,
                result,
                profile,
                ctx.baselines,
                station_id,
                has_numbering=bool(result.marks),
            )
        ]
        live = [m for m in result.marks if not m.struck]
        folio = parse_folio(live[0].readings[0].text) if live and live[0].readings else None
        if result.numbering_crop:
            crops = self.batch_dir(batch_id) / NUMBERING_CROPS
            crops.mkdir(parents=True, exist_ok=True)
            (crops / f"{page_id}.png").write_bytes(result.numbering_crop)
        now = iso(self.now())
        with self.repo.locked():
            report = self.repo.get_report(batch_id)
            if report is None or not any(d["id"] == document_id for d in report["documents"]):
                path.unlink(missing_ok=True)
                raise HTTPException(404, "processo não encontrado neste lote")
            suggested = suggest_position(report, document_id, folio)
            chosen = suggested if position is None else max(0, position - 1)
            new = insert_page(
                report,
                profile,
                row.root,
                document_id,
                page,
                found,
                marks_for_report(result.marks),
                chosen,
                self.repo.numbering_overrides(batch_id),
                _orders(self.repo.manual_orders(batch_id)),
                numbering_reader=self.numbering,
            )
            validate(new, "analysis.schema.json")
            self.repo.add_complement(
                {
                    "batch_id": batch_id,
                    "file": name,
                    "position": chosen + 1,
                    "reviewer": reviewer,
                    "at": now,
                },
                page,
            )
            self.repo.replace_report(batch_id, new)
        self.generate_box_reports(batch_id, reviewer)
        return self.document_view(new, document_id) | {
            "page_id": page_id,
            "position": chosen + 1,
            "suggested_position": suggested + 1,
            "folio_read": str(folio) if folio is not None else None,
        }

    def remove_complement(self, batch_id: str, page_id: str, reviewer: str) -> dict[str, Any]:
        """Desfaz a inserção de uma folha (a auditoria fica)."""
        row = self.repo.get_batch(batch_id)
        if row is None:
            raise HTTPException(404, "lote não encontrado")
        profile = self.batch_profile(batch_id, row.profile_id)
        with self.repo.locked():
            report = self.repo.get_report(batch_id)
            page = next((p for p in (report or {}).get("pages", []) if p["id"] == page_id), None)
            if report is None or page is None:
                raise HTTPException(404, "página não encontrada")
            if not is_complement(page["source_file"]):
                raise HTTPException(409, "só uma folha inserida depois pode ser removida")
            document_id = page["document_id"]
            new = remove_page(
                report,
                profile,
                row.root,
                page_id,
                self.repo.numbering_overrides(batch_id),
                _orders(self.repo.manual_orders(batch_id)),
                numbering_reader=self.numbering,
            )
            orders = self.repo.manual_orders(batch_id)
            if document_id in orders:
                kept = [p for p in orders[document_id]["page_ids"] if p != page_id]
                self.repo.set_manual_order(document_id, batch_id, kept, reviewer, iso(self.now()))
            self.repo.remove_complement(page_id, reviewer, iso(self.now()))
            self.repo.replace_report(batch_id, new)
        page_path(row.root, self.batch_dir(batch_id), page["source_file"]).unlink(missing_ok=True)
        self.generate_box_reports(batch_id, reviewer)
        return self.document_view(new, document_id)

    @staticmethod
    def document_view(report: Mapping[str, Any], document_id: str) -> dict[str, Any]:
        """Documento depois de uma mudança (``document-numbering.schema.json``)."""
        doc = next(d for d in report["documents"] if d["id"] == document_id)
        ids_ = set(doc["page_ids"]) | {document_id}
        return {
            "document": doc,
            "pages": {
                p["id"]: p["numbering"]
                for p in report["pages"]
                if p["id"] in ids_ and "numbering" in p
            },
            "findings": [f for f in report["findings"] if f["target"]["id"] in ids_],
            "summary": report["batch"]["summary"],
        }

    def collect_numbering(
        self,
        batch_id: str,
        profile: Profile,
        before: Mapping[str, Any],
        values: Mapping[str, str | None],
        reviewer: str,
        at: str,
    ) -> None:
        """Coleta do beta: numeração digitada vira exemplo (desfazer apaga o exemplo)."""
        if not profile.feedback_enabled:
            return
        pages = {p["id"]: p for p in before["pages"]}
        for page_id, value in values.items():
            if value is None:
                self.feedback.remove("numbering", page_id)
                continue
            crop = self.batch_dir(batch_id) / NUMBERING_CROPS / f"{page_id}.png"
            self.feedback.add(
                numbering_example(
                    batch_id,
                    pages[page_id],
                    value,
                    reviewer,
                    at,
                    profile.feedback_retention_days,
                    crop.read_bytes() if crop.is_file() else None,
                )
            )

    def collect_orientation(self, batch_id: str, profile: Profile, finding_id: str) -> None:
        """Coleta do beta: decisão de orientação do revisor vira exemplo."""
        if not profile.feedback_enabled:
            return
        found = self.repo.get_finding(finding_id)
        if found is None or found[1]["rule"] != "orientation":
            return
        finding = found[1]
        page_id = finding["target"]["id"]
        decision = finding.get("decision")
        if not decision:
            self.feedback.remove("orientation", page_id)
            return
        thumb = None
        page = self.repo.get_page(page_id)
        row = self.repo.get_batch(batch_id)
        if page is not None and row is not None:
            try:
                img = self.images.load_original(
                    page_path(row.root, self.batch_dir(batch_id), page["source_file"]),
                    page["page_in_file"],
                )
                h = max(1, round(img.shape[0] * THUMB_WIDTH / img.shape[1]))
                buf = io.BytesIO()
                small = cv2.resize(img, (THUMB_WIDTH, h), interpolation=cv2.INTER_AREA)
                Image.fromarray(small).save(buf, format="PNG")
                thumb = buf.getvalue()
            except (OSError, ValueError, LoadError):
                thumb = None
        example = orientation_example(
            batch_id,
            finding,
            decision.get("reviewer", "revisor"),
            decision.get("decided_at") or iso(self.now()),
            profile.feedback_retention_days,
            thumb,
        )
        if example is not None:
            self.feedback.add(example)

    def context(self, batch_id: str) -> BatchContext:
        """Contexto dos casos de uso de correção para um lote."""
        row = self.repo.get_batch(batch_id)
        if row is None:
            raise HTTPException(404, "lote não encontrado")
        work = self.batch_dir(batch_id)
        baselines_path = work / "baselines.json"
        baselines = (
            baselines_from_json(json.loads(baselines_path.read_text("utf-8")))
            if baselines_path.is_file()
            else {}
        )
        return BatchContext(
            batch_id=batch_id,
            name=row.name,
            root=row.root,
            profile=self.batch_profile(batch_id, row.profile_id),
            baselines=baselines,
            versions=FilePageVersionStore(work / "corrected"),
            work=work,
        )

    def run_bulk(self, batch_id: str, operation_id: str) -> None:
        """Trabalho de fundo do "Corrigir tudo" e do "Decidir semelhantes".

        Decisão em lote não vira exemplo da coleta do beta: ninguém olhou cada página.
        """
        try:
            self.service.run_bulk(self.context(batch_id), operation_id)
        except Exception as exc:
            if self.closing:
                log.info("correção em lote %s interrompida ao fechar o programa", operation_id)
                return
            log.exception("falha na correção em lote %s", operation_id)
            self.record_error(exc, "worker", "correção em lote", batch_id)

    def purge(self) -> None:
        """Apaga lotes mais antigos que a retenção.

        Só a pasta de trabalho do lote (dentro de ``data_dir``) é apagada. A pasta de um
        lote local é o original e nunca é tocada.
        """
        cutoff = iso(self.now() - timedelta(hours=self.settings.retention_hours))
        # As contagens do beta ficam: só números, nada de conteúdo de documento.
        for batch_id in self.repo.batches_before(cutoff):
            metrics = self.beta_metrics(batch_id)
            if metrics is not None:
                self.repo.save_beta_metrics(batch_id, metrics["created_at"], metrics)
        self.feedback.purge(iso(self.now()))
        for batch_id in self.repo.batches_before(cutoff):
            self.release_box_locks(batch_id)
            self.repo.delete_box_holds(batch_id)
        for batch_id in self.repo.purge_before(cutoff):
            shutil.rmtree(self.batch_dir(batch_id), ignore_errors=True)

    def analyze(
        self,
        batch_id: str,
        root: Path,
        profile: Profile,
        name: str,
        station_id: str | None = None,
        local: bool = False,
        resumed: bool = False,
    ) -> None:
        """Trabalho de fundo: analisa e grava o resultado.

        Lote local: antes, espera a pasta parar de mudar e tira o retrato dos arquivos.
        Análise retomada fica com o retrato que já existe: arquivo trocado enquanto o
        programa estava fechado continua barrando o salvamento.
        """
        failures = 0

        def page_failed(page_id: str, failure: PageFailure) -> None:
            nonlocal failures
            failures += 1
            log.warning("análise da página %s falhou: %s", page_id, failure.kind)
            if failures <= MAX_PAGE_FAILURES:
                self.record_page_failure(batch_id, page_id, failure)

        try:
            work = self.batch_dir(batch_id)
            work.mkdir(parents=True, exist_ok=True)
            if local and not (resumed and (work / SNAPSHOT_FILE).is_file()):
                self.repo.set_stage(batch_id, "settling")
                wait_until_stable(self.folder, root, self.settings.batch_settle_seconds)
                self.repo.set_stage(batch_id, "snapshot")
                write_whole(
                    work / SNAPSHOT_FILE,
                    json.dumps(take_snapshot(self.folder, root), ensure_ascii=False),
                )
            self.repo.set_stage(batch_id, "analyzing")
            write_whole(
                work / PROFILE_SNAPSHOT,
                json.dumps(dict(profile.raw), ensure_ascii=False, indent=2),
            )
            write_whole(
                work / CONFIG_SUMMARY,
                json.dumps(self.config_summary(profile), ensure_ascii=False, indent=2),
            )
            analysis = run_analysis(
                root,
                profile,
                workers=self.settings.effective_workers(memory_mb=total_memory_mb()),
                name=name,
                batch_id=batch_id,
                progress=lambda done, total: self.repo.set_progress(batch_id, done, total),
                fallback_station=station_id or self.settings.default_station,
                models_dir=self.settings.models_dir if self.models.checked else None,
                on_document=lambda partial, _doc: self.release(batch_id, root, profile, partial),
                on_page_failure=page_failed,
            )
            write_whole(work / "baselines.json", json.dumps(baselines_json(analysis.baselines)))
            self.release(batch_id, root, profile, analysis)
        except Exception as exc:
            if self.closing:
                # O programa fechou no meio da análise: o banco já foi fechado. O lote
                # fica como estava e pode ser aberto de novo.
                log.info("análise do lote %s interrompida ao fechar o programa", batch_id)
                return
            log.exception("falha na análise do lote %s", batch_id)
            self.record_error(exc, "worker", "análise do lote", batch_id, "critical")
            self.repo.fail(batch_id, f"{exc.__class__.__name__}: {exc}"[:500])
            self.release_box_locks(batch_id)


INTERRUPTED = "o programa fechou no meio da correção; confira e corrija o resto"
"""Motivo da operação em lote que o programa não terminou."""
RESUME_WAIT_SECONDS = 60.0
"""Quanto a retomada espera a pasta da caixa voltar (a rede sobe depois do programa)."""
RESUME_POLL_SECONDS = 3.0
HEARTBEAT_EVERY = timedelta(hours=1)
"""A versão desta máquina é regravada na pasta compartilhada a cada hora."""
MAX_PAGE_FAILURES = 50
"""Páginas com falha registradas no diagnóstico por análise: a mesma causa em todas as folhas
não pode encher a pasta compartilhada. Cada página continua sinalizada no lote."""
CONFIG_SUMMARY = "configuracao.json"
"""Resumo de configuração gravado na pasta de trabalho de cada lote e no lote corrigido."""
THUMB_WIDTH = 256
"""Largura da miniatura guardada nos exemplos de orientação da coleta do beta."""
NUMBERING_CROPS = "numbering"
"""Pasta, dentro da pasta de trabalho do lote, com o recorte da numeração de cada página."""


def _orders(rows: Mapping[str, Mapping[str, Any]]) -> dict[str, ManualOrder]:
    return {
        doc: ManualOrder(tuple(o["page_ids"]), o["reviewer"], o["decided_at"])
        for doc, o in rows.items()
    }


class ResumeError(Exception):
    """A análise interrompida não pode ser retomada; a mensagem vai para a tela."""


def write_whole(path: Path, text: str) -> None:
    """Grava o arquivo inteiro ou nada: quem reabre depois de uma queda não acha metade."""
    part = path.with_name(path.name + ".part")
    with part.open("w", encoding="utf-8") as out:
        out.write(text)
        out.flush()
        os.fsync(out.fileno())  # numa queda de luz, a troca não pode chegar antes do conteúdo
    part.replace(path)


def safe_name(text: str) -> str:
    """Nome de arquivo seguro no Windows: sem barras, caracteres reservados nem espaço no fim."""
    cleaned = "".join("_" if ch in '\\/:*?"<>|' or ord(ch) < 32 else ch for ch in str(text))
    return cleaned.strip(" .") or "sem-nome"


def capabilities(settings: Settings, demo_batches: int, editable: bool = False) -> list[str]:
    """O que o motor oferece, conforme o modo (``capabilities`` em ``/health``).

    Args:
        settings: configuração efetiva.
        demo_batches: lotes de demonstração prontos.
        editable: há camada de configuração editável pela tela.
    """
    if settings.mode == "desktop":
        caps = ["local_batches", "folder_export", "os_session", "box_locks"]
        return [*caps, "settings"] if editable else caps
    caps = ["upload", "folder_export"] if settings.mode == "server" else ["upload"]
    if demo_batches:
        caps.append("demo_batches")
    if settings.mode == "cloud":
        caps.append("synthetic_only")
    return caps


def os_user() -> str:
    """Usuário do sistema operacional, gravado como revisor no programa desktop."""
    try:
        return getpass.getuser()
    except (KeyError, OSError):
        return "usuário"


USER_EDITABLE = (
    "workers",
    "max_memory_mb",
    "output_dir",
    "temp_dir",
    "data_dir",
    "allowed_roots",
    "default_station",
    "batch_settle_seconds",
    "retention_days",
    "log_level",
)
"""Chaves de configuração que a pessoa muda pela tela (as travadas pela máquina saem)."""


def settings_view(resolved: ResolvedSettings, restart_required: bool) -> dict[str, Any]:
    """Configuração no formato de ``settings-view.schema.json``."""
    view = resolved.json()
    view["editable"] = [k for k in USER_EDITABLE if k not in resolved.locked]
    view["restart_required"] = restart_required
    return view


def create_app(
    settings: Settings | None = None, settings_source: SettingsSource | None = None
) -> FastAPI:
    """Monta a aplicação.

    Args:
        settings: configuração efetiva (padrão: a do servidor, por variáveis ``QA_*``).
        settings_source: camadas de configuração editáveis pela tela (programa desktop).
    """
    settings = settings or server_settings()
    engine = Engine(settings)
    if settings.api_token is None:
        log.warning("QA_API_TOKEN não definido: API sem autenticação (só desenvolvimento)")

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        engine.purge()
        engine.ingest_crashes()
        engine.recover_jobs()
        engine.start_maintenance()
        yield
        engine.stop_maintenance()
        engine.closing = True
        engine.queue.shutdown(wait=False, cancel_futures=True)
        engine.corrections.shutdown(wait=False, cancel_futures=True)
        engine.repo.close()

    app = FastAPI(
        title="QA Automático de Digitalização",
        version=__version__,
        lifespan=lifespan,
        docs_url="/docs",
        openapi_url="/openapi.json",
    )
    app.state.engine = engine

    # Ordem das camadas, de fora para dentro: CORS → erros → autenticação → rotas.
    # Assim toda resposta, inclusive 401 e 500, leva os cabeçalhos CORS; sem eles o
    # navegador esconde o erro real e mostra só "Failed to fetch".
    @app.middleware("http")
    async def auth(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        protected = request.url.path.startswith(API_PREFIXES) and request.url.path not in PUBLIC
        if settings.api_token and protected and request.method != "OPTIONS":
            header = request.headers.get("authorization", "")
            expected = f"Bearer {settings.api_token}"
            # Tempo constante; em bytes, porque texto fora do ASCII faria a comparação falhar.
            if not secrets.compare_digest(header.encode("utf-8"), expected.encode("utf-8")):
                return problem(401, "Não autorizado", "Envie Authorization: Bearer <token>.")
        return await call_next(request)

    @app.middleware("http")
    async def trusted_host(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        # Desktop: outro site aberto na máquina pode tentar chamar 127.0.0.1 com outro Host
        # (DNS rebinding). Só o endereço do próprio programa passa.
        engine.last_request = time.monotonic()
        if settings.trusted_hosts:
            host = request.headers.get("host", "").lower()
            if host not in settings.trusted_hosts:
                return problem(400, "Endereço não aceito", "Abra o programa pelo atalho.")
        return await call_next(request)

    @app.middleware("http")
    async def errors(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        try:
            return await call_next(request)
        except Exception as exc:
            log.exception("erro não tratado em %s %s", request.method, request.url.path)
            route = request.scope.get("route")
            where = f"{request.method} {getattr(route, 'path', request.url.path)}"
            engine.record_error(exc, "engine", where, request.path_params.get("batch_id"))
            return problem(500, "Erro interno do motor", "Veja o log do servidor.")

    origins = sorted({normalize_origin(o) for o in settings.cors_origins})
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_methods=["GET", "POST", "PUT", "DELETE"],
            allow_headers=["Authorization", "Content-Type", "X-Admin-Token"],
            max_age=600,
        )

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, exc: HTTPException) -> JSONResponse:
        return problem(exc.status_code, str(exc.detail))

    @app.exception_handler(NotFoundError)
    async def not_found(_: Request, exc: NotFoundError) -> JSONResponse:
        return problem(404, str(exc))

    @app.exception_handler(SettingsError)
    async def settings_error(_: Request, exc: SettingsError) -> JSONResponse:
        body: dict[str, Any] = {
            "title": "Configuração inválida",
            "status": 422,
            "detail": str(exc),
            "problems": [p.json() for p in exc.problems],
        }
        return JSONResponse(body, status_code=422, media_type="application/problem+json")

    @app.exception_handler(LocalBatchError)
    async def local_batch_error(_: Request, exc: LocalBatchError) -> JSONResponse:
        return problem(exc.status, "Pasta não pode ser aberta como lote", str(exc))

    @app.exception_handler(BoxLockedError)
    async def box_locked(_: Request, exc: BoxLockedError) -> JSONResponse:
        body = {
            "title": "Caixa em conferência noutra máquina",
            "status": 409,
            "detail": str(exc),
            "locks": exc.locks,
            "can_take_over": exc.can_take_over,
        }
        validate(body, "box-locked.schema.json")
        return JSONResponse(body, status_code=409, media_type="application/problem+json")

    @app.exception_handler(SourceChangedError)
    async def source_changed(_: Request, exc: SourceChangedError) -> JSONResponse:
        return problem(409, "Lote original alterado", str(exc))

    @app.exception_handler(SaveBlockedError)
    async def save_blocked(_: Request, exc: SaveBlockedError) -> JSONResponse:
        return problem(409, "Página faltando sem decisão", str(exc))

    @app.exception_handler(ConflictError)
    async def conflict(_: Request, exc: ConflictError) -> JSONResponse:
        return problem(409, "Conflito", str(exc))

    @app.exception_handler(ContractError)
    async def contract_error(_: Request, exc: ContractError) -> JSONResponse:
        return problem(422, "Documento fora do contrato", str(exc))

    @app.get("/health")
    def health() -> dict[str, Any]:
        demos = len(list_demo_batches(settings.demo_dir))
        return {
            "status": "ok",
            "version": __version__,
            "auth_required": settings.api_token is not None,
            "demo_batches": demos,
            "mode": settings.mode,
            "capabilities": capabilities(settings, demos, settings_source is not None),
            "models": engine.models.json(),
            "admin": settings.admin_token_hash is not None,
        }

    @app.post("/desktop/focus", status_code=204)
    def focus(request: Request) -> Response:
        """Outra abertura do programa pede para trazer a janela desta instância para a frente."""
        secret = getattr(app.state, "focus_secret", None)
        handler = getattr(app.state, "focus_handler", None)
        given = request.headers.get("x-instance-secret", "")
        if settings.mode != "desktop" or not secret or not secrets.compare_digest(given, secret):
            raise HTTPException(404, "não encontrado")
        if handler is not None:
            handler()
        return Response(status_code=204)

    @app.post("/session/exchange")
    def exchange(body: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
        if settings.mode != "desktop" or settings.api_token is None:
            raise HTTPException(404, "só existe no programa desktop")
        validate(body, "session-exchange-request.schema.json")
        if not engine.redeem_code(body["code"]):
            raise HTTPException(
                403, "código inválido, já usado ou vencido: abra o programa de novo"
            )
        return {"token": settings.api_token}

    @app.get("/session")
    def session() -> dict[str, Any]:
        if settings.mode == "desktop":
            return {"reviewer": os_user(), "machine": platform.node() or None, "source": "os"}
        return {"reviewer": None, "machine": None, "source": "none"}

    # Lotes -----------------------------------------------------------------

    @app.get("/batches")
    def list_batches() -> list[dict[str, Any]]:
        engine.purge()
        return [b.status_json() for b in engine.repo.list_batches()]

    @app.post("/batches", status_code=202)
    async def create_batch(
        files: Annotated[list[UploadFile], File()],
        profile_id: Annotated[str, Form()] = "demo",
        name: Annotated[str | None, Form()] = None,
        manifest: Annotated[UploadFile | None, File()] = None,
        numbering: Annotated[UploadFile | None, File()] = None,
    ) -> dict[str, Any]:
        require_models()
        profile = engine.profile(profile_id)
        batch_id = str(uuid.uuid4())
        root = engine.batch_dir(batch_id) / "input"
        root.mkdir(parents=True)
        limit = settings.max_upload_mb * 1024 * 1024
        try:
            written = 0
            raw = [safe_relative(f.filename or "") for f in files]
            names = strip_common_root(raw)
            folder = raw[0].parts[0] if names != raw else None
            for upload, rel in zip(files, names, strict=True):
                target = root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("wb") as out:
                    while chunk := await upload.read(1 << 20):
                        written += len(chunk)
                        if written > limit:
                            raise UploadError("envio excede o limite configurado")
                        out.write(chunk)
            if len(names) == 1 and names[0].suffix.lower() == ".zip":
                archive = root / names[0]
                extract_zip(archive, root, limit)
                archive.unlink()
            if manifest is not None:
                (root / "manifest.csv").write_bytes(await manifest.read())
            if numbering is not None:
                data = json.loads(await numbering.read())
                validate(data, "numbering-sidecar.schema.json")
                (root / "numbering.json").write_text(json.dumps(data), encoding="utf-8")
        except (UploadError, json.JSONDecodeError) as exc:
            shutil.rmtree(root.parent, ignore_errors=True)
            status = 413 if "limite" in str(exc) else 400
            raise HTTPException(status, str(exc)) from exc
        except ContractError:
            shutil.rmtree(root.parent, ignore_errors=True)
            raise
        if folder is None and len(names) == 1 and names[0].suffix.lower() == ".zip":
            folder = names[0].stem
        return enqueue(batch_id, root, profile, name or folder or f"lote-{batch_id[:8]}")

    def require_models() -> None:
        if not engine.models.ok:
            raise HTTPException(
                503,
                "Análise bloqueada: "
                + "; ".join(engine.models.problems)
                + ". Reinstale o programa a partir do pacote original.",
            )

    def enqueue(
        batch_id: str,
        root: Path,
        profile: Profile,
        batch_name: str,
        source: str = "upload",
        station_id: str | None = None,
    ) -> dict[str, Any]:
        require_models()
        # A estação que vale agora: a padrão do computador pode mudar antes de uma retomada.
        station_id = station_id or settings.default_station
        engine.repo.create_batch(
            batch_id, batch_name, profile.id, root, iso(engine.now()), source, station_id
        )
        engine.queue.submit(
            engine.analyze, batch_id, root, profile, batch_name, station_id, source == "local"
        )
        row = engine.repo.get_batch(batch_id)
        assert row is not None
        status: dict[str, Any] = row.status_json()
        return status

    @app.get("/demo-batches")
    def demo_batches() -> list[dict[str, Any]]:
        return [
            {"name": b.name, "pages": b.pages, "documents": b.documents}
            for b in list_demo_batches(settings.demo_dir)
        ]

    @app.post("/demo-batches/{name}", status_code=202)
    def start_demo_batch(
        name: str, body: Annotated[dict[str, Any] | None, Body()] = None
    ) -> dict[str, Any]:
        body = body or {}
        require_models()
        validate(body, "demo-batch-request.schema.json")
        profile = engine.profile(body.get("profile_id", "demo"))
        batch_id = str(uuid.uuid4())
        root = engine.batch_dir(batch_id) / "input"
        try:
            copy_demo_batch(settings.demo_dir, name, root)
        except LookupError as exc:
            shutil.rmtree(root.parent, ignore_errors=True)
            raise HTTPException(404, str(exc)) from exc
        return enqueue(batch_id, root, profile, name, source="demo")

    @app.post("/local-batches", status_code=202)
    def open_local(body: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
        if settings.mode != "desktop":
            raise HTTPException(404, "lote por pasta só existe no programa desktop")
        require_models()
        validate(body, "local-batch-request.schema.json")
        default = "sos-piloto" if (settings.profiles_dir / "sos-piloto.yaml").is_file() else "demo"
        profile = engine.profile(body.get("profile_id", default))
        station_id = body.get("station_id")
        if station_id is not None and profile.station(station_id) is None:
            raise HTTPException(422, f"estação {station_id!r} não existe no perfil {profile.id!r}")
        batch = open_local_batch(
            engine.folder, body["path"], settings.allowed_roots, is_within, body.get("name")
        )
        batch_id = str(uuid.uuid4())
        if engine.box_locks is not None:
            listing = engine.folder.listing(batch.root)
            names = boxes_of_files(listing, batch.name, multipage(batch.root))
            engine.box_locks.acquire(batch_id, names, bool(body.get("take_over")))
        try:
            return enqueue(batch_id, batch.root, profile, batch.name, "local", station_id)
        except Exception:
            engine.release_box_locks(batch_id)
            raise

    def multipage(root: Path) -> Callable[[str], bool]:
        def check(rel: str) -> bool:
            if Path(rel).suffix.lower() not in {".tif", ".tiff"}:
                return False
            try:
                return engine.images.page_count(root / rel) > 1
            except LoadError:
                return False

        return check

    @app.get("/batches/{batch_id}/box-locks")
    def batch_box_locks(batch_id: str) -> dict[str, Any]:
        row = batch_or_404(batch_id)
        if engine.box_locks is None or row.source != "local":
            view: dict[str, Any] = {
                "enabled": False,
                "shared_configured": settings.reports_dir is not None,
                "boxes": [],
                "events": [],
            }
        else:
            view = engine.box_locks.status(batch_id)
        validate(view, "box-locks.schema.json")
        return view

    def batch_or_404(batch_id: str) -> Any:
        row = engine.repo.get_batch(batch_id)
        if row is None:
            raise HTTPException(404, "lote não encontrado")
        return row

    def require_final(batch_id: str) -> None:
        """Corrigir tudo e salvar esperam a passada final (liberação por processo)."""
        if batch_or_404(batch_id).status != "analyzed":
            raise HTTPException(409, "espere a análise da caixa terminar")

    def report_or_409(batch_id: str) -> dict[str, Any]:
        batch_or_404(batch_id)
        report = engine.repo.get_report(batch_id)
        if report is None:
            raise HTTPException(409, "lote ainda não analisado")
        return report

    @app.get("/batches/{batch_id}")
    def get_batch(batch_id: str) -> dict[str, Any]:
        status: dict[str, Any] = batch_or_404(batch_id).status_json()
        return status

    @app.get("/batches/{batch_id}/events")
    async def batch_events(batch_id: str) -> StreamingResponse:
        batch_or_404(batch_id)

        async def stream() -> AsyncIterator[str]:
            last = None
            announced: set[str] = set()
            while True:
                row = engine.repo.get_batch(batch_id)
                if row is None:
                    return
                status = row.status_json()
                data = json.dumps(status, ensure_ascii=False)
                # Liberação por processo: um evento por processo que ficou pronto.
                ready = status.get("documents", {}).get("ready", [])
                for position, doc in enumerate(ready, start=1):
                    if doc["id"] in announced:
                        continue
                    announced.add(doc["id"])
                    event = {
                        **doc,
                        "ready": position,
                        "pending": len(status["documents"]["pending"]),
                    }
                    payload = json.dumps(event, ensure_ascii=False)
                    yield f"event: document_ready\ndata: {payload}\n\n"
                if data != last:
                    yield f"event: progress\ndata: {data}\n\n"
                    last = data
                if row.status in {"analyzed", "failed"}:
                    yield f"event: done\ndata: {data}\n\n"
                    return
                await asyncio.sleep(0.5)

        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.get("/batches/{batch_id}/report")
    def get_report(batch_id: str) -> dict[str, Any]:
        return report_or_409(batch_id)

    @app.get("/batches/{batch_id}/findings")
    def list_findings(
        batch_id: str,
        severity: Annotated[list[str] | None, Query()] = None,
        rule: Annotated[list[str] | None, Query()] = None,
        pending: bool | None = None,
    ) -> list[dict[str, Any]]:
        report_or_409(batch_id)
        result = []
        for f in engine.repo.findings(batch_id):
            if severity and f["severity"] not in severity:
                continue
            if rule and f["rule"] not in rule:
                continue
            if pending is not None and finding_from_json(f).pending != pending:
                continue
            result.append(f)
        return result

    # Revisão -----------------------------------------------------------------

    def finding_batch(finding_id: str) -> str:
        found = engine.repo.get_finding(finding_id)
        if found is None:
            raise HTTPException(404, "sinalização não encontrada")
        return found[0]

    @app.post("/findings/{finding_id}/decision")
    def decide_finding(finding_id: str, body: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
        validate(body, "decision-request.schema.json")
        batch_id = finding_batch(finding_id)
        ctx = engine.context(batch_id)
        result = engine.service.decide(
            ctx, finding_id, DecisionAction(body["action"]), body["reviewer"], body.get("note")
        )
        engine.collect_orientation(batch_id, ctx.profile, finding_id)
        return result

    @app.delete("/findings/{finding_id}/decision")
    def undo_decision(finding_id: str, reviewer: str = "revisor") -> dict[str, Any]:
        batch_id = finding_batch(finding_id)
        ctx = engine.context(batch_id)
        result = engine.service.undo(ctx, finding_id, reviewer)
        engine.collect_orientation(batch_id, ctx.profile, finding_id)
        return result

    # Correção em lote e lote corrigido -----------------------------------------------

    @app.post("/batches/{batch_id}/bulk-corrections", status_code=202)
    def start_bulk(batch_id: str, body: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
        """Corrigir pasta, Corrigir tudo, Decidir semelhantes e Aprovar tudo (ADR-0024, 0031).

        Com a caixa em análise, vale para os processos já prontos: a pasta pedida tem de
        estar pronta, e a caixa inteira fica marcada ``partial``. As decisões entram como
        as individuais e a passada final as mantém (liberação por processo).
        """
        validate(body, "bulk-correction-request.schema.json")
        row = batch_or_404(batch_id)
        partial = row.status != "analyzed"
        if partial:
            report = engine.repo.get_report(batch_id) if row.status == "processing" else None
            if report is None:
                raise HTTPException(409, "nenhuma pasta pronta ainda: espere a primeira")
            ready = {d["id"] for d in report["documents"]}
            if body["scope"] == "document" and body.get("document_id") not in ready:
                raise HTTPException(409, "esta pasta ainda está em análise")
        ctx = engine.context(batch_id)
        action = body.get("action")
        try:
            operation = engine.service.start_bulk(
                ctx,
                body["scope"],
                body.get("document_id"),
                body["reviewer"],
                rule=body.get("rule"),
                action=DecisionAction(action) if action else None,
                partial=partial and body["scope"] == "batch",
                note=body.get("note"),
                include_missing=bool(body.get("include_missing")),
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        engine.corrections.submit(engine.run_bulk, batch_id, operation["id"])
        return operation

    @app.get("/batches/{batch_id}/bulk-corrections")
    def list_bulk(batch_id: str) -> list[dict[str, Any]]:
        batch_or_404(batch_id)
        return engine.service.operations(batch_id)

    @app.get("/bulk-corrections/{operation_id}")
    def get_bulk(operation_id: str) -> dict[str, Any]:
        return engine.service.operation(operation_id)

    @app.delete("/bulk-corrections/{operation_id}")
    def undo_bulk(operation_id: str, reviewer: str) -> dict[str, Any]:
        operation = engine.service.operation(operation_id)
        return engine.service.undo_bulk(
            engine.context(operation["batch_id"]), operation_id, reviewer
        )

    @app.get("/batches/{batch_id}/corrected-plan")
    def corrected_plan(batch_id: str) -> dict[str, Any]:
        return engine.service.plan(engine.context(batch_id))

    @app.post("/batches/{batch_id}/corrected-batch", status_code=201)
    def save_corrected(batch_id: str, body: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
        validate(body, "corrected-batch-request.schema.json")
        require_final(batch_id)
        ctx = engine.context(batch_id)
        destination = body.get("destination", "zip")
        writer: Callable[[datetime], Any]
        if destination == "folder":
            output = settings.output_root

            def writer(when: datetime) -> Any:
                return FolderTiffWriter(output, ctx.name, when)

        else:
            target = engine.batch_dir(batch_id) / "exports" / CORRECTED_ZIP

            def writer(when: datetime) -> Any:
                return ZipTiffWriter(target, when)

        saved = engine.service.save(
            ctx,
            body["reviewer"],
            writer,
            destination=destination,
            check_source=lambda: engine.source_changes(batch_id, ctx.root),
        )
        engine.generate_box_reports(batch_id, body["reviewer"])
        return saved

    @app.get("/batches/{batch_id}/box-reports")
    def list_box_reports(batch_id: str) -> list[dict[str, Any]]:
        batch_or_404(batch_id)
        return [
            {"id": item["id"], "report": item["report"]}
            for item in engine.repo.box_reports(batch_id)
        ]

    @app.post("/batches/{batch_id}/box-reports")
    def make_box_reports(
        batch_id: str, body: Annotated[dict[str, Any], Body()]
    ) -> list[dict[str, Any]]:
        reviewer = str(body.get("reviewer") or "").strip()
        if not reviewer:
            raise HTTPException(422, "reviewer é obrigatório")
        batch_or_404(batch_id)
        return engine.generate_box_reports(batch_id, reviewer)

    def management_reports() -> tuple[list[tuple[str, Mapping[str, Any]]], int, bool]:
        if settings.reports_dir is None:
            local = [(f"local:{rid}", rep) for rid, rep in engine.repo.all_box_reports()]
            return list(local), 0, False

        def valid(data: Any) -> bool:
            try:
                validate(data, "box-report.schema.json")
            except ContractError:
                return False
            return True

        found, skipped = SharedReportsFolder(settings.reports_dir).read(valid)
        return [(f"shared:{rel}", rep) for rel, rep in found], skipped, True

    @app.get("/management")
    def management(since: str | None = None, until: str | None = None) -> dict[str, Any]:
        for value in (since, until):
            if value:
                try:
                    datetime.fromisoformat(value.replace("Z", "+00:00"))
                except ValueError as exc:
                    raise HTTPException(422, f"data inválida: {value}") from exc
        reports, skipped, shared = management_reports()
        seen = (
            SharedReportsFolder(settings.reports_dir).machines()
            if settings.reports_dir is not None
            else []
        )
        if settings.mode == "desktop" and not any(
            m["machine"] == engine.machine_info()["machine"] for m in seen
        ):
            seen = [*seen, engine.machine_info()]
        view = management_view(reports, since, until, skipped, shared, seen)
        validate(view, "management.schema.json")
        return view

    @app.get("/management/report.pdf")
    def management_pdf(ref: str) -> Response:
        built: Mapping[str, Any] | None = None
        if ref.startswith("local:"):
            built = engine.repo.get_box_report(ref.removeprefix("local:"))
        elif ref.startswith("shared:") and settings.reports_dir is not None:
            path = SharedReportsFolder(settings.reports_dir).resolve(ref.removeprefix("shared:"))
            if path is not None:
                try:
                    data = json.loads(path.read_text("utf-8"))
                    validate(data, "box-report.schema.json")
                    built = data
                except (OSError, ValueError, ContractError):
                    built = None
        if built is None:
            raise HTTPException(404, "relatório não encontrado")
        name = f"{safe_name(built['box'])}-v{built['version']}.pdf"
        return Response(
            render_box_report_pdf(built),
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    @app.get("/box-reports/{report_id}.pdf")
    def box_report_pdf(report_id: str) -> Response:
        built = engine.repo.get_box_report(report_id)
        if built is None:
            raise HTTPException(404, "relatório não encontrado")
        name = f"{safe_name(built['box'])}-v{built['version']}.pdf"
        return Response(
            render_box_report_pdf(built),
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    @app.post("/batches/{batch_id}/documents/{document_id}/pages", status_code=201)
    async def insert_document_page(
        batch_id: str,
        document_id: str,
        file: Annotated[UploadFile, File()],
        reviewer: Annotated[str, Form()],
        position: Annotated[int | None, Form()] = None,
    ) -> dict[str, Any]:
        if not reviewer.strip():
            raise HTTPException(422, "reviewer é obrigatório")
        data = await file.read()
        if len(data) > settings.max_upload_mb * 1024 * 1024:
            raise HTTPException(413, "arquivo maior que o limite de envio")
        result = await asyncio.to_thread(
            engine.insert_complement,
            batch_id,
            document_id,
            file.filename or "folha.tif",
            data,
            position,
            reviewer.strip(),
        )
        validate(result, "page-insert-result.schema.json")
        return result

    @app.delete("/batches/{batch_id}/documents/{document_id}/pages/{page_id}")
    def delete_document_page(
        batch_id: str, document_id: str, page_id: str, reviewer: str = "revisor"
    ) -> dict[str, Any]:
        result = engine.remove_complement(batch_id, page_id, reviewer)
        if result["document"]["id"] != document_id:
            raise HTTPException(404, "a página não é deste processo")
        validate(result, "document-numbering.schema.json")
        return result

    @app.put("/pages/{page_id}/rotation")
    def put_rotation(page_id: str, body: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
        validate(body, "rotation-request.schema.json")
        page = engine.repo.get_page(page_id)
        if page is None:
            raise HTTPException(404, "página não encontrada")
        ctx = engine.context(page["batch_id"])
        result = engine.service.set_rotation(ctx, page_id, int(body["angle_deg"]), body["reviewer"])
        engine.collect_orientation(page["batch_id"], ctx.profile, result["finding"]["id"])
        return result

    def apply_numbering(
        batch_id: str,
        reviewer: str,
        values: dict[str, str | None],
        document_id: str | None = None,
        order: list[str] | None = None,
    ) -> dict[str, Any]:
        """Valida, re-resolve e só então grava numeração digitada e ordem manual."""
        with engine.repo.locked():
            return _apply_numbering(batch_id, reviewer, values, document_id, order)

    def _apply_numbering(
        batch_id: str,
        reviewer: str,
        values: dict[str, str | None],
        document_id: str | None = None,
        order: list[str] | None = None,
    ) -> dict[str, Any]:
        row = batch_or_404(batch_id)
        profile = engine.batch_profile(batch_id, row.profile_id)
        report = report_or_409(batch_id)
        now = iso(engine.now())
        overrides = dict(engine.repo.numbering_overrides(batch_id))
        for page_id, value in values.items():
            if value is None:
                overrides.pop(page_id, None)
            else:
                overrides[page_id] = value
        orders = _orders(engine.repo.manual_orders(batch_id))
        if document_id is not None:
            if order is None:
                orders.pop(document_id, None)
            else:
                orders[document_id] = ManualOrder(tuple(order), reviewer, now)
        try:
            new = set_manual_numbering(
                report, profile, row.root, overrides, orders, numbering_reader=engine.numbering
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        before = {p["id"]: p.get("numbering") or {} for p in report["pages"]}
        for page_id, value in values.items():
            if value is None:
                engine.repo.clear_numbering(page_id)
            else:
                model = before.get(page_id, {})
                engine.repo.set_numbering(
                    page_id,
                    batch_id,
                    value,
                    reviewer,
                    now,
                    model.get("value") if "typed" not in model else None,
                    model.get("state") if "typed" not in model else None,
                )
        engine.collect_numbering(batch_id, profile, report, values, reviewer, now)
        if document_id is not None:
            engine.repo.set_manual_order(document_id, batch_id, order, reviewer, now)
        engine.repo.replace_report(batch_id, new)
        return new

    @app.put("/batches/{batch_id}/documents/{document_id}/numbering")
    def put_document_numbering(
        batch_id: str, document_id: str, body: Annotated[dict[str, Any], Body()]
    ) -> dict[str, Any]:
        validate(body, "document-numbering-update.schema.json")
        report = report_or_409(batch_id)
        doc = next((d for d in report["documents"] if d["id"] == document_id), None)
        if doc is None:
            raise HTTPException(404, "documento não encontrado neste lote")
        values = dict(body.get("values") or {})
        outside = [pid for pid in values if pid not in doc["page_ids"]]
        if outside:
            raise HTTPException(422, "página de outro documento: " + ", ".join(outside))
        if "order" in body:
            new = apply_numbering(batch_id, body["reviewer"], values, document_id, body["order"])
        else:
            new = apply_numbering(batch_id, body["reviewer"], values)
        new_doc = next(d for d in new["documents"] if d["id"] == document_id)
        ids = set(new_doc["page_ids"]) | {document_id}
        result = {
            "document": new_doc,
            "pages": {
                p["id"]: p["numbering"] for p in new["pages"] if p["id"] in ids and "numbering" in p
            },
            "findings": [
                f
                for f in new["findings"]
                if f["rule"] in SEQUENCE_RULES and f["target"]["id"] in ids
            ],
            "summary": new["batch"]["summary"],
        }
        validate(result, "document-numbering.schema.json")
        return result

    @app.put("/pages/{page_id}/numbering")
    def put_numbering(page_id: str, body: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
        validate(body, "numbering-update.schema.json")
        page = engine.repo.get_page(page_id)
        if page is None:
            raise HTTPException(404, "página não encontrada")
        batch_id = page["batch_id"]
        new = apply_numbering(batch_id, body["reviewer"], {page_id: body["value"]})
        doc_pages = next(d["page_ids"] for d in new["documents"] if page_id in d["page_ids"])
        numbering = {
            p["id"]: p["numbering"]
            for p in new["pages"]
            if p["id"] in doc_pages and "numbering" in p
        }
        return {"pages": numbering, "summary": new["batch"]["summary"]}

    # Páginas, metadados e exportação -----------------------------------------------

    @app.get("/pages/{page_id}/image")
    def page_image(
        page_id: str, variant: str = "original", max_width: int | None = None
    ) -> Response:
        page = engine.repo.get_page(page_id)
        if page is None:
            raise HTTPException(404, "página não encontrada")
        row = batch_or_404(page["batch_id"])
        if variant == "corrected":
            corrected = engine.service.corrected_image(engine.context(row.id), page_id)
            if corrected is None:
                raise HTTPException(404, "página sem cópia corrigida")
            img = corrected
        elif variant == "original":
            source = page_path(row.root, engine.batch_dir(row.id), page["source_file"])
            img = engine.images.load_original(source, page["page_in_file"])
        else:
            raise HTTPException(422, "variant deve ser original ou corrected")
        if max_width and img.shape[1] > max_width:
            h = max(1, round(img.shape[0] * max_width / img.shape[1]))
            img = cv2.resize(img, (max_width, h), interpolation=cv2.INTER_AREA)
        buf = io.BytesIO()
        Image.fromarray(img).save(buf, format="PNG")
        return Response(buf.getvalue(), media_type="image/png")

    @app.get("/pages/{page_id}/numbering-crop")
    def numbering_crop(page_id: str) -> Response:
        page = engine.repo.get_page(page_id)
        if page is None:
            raise HTTPException(404, "página não encontrada")
        path = engine.batch_dir(page["batch_id"]) / NUMBERING_CROPS / f"{page_id}.png"
        if not path.is_file():
            raise HTTPException(404, "página sem recorte de numeração")
        return Response(path.read_bytes(), media_type="image/png")

    @app.get("/documents/{document_id}/metadata")
    def document_metadata(document_id: str) -> list[dict[str, Any]]:
        batch_id = engine.repo.document_batch(document_id)
        if batch_id is None:
            raise HTTPException(404, "documento não encontrado")
        fields: list[dict[str, Any]] = report_or_409(batch_id)["metadata"][document_id]
        return fields

    @app.put("/documents/{document_id}/metadata/{name}")
    def put_metadata(
        document_id: str, name: str, body: Annotated[dict[str, Any], Body()]
    ) -> list[dict[str, Any]]:
        validate(body, "metadata-update.schema.json")
        batch_id = engine.repo.document_batch(document_id)
        if batch_id is None:
            raise HTTPException(404, "documento não encontrado")
        fields: list[dict[str, Any]] = report_or_409(batch_id)["metadata"][document_id]
        field = next((f for f in fields if f["name"] == name), None)
        if field is None:
            raise HTTPException(404, f"metadado {name!r} não existe neste documento")
        if "value" in body:
            field["value"] = body["value"]
            field["source"] = "reviewer"
            field["confidence"] = 1.0
        field["confirmed"] = True
        field["note"] = f"Confirmado por {body['reviewer']} em {iso(engine.now())}."
        validate(field, "metadata-field.schema.json")
        engine.repo.update_metadata(batch_id, document_id, fields)
        return fields

    @app.post("/batches/{batch_id}/exports", status_code=201)
    def create_exports(batch_id: str) -> dict[str, Any]:
        report = report_or_409(batch_id)
        out = engine.batch_dir(batch_id) / "exports"
        out.mkdir(parents=True, exist_ok=True)
        pages = {p["id"]: p for p in report["pages"]}
        contents = {
            "report.json": json.dumps(report, ensure_ascii=False, indent=2),
            "findings.csv": findings_csv(report["findings"], pages),
            "metadata.csv": metadata_csv(report),
            "rework_order.csv": rework_csv(report),
        }
        for name, text in contents.items():
            (out / name).write_text(text, encoding="utf-8")
        return {"files": list(contents)}

    @app.get("/batches/{batch_id}/exports/{name}")
    def get_export(batch_id: str, name: str) -> Response:
        batch_or_404(batch_id)
        path = engine.batch_dir(batch_id) / "exports" / name
        if name not in EXPORTS or not path.is_file():
            raise HTTPException(404, "exportação não encontrada; gere com POST .../exports")
        filename = f"{batch_or_404(batch_id).name}-{name}" if name == CORRECTED_ZIP else name
        return FileResponse(path, media_type=EXPORTS[name], filename=filename)

    # Perfis -----------------------------------------------------------------

    def source_or_404() -> SettingsSource:
        if settings_source is None:
            raise HTTPException(404, "configuração pela tela só existe no programa desktop")
        return settings_source

    restart = {"required": False}

    @app.get("/settings")
    def get_settings() -> dict[str, Any]:
        return settings_view(source_or_404().load(), restart["required"])

    @app.put("/settings")
    def put_settings(body: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
        source = source_or_404()
        validate(body, "settings-update.schema.json")
        changes = dict(body.get("changes") or {})
        reset = list(body.get("reset") or [])
        refused = sorted((set(changes) | set(reset)) - set(USER_EDITABLE))
        if refused:
            raise SettingsError(
                [
                    SettingsProblem(
                        k, "tela de configurações", "chave editável pela tela", changes.get(k)
                    )
                    for k in refused
                ]
            )
        before = dict(source.load().values)
        resolved = source.save_user(changes, reset)
        after = dict(resolved.values)
        engine.repo.add_config_changes(
            iso(engine.now()),
            os_user() if settings.mode == "desktop" else "usuário",
            "settings",
            "user",
            [
                (key, before.get(key), after.get(key))
                for key in sorted(set(changes) | set(reset))
                if before.get(key) != after.get(key)
            ],
        )
        restart["required"] = True
        log.info("configuração do usuário alterada: %s", sorted(set(changes) | set(reset)))
        return settings_view(resolved, True)

    # Diagnóstico ---------------------------------------------------------------------

    @app.post("/diagnostics/client-errors", status_code=204)
    def client_error(body: Annotated[dict[str, Any], Body()]) -> Response:
        validate(body, "client-error.schema.json")
        user = os_user() if settings.mode == "desktop" else None
        engine.record(record_from_client(body, version=__version__, user=user))
        return Response(status_code=204)

    def require_admin(request: Request) -> str:
        """Confere ``X-Admin-Token``; devolve quem é (para o histórico)."""
        if settings.admin_token_hash is None:
            raise HTTPException(404, "área de administração desligada neste computador")
        wait = engine.admin_attempts.blocked_for()
        if wait > 0:
            raise HTTPException(429, f"tentativas demais; espere {wait:.0f} s")
        given = request.headers.get("x-admin-token", "")
        if not given or not verify_token(given, settings.admin_token_hash):
            engine.admin_attempts.failure()
            raise HTTPException(401, "token de administrador inválido")
        engine.admin_attempts.success()
        return os_user() if settings.mode == "desktop" else "administrador"

    def diagnostic_filters(
        version: str | None, machine: str | None, severity: str | None, origin: str | None
    ) -> dict[str, str | None]:
        return {"version": version, "machine": machine, "severity": severity, "origin": origin}

    @app.get("/admin/diagnostics")
    def list_diagnostics(
        request: Request,
        version: str | None = None,
        machine: str | None = None,
        severity: str | None = None,
        origin: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        require_admin(request)
        records = filtered(
            engine.all_diagnostics(), diagnostic_filters(version, machine, severity, origin)
        )
        grouped = groups(records, engine.repo.diagnostic_resolutions())
        everything = engine.all_diagnostics()
        return {
            "summary": diagnostics_summary(records, grouped, engine.now()),
            "groups": [g for g in grouped if status is None or g["status"] == status],
            "filters": {
                "versions": sorted({r["version"] for r in everything}),
                "machines": sorted({r["machine"] for r in everything}),
            },
        }

    @app.get("/admin/diagnostics/export")
    def export_diagnostics(request: Request) -> Response:
        require_admin(request)
        records = engine.all_diagnostics()
        grouped = groups(records, engine.repo.diagnostic_resolutions())
        view = settings_view(settings_source.load(), False) if settings_source else {}
        data = export_package(records, grouped, view, __version__, engine.now())
        name = f"diagnostico-qa-{engine.now():%Y%m%d-%H%M%S}.zip"
        return Response(
            data,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    @app.get("/admin/diagnostics/{signature}")
    def diagnostic_detail(request: Request, signature: str) -> dict[str, Any]:
        require_admin(request)
        records = [r for r in engine.all_diagnostics() if r["signature"] == signature]
        if not records:
            raise HTTPException(404, "erro não encontrado")
        (group,) = groups(records, engine.repo.diagnostic_resolutions())
        return {"group": group, "occurrences": records[-200:]}

    @app.post("/admin/diagnostics/{signature}/resolve")
    def resolve_diagnostic(request: Request, signature: str) -> dict[str, Any]:
        who = require_admin(request)
        if not any(r["signature"] == signature for r in engine.all_diagnostics()):
            raise HTTPException(404, "erro não encontrado")
        engine.repo.resolve_diagnostic(signature, who, iso(engine.now()))
        return diagnostic_detail(request, signature)

    @app.get("/profiles/{profile_id}/rules")
    def profile_rules(profile_id: str, station_id: str | None = None) -> list[dict[str, Any]]:
        profile = engine.profile(profile_id)
        if station_id is not None and profile.station(station_id) is None:
            raise HTTPException(404, f"estação {station_id!r} não existe no perfil")
        return profile.effective_rules(station_id)

    @app.get("/profiles")
    def list_profiles() -> list[dict[str, Any]]:
        return [dict(load_profile(p).raw) for p in sorted(settings.profiles_dir.glob("*.yaml"))]

    @app.get("/profiles/{profile_id}")
    def get_profile(profile_id: str) -> dict[str, Any]:
        return dict(engine.profile(profile_id).raw)

    @app.put("/profiles/{profile_id}")
    def put_profile(
        profile_id: str, body: Annotated[dict[str, Any], Body()], request: Request
    ) -> dict[str, Any]:
        # Perfis e ajustes das digitalizadoras: só com token de administrador (fora da
        # demonstração, onde os perfis são sintéticos).
        if settings.mode != "cloud" and settings.admin_token_hash is None:
            raise HTTPException(
                403,
                "ajustes de perfil e das digitalizadoras exigem o token de administrador; "
                "a TI gera com QA-suporte.exe admin token",
            )
        who = "demonstração" if settings.mode == "cloud" else require_admin(request)
        if body.get("id") != profile_id:
            raise HTTPException(422, "o id do corpo deve ser igual ao da rota")
        try:
            profile = profile_from_dict(body)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        path = settings.profiles_dir / f"{profile.id}.yaml"
        previous: dict[str, Any] = {}
        if path.is_file():
            previous = yaml.safe_load(path.read_text("utf-8")) or {}
        path.write_text(yaml.safe_dump(body, allow_unicode=True, sort_keys=False), "utf-8")
        engine.repo.add_config_changes(
            iso(engine.now()), who, "profile", profile.id, config_changes(previous, body)
        )
        return dict(profile.raw)

    @app.get("/config-history")
    def config_history(limit: int = 200) -> list[dict[str, Any]]:
        return engine.repo.config_history(max(1, min(limit, 1000)))

    # Interface na mesma origem: sem CORS e sem VITE_API_URL (ADR-0010). Montada por
    # último, só atende o que nenhuma rota da API atendeu.
    if settings.ui_dir is not None and (settings.ui_dir / "index.html").is_file():
        app.mount("/", StaticFiles(directory=settings.ui_dir, html=True), name="ui")

    return app
