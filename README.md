# KDE Tray Cato client

A small KDE Plasma system-tray application that drives the **official Cato SDP
client** (`cato-sdp`) so you never have to open a terminal to connect, check or
unstick the VPN.

It is a frontend only: every action is one of the official commands
(`cato-sdp start|stop|status`, `systemctl restart cato-client`). No protocol is
reimplemented, no credential is stored.

```
🟢 Connected      🟡 Connecting      🟠 Authentication required / session expired
🔴 Disconnected   ⚫ Daemon not responding / error      ⚪ Unknown
```

## Features

* Tray icon and tooltip always reflecting the real client state.
* Context menu: **Connect**, **Disconnect**, **Restart Client**, **Status…**,
  **Settings…**, **Open log file**, **Quit**.
* **Single click** on the tray icon opens the status window (configurable via
  `left_click_action`); **double click** toggles connect/disconnect.
* The status window is non-modal and **updates itself on every poll**.
* When a status check stops answering, the icon turns yellow after 5 s and counts
  the seconds instead of leaving the last known state on screen.
* Background polling of `cato-sdp status` every *N* seconds (configurable).
* KDE notifications on connect, disconnect, connection lost, session expired,
  automatic client restart and unrecoverable errors.
* Automatic reconnection after an unexpected drop - but never when the session
  expired, and never twice in a row (see below).
* **Restart Client is always available**, including while a command is running:
  it aborts what is in flight and restarts the service straight away.
* **Every command has a timeout.** A stuck client is killed together with its
  whole process group, `cato-client` is restarted and the original command is
  retried automatically.
* The GUI thread never runs a command, so the tray stays responsive even while
  the client hangs.
* Full audit trail in `~/.local/state/cato-kde-connector.log`: command line,
  timestamp, exit code, duration, stdout/stderr and every retry.
* Status parsing is isolated in a single resilient `StatusParser` class.

## Requirements

* Linux with KDE Plasma (works on any desktop that provides a system tray)
* Python ≥ 3.10 and **PySide6** (`pacman -S pyside6` on Arch,
  `pip install PySide6` elsewhere)
* The official Cato client installed (`cato-sdp` in `PATH`, `cato-client.service`)
* Optional: `notify-send` (libnotify) for native Plasma notifications

## Quick start

```bash
./run.sh                # start in the tray
./run.sh --status       # headless: print the parsed state and exit
./run.sh --selftest     # check environment (binary, helper, notifications)
```

Install the application into `~/.local/share/cato-kde-connector` (no root
needed):

```bash
./install.sh                # application + menu entry
./install.sh --autostart    # also start automatically at login
```

The code and the icons are **copied** there, with their own launcher
(`~/.local/share/cato-kde-connector/cato-kde-connector`); the menu and autostart
entries point at that copy. The checkout can then be edited, moved or deleted
without affecting the running tray. To deploy changes, run `./install.sh`
again: it stops the running tray, replaces the copy and starts it again.

To remove it again (stops the tray, removes the installed copy, launcher, icon
and autostart entry):

```bash
./uninstall.sh              # keeps your configuration and log
./uninstall.sh --purge      # also deletes configuration and log (asks first)
```

Neither script needs root, and neither touches the checkout — delete the
directory yourself when done. A sudoers rule, if you installed one, has to be
removed with root: `sudo rm /etc/sudoers.d/cato-kde-connector`.

## First run

The first time you click **Connect**, the username is requested and then stored
in the configuration; later clicks reuse it. You can change it any time from
**Settings… → User**.

The client itself opens the browser for SSO authentication (through `xdg-open`);
the application deliberately stays out of that flow. When the session expires
the parsed authentication link is available from **Status…** (with a *Copy link*
button) and from the **Copy authentication link** menu entry. If your desktop
never opens the browser automatically, enable *"Open the authentication link
myself"* in the settings.

The daemon prints the SSO link only once, and `status` shows it for a few
seconds. If nobody opens it, the daemon keeps waiting for that browser login
for hours: `status` reports an unauthenticated tunnel without a link and
`cato-sdp start` only answers "Authentication is already in progress". In that
state **Connect** escalates:

1. link shown by `status` → open it;
2. no link → `cato-sdp stop` + `cato-sdp start` (no root, a few seconds) and
   open the fresh link;
3. still no link, or `stop` hangs → `systemctl restart cato-client`, then
   `start` again.

The last link seen stays available as *"Copy last authentication link (may be
expired)"* in the menu.

## Root privileges for `systemctl restart cato-client`

Restarting the service needs root. The helper is chosen by
`privilege_helper`:

| Value | Behaviour |
|-------|-----------|
| `auto` (default) | use passwordless `sudo` if available, otherwise `pkexec` |
| `pkexec` | always ask through the KDE polkit dialog |
| `sudo` | always `sudo -n` (requires a sudoers rule, never prompts) |
| `none` | never elevate (only useful when already running as root) |

