"""Backend: run the official ``cato-sdp`` commands safely.

Guarantees required by the specification and enforced here:

* every command has a timeout;
* a timed-out command is killed together with its whole process group, so a
  stuck client cannot leave orphans behind;
* stdout/stderr are always captured and logged;
* nothing in this module touches Qt or blocks a GUI thread - it is called from
  the worker thread in :mod:`monitor`;
* on timeout or on a dead daemon the service is restarted and the original
  command is retried automatically.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from .config import Config
from .logger import get_logger, log_command_result
from .parser import ConnectionState, StatusSnapshot, default_parser, strip_ansi

EventSink = Callable[[str, dict], None]


@dataclass
class CommandResult:
    label: str
    argv: list[str] = field(default_factory=list)
    rc: int | None = None
    stdout: str = ""
    stderr: str = ""
    duration: float = 0.0
    timed_out: bool = False
    attempts: int = 1
    recovered: bool = False
    aborted: bool = False          # killed on purpose, not a client failure

    @property
    def ok(self) -> bool:
        return self.rc == 0 and not self.timed_out

    @property
    def output(self) -> str:
        return "\n".join(part for part in (self.stdout, self.stderr) if part.strip()).strip()


class CatoClient:
    """Thin, defensive wrapper around the ``cato-sdp`` CLI."""

    #: Recovery is attempted when the command timed out or when the parsed
    #: state says the daemon is not answering.
    RECOVERABLE_STATES = (ConnectionState.DAEMON_DOWN,)

    #: Floor for the service restart timeout, regardless of ``command_timeout``:
    #: systemd's own stop timeout plus room for a password prompt.
    SERVICE_RESTART_MIN_TIMEOUT = 150

    def __init__(self, config: Config, on_event: EventSink | None = None) -> None:
        self.config = config
        self.log = get_logger()
        self._on_event = on_event
        self._parser = default_parser
        self._resolved_helper: list[str] | None = None
        # Guards the handle on the command currently running, so the GUI thread
        # can cut it short (see :meth:`abort_current`).
        self._proc_lock = threading.Lock()
        self._current_proc: subprocess.Popen | None = None
        self._current_label = ""
        self._current_aborted = False

    # ------------------------------------------------------------------
    # public API
    # ------------------------------------------------------------------
    def status(self) -> StatusSnapshot:
        result = self._run_with_recovery(
            ["status"], self.config.command_timeout, label="status"
        )
        return self._snapshot(result)

    def connect(self, username: str) -> tuple[CommandResult, StatusSnapshot]:
        preflight = self.status()
        if preflight.aborted:
            # Aborted before we even know where we stand: starting the tunnel
            # now would race whatever asked for the abort.
            result = CommandResult(
                label="start", argv=[self.config.cato_binary, "start"], rc=None, aborted=True
            )
            return result, preflight
        if preflight.state.needs_user_action:
            if preflight.auth_url:
                self.log.info("connect skipped: status returned an authentication link")
                return self._auth_link_result(preflight)
            return self._stop_start_for_auth_link(preflight, username)

        result = self._run_with_recovery(
            self._start_args(username), self.config.connect_timeout, label="start"
        )
        return result, self._snapshot(result)

    def _start_args(self, username: str) -> list[str]:
        args = ["start"]
        if username:
            args += ["--user", username]
        return args + list(self.config.extra_start_args)

    def _stop_start_for_auth_link(
        self, snapshot: StatusSnapshot, username: str
    ) -> tuple[CommandResult, StatusSnapshot]:
        """STOP-START: get a fresh SSO link without touching systemd.

        The daemon hands out the SSO link once (``requestExternalBrowser``) and
        ``status`` shows it only for a few seconds. If nobody opens it, the
        daemon stays in ``CONNECTED_UNAUTH_IN_BROWSER`` for hours: ``status``
        reports an unauthenticated tunnel with no link and every ``start``
        answers "Authentication is already in progress". ``stop`` gets it out of
        that state and the following ``start`` prints a new link - no root, a
        few seconds instead of a service restart. When that is not enough
        (timeout, still no link) fall back to RESET-START.
        """
        self.log.warning("authentication required but status has no link -> stop + start")
        self._emit("stop_start_started", {"reason": "authentication link missing"})

        # Plain _run: a timeout here must fall through to the service restart
        # below, not trigger a second one inside _run_with_recovery.
        stop = self._run(["stop"], self.config.disconnect_timeout, label="stop")
        if stop.aborted:
            return stop, self._snapshot(stop)
        if stop.timed_out:
            # A daemon that cannot even stop would just make start time out too.
            self.log.warning("stop timed out -> skipping start, restarting the service")
            return self._recover_missing_auth_link(snapshot, username)

        start = self._run(self._start_args(username), self.config.connect_timeout, label="start")
        refreshed = self._snapshot(start)
        if start.aborted:
            return start, refreshed
        if refreshed.auth_url and refreshed.state.needs_user_action:
            self.log.info("authentication link obtained with stop + start")
            return self._auth_link_result(refreshed)
        if refreshed.state.is_online:
            self.log.info("tunnel up after stop + start")
            return start, refreshed

        self.log.warning(
            "stop + start did not return a link (state=%s, stop rc=%s, start rc=%s%s)",
            refreshed.state.value, stop.rc, start.rc, ", timed out" if start.timed_out else "",
        )
        return self._recover_missing_auth_link(refreshed, username)

    def _auth_link_result(self, snapshot: StatusSnapshot, recovered: bool = False) -> tuple[CommandResult, StatusSnapshot]:
        result = CommandResult(
            label="auth-link",
            argv=[self.config.cato_binary, "status"],
            rc=0,
            stdout=snapshot.raw_output,
            recovered=recovered,
        )
        snapshot.recovered = recovered
        return result, snapshot

    def _missing_auth_link_result(
        self, snapshot: StatusSnapshot, message: str, recovered: bool = False
    ) -> tuple[CommandResult, StatusSnapshot]:
        result = CommandResult(
            label="auth-missing-link",
            argv=[self.config.cato_binary, "status"],
            rc=1,
            stdout=snapshot.raw_output,
            stderr=message,
            recovered=recovered,
        )
        snapshot.recovered = recovered
        snapshot.message = snapshot.message or message
        return result, snapshot

    def _recover_missing_auth_link(
        self, snapshot: StatusSnapshot, username: str
    ) -> tuple[CommandResult, StatusSnapshot]:
        """RESET-START: restart the service, then look for a link again."""
        message = "authentication required, but status did not return a link"
        self.log.warning("connect skipped: %s", message)
        if not self.config.recovery_enabled or self.config.max_retries == 0:
            return self._missing_auth_link_result(snapshot, message)

        self._emit("recovery_started", {"label": "connect", "reason": "authentication link missing"})
        restart = self.restart_service()
        if not restart.ok:
            return self._missing_auth_link_result(
                snapshot,
                f"authentication link missing and service restart failed: {restart.output or restart.rc}",
                recovered=True,
            )

        if self.config.recovery_wait:
            self.log.info("waiting %ss for the daemon to settle", self.config.recovery_wait)
            time.sleep(self.config.recovery_wait)

        refreshed = self.status()
        if refreshed.auth_url and refreshed.state.needs_user_action:
            self.log.info("authentication link found after service restart")
            return self._auth_link_result(refreshed, recovered=True)

        if refreshed.state in (ConnectionState.DISCONNECTED, ConnectionState.UNKNOWN):
            # The restart dropped the tunnel: nothing will hand out a link
            # until somebody asks for a new connection.
            self.log.info("service restarted and tunnel down -> start")
            start = self._run(self._start_args(username), self.config.connect_timeout, label="start")
            start.recovered = True
            refreshed = self._snapshot(start)
            if start.aborted:
                return start, refreshed
            if refreshed.auth_url and refreshed.state.needs_user_action:
                self.log.info("authentication link obtained with start after service restart")
                return self._auth_link_result(refreshed, recovered=True)
            if refreshed.state.is_online or start.ok:
                return start, refreshed

        return self._missing_auth_link_result(refreshed, message, recovered=True)

    def disconnect(self) -> tuple[CommandResult, StatusSnapshot]:
        result = self._run_with_recovery(
            ["stop"], self.config.disconnect_timeout, label="stop"
        )
        return result, self._snapshot(result)

    def version(self) -> str:
        result = self._run(["version"], self.config.command_timeout, label="version")
        return strip_ansi(result.output).strip()

    def restart_service(self) -> CommandResult:
        """``systemctl restart <service>`` through the configured privilege helper.

        This is the one command that must not be cut short. When the daemon is
        wedged it does not react to SIGTERM either, so systemd waits for its own
        ``TimeoutStopSec`` (90 s by default) before resorting to SIGKILL - and on
        top of that the user may be typing a password into the polkit dialog.
        Killing our ``systemctl`` while it waits would leave the restart
        half-done and report a failure that never happened.
        """
        helper = self._privilege_helper()
        argv = helper + ["systemctl", "restart", self.config.service_name]
        self._emit("service_restart_started", {"argv": argv})
        timeout = max(self.config.command_timeout, self.SERVICE_RESTART_MIN_TIMEOUT)
        result = self._exec(argv, timeout, label="restart-service")
        if result.ok:
            self._emit("service_restarted", {"service": self.config.service_name})
        else:
            self._emit(
                "service_restart_failed",
                {"service": self.config.service_name, "output": result.output, "rc": result.rc},
            )
        return result

    def privilege_helper_description(self, resolve: bool = True) -> str:
        """Human-readable helper description.

        ``resolve=False`` is for GUI code: it reports the configured behaviour
        without running probes such as ``sudo -n ...`` on the main thread.
        """
        if not resolve:
            return self.configured_privilege_helper_description()
        helper = self._privilege_helper()
        return " ".join(helper) if helper else "(none - running as root or disabled)"

    def configured_privilege_helper_description(self) -> str:
        """Describe the configured helper without executing external commands."""
        mode = self.config.privilege_helper
        if os.geteuid() == 0:
            return "(none - running as root)"
        if mode == "none":
            return "(none - disabled)"
        if mode == "sudo":
            return "sudo -n"
        if mode == "pkexec":
            return "pkexec"
        return "auto (resolved when a service restart is needed)"

    def invalidate_helper_cache(self) -> None:
        """Call after the user changes ``privilege_helper`` in the settings."""
        self._resolved_helper = None

    def abort_current(self, reason: str = "aborted") -> bool:
        """Kill the command running right now, from any thread.

        Called when the user asks for a service restart while something else is
        still in flight: a wedged ``cato-sdp`` would otherwise hold the worker
        for the whole timeout before the restart could even start. The result of
        the killed command is flagged :attr:`CommandResult.aborted` so the
        caller reports nothing and the recovery logic stays out of the way.
        """
        with self._proc_lock:
            proc = self._current_proc
            if proc is None or proc.poll() is not None:
                return False
            if self._current_label == "restart-service":
                # See :meth:`restart_service`: interrupting systemd halfway
                # leaves the unit in an unknown state for no gain.
                self.log.info("abort ignored (%s): a service restart is in progress", reason)
                return False
            self._current_aborted = True
            argv = " ".join(proc.args) if isinstance(proc.args, list) else str(proc.args)
            self.log.warning("aborting running command (%s): %s", reason, argv)
        # Outside the lock: killing waits for the process group to die.
        self._kill_process_group(proc)
        return True

    # ------------------------------------------------------------------
    # command execution
    # ------------------------------------------------------------------
    def _run(self, args: list[str], timeout: int, label: str) -> CommandResult:
        return self._exec([self.config.cato_binary] + args, timeout, label=label)

    def _exec(self, argv: list[str], timeout: int, label: str, attempt: int = 1) -> CommandResult:
        started = time.monotonic()
        result = CommandResult(label=label, argv=argv, attempts=attempt)

        env = dict(os.environ)
        env.setdefault("LC_ALL", "C")  # keep the client's output predictable

        try:
            proc = subprocess.Popen(
                argv,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                text=True,
                errors="replace",
                start_new_session=True,  # own process group -> killable as a whole
                env=env,
            )
        except FileNotFoundError:
            result.rc = 127
            result.stderr = f"executable not found: {argv[0]}"
            result.duration = time.monotonic() - started
            log_command_result(self.log, result, attempt)
            return result
        except OSError as exc:
            result.rc = 126
            result.stderr = f"cannot execute {argv[0]}: {exc}"
            result.duration = time.monotonic() - started
            log_command_result(self.log, result, attempt)
            return result

        with self._proc_lock:
            self._current_proc = proc
            self._current_label = label
            self._current_aborted = False

        try:
            try:
                result.stdout, result.stderr = proc.communicate(timeout=timeout)
                result.rc = proc.returncode
            except subprocess.TimeoutExpired:
                result.timed_out = True
                self._kill_process_group(proc)
                try:
                    extra_out, extra_err = proc.communicate(timeout=5)
                    result.stdout += extra_out or ""
                    result.stderr += extra_err or ""
                except subprocess.TimeoutExpired:  # pragma: no cover - kill -9 already sent
                    pass
                result.rc = proc.returncode
        finally:
            with self._proc_lock:
                result.aborted = self._current_aborted
                self._current_proc = None
                self._current_label = ""
                self._current_aborted = False

        if result.aborted:
            # We killed it ourselves: it neither timed out nor failed.
            result.timed_out = False

        result.duration = time.monotonic() - started
        log_command_result(self.log, result, attempt)
        return result

    @staticmethod
    def _kill_process_group(proc: subprocess.Popen) -> None:
        """SIGTERM the group, then SIGKILL what is left."""
        for sig, grace in ((signal.SIGTERM, 2.0), (signal.SIGKILL, 1.0)):
            if proc.poll() is not None:
                return
            try:
                os.killpg(os.getpgid(proc.pid), sig)
            except (ProcessLookupError, PermissionError, OSError):
                try:
                    proc.kill()
                except OSError:
                    return
            deadline = time.monotonic() + grace
            while time.monotonic() < deadline and proc.poll() is None:
                time.sleep(0.05)

    # ------------------------------------------------------------------
    # recovery
    # ------------------------------------------------------------------
    def _run_with_recovery(self, args: list[str], timeout: int, label: str) -> CommandResult:
        attempt = 1
        recovered = False
        while True:
            result = self._run(args, timeout, label=label)
            result.attempts = attempt
            result.recovered = recovered

            if not self._needs_recovery(result):
                return result

            # max_retries == 0 means "never restart the service on my behalf".
            if not self.config.recovery_enabled or self.config.max_retries == 0:
                self.log.warning("cmd[%s] failed and auto-recovery is disabled", label)
                return result

            if attempt > self.config.max_retries:
                self.log.error("cmd[%s] still failing after %d attempt(s)", label, attempt)
                self._emit("recovery_exhausted", {"label": label, "output": result.output})
                return result

            reason = "timeout" if result.timed_out else "daemon not responding"
            self.log.warning("cmd[%s] %s -> restarting %s", label, reason, self.config.service_name)
            self._emit("recovery_started", {"label": label, "reason": reason})

            restart = self.restart_service()
            recovered = True
            if not restart.ok:
                result.recovered = True
                self.log.error(
                    "cmd[%s] service restart failed (rc=%s): %s",
                    label, restart.rc, restart.output or "<no output>",
                )
                return result

            if self.config.recovery_wait:
                self.log.info("waiting %ss for the daemon to settle", self.config.recovery_wait)
                time.sleep(self.config.recovery_wait)

            attempt += 1
            self.log.info("cmd[%s] retrying (attempt %d)", label, attempt)
            self._emit("retry", {"label": label, "attempt": attempt})

    def _needs_recovery(self, result: CommandResult) -> bool:
        if result.aborted:  # we killed it; a restart is already on its way
            return False
        if result.timed_out:
            return True
        if result.ok:
            return False
        if result.rc in (126, 127):  # binary missing / not executable: retrying is pointless
            return False
        snap = self._parser.parse(result.output, rc=result.rc)
        return snap.state in self.RECOVERABLE_STATES

    # ------------------------------------------------------------------
    def _snapshot(self, result: CommandResult) -> StatusSnapshot:
        snap = self._parser.parse(result.output, rc=result.rc, timed_out=result.timed_out)
        snap.recovered = result.recovered
        snap.aborted = result.aborted
        if not snap.user and self.config.username:
            snap.user = self.config.username
        return snap

    def _privilege_helper(self) -> list[str]:
        """Resolve how to gain root, caching the decision."""
        if self._resolved_helper is not None:
            return self._resolved_helper

        mode = self.config.privilege_helper
        helper: list[str]

        if os.geteuid() == 0 or mode == "none":
            helper = []
        elif mode == "sudo":
            helper = ["sudo", "-n"]
        elif mode == "pkexec":
            helper = ["pkexec"]
        else:  # auto: prefer passwordless sudo, fall back to the polkit dialog
            helper = []
            if shutil.which("sudo") and self._sudo_is_passwordless():
                helper = ["sudo", "-n"]
            elif shutil.which("pkexec"):
                helper = ["pkexec"]
            elif shutil.which("sudo"):
                helper = ["sudo", "-n"]
            self.log.info("privilege helper auto-detected: %s", " ".join(helper) or "(none)")

        self._resolved_helper = helper
        return helper

    def _sudo_is_passwordless(self) -> bool:
        try:
            probe = subprocess.run(
                ["sudo", "-n", "systemctl", "--version"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                timeout=5,
            )
            return probe.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def _emit(self, event: str, payload: dict) -> None:
        if self._on_event:
            try:
                self._on_event(event, payload)
            except Exception:  # never let a UI callback break the backend
                self.log.exception("event sink failed for %s", event)
