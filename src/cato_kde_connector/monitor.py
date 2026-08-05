"""Background worker: periodic polling plus serialised user actions.

All ``cato-sdp`` invocations happen in one single worker thread, which gives
two properties for free:

* the GUI thread never blocks, whatever the client does;
* two commands can never hit the daemon at the same time (a status poll during
  a ``start`` used to be a reliable way to wedge the client).

The worker sleeps on its job queue, so an action requested from the tray is
picked up immediately instead of waiting for the next poll tick.
"""

from __future__ import annotations

import queue
import time
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QObject, QThread, Signal

from .cato import CatoClient, CommandResult
from .config import Config
from .logger import get_logger
from .parser import StatusSnapshot


@dataclass
class Job:
    kind: str                      # status | connect | disconnect | restart | quit
    payload: dict[str, Any] | None = None
    user_initiated: bool = False


class CatoWorker(QObject):
    """Lives in its own QThread and owns the :class:`CatoClient`."""

    statusReady = Signal(object)                     # StatusSnapshot
    actionFinished = Signal(str, object, object)     # kind, CommandResult, StatusSnapshot
    busyChanged = Signal(bool, str)                  # busy, human readable action
    backendEvent = Signal(str, dict)                 # recovery / retry / restart events
    commandStarted = Signal(str, bool)               # kind, user_initiated
    commandFinished = Signal(str)                    # kind
    finished = Signal()

    def __init__(self, config: Config) -> None:
        super().__init__()
        self.config = config
        self.log = get_logger()
        self._queue: queue.Queue[Job] = queue.Queue()
        self._stop = False
        self._client = CatoClient(config, on_event=self._forward_event)

    # ------------------------------------------------------------------
    # thread-safe API (callable from the GUI thread)
    # ------------------------------------------------------------------
    def submit(self, job: Job) -> None:
        self._queue.put(job)

    def request_status(self, user_initiated: bool = False) -> None:
        self.submit(Job("status", user_initiated=user_initiated))

    def request_connect(self, username: str) -> None:
        self.submit(Job("connect", {"username": username}, user_initiated=True))

    def request_disconnect(self) -> None:
        self.submit(Job("disconnect", user_initiated=True))

    def request_restart(self) -> None:
        self.submit(Job("restart", user_initiated=True))

    def request_quit(self) -> None:
        self._stop = True
        self.submit(Job("quit"))

    @property
    def client(self) -> CatoClient:
        return self._client

    # ------------------------------------------------------------------
    # worker loop
    # ------------------------------------------------------------------
    def run(self) -> None:
        self.log.info("monitor thread started (poll every %ss)", self.config.poll_interval)
        self._handle(Job("status"))  # immediate first reading
        next_poll = time.monotonic() + self.config.poll_interval

        while not self._stop:
            wait = max(0.0, next_poll - time.monotonic())
            try:
                job = self._queue.get(timeout=wait)
            except queue.Empty:
                job = Job("status")

            if job.kind == "quit":
                break

            self._handle(job)
            # Reschedule from *now*: a long action must not trigger a poll burst.
            next_poll = time.monotonic() + self.config.poll_interval

        self.log.info("monitor thread stopping")
        self.finished.emit()

    # ------------------------------------------------------------------
    def _handle(self, job: Job) -> None:
        label = {
            "status": "Checking status",
            "connect": "Connecting",
            "disconnect": "Disconnecting",
            "restart": "Restarting client",
        }.get(job.kind, job.kind)

        busy = job.kind != "status" or job.user_initiated
        if busy:
            self.busyChanged.emit(True, label)
        # Emitted for *every* job, including silent polls: the GUI uses it to
        # notice a poll that is taking suspiciously long (a wedged client).
        self.commandStarted.emit(job.kind, job.user_initiated)
        try:
            if job.kind == "status":
                snap = self._client.status()
                self.statusReady.emit(snap)
                if job.user_initiated:
                    self.actionFinished.emit("status", None, snap)
                return

            if job.kind == "connect":
                username = (job.payload or {}).get("username", "")
                result, snap = self._client.connect(username)
            elif job.kind == "disconnect":
                result, snap = self._client.disconnect()
            elif job.kind == "restart":
                result = self._client.restart_service()
                if result.ok and self.config.recovery_wait:
                    time.sleep(self.config.recovery_wait)
                snap = self._client.status()
            else:
                self.log.warning("unknown job kind: %s", job.kind)
                return

            # After an action, the freshest truth comes from a dedicated poll.
            # If connect only found an auth link, keep that snapshot so the GUI can use it.
            if job.kind in ("connect", "disconnect") and result.label != "auth-link":
                snap = self._client.status()

            self.statusReady.emit(snap)
            self.actionFinished.emit(job.kind, result, snap)
        except Exception:
            self.log.exception("worker failed while handling %s", job.kind)
        finally:
            if busy:
                self.busyChanged.emit(False, "")
            self.commandFinished.emit(job.kind)
            # Drop stale queued polls so a burst of ticks is collapsed into one.
            self._drain_status_jobs()

    def _drain_status_jobs(self) -> None:
        pending: list[Job] = []
        try:
            while True:
                job = self._queue.get_nowait()
                if job.kind == "quit":
                    self._stop = True
                    pending.append(job)
                elif job.kind != "status" or job.user_initiated:
                    pending.append(job)
        except queue.Empty:
            pass
        for job in pending:
            self._queue.put(job)

    def _forward_event(self, event: str, payload: dict) -> None:
        self.backendEvent.emit(event, payload)


class Monitor(QObject):
    """GUI-side facade owning the worker thread."""

    statusReady = Signal(object)
    actionFinished = Signal(str, object, object)
    busyChanged = Signal(bool, str)
    backendEvent = Signal(str, dict)
    commandStarted = Signal(str, bool)
    commandFinished = Signal(str)

    def __init__(self, config: Config, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.config = config
        self.log = get_logger()
        self._thread = QThread()
        self._thread.setObjectName("cato-monitor")
        self.worker = CatoWorker(config)
        self.worker.moveToThread(self._thread)

        self._thread.started.connect(self.worker.run)
        self.worker.statusReady.connect(self.statusReady)
        self.worker.actionFinished.connect(self.actionFinished)
        self.worker.busyChanged.connect(self.busyChanged)
        self.worker.backendEvent.connect(self.backendEvent)
        self.worker.commandStarted.connect(self.commandStarted)
        self.worker.commandFinished.connect(self.commandFinished)
        self.worker.finished.connect(self._thread.quit)

    def start(self) -> None:
        self._thread.start()

    def stop(self, timeout_ms: int = 8000) -> None:
        self.worker.request_quit()
        if not self._thread.wait(timeout_ms):
            self.log.warning("monitor thread did not stop in time, terminating")
            self._thread.terminate()
            self._thread.wait(2000)

    # convenience passthroughs -----------------------------------------
    def refresh(self, user_initiated: bool = False) -> None:
        self.worker.request_status(user_initiated)

    def connect_vpn(self, username: str) -> None:
        self.worker.request_connect(username)

    def disconnect_vpn(self) -> None:
        self.worker.request_disconnect()

    def restart_client(self) -> None:
        self.worker.request_restart()

    @property
    def client(self) -> CatoClient:
        return self.worker.client
