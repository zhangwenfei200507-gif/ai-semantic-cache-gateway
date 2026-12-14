from __future__ import annotations

import copy
import queue
import threading
from typing import Any


def stream_events(operation):
    """Deliver producer events while synchronous provider and tool calls are running."""
    events: queue.Queue[tuple[str | None, Any]] = queue.Queue()
    detached = threading.Event()

    def emit(name: str, data: dict) -> None:
        if not detached.is_set():
            events.put((name, copy.deepcopy(data)))

    def produce() -> None:
        try:
            operation(emit)
        except Exception as exc:
            events.put((None, exc))
        finally:
            events.put((None, None))

    worker = threading.Thread(target=produce, name="agent-event-stream", daemon=True)
    worker.start()
    try:
        while True:
            try:
                name, value = events.get(timeout=15)
            except queue.Empty:
                yield "ping", {}
                continue
            if name is not None:
                yield name, value
            elif value is None:
                return
            else:
                raise value
    finally:
        # A disconnected client stops consuming events. The run retains its
        # workspace lease and records any approved side effects before releasing it.
        detached.set()
