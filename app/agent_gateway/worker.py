"""One local consumer per API process. Database claims coordinate multiple consumers."""
import logging
import threading
import time
from contextlib import contextmanager

from app.agent_gateway import get_agent_gateway

logger = logging.getLogger(__name__)


@contextmanager
def run_worker():
    stop = threading.Event()

    def consume():
        next_check = 0
        while not stop.is_set():
            try:
                runtime = get_agent_gateway()
                if time.monotonic() >= next_check:
                    runtime.control.reconcile()
                    next_check = time.monotonic() + 60
                if runtime.work_once():
                    continue
            except Exception as exc:
                logger.warning("Agent worker could not claim work (%s)", type(exc).__name__)
                stop.wait(3)
            stop.wait(1)

    thread = threading.Thread(target=consume, name="agent-worker", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=3)
