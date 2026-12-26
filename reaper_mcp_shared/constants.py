"""Shared constants: IPC paths, timeouts, and safety limits.

Limits are picked to keep REAPER responsive and avoid blocking the MCP server
for too long on any single call. Raise them carefully — Lua table construction
scales with total payload size.
"""
import os
import sys
import tempfile


def darwin_user_temp_dir(confstr=None) -> str | None:
    """The per-user temporary directory macOS gives every app, or None.

    launchd exports it as $TMPDIR (``/var/folders/.../T/``) to apps started
    from the Dock or Finder, which is the folder REAPER's Lua bridge builds
    its IPC directory in. Asking the C library for it
    (``confstr(_CS_DARWIN_USER_TEMP_DIR)``) gives the same answer without
    depending on the environment, which a server started by an MCP client may
    not have inherited.
    """
    confstr = confstr or getattr(os, "confstr", None)
    if confstr is None:
        return None
    try:
        path = confstr("CS_DARWIN_USER_TEMP_DIR")
    except (ValueError, OSError):
        return None
    path = (path or "").rstrip("/")
    if path and os.path.isdir(path) and os.access(path, os.W_OK):
        return path
    return None


def resolve_temp_dir(platform: str | None = None, environ=None, confstr=None) -> str:
    """The folder that holds ``reaper_mcp/``, the directory both ends of the
    bridge exchange files in. The Python server and the Lua script must pick
    the same one.

    The Lua side uses $TMPDIR on macOS and Linux (``/tmp`` when it is unset)
    and %TEMP% on Windows. ``tempfile.gettempdir()`` agrees with that
    whenever the two processes have the same environment. On macOS they often
    don't: REAPER, started by launchd, has TMPDIR=/var/folders/.../T/, while a
    server started by an MCP client may have no TMPDIR at all, falls back to
    ``/tmp``, and never finds the Lua script's ``server.lock`` (issue #57).

    On macOS a usable $TMPDIR is used when set (what the Lua side does with
    it). Otherwise this is the per-user temp directory REAPER would have been
    given. Everywhere else, and when neither is usable, it is
    ``tempfile.gettempdir()``, as before.
    """
    platform = sys.platform if platform is None else platform
    if platform == "darwin":
        env = os.environ if environ is None else environ
        tmpdir = env.get("TMPDIR", "")
        if tmpdir and os.path.isdir(tmpdir) and os.access(tmpdir, os.W_OK):
            return tmpdir
        user_dir = darwin_user_temp_dir(confstr)
        if user_dir:
            return user_dir
    return tempfile.gettempdir()


