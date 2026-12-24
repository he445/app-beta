"""Relógio e executores."""

from __future__ import annotations

import concurrent.futures
import ctypes
import itertools
import multiprocessing
import os
import sys
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures.process import BrokenProcessPool
from datetime import UTC, datetime
from typing import TypeVar

from qa_engine.ports import TooManyCrashesError

T = TypeVar("T")
R = TypeVar("R")


class SystemClock:
    """Relógio do sistema, em UTC."""

    def now(self) -> datetime:
        """Agora, em UTC."""
        return datetime.now(tz=UTC)


class FixedClock:
    """Relógio fixo para testes e execuções reprodutíveis."""

    def __init__(self, instant: datetime) -> None:
        self._instant = instant

    def now(self) -> datetime:
        """O instante fixado."""
        return self._instant


class SerialExecutor:
    """Executa em série, no próprio processo."""

    def map(
        self,
        fn: Callable[[T], R],
        items: Iterable[T],
        on_crash: Callable[[T], R] | None = None,
    ) -> Iterator[R]:
        """Aplica ``fn`` em ordem. Aqui uma queda leva o programa: ``on_crash`` não atua."""
        return map(fn, items)


MAX_CRASHES = 20
"""Quedas de processo toleradas por execução (ADR-0036)."""


class ProcessPoolExecutor:
    """Pool de processos que usa todos os núcleos (porta ``Executor``)."""

    def __init__(self, workers: int | None = None) -> None:
        self._workers = workers

    def _pool(self, workers: int | None) -> concurrent.futures.ProcessPoolExecutor:
        # forkserver: seguro quando chamado de uma thread (API); spawn fora do Linux.
        method = "forkserver" if sys.platform.startswith("linux") else "spawn"
        return concurrent.futures.ProcessPoolExecutor(
            max_workers=workers, mp_context=multiprocessing.get_context(method)
        )

    def map(
        self,
        fn: Callable[[T], R],
        items: Iterable[T],
        on_crash: Callable[[T], R] | None = None,
    ) -> Iterator[R]:
        """Aplica ``fn`` em paralelo, preservando a ordem.

        Quando um processo morre, o pool inteiro quebra e não diz qual item foi. Com
        ``on_crash``, os itens que podiam estar rodando são refeitos um a um, num processo
        só; quem o derruba de novo recebe ``on_crash(item)``, e o paralelismo volta.
        """
        todo = list(items)
        done: dict[int, R] = {}
        crashes = 0
        following = 0  # próximo resultado a entregar

        def crashed() -> None:
            nonlocal crashes
            crashes += 1
            if crashes > MAX_CRASHES:
                raise TooManyCrashesError(
                    f"o processo de análise caiu mais de {MAX_CRASHES} vezes: pode faltar "
                    "memória neste computador"
                )

        while following < len(todo):
            pool = self._pool(self._workers)
            broken = False
            futures: dict[int, concurrent.futures.Future[R]] = {}
            try:
                try:
                    for i in range(following, len(todo)):
                        if i not in done:
                            futures[i] = pool.submit(fn, todo[i])
                except BrokenProcessPool:
                    if on_crash is None:
                        raise
                    broken = True  # caiu enquanto os últimos itens eram enviados
                while not broken and following < len(todo):
                    if following not in done:
                        try:
                            done[following] = futures.pop(following).result()
                        except BrokenProcessPool:
                            if on_crash is None:
                                raise
                            broken = True
                            break
                    yield done.pop(following)
                    following += 1
                if broken:
                    for i, future in futures.items():
                        if future.done() and not future.cancelled() and not future.exception():
                            done[i] = future.result()
            finally:
                pool.shutdown(wait=True, cancel_futures=True)
            if not broken or on_crash is None:
                continue
            # O pool roda os itens na ordem de envio: quem estava num processo, ou na fila
            # curta que o alimenta, é um dos primeiros que não terminaram.
            running = 2 * (self._workers or os.cpu_count() or 1) + 1
            pending = (i for i in range(following, len(todo)) if i not in done)
            found = False
            solo: concurrent.futures.ProcessPoolExecutor | None = None
            try:
                for i in list(itertools.islice(pending, running)):
                    solo = solo or self._pool(1)
                    try:
                        done[i] = solo.submit(fn, todo[i]).result()
                    except BrokenProcessPool:
                        solo.shutdown(wait=True, cancel_futures=True)
                        solo = None
                        found = True
                        crashed()
                        done[i] = on_crash(todo[i])
            finally:
                if solo is not None:
                    solo.shutdown(wait=True, cancel_futures=True)
            if not found:
                crashed()  # sozinhos, todos passaram: faltou memória com todos juntos


def total_memory_mb() -> int | None:
    """Memória física do computador em MB, ou ``None`` se o sistema não informar."""
    if sys.platform == "win32":

        class _MemoryStatus(ctypes.Structure):
            _fields_ = (
                ("length", ctypes.c_ulong),
                ("load", ctypes.c_ulong),
                ("total_phys", ctypes.c_ulonglong),
                ("avail_phys", ctypes.c_ulonglong),
                ("total_page", ctypes.c_ulonglong),
                ("avail_page", ctypes.c_ulonglong),
                ("total_virtual", ctypes.c_ulonglong),
                ("avail_virtual", ctypes.c_ulonglong),
                ("avail_extended", ctypes.c_ulonglong),
            )

        status = _MemoryStatus()
        status.length = ctypes.sizeof(_MemoryStatus)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
        return int(status.total_phys // (1024 * 1024))
    try:
        return int(os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") // (1024 * 1024))
    except (ValueError, OSError, AttributeError):
        return None
