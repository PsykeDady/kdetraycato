"""Single place where ``cato-sdp`` output is turned into application state.

Design rule (deliberate): **no other module may inspect the client's text.**
Everything downstream works on :class:`ConnectionState` and
:class:`StatusSnapshot`. When a future client release rewords a message, only
the tables and patterns in this file need to change.

How the state is decided:

* the client prints a state token, matched through :attr:`StatusParser.STATE_MAP`
  and, for tokens this version does not know, through keyword heuristics;
* a few message patterns act as fallbacks and overrides (see
  :attr:`StatusParser.TEXT_PATTERNS`);
* a command that timed out is treated as a broken daemon.

Matching is done on lower-cased, ANSI-stripped text with loose regexes rather
than on exact strings, so wording changes between client releases degrade
gracefully instead of raising.

Nothing here depends on *who* is logged in: user, account, PoP name and
addresses are read out by key name and only ever reported, never matched on.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from enum import Enum


class ConnectionState(Enum):
    """Normalised state, independent from the client's wording."""

    CONNECTED = "connected"
    CONNECTING = "connecting"
    AUTH_REQUIRED = "auth_required"
    SESSION_EXPIRED = "session_expired"
    DISCONNECTED = "disconnected"
    DAEMON_DOWN = "daemon_down"
    ERROR = "error"
    UNKNOWN = "unknown"

    @property
    def label(self) -> str:
        return _STATE_LABELS[self]

    @property
    def is_online(self) -> bool:
        """True when traffic actually flows through an authenticated tunnel."""
        return self is ConnectionState.CONNECTED

    @property
    def is_transient(self) -> bool:
        """True while the client is still working towards a stable state."""
        return self in (ConnectionState.CONNECTING,)

    @property
    def needs_user_action(self) -> bool:
        return self in (ConnectionState.AUTH_REQUIRED, ConnectionState.SESSION_EXPIRED)

    @property
    def is_problem(self) -> bool:
        return self in (ConnectionState.DAEMON_DOWN, ConnectionState.ERROR)


_STATE_LABELS = {
    ConnectionState.CONNECTED: "Connected",
    ConnectionState.CONNECTING: "Connecting",
    ConnectionState.AUTH_REQUIRED: "Authentication required",
    ConnectionState.SESSION_EXPIRED: "Session expired",
    ConnectionState.DISCONNECTED: "Disconnected",
    ConnectionState.DAEMON_DOWN: "Client daemon not responding",
    ConnectionState.ERROR: "Error",
    ConnectionState.UNKNOWN: "Unknown",
}

# --------------------------------------------------------------------------
# low level regexes
# --------------------------------------------------------------------------
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
KV_RE = re.compile(r"^[ \t]*([A-Za-z][A-Za-z0-9 _.\-]*?)[ \t]*=[ \t]*(.*?)[ \t]*$")
COLON_RE = re.compile(r"^[ \t]*([A-Za-z][A-Za-z0-9 _.\-]*?)[ \t]*:[ \t]+(.+?)[ \t]*$")
URL_RE = re.compile(r"https?://[^\s'\"<>]+")
STATE_TOKEN_RE = re.compile(r"\bSTATE_[A-Z0-9_]+\b")


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text or "")


# --------------------------------------------------------------------------
@dataclass
class StatusSnapshot:
    """Everything the UI needs to know about one ``cato-sdp status`` run."""

    state: ConnectionState = ConnectionState.UNKNOWN
    raw_state: str = ""             # the client's own state token, verbatim
    message: str = ""               # short human readable reason
    user: str = ""
    account: str = ""
    pop_name: str = ""
    tunnel_ip: str = ""
    duration: str = ""
    rtt: str = ""
    client_version: str = ""
    auth_url: str = ""
    fields: dict[str, str] = field(default_factory=dict)
    raw_output: str = ""
    rc: int | None = None
    timed_out: bool = False
    recovered: bool = False         # a service restart happened for this result
    aborted: bool = False           # cut short on purpose: not a real reading
    timestamp: float = field(default_factory=time.time)

    @property
    def checked_at(self) -> str:
        return time.strftime("%H:%M:%S", time.localtime(self.timestamp))

    def tooltip(self, fallback_user: str = "") -> str:
        lines = [f"Cato VPN", "", f"Status: {self.state.label}"]
        user = self.user or fallback_user
        if user:
            lines.append(f"User: {user}")
        if self.state.is_online:
            if self.pop_name:
                lines.append(f"PoP: {self.pop_name}")
            if self.duration:
                lines.append(f"Uptime: {self.duration}")
        elif self.message:
            lines.append(self.message)
        lines.append(f"Last check: {self.checked_at}")
        return "\n".join(lines)

    def diagnostic_summary(self) -> str:
        """One-line status summary for logs."""
        parts = [
            f"state={self.state.value}",
            f"raw_state={self.raw_state or '-'}",
            f"rc={self.rc}",
            f"timed_out={self.timed_out}",
            f"recovered={self.recovered}",
            f"auth_url={'yes' if self.auth_url else 'no'}",
        ]
        if self.user:
            parts.append(f"user={self.user}")
        if self.account:
            parts.append(f"account={self.account}")
        if self.pop_name:
            parts.append(f"pop={self.pop_name}")
        if self.tunnel_ip:
            parts.append(f"tunnel_ip={self.tunnel_ip}")
        if self.duration:
            parts.append(f"duration={self.duration}")
        if self.rtt:
            parts.append(f"rtt={self.rtt}")
        if self.message:
            parts.append(f"message={self.message!r}")
        return " ".join(parts)