With `pkexec` you get a password dialog every time the client has to be
restarted — including during automatic recovery. For **completely silent
recovery**, install the sample sudoers rule:

```bash
sudo cp packaging/cato-kde-connector.sudoers /etc/sudoers.d/cato-kde-connector
sudo sed -i "s/YOURUSER/$USER/" /etc/sudoers.d/cato-kde-connector
sudo chmod 0440 /etc/sudoers.d/cato-kde-connector
sudo visudo -c          # validate before logging out
```

This grants exactly one command: `systemctl restart cato-client`.

## Tray interaction

| Gesture | Action |
|---------|--------|
| single left click | open the status window (`left_click_action`) |
| double click | connect / disconnect |
| middle click | open the status window |
| right click | context menu |

A single click is acted upon only after the system double-click interval has
elapsed, so double clicking does not also open the status window. Note that not
every desktop delivers a *double* click to the application: with
StatusNotifierItem (the modern Plasma tray) Qt usually only sees single clicks,
in which case use the menu or `left_click_action: toggle` to connect.

## Configuration

`~/.config/cato-kde-connector/config.json` (see `config/config.example.json`).
Everything can also be edited from the **Settings…** dialog.

| Key | Default | Meaning |
|-----|---------|---------|
| `username` | `""` | Cato SDP user, asked on first connect |
| `cato_binary` | `cato-sdp` | client executable |
| `service_name` | `cato-client` | systemd unit to restart |
| `extra_start_args` | `[]` | extra flags appended to `cato-sdp start` |
| `poll_interval` | `10` | seconds between status checks |
| `command_timeout` | `30` | timeout for `cato-sdp status` |
| `connect_timeout` | `240` | timeout for `cato-sdp start` (includes the interactive login) |
| `disconnect_timeout` | `30` | timeout for `cato-sdp stop` |
| `recovery_enabled` | `true` | master switch for automatic recovery |
| `recovery_wait` | `6` | seconds to wait after a service restart |
| `max_retries` | `1` | restart-and-retry cycles per command (`0` = no recovery) |
| `auto_reconnect` | `false` | reconnect by itself after an unexpected tunnel drop |
| `auto_reconnect_delay` | `3` | seconds to wait before that reconnect |
| `privilege_helper` | `auto` | see the table above |
| `icon_theme` | `color` | `color` (whole icon coloured) or `mono` (grey icon + colour badge) |
| `left_click_action` | `status` | single left click: `status`, `toggle`, `menu` or `none` |
| `notifications_enabled` | `true` | desktop notifications on/off |
| `notify_events` | all | subset of `connected`, `disconnected`, `connection_lost`, `session_expired`, `auth_required`, `service_restarted`, `error` |
| `open_auth_url` | `false` | open the SSO link with `xdg-open` ourselves |
| `log_level` | `INFO` | `DEBUG` logs full command output |
| `log_max_bytes` / `log_backup_count` | `1 MiB` / `3` | log rotation |

Unknown or out-of-range values never break startup: they are clamped or ignored
and reported in the log.

## Architecture

If you want to modify the project and need a guided walkthrough, see
[`docs/CODICE_GUIDA.md`](docs/CODICE_GUIDA.md).

```
src/cato_kde_connector/
    __main__.py     CLI entry point, single-instance lock, headless modes
    app.py          wiring: tray + worker + notifications + config, state transitions
    tray.py         QSystemTrayIcon, menu, tooltip (presentation only)
    dialogs.py      status dialog, settings dialog, username prompt
    monitor.py      worker QThread with a job queue: polling + serialised actions
    cato.py         command execution: timeout, process-group kill, recovery, retry
    parser.py       StatusParser + ConnectionState + StatusSnapshot   <- the only text-aware module
    notifications.py notify-send with tray-bubble fallback, per-event throttling
    icons.py        state-coloured icons rendered from the SVG template
    config.py       config.json load/save/validate
    logger.py       rotating log, per-command logging
resources/          icon.svg (application) + icon-template.svg (recoloured per state)
packaging/          .desktop entry, sample sudoers rule
```

Two rules keep the code maintainable:

1. **Only `parser.py` knows what the client's text looks like.** Everything else
   consumes `ConnectionState` and `StatusSnapshot`. When a new client release
   rewords its messages, you update `STATE_MAP`, `STATE_KEYWORDS` or
   `TEXT_PATTERNS` and nothing else.
2. **Only the worker thread runs commands**, one at a time. Concurrent
   invocations were a reliable way to wedge the daemon, and the GUI can never
   block.

### How the state is derived

Matching is done on ANSI-stripped, lower-cased output, in this order:

1. a command that timed out → *Daemon not responding*
2. the client's state token → exact table lookup, then keyword heuristics, so a
   token this version has never seen still maps to a sensible state
3. an expired-session message overrides a merely unauthenticated tunnel
4. otherwise, ordered message patterns
5. a daemon-down message always wins; a non-zero exit code with no known pattern
   becomes *Error* rather than a wrong guess

All of it lives in `STATE_MAP`, `STATE_KEYWORDS` and `TEXT_PATTERNS` in
`parser.py`: adapting to a new client release means editing those tables.

### Stuck-client recovery

```
run command (timeout)
   ├── ok ─────────────────────────────► parse and report
   └── timed out, or "daemon not responding"
         ├── kill process group (SIGTERM → SIGKILL)
         ├── systemctl restart cato-client      (via sudo/pkexec)
         ├── wait recovery_wait seconds
         └── retry the original command (up to max_retries times)
               └── still failing ─► notify "client not responding", log everything
```

A missing or non-executable binary is reported immediately and never triggers a
service restart. The service restart itself is given at least 150 s regardless of
`command_timeout`: a wedged daemon ignores SIGTERM too, so systemd waits for its
own stop timeout before using SIGKILL, and the polkit dialog may be waiting for a
password.

**Manual restart preempts everything.** *Restart Client* is never greyed out,
whatever the state and even while another command is in flight — that is exactly
when it is needed, because a wedged client holds the worker for the whole
timeout. Asking for it kills the running command's process group, drops anything
else still queued, and restarts the service right away; the killed command's
result is discarded rather than reported as a failure. The one command that is
never cut short is the service restart itself.

### Automatic reconnection

**Off by default** — enable it from **Settings… → Automatic recovery →
Reconnect after an unexpected drop** (`auto_reconnect`). The tunnel also drops
while nobody is at the PC, and reconnecting then only leaves an SSO page
waiting in the browser.

When enabled, after an **unexpected** drop (a reading of *Connected* followed by
*Disconnected*) the tray waits `auto_reconnect_delay` seconds and connects
again by itself. A disconnect you asked for never triggers it.

It deliberately stays out of the way whenever a human is needed:

* **never after a session expiry**, and never when the tunnel is merely
  unauthenticated — `cato-sdp start` would open the browser for SSO, and at
  three in the morning it just hangs there until the timeout, after which the
  recovery logic restarts the service for nothing;
* **never when the disconnected reading already carries an SSO link**, which is
  the same situation seen without an intermediate *Session expired* poll;
* **never twice in a row**: one failed automatic attempt is enough, a loop is
  how you come back to a client that has been retrying all night.

In all of those cases it stops and waits for you to click **Connect**. That
manual connect re-arms it, and so does any successfully established tunnel.

**The failure this exists for**: after about a day of uptime the Cato session
expires. Usually `status` still answers and hands out a login link. Occasionally
the client deadlocks instead — `status` returns nothing at all, and every
subsequent command hangs too, so there is no output and no exit code to inspect.
Only a service restart clears it. That is why a timeout, and not a message, is
the primary detection mechanism.

## Logging

```
~/.local/state/cato-kde-connector.log     (rotated, 1 MiB × 3 by default)
```

Each entry records the command, its exit code, whether it timed out, its
duration and any retry. Set `log_level` to `DEBUG` to also record the full
stdout/stderr of every command. The client's own log stays at
`/var/log/cato-clientd.log`.

## Verifying a change

There is no test suite: this is a thin frontend over the official client, and
the checks that matter are done against the real thing.

```bash
./run.sh --selftest    # environment: binary, service, privilege helper, notifications
./run.sh --status      # parsed state, headless (exit 0 online, 2 otherwise)
```

`--status` is the quickest way to confirm the parser still understands a new
client release: if the reported state matches reality, the tables in `parser.py`
are still correct. Then exercise connect / disconnect / restart from the tray
with `log_level: DEBUG` and read the log.

## Privacy

This repository contains no sample client output, no identities and no captured
sessions — by design, since the client's output carries the user, the account,
internal addresses and SSO links with authentication tokens.

Keep it that way when reporting a problem or committing a change:

* `~/.config/cato-kde-connector/config.json` stores your user name (mode 0600).
* `~/.local/state/cato-kde-connector.log` records the executed commands; with
  `log_level: DEBUG` it also records the client's full output.
* `.gitignore` excludes `*.log` and `config/config.json`. Never paste real client
  output into the sources, the documentation or an issue.

## Notes and limitations

* The application never handles passwords or MFA: authentication stays entirely
  inside the official client and the browser.
* `resources/icon.svg` was created for this project (a shield with a padlock);
  drop in your own SVG with the same file names to rebrand — the tray icon is
  recoloured from `icon-template.svg` via the `__BODY__` / `__ACCENT__` tokens.
* A single instance is enforced with a lock file in the config directory.