def ensure_private_dir(path: str) -> None:
    """Create a directory if missing, and best-effort restrict it to the
    owning user only (0700).

    Defense against a shared multi-user Unix machine: if TMPDIR isn't set,
    IPC_DIR falls back to a bare /tmp/reaper_mcp — on a system where /tmp is
    shared across users (the Unix default), a different local user's
    reaper-mcp could otherwise read or write into these IPC files. 0700
    closes that off. Best-effort and non-fatal: if the directory already
    exists owned by a different user, this chmod attempt simply fails here
    (caught), and subsequent read/write attempts inside it will then fail
    with a normal permission error instead of silently succeeding across
    users — a safe failure, not a silent one. Largely a no-op on Windows
    (%TEMP% is already per-user by default there, and os.chmod only
    toggles the read-only attribute, not real multi-user ACLs).
    """
    os.makedirs(path, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


class Connection:
    IPC_DIR = os.path.join(resolve_temp_dir(), "reaper_mcp")
    COMMAND_FILE = os.path.join(IPC_DIR, "command.json")
    RESPONSE_FILE = os.path.join(IPC_DIR, "response.json")
    COMMAND_TMP = os.path.join(IPC_DIR, "command.tmp")
    RESPONSE_TMP = os.path.join(IPC_DIR, "response.tmp")
    LOCK_FILE = os.path.join(IPC_DIR, "server.lock")
    # Cross-process mutex guarding one full command round-trip (write command
    # -> poll -> read response) against another reaper-mcp server process
    # doing the same at the same time. Real OS-level lock, not a kill-based
    # singleton — multiple server processes (e.g. two separate Claude
    # clients) can coexist safely; the second just waits its turn instead of
    # racing on the same command.json/response.json.
    IPC_MUTEX_FILE = os.path.join(IPC_DIR, "ipc.mutex")
    # One tiny marker file per parent client PID, holding the PID of the
    # most-recently-started server for that client. Written on startup by
    # every server; watched by every server (including itself). If a server
    # ever reads back a PID here that isn't its own, it means a newer server
    # for the same client has taken over — e.g. the client reconnected and
    # spawned a replacement without stopping this one — and it retires
    # itself. Nothing ever reads this file to kill another process; each
    # server only ever acts on what it reads about itself.
    GENERATION_DIR = os.path.join(IPC_DIR, "generations")
    # One JSON file per completed command (pass or fail), for after-the-fact
    # debugging — command.json/response.json get deleted immediately after
    # each round-trip, so without this there's no record of what was sent
    # once it's done. Swept for entries older than HISTORY_RETENTION_DAYS.
    HISTORY_DIR = os.path.join(IPC_DIR, "history")


class Timeouts:
    POLL_INTERVAL = 0.05       # 50ms between file checks
    COMMAND = 30.0             # Default timeout for short operations
    LONG_COMMAND = 600.0       # For batch MIDI/FX writes (up to ~500KB payloads)


HISTORY_RETENTION_DAYS = 30
HISTORY_PARAM_PREVIEW_CHARS = 2000  # cap stored params — a huge batch call
                                     # shouldn't turn the history dir into
                                     # its own version of the data-dump bug


ALLOWED_EXPORT_FORMATS = {"wav", "mp3", "ogg", "flac", "aiff"}

# Cache of scanned VST/AU parameter behavior (units, curve shape), keyed by
# plugin name. Deliberately NOT under Connection.IPC_DIR (private, 0700,
# per-machine) — these files are meant to be committed and shared, so a plain
# world-readable directory under the package is correct here.
PLUGIN_MAP_DIR = os.path.join(os.path.dirname(__file__), "plugin_maps")
MAX_SCAN_PARAMS = 200  # cap per fx_scan_params call — mirrors MAX_ANALYSIS_CANDIDATES's purpose

# Hard ceilings for single-call operations. The Lua bridge streams JSON into a
# string buffer and parses it; very large payloads block REAPER's main thread.
# Empirically these values keep any one call under ~2 seconds on typical HW.
MAX_LABEL_LENGTH = 1000          # Track/marker/item name max length

MAX_COMPOSE_TRACKS = 50          # Per `compose_arrangement` / `configure_tracks` call
MAX_NOTES_PER_TRACK = 10000      # Per-track limit on notes in a single batch insert
MAX_TOTAL_NOTES_PER_CALL = 50000 # Sum of notes across all tracks in one call

# Read-side context-size caps — distinct purpose from the write-side limits
# above (those protect REAPER's main thread; these protect the calling
# model's context window). Coincidentally close in magnitude to some of the
# write-side limits, but tune independently — they bound different things.
MAX_NOTES_READ_RESULTS = 10000       # `midi_get_notes` max_results ceiling
MAX_ENVELOPE_POINTS_PER_CALL = 50000 # `envelope_add_points` points-per-call ceiling

# analyze_silence/analyze_peaks candidate lists were unbounded — a busy
# percussive mix could return thousands of peak candidates (same shape of
# problem as the fx_set_preset full-param-dump issue, different tool).
# Whole-file cap; analyze_region_qc uses a smaller per-region cap since its
# total is multiplied across up to 200 regions in one call.
MAX_ANALYSIS_CANDIDATES = 300
MAX_ANALYSIS_CANDIDATES_PER_REGION = 50