# --------------------------------------------------------------------------
class StatusParser:
    """Resilient translator from client output to :class:`StatusSnapshot`.

    Extending for a new client version means touching only the class level
    tables: ``STATE_MAP``, ``STATE_KEYWORDS`` and ``TEXT_PATTERNS``.
    """

    #: Exact ``STATE_*`` tokens -> normalised state (fast, preferred path).
    STATE_MAP: dict[str, ConnectionState] = {
        "STATE_AUTHENTICATED": ConnectionState.CONNECTED,
        "STATE_CONNECTED": ConnectionState.CONNECTED,
        "STATE_CONNECTED_AUTH": ConnectionState.CONNECTED,
        "STATE_CONNECTED_UNAUTH": ConnectionState.AUTH_REQUIRED,
        "STATE_UNAUTHENTICATED": ConnectionState.AUTH_REQUIRED,
        "STATE_AUTHENTICATING": ConnectionState.CONNECTING,
        "STATE_CONNECTING": ConnectionState.CONNECTING,
        "STATE_RECONNECTING": ConnectionState.CONNECTING,
        "STATE_RESOLVING": ConnectionState.CONNECTING,
        "STATE_DISCONNECTING": ConnectionState.DISCONNECTED,
        "STATE_DISCONNECTED": ConnectionState.DISCONNECTED,
        "STATE_IDLE": ConnectionState.DISCONNECTED,
        "STATE_INIT": ConnectionState.DISCONNECTED,
        "STATE_STOPPED": ConnectionState.DISCONNECTED,
        "STATE_ERROR": ConnectionState.ERROR,
        "STATE_FAILED": ConnectionState.ERROR,
    }

    #: Ordered keyword heuristics for *unknown* ``STATE_*`` tokens.
    #: Order matters: UNAUTH before AUTHENTICATED, DISCONNECT before CONNECTING.
    STATE_KEYWORDS: tuple[tuple[str, ConnectionState], ...] = (
        ("UNAUTH", ConnectionState.AUTH_REQUIRED),
        ("DISCONNECT", ConnectionState.DISCONNECTED),
        ("STOPPED", ConnectionState.DISCONNECTED),
        ("IDLE", ConnectionState.DISCONNECTED),
        ("ERR", ConnectionState.ERROR),
        ("FAIL", ConnectionState.ERROR),
        ("CONNECTING", ConnectionState.CONNECTING),
        ("AUTHENTICATING", ConnectionState.CONNECTING),
        ("PENDING", ConnectionState.CONNECTING),
        ("AUTHENTICATED", ConnectionState.CONNECTED),
        ("CONNECTED", ConnectionState.CONNECTED),
    )

    #: Text fallbacks, evaluated in order when no usable ``STATE_*`` is found.
    #: ``(regex, state, message)``
    TEXT_PATTERNS: tuple[tuple[re.Pattern[str], ConnectionState, str], ...] = (
        (re.compile(r"failed to communicate with (the )?daemon|daemon is (not )?running"
                    r"|systemctl status cato|connection refused|no such file or directory.*cato"),
         ConnectionState.DAEMON_DOWN,
         "The cato-client daemon is not responding"),
        (re.compile(r"session (has )?been expired|session (has )?expired|please re-?login"),
         ConnectionState.SESSION_EXPIRED,
         "SSO session expired, re-authentication needed"),
        (re.compile(r"successfully connected|cato client is connected|client is connected"),
         ConnectionState.CONNECTED,
         ""),
        # The daemon is waiting for a browser login whose link nobody opened
        # (CONNECTED_UNAUTH_IN_BROWSER); start will not print a new link.
        (re.compile(r"authentication is already in progress"),
         ConnectionState.AUTH_REQUIRED,
         "Authentication pending in a browser that never opened"),
        (re.compile(r"authentication is now in progress|open in your browser|please check"),
         ConnectionState.AUTH_REQUIRED,
         "Authentication in progress in the browser"),
        (re.compile(r"connecting\.\.\.|please wait"),
         ConnectionState.CONNECTING,
         ""),
        (re.compile(r"unauth tunnel"),
         ConnectionState.AUTH_REQUIRED,
         "Unauthenticated tunnel established"),
        (re.compile(r"cato client is disconnected|client is disconnected|not connected"
                    r"|no active (tunnel|connection)|tunnel is down"),
         ConnectionState.DISCONNECTED,
         ""),
        (re.compile(r"permission denied|must be run as root|access denied"),
         ConnectionState.ERROR,
         "Permission denied while talking to the client"),
    )

    #: ``STATE_*`` values that only describe the tunnel, so an expired-session
    #: message in the same output must win over them.
    OVERRIDABLE_BY_EXPIRY = (ConnectionState.AUTH_REQUIRED, ConnectionState.CONNECTING)

    # ----------------------------------------------------------------------
    def parse(self, output: str, rc: int | None = None, timed_out: bool = False) -> StatusSnapshot:
        clean = strip_ansi(output or "")
        snap = StatusSnapshot(raw_output=clean.strip(), rc=rc, timed_out=timed_out)
        lowered = clean.lower()

        self._extract_fields(clean, snap)

        if timed_out:
            snap.state = ConnectionState.DAEMON_DOWN
            snap.message = "The client did not answer in time (stuck daemon)"
            return snap

        expired = self._matches_expiry(lowered)

        state_from_token = self._state_from_token(snap.raw_state)
        if state_from_token is not None:
            snap.state = state_from_token
            if expired and state_from_token in self.OVERRIDABLE_BY_EXPIRY:
                snap.state = ConnectionState.SESSION_EXPIRED
                snap.message = "SSO session expired, re-authentication needed"
            elif state_from_token is ConnectionState.AUTH_REQUIRED and not snap.message:
                snap.message = "Tunnel up but not authenticated"
        else:
            self._state_from_text(lowered, snap)

        # A daemon-down message always wins: without a daemon nothing else is true.
        if self.TEXT_PATTERNS[0][0].search(lowered):
            snap.state = ConnectionState.DAEMON_DOWN
            snap.message = self.TEXT_PATTERNS[0][2]

        # Some client versions expose the SSO URL without wording we already know.
        # If status returns an auth link, Connect should use it instead of start.
        if snap.auth_url and snap.state in (ConnectionState.UNKNOWN, ConnectionState.DISCONNECTED):
            snap.state = ConnectionState.AUTH_REQUIRED
            snap.message = snap.message or "Authentication required in the browser"

        if snap.state is ConnectionState.UNKNOWN and rc not in (None, 0):
            snap.state = ConnectionState.ERROR
            snap.message = snap.message or self._first_meaningful_line(clean) or f"Command failed (rc={rc})"

        if not snap.message and snap.state.needs_user_action and snap.auth_url:
            snap.message = "Authentication required in the browser"

        return snap

    # ----------------------------------------------------------------------
    def _extract_fields(self, clean: str, snap: StatusSnapshot) -> None:
        for line in clean.splitlines():
            if not line.strip() or set(line.strip()) <= {"-"}:
                continue
            match = KV_RE.match(line)
            if match:
                key = re.sub(r"\s+", "_", match.group(1).strip().lower())
                snap.fields[key] = match.group(2).strip().strip('"')
                continue
            match = COLON_RE.match(line)
            if match:
                key = re.sub(r"\s+", "_", match.group(1).strip().lower())
                value = match.group(2).strip()
                # "link: https://..." style lines carry a URL, not a field value
                if not URL_RE.match(value):
                    snap.fields.setdefault(key, value.strip('"'))

        url = URL_RE.search(clean)
        if url:
            snap.auth_url = url.group(0).rstrip(".,)")

        state_token = STATE_TOKEN_RE.search(clean)
        if state_token:
            snap.raw_state = state_token.group(0)

        f = snap.fields
        snap.user = f.get("user", "")
        snap.account = f.get("account", "")
        snap.pop_name = f.get("pop_name", "")
        snap.tunnel_ip = f.get("tunnel_ip", "")
        snap.duration = f.get("duration", "")
        snap.client_version = f.get("cato_client", "")
        rtt = f.get("rtt", "")
        if rtt:
            # The client reports slash-separated n/min/avg/max/last: keep the average.
            parts = rtt.split("(")[0].strip().split("/")
            snap.rtt = f"{parts[2]} ms" if len(parts) >= 3 else rtt

    def _matches_expiry(self, lowered: str) -> bool:
        return bool(self.TEXT_PATTERNS[1][0].search(lowered))

    def _state_from_token(self, token: str) -> ConnectionState | None:
        if not token:
            return None
        if token in self.STATE_MAP:
            return self.STATE_MAP[token]
        for keyword, state in self.STATE_KEYWORDS:
            if keyword in token:
                return state
        return ConnectionState.UNKNOWN

    def _state_from_text(self, lowered: str, snap: StatusSnapshot) -> None:
        for pattern, state, message in self.TEXT_PATTERNS:
            if pattern.search(lowered):
                snap.state = state
                snap.message = message
                return

    @staticmethod
    def _first_meaningful_line(clean: str) -> str:
        for line in clean.splitlines():
            stripped = line.strip()
            if stripped and stripped.strip("-"):
                return stripped
        return ""


#: Shared instance: parsing is stateless, no need for one per caller.
default_parser = StatusParser()
