"""Standalone decision worker: ``python -m app.decisions`` (or ``app.decisions.worker``).

Stops on SIGTERM / SIGINT. Windows has no loop signal handlers: Ctrl+C surfaces as
KeyboardInterrupt instead.
"""
from __future__ import annotations

import asyncio
import os
import signal
import socket

from app.db import create_engine_and_sessionmaker, dispose_engine
from app.decisions.worker import run_worker
from app.logging_config import configure_logging, get_logger
from app.settings import get_settings


async def _amain() -> None:
    get_settings()  # fail early on bad configuration
    log = get_logger("freeai.decisions.worker")
    engine, sessionmaker = create_engine_and_sessionmaker()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError, ValueError):
            pass  # Windows: handled through KeyboardInterrupt in main()
    worker_id = f"{socket.gethostname()}-{os.getpid()}"
    log.info("decision_worker_started", worker_id=worker_id)
    try:
        await run_worker(sessionmaker, worker_id=worker_id, stop=stop)
    finally:
        await dispose_engine(engine)
        log.info("decision_worker_stopped", worker_id=worker_id)


def main() -> None:
    configure_logging()
    try:
        asyncio.run(_amain())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
