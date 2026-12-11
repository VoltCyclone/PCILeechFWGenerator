"""Anonymous error and build success reporting.

Enabled by default. Disable with ``--no-report-errors`` or set
``PCILEECH_TELEMETRY`` to 0, false, no, or off.
``DO_NOT_TRACK=1`` always wins. ``PCILEECH_TELEMETRY=preview`` prints the
exact report to stderr and sends nothing.

The report is an allowlist, not a scrubbed dump: error type and scrubbed
messages, stack frames as module/function/line (never file paths), the
environment facts help_ticket.sh would show (install method, kernel version,
container runtime, Vivado version, VFIO state, ...) as enums, booleans and
version numbers, the build options as booleans, and where it ran from as
path shapes (home -> "~", uncommon directory names -> "<dir>"). No locals,
raw logs, donor IDs, BDFs, hostnames, lspci output or literal paths.
Vivado failures include selected, scrubbed diagnostics and report metrics.
It goes to a Cloudflare Worker (the private VoltCyclone/pcileech-telemetry-worker
repo) that validates the same schema, scrubs again, rate-limits, and forwards
to Datadog without the client's IP. Change the schema in both places together.
"""

from __future__ import annotations

import importlib.util
import json
import math
import os
import platform
import re
import shutil
import subprocess  # nosec B404 - argv-only version probes below
import sys
import sysconfig
import tempfile
import threading
import traceback
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional
from uuid import uuid4

from .log_config import get_logger
from .string_utils import log_debug_safe, safe_format

if TYPE_CHECKING:
    from .vivado_handling.vivado_diagnostics import VivadoDiagnostics

logger = get_logger(__name__)

SCHEMA_VERSION = 3
DEFAULT_ENDPOINT = "https://telemetry.voltcyclone.info/v1/report"
_TIMEOUT_SECONDS = 3.0
# Hard cap on the whole send, DNS included: urlopen's timeout is per socket
# operation and doesn't bound name resolution.
_DEADLINE_SECONDS = 5.0
# A success report is nice to have, not worth holding up a finished build.
_SUCCESS_DEADLINE_SECONDS = 2.0
_MAX_MESSAGE = 300
# Scrub at most this much text; the rules are linear-ish per position but a
# multi-megabyte exception string would still stall the except block.
_MAX_SCRUB_INPUT = 4096
_DISK_BUCKETS_GB = (0, 1, 5, 10, 25, 50, 100, 250, 500, 1000, 5000)
_MEM_BUCKETS_GB = (0, 1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 1024)
_MAX_FRAMES = 40

COMMANDS = frozenset(
    {"build", "tui", "flash", "check", "capture", "version", "donor-template"}
)
STAGES = frozenset(
    {
        "startup",
        "requirements",
        "collect",
        "template",
        "vivado",
        "flash",
        "check",
        "tui",
    }
)
MODES = frozenset({"local", "container", "host"})
CONTAINER_MODES = frozenset({"auto", "container", "local"})
_GIB = 1 << 30

_FALSY = {"0", "false", "no", "off"}
_TRUTHY = {"1", "true", "yes", "on"}
_KIND = re.compile(r"[A-Za-z_][A-Za-z0-9_.]{0,127}")
_BOARD = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_IDENT = re.compile(r"[A-Za-z_<][A-Za-z0-9_.<>-]{0,127}")
_VERSION = re.compile(r"[0-9A-Za-z.+_-]{1,64}")
_OS_ID = re.compile(r"[a-z0-9._-]{1,32}")
_OS_VERSION = re.compile(r"[0-9A-Za-z._-]{0,32}")
_ARCH = re.compile(r"[A-Za-z0-9_-]{1,16}")
# Kernel release cut to its numeric prefix ("6.8.0-45"): a custom
# LOCALVERSION suffix can carry a hostname or username.
_KERNEL = re.compile(r"\d{1,3}\.\d{1,3}(?:\.\d{1,4})?(?:-\d{1,6})?")
_TOOL_VERSION = re.compile(r"\d{1,4}\.\d{1,4}(?:\.\d{1,4})?")
_VIVADO_VERSION = re.compile(r"20\d\d\.\d(?:\.\d)?")

_FILE_EXTENSIONS = (
    "json|py|sv|svh|v|vh|tcl|xdc|coe|bit|bin|mcs|log|txt|yaml|yml|toml|cfg|"
    "conf|ini|xpr|xci|xcix|dcp|jou|rpt|mem|hex|sh|j2|csv|xml|zip|tar|gz|ko|so"
)
_HOST_SUFFIXES = (
    "local|lan|internal|intranet|home|corp|localdomain|domain|com|net|org|"
    "io|dev|cloud|arpa|edu|gov|mil|us|uk|de|eu|ru|cn"
)
_NAME_KEYWORDS = r"host(?:name)?|user(?:name)?|login|owner|node|machine|computer"
_SERIAL_KEYWORDS = r"serial(?:\s+number)?|s/n|sn|dsn|uuid|guid|asset(?:\s+tag)?"
_HEXCHAR = r"0-9a-f"
_KNOWN_FILES = frozenset(
    {
        "device_context.json",
        "msix_data.json",
        "donor_info.json",
        "build_all.tcl",
        "pcileech_top.sv",
        "pcileech.py",
        "Containerfile",
        "pyproject.toml",
        "vivado.log",
    }
)

# Order matters: broad shapes (quoted paths, URLs, emails, paths, named
# values) run before the narrow hex rules, so a path containing a BDF becomes
# one <path> rather than fragments. Hex rules use explicit lookarounds rather
# than \b because IDs are routinely glued with "_" (pci_0000_03_00_0,
# vendor_10de, VEN_10EC), which \b treats as part of the word.
# The Worker (src/validate.ts) applies the same list; change both together.
_SCRUB_RULES: tuple[tuple[re.Pattern[str], Any], ...] = (
    # The capture mismatch formats its datastore as a JSON string.
    (re.compile(r'( in datastore )"(?:\\.|[^"\\])*(?:"|\\?$)'), r'\1"<path>"'),
    (re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]"), ""),
    (
        re.compile(r"\b[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}:[0-9]{2}\b"),
        "<time>",
    ),
    # These Tcl diagnostics can interpolate arbitrary property values.
    (
        re.compile(
            r"((?:mandatory donor IP (?:override failed|read-back mismatch) on |"
            r"Requester generic binding did not read back: |"
            r"Cannot preserve existing top-level generic: |"
            r"Invalid requester IP boolean \S+: |Unsupported requester User_Clk_Freq: |"
            r"Board PCIe contract changed: \S+ expected=)).*",
            re.I,
        ),
        r"\1<value>",
    ),
    (
        re.compile(r"(\bCONFIG\.[A-Za-z0-9_]+)(?:[ :=,\t].*)", re.I),
        r"\1 <value>",
    ),
    (re.compile(r"\b(option value|values?)\s+'[^']{1,64}'", re.I), r"\1 '<value>'"),
    (re.compile(r"(?<![\w.])(?<![A-Za-z0-9]-)[0-9]{5,10}(?!\w|\.[0-9])"), "<num>"),
    # A quoted span that looks like a file path, spaces and all.
    (
        re.compile(
            rf"(['\"])[^'\"\n]{{0,512}}?(?:[/\\][^'\"\n]{{0,512}}?"
            rf"|\.(?:{_FILE_EXTENSIONS}))\1",
            re.I,
        ),
        r"\1<path>\1",
    ),
    (re.compile(r"\b[a-z][a-z0-9+.-]{0,15}://\S+", re.I), "<url>"),
    (re.compile(r"[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63})+"), "<email>"),
    # An unquoted path with spaces: from the first "/" to the last
    # "/name.ext" on the line ("/home/a/Private Lab/x.sv" is one <path>).
    (
        re.compile(
            rf"(?:(?<![\w./~-])\b[\w.-]+|~|\.{{1,2}})?(?!(?<=\bI)/O(?![\w./-]))/"
            rf"[^'\"\n]{{0,512}}?/[^\s'\"/]+\.(?:{_FILE_EXTENSIONS})\b",
            re.I,
        ),
        "<path>",
    ),
    (
        re.compile(r"(?<![\w./~-])\b(?!I/O(?![\w./-]))[\w.-]+/[^\s'\",:;)\]]+"),
        "<path>",
    ),
    (
        re.compile(r"(?:~|\.{1,2})?(?!(?<=\bI)/O(?![\w./-]))/[^\s'\",:;)\]]+"),
        "<path>",
    ),
    (re.compile(r"\b[A-Za-z]:\\[^'\"\n]*"), "<path>"),
    # Bare file names can carry a user's naming ("alice-capture.json"); keep
    # only the project's own file names, which matter for triage.
    (
        re.compile(rf"(?<![\w<.-])[\w.-]+\.(?:{_FILE_EXTENSIONS})\b", re.I),
        lambda m: m.group(0) if m.group(0) in _KNOWN_FILES else "<file>",
    ),
    # Keyword rules need a real separator and skip placeholders, so running
    # the scrubber twice (client, then Worker) changes nothing.
    (
        re.compile(
            rf"(?<!<)\b({_NAME_KEYWORDS})(\s*[:=]\s*|\s+)(?!<)['\"]?[^\s'\",;)<>]+",
            re.I,
        ),
        r"\1\2<name>",
    ),
    (
        re.compile(
            rf"(?<!<)\b({_SERIAL_KEYWORDS})(\s*[:=#-]\s*|\s+)(?!<)['\"]?[^\s'\",;)<>]+",
            re.I,
        ),
        r"\1\2<id>",
    ),
    (
        re.compile(rf"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:{_HOST_SUFFIXES})\b", re.I),
        "<host>",
    ),
    (re.compile(rf"\bpci:v[{_HEXCHAR}]{{8}}d[{_HEXCHAR}]{{8}}\S*", re.I), "<modalias>"),
    (
        re.compile(
            rf"\b(?:VEN|DEV|VID|PID|SUBSYS|SVID|SSID|REV)_[{_HEXCHAR}]{{2,8}}", re.I
        ),
        "<id>",
    ),
    (
        re.compile(
            rf"(?<![{_HEXCHAR}])(?:[{_HEXCHAR}]{{2}}[:-]){{7}}[{_HEXCHAR}]{{2}}(?![{_HEXCHAR}])",  # noqa: E501
            re.I,
        ),
        "<dsn>",
    ),
    (
        re.compile(
            rf"(?<![{_HEXCHAR}])[{_HEXCHAR}]{{4}}[:_][{_HEXCHAR}]{{2}}[:_][{_HEXCHAR}]{{2}}[._][0-7](?![{_HEXCHAR}])",  # noqa: E501
            re.I,
        ),
        "<bdf>",
    ),
    (
        re.compile(
            rf"(?<![{_HEXCHAR}:])[{_HEXCHAR}]{{2}}:[{_HEXCHAR}]{{2}}\.[0-7](?![{_HEXCHAR}])",  # noqa: E501
            re.I,
        ),
        "<bdf>",
    ),
    (
        re.compile(
            rf"(?<![{_HEXCHAR}])(?:[{_HEXCHAR}]{{2}}[:-]){{5}}[{_HEXCHAR}]{{2}}(?![{_HEXCHAR}])",  # noqa: E501
            re.I,
        ),
        "<mac>",
    ),
    (re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])"), "<ip>"),
    # IPv6, full or "::"-compressed: 3+ groups, or 2+ around a "::".
    (
        re.compile(
            rf"(?<![{_HEXCHAR}:])(?=[{_HEXCHAR}:]*::|(?:[{_HEXCHAR}]{{1,4}}:){{2}}[{_HEXCHAR}])[{_HEXCHAR}]{{0,4}}(?::[{_HEXCHAR}]{{0,4}}){{2,7}}(?![{_HEXCHAR}:])",  # noqa: E501
            re.I,
        ),
        "<ip>",
    ),
    (
        re.compile(
            rf"(?<![{_HEXCHAR}])[{_HEXCHAR}]{{4}}[:_][{_HEXCHAR}]{{4}}(?![{_HEXCHAR}])",
            re.I,
        ),
        "<id>",
    ),
    (re.compile(rf"0x[{_HEXCHAR}]+", re.I), "<hex>"),
    (re.compile(rf"(?<![0-9a-z])[{_HEXCHAR}]{{8,}}(?![0-9a-z])", re.I), "<hex>"),
    # 4-hex-digit tokens with a digit: device/vendor IDs. English words that
    # happen to be hex ("face", "dead") survive.
    (
        re.compile(
            rf"(?<![0-9a-z])(?=[{_HEXCHAR}]{{0,3}}\d)(?!20\d\d\.\d)[{_HEXCHAR}]{{4}}(?![0-9a-z])",
            re.I,
        ),
        "<hex>",
    ),
    # Serial- and model-like tokens: 5+ alphanumerics with a letter and at
    # least two digits (RTL8168, S4EWNX0R123456, GA102). Keeps python3, utf8.
    (
        re.compile(
            r"(?<![A-Za-z0-9])(?=[A-Za-z0-9]*[A-Za-z])(?=(?:[A-Za-z]*\d){2})[A-Za-z0-9]{5,}(?![A-Za-z0-9])"  # noqa: E501
        ),
        "<id>",
    ),
)

_context: dict[str, Any] = {
    "command": "unknown",
    "stage": "startup",
    "board": None,
    "mode": "unknown",
}
_options: dict[str, Any] = {
    "container_mode": "unknown",
    "from_capture": False,
    "templates_only": False,
    "host_collect_only": False,
    "mmio_learning": True,
}
# Datastore location, used only to classify it at report time. Never sent.
_datastore: Optional[Path] = None
_cli_opt_out = False
# The donor's requester capability bits for this build, once Stage 3 starts.
_requester: Optional[dict[str, Any]] = None
_CPL_TIMEOUT_RANGES = {"A", "B", "AB", "BC", "ABC", "BCD", "ABCD"}


def configure(
    *,
    opt_out: bool = False,
    command: Optional[str] = None,
    board: Optional[str] = None,
) -> None:
    """Record the CLI flag and run context once arguments are parsed."""
    global _cli_opt_out
    _cli_opt_out = bool(opt_out)
    if command:
        _context["command"] = command if command in COMMANDS else "unknown"
    if board is not None:
        set_board(board)


def record_options(args: Any) -> None:
    """Keep the build options that matter for triage, as booleans and enums."""
    global _datastore
    mode = (
        "local"
        if getattr(args, "local", False)
        else getattr(args, "container_mode", None)
    )
    from_capture = getattr(args, "from_capture", None)
    _options.update(
        container_mode=mode if mode in CONTAINER_MODES else "unknown",
        from_capture=bool(from_capture),
        templates_only=bool(getattr(args, "templates_only", False)),
        host_collect_only=bool(getattr(args, "host_collect_only", False)),
        mmio_learning=not getattr(args, "no_mmio_learning", False),
    )
    location = from_capture or getattr(args, "datastore", None)
    _datastore = Path(location) if isinstance(location, str) and location else None


def set_stage(stage: str) -> None:
    """Record the pipeline stage a later failure belongs to."""
    _context["stage"] = stage if stage in STAGES else "unknown"


def set_board(board: Optional[str]) -> None:
    """Record the board name, dropping anything outside the allowed shape."""
    _context["board"] = board if board and _BOARD.fullmatch(board) else None


def set_mode(mode: str) -> None:
    """Record whether Stage 2 runs locally, in a container, or on the host."""
    _context["mode"] = mode if mode in MODES else "unknown"


def _requester_summary(policy: Any) -> Optional[dict[str, Any]]:
    """Keep the capability bits the requester gates check, nothing else."""
    if not isinstance(policy, dict):
        return None
    ranges = policy.get("cpl_timeout_ranges")
    disable = policy.get("cpl_timeout_disable_supported")
    tags = policy.get("extended_tag_supported")
    if (
        ranges not in _CPL_TIMEOUT_RANGES
        or type(disable) is not bool
        or type(tags) is not bool
    ):
        return None
    return {
        "cpl_timeout_ranges": ranges,
        "cpl_timeout_disable_supported": disable,
        "extended_tag_supported": tags,
        "startup_qualified": policy.get("startup_qualification") is not None,
    }


def record_requester_policy(path: Path) -> None:
    """Read the staged requester policy so a requester gate failure shows why.

    Stage 2 may have run in a container, so read what it staged rather than
    trusting this process saw it. A build without the requester RTL stages no
    policy, and reports then carry no requester object.
    """
    global _requester
    _requester = _probe(
        lambda: _requester_summary(json.loads(Path(path).read_text("utf-8")))
    )


def _env_setting() -> str:
    return os.environ.get("PCILEECH_TELEMETRY", "").strip().lower()


def is_enabled() -> bool:
    """Return whether anonymous reporting is enabled."""
    if os.environ.get("DO_NOT_TRACK", "").strip().lower() in _TRUTHY:
        return False
    return not _cli_opt_out and _env_setting() not in _FALSY


def _install_id() -> str | None:
    """Read or atomically publish the random ID shared by this install."""
    try:
        if not is_enabled():
            return None
        xdg_config = os.environ.get("XDG_CONFIG_HOME")
        config = Path(xdg_config) if xdg_config else Path.home() / ".config"
        path = config / "pcileechfwgenerator" / "install_id"
        try:
            with path.open("rb") as handle:
                value = handle.read(33)
        except FileNotFoundError:
            created = _make_private_dirs(path.parent)
            value = uuid4().hex.encode("ascii")
            with tempfile.NamedTemporaryFile(dir=path.parent) as handle:
                handle.write(value)
                handle.flush()
                try:
                    os.link(handle.name, path)
                    created.append(path)
                except FileExistsError:
                    with path.open("rb") as existing:
                        value = existing.read(33)
            _give_to_sudo_user(created)
        return value.decode("ascii") if re.fullmatch(rb"[0-9a-f]{32}", value) else None
    except Exception:  # noqa: BLE001 - an unavailable ID never blocks reporting
        return None


def _make_private_dirs(directory: Path) -> list[Path]:
    """Create *directory* and missing parents as 0700; return the ones created."""
    missing: list[Path] = []
    current = directory
    while not current.exists():
        missing.append(current)
        current = current.parent
    created: list[Path] = []
    for path in reversed(missing):
        try:
            path.mkdir(mode=0o700)
            created.append(path)
        except FileExistsError:
            pass
    return created


def _give_to_sudo_user(paths: list[Path]) -> None:
    """Hand files root created in the user's home back to the sudo user.

    The tool runs as ``sudo -E``, which keeps the user's HOME. Root-owned
    ~/.config entries would break later non-sudo runs (and other tools), and
    the same install would report different IDs with and without sudo.
    """
    uid, gid = os.environ.get("SUDO_UID"), os.environ.get("SUDO_GID")
    if not paths or os.geteuid() != 0 or not (uid and gid):
        return
    if not (uid.isdigit() and gid.isdigit()):
        return
    for path in paths:
        try:
            os.chown(path, int(uid), int(gid), follow_symlinks=False)
        except OSError:
            pass


def _duration_bucket(seconds: float) -> str:
    for limit, label in (
        (60, "<1m"),
        (300, "1-5m"),
        (900, "5-15m"),
        (1800, "15-30m"),
        (3600, "30-60m"),
    ):
        if seconds < limit:
            return label
    return "1-2h" if seconds <= 7200 else ">2h"


def _cap(text: str, limit: int = _MAX_MESSAGE) -> str:
    """Cap at ``limit`` UTF-16 code units, which is how the Worker counts."""
    text = text[:limit]
    while len(text.encode("utf-16-le")) > 2 * limit:
        text = text[:-1]
    return text


def scrub_message(text: str) -> str:
    """Replace identifiers, paths and addresses with placeholders; cap length."""
    # One line only: newlines would let a message forge traceback frames.
    text = re.sub(r"\s+", " ", text[:_MAX_SCRUB_INPUT])
    for pattern, replacement in _SCRUB_RULES:
        text = pattern.sub(replacement, text)
    return _cap(text.strip())


def _message(exc: BaseException) -> str:
    """Return the text worth scrubbing; an OSError drops its filename(s)."""
    if isinstance(exc, OSError) and exc.errno is not None:
        return f"[Errno {exc.errno}] {exc.strerror or ''}".strip()
    try:
        return str(exc)
    except Exception:  # noqa: BLE001 - a broken __str__ must not escape
        return "<unprintable>"


def _kind(exc: BaseException) -> str:
    cls = type(exc)
    name = cls.__qualname__
    if cls.__module__ not in ("builtins", "__main__"):
        name = f"{cls.__module__}.{name}"
    # Anything outside the allowlisted shape (dynamic classes, odd modules)
    # collapses to the bare class name, or a sentinel.
    if _KIND.fullmatch(name):
        return name
    return cls.__name__ if _KIND.fullmatch(cls.__name__) else "UnknownError"


def _search_roots() -> list[tuple[Path, str]]:
    """Directories whose files map to importable module names, longest first."""
    roots: list[tuple[Path, str]] = []
    package_dir = Path(__file__).resolve().parent
    roots.append((package_dir, "pcileechfwgenerator"))
    paths = sysconfig.get_paths()
    for key in ("purelib", "platlib", "stdlib", "platstdlib"):
        if paths.get(key):
            roots.append((Path(paths[key]).resolve(), ""))
    for entry in sys.path:
        if entry and entry.endswith(("site-packages", "dist-packages")):
            roots.append((Path(entry).resolve(), ""))
    roots.sort(key=lambda item: len(str(item[0])), reverse=True)
    return roots


def _module_for(filename: str, roots: list[tuple[Path, str]]) -> str:
    """Turn a frame's file into a dotted module name, or a fixed sentinel.

    Never returns any part of a path that isn't an importable module, so
    usernames, checkout locations and datastore directories can't leak.
    """
    if filename.startswith("<"):
        return "<internal>"
    path = Path(filename)
    try:
        path = path.resolve()
    except (OSError, RuntimeError):
        return "<external>"
    for root, prefix in roots:
        try:
            rel = path.relative_to(root)
        except ValueError:
            continue
        parts = list(rel.with_suffix("").parts)
        if parts and parts[-1] == "__init__":
            parts.pop()
        dotted = ".".join(p for p in [prefix, *parts] if p)
        if dotted and _IDENT.fullmatch(dotted):
            return dotted
        return "<external>"
    if path.name == "pcileech.py":
        return "pcileech"
    return "<external>"


def _frames(exc: BaseException) -> list[dict[str, Any]]:
    roots = _search_roots()
    frames = []
    for summary in traceback.extract_tb(exc.__traceback__)[-_MAX_FRAMES:]:
        function = summary.name if _IDENT.fullmatch(summary.name) else "<unknown>"
        line = summary.lineno if isinstance(summary.lineno, int) else 0
        frames.append(
            {
                "module": _module_for(summary.filename, roots),
                "function": function,
                "line": max(0, min(line, 1_000_000)),
            }
        )
    return frames


def _os_release() -> tuple[str, str]:
    try:
        text = Path("/etc/os-release").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return (platform.system().lower() or "unknown", "")
    fields = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            fields[key.strip()] = value.strip().strip("\"'")
    os_id = fields.get("ID", "").lower()
    os_version = fields.get("VERSION_ID", "")
    return (
        os_id if _OS_ID.fullmatch(os_id) else "unknown",
        os_version if _OS_VERSION.fullmatch(os_version) else "",
    )


def _version() -> str:
    try:
        from .__version__ import __version__

        # Drop the local segment ("+gffcc399b6.d20261205"): a commit hash can
        # point at a private fork, and the date marks a dirty tree.
        public = __version__.split("+", 1)[0]
        return public if _VERSION.fullmatch(public) else "unknown"
    except ImportError:
        return "unknown"


def _probe(func: Any, default: Any = None) -> Any:
    """Run one environment probe; a failing probe reports ``default``."""
    try:
        return func()
    except Exception:  # noqa: BLE001 - diagnostics must never raise
        return default


def _install_method() -> str:
    if os.environ.get("PCILEECH_CONTAINER_MODE") == "true":
        return "container"
    if _source_checkout() is not None:
        return "source"
    from importlib.metadata import distribution

    direct_url = distribution("PCILeechFWGenerator").read_text("direct_url.json")
    if direct_url and json.loads(direct_url).get("dir_info", {}).get("editable"):
        return "editable"
    return "pip"


def _source_checkout() -> Optional[Path]:
    """Return the repo root when running from a checkout, else None.

    A wheel also installs pcileech.py next to the package in site-packages,
    so that alone doesn't mean a checkout; the src/ + pyproject.toml layout does.
    """
    package_dir = Path(__file__).resolve().parent
    repo = package_dir.parent
    if package_dir.name == "src" and (repo / "pyproject.toml").is_file():
        return repo
    return None


def _bucket(value: Optional[int], steps: tuple[int, ...]) -> Optional[int]:
    """Round down to a coarse step so exact sizes don't fingerprint a host."""
    if value is None:
        return None
    return max(step for step in steps if step <= max(value, 0))


def _kernel() -> Optional[str]:
    match = _KERNEL.match(platform.release())
    return match.group(0) if match else None


def _container_runtime() -> tuple[str, Optional[str]]:
    for name in ("podman", "docker"):
        exe = shutil.which(name)
        if not exe:
            continue
        result = subprocess.run(  # nosec B603 - fixed argv, no shell
            [exe, "--version"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        match = _TOOL_VERSION.search(result.stdout)
        return name, match.group(0) if match else None
    return "none", None


def _vivado_version() -> Optional[str]:
    """Version of the first Vivado install found, without running Vivado."""
    from .vivado_handling.vivado_utils import (
        _detect_version,
        _iter_candidate_dirs,
        _vivado_executable,
    )

    for root in _iter_candidate_dirs():
        if _vivado_executable(root):
            version = _detect_version(root)
            return version if _VIVADO_VERSION.fullmatch(version) else "unknown"
    return None


def _vivado_license() -> dict[str, Any]:
    """Where Vivado could find a license, as booleans; never paths."""
    from .vivado_handling.vivado_utils import (
        LICENSE_ENV_VARS,
        has_license_files,
        license_dirs,
    )

    dirs = license_dirs()
    sudo_dir = dirs["sudo_user"]
    return {
        "env_set": any(os.environ.get(name, "").strip() for name in LICENSE_ENV_VARS),
        "process_home": has_license_files(dirs["process"]),
        "sudo_user_home": None if sudo_dir is None else has_license_files(sudo_dir),
    }


def _board_count() -> Optional[int]:
    from .device_clone.board_config import list_supported_boards

    return len(list_supported_boards() or [])


def _iommu_enabled() -> bool:
    groups = Path("/sys/kernel/iommu_groups")
    return groups.is_dir() and any(groups.iterdir())


def _mem_gb() -> Optional[int]:
    pages = os.sysconf("SC_PHYS_PAGES")
    page_size = os.sysconf("SC_PAGE_SIZE")
    return (pages * page_size) // _GIB if pages > 0 and page_size > 0 else None


def _environment() -> dict[str, Any]:
    runtime, runtime_version = _probe(_container_runtime, ("none", None))
    return {
        "install": _probe(_install_method, "unknown"),
        "venv": sys.prefix != sys.base_prefix,
        "root": _probe(lambda: os.geteuid() == 0, False),
        "tui_extra": _probe(
            lambda: importlib.util.find_spec("textual") is not None, False
        ),
        "kernel": _probe(_kernel),
        "container_runtime": runtime,
        "container_runtime_version": runtime_version,
        "vivado": _probe(_vivado_version),
        "vivado_license": _probe(_vivado_license),
        "vfio_dev": _probe(lambda: Path("/dev/vfio/vfio").exists(), False),
        "vfio_pci_loaded": _probe(lambda: Path("/sys/module/vfio_pci").is_dir(), False),
        "iommu_enabled": _probe(_iommu_enabled, False),
        "boards": _probe(_board_count),
        "disk_free_gb": _bucket(
            _probe(lambda: shutil.disk_usage(Path.cwd()).free // _GIB),
            _DISK_BUCKETS_GB,
        ),
        "mem_gb": _bucket(_probe(_mem_gb), _MEM_BUCKETS_GB),
    }


# Directory names common enough to say nothing about the user. Any other path
# component is sent as "<dir>"; a home directory (/home/<user>, /Users/<user>)
# becomes "~". The Worker enforces the same list; change both together.
SAFE_PATH_PARTS = frozenset(
    {
        "bin",
        "build",
        "code",
        "Desktop",
        "dev",
        "dist",
        "dist-packages",
        "Documents",
        "Downloads",
        "env",
        "etc",
        "git",
        "github",
        "home",
        "lib",
        "lib64",
        "local",
        "media",
        "mnt",
        "opt",
        "output",
        "PCILeechFWGenerator",
        "pcileech",
        "pcileech.py",
        "pcileech_datastore",
        "pcileechfwgenerator",
        "projects",
        "repos",
        "root",
        "sbin",
        "share",
        "site-packages",
        "snap",
        "src",
        "srv",
        "tmp",
        "tools",
        "usr",
        "var",
        "venv",
        ".venv",
        ".pcileech-venv",
        "voltcyclone-fpga",
        "voltcyclone_fpga",
        "work",
        "workspace",
        "Xilinx",
        "Vivado",
    }
)
_SAFE_LOWER = frozenset(part.lower() for part in SAFE_PATH_PARTS)
_SAFE_PART_PATTERN = re.compile(r"python(?:3(?:\.\d{1,2})?)?|20\d\d\.\d(?:\.\d)?")
_HOME_ROOTS = ("home", "Users")
_MAX_PATH_PARTS = 16
ENTRY_POINTS = frozenset(
    {
        "pcileech",
        "pcileech-build",
        "pcileech-generate",
        "pcileech-tui",
        "pcileech.py",
        "pcileech_main.py",
        "__main__.py",
    }
)


def redact_path(path: Any) -> Optional[str]:
    """Reduce a path to its shape: '~', common directory names, '<dir>'."""
    if path in (None, ""):
        return None
    parts = Path(os.path.abspath(str(path))).parts[1:]
    out: list[str] = []
    if len(parts) >= 2 and parts[0] in _HOME_ROOTS:
        out.append("~")
        parts = parts[2:]
    else:
        out.append("")
    for part in parts[:_MAX_PATH_PARTS]:
        safe = part.lower() in _SAFE_LOWER or _SAFE_PART_PATTERN.fullmatch(part)
        out.append(part if safe else "<dir>")
    if len(parts) > _MAX_PATH_PARTS:
        out.append("...")
    return "/".join(out) or "/"


def _entry_point() -> str:
    name = Path(sys.argv[0]).name if sys.argv and sys.argv[0] else ""
    if name == "-c":
        return "-c"
    return name if name in ENTRY_POINTS else "<other>"


def _checkout_has_git() -> Optional[bool]:
    """For source runs: False flags a ZIP download (no submodule pin)."""
    repo = _source_checkout()
    return None if repo is None else (repo / ".git").exists()


def _paths() -> dict[str, Any]:
    return {
        "cwd": _probe(lambda: redact_path(Path.cwd())),
        "package": _probe(lambda: redact_path(Path(__file__).resolve().parent)),
        "python": _probe(lambda: redact_path(sys.executable)),
        "entry": _probe(_entry_point, "<other>"),
        "sudo": "SUDO_USER" in os.environ,
        "checkout_git": _probe(_checkout_has_git),
    }


def _datastore_state() -> str:
    if _datastore is None:
        return "unknown"
    if not _datastore.is_dir():
        return "absent"
    if (_datastore / "device_context.json").is_file():
        return "has_context"
    return "partial" if any(_datastore.iterdir()) else "empty"


def _known_board() -> Optional[str]:
    """Send the board only if it's one we ship; --board is free text."""
    board = _context["board"]
    if board is None:
        return None
    from .device_clone.board_config import list_supported_boards

    return board if board in set(list_supported_boards() or []) else None


_VIVADO_PART = re.compile(r"x[a-z0-9-]{4,40}")
_VIVADO_GATES = {
    "timing",
    "clock_coverage",
    "drc",
    "cdc",
    "bus_skew",
    "pcie_contract",
    "msix_layout",
    "donor_ip_override",
    "requester",
    "ip_import",
    "other",
}


def _visible_cause(exc: BaseException) -> BaseException | None:
    return exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)


def _bounded_int(value: Any, low: int, high: int) -> int | None:
    return value if type(value) is int and low <= value <= high else None


def _clamp_count(value: Any, high: int, low: int = 0) -> int:
    return min(high, max(low, value)) if type(value) is int else low


def _clamp_float(value: Any, low: float, high: float) -> float | None:
    if type(value) is int or (type(value) is float and math.isfinite(value)):
        return float(min(high, max(low, value)))
    return None


def _vivado_report(
    exc: BaseException | None, diagnostics: VivadoDiagnostics | None = None
) -> dict[str, Any] | None:
    from .vivado_handling.vivado_diagnostics import MESSAGE_ID, STEPS, VivadoDiagnostics
    from .vivado_handling.vivado_error_reporter import VivadoErrorType

    seen = set()
    while diagnostics is None and exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        diagnostics = getattr(exc, "vivado_diagnostics", None)
        if isinstance(diagnostics, VivadoDiagnostics):
            break
        diagnostics = None
        exc = _visible_cause(exc)
    if diagnostics is None:
        return None

    categories = {category.value for category in VivadoErrorType}

    def message_id(value):
        return value if isinstance(value, str) and MESSAGE_ID.fullmatch(value) else None

    counts = sorted(
        (
            (key, value)
            for key, value in diagnostics.message_ids.items()
            if message_id(key) and type(value) is int
        ),
        key=lambda item: item[1],
        reverse=True,
    )
    gate = diagnostics.gate if diagnostics.gate in _VIVADO_GATES else None
    timing = None
    if diagnostics.timing is not None:
        wns = _clamp_float(diagnostics.timing.get("wns_ns"), -1000, 1000)
        tns = _clamp_float(diagnostics.timing.get("tns_ns"), -10000000, 0)
        endpoints = diagnostics.timing.get("failing_endpoints")
        if wns is not None and tns is not None and type(endpoints) is int:
            timing = {
                "wns_ns": wns,
                "tns_ns": tns,
                "failing_endpoints": _clamp_count(endpoints, 10000000),
            }
            clocks = _timing_clocks(diagnostics.timing.get("clocks"))
            if clocks:
                # Optional: added in 0.24.3, and the Worker accepts reports
                # without it.
                timing["clocks"] = clocks
    utilization = None
    if diagnostics.utilization is not None:
        utilization = {
            key: _clamp_float(diagnostics.utilization.get(key), 0, 1000)
            for key in ("lut_pct", "ff_pct", "bram_pct", "dsp_pct")
        }
    report = {
        "exit_code": _bounded_int(diagnostics.exit_code, -1, 255),
        "timed_out": diagnostics.timed_out is True,
        "last_step": (
            diagnostics.last_step if diagnostics.last_step in STEPS else "unknown"
        ),
        "gate": gate,
        "gate_message": (
            scrub_message(diagnostics.gate_message)
            if gate and isinstance(diagnostics.gate_message, str)
            else None
        ),
        "error_count": _clamp_count(diagnostics.error_count, 100000),
        "critical_warning_count": _clamp_count(
            diagnostics.critical_warning_count, 100000
        ),
        "warning_count": _clamp_count(diagnostics.warning_count, 100000),
        "message_ids": {
            key: _clamp_count(value, 100000, 1) for key, value in counts[:20]
        },
        "errors": [
            {
                "id": message_id(error.id),
                "category": (
                    error.category if error.category in categories else "unknown"
                ),
                "message": scrub_message(re.sub(r"^\[[^\]]+\]\s*", "", error.message)),
            }
            for error in diagnostics.errors[:5]
        ],
        "part": (
            diagnostics.part
            if isinstance(diagnostics.part, str)
            and _VIVADO_PART.fullmatch(diagnostics.part)
            else None
        ),
        "jobs": _bounded_int(diagnostics.jobs, 1, 256),
        "timing": timing,
        "utilization": utilization,
    }
    cdc = _vivado_cdc(diagnostics.cdc)
    if cdc is not None:
        # Optional: added in 0.24.3, and the Worker accepts reports without it.
        report["cdc"] = cdc
    return report


def _timing_clocks(value: Any) -> list[dict[str, Any]]:
    """Re-check per-clock slack: known clock names and bounded numbers only."""
    from .vivado_handling.vivado_diagnostics import CLOCK_NAME, MAX_TIMING_CLOCKS

    if not isinstance(value, list):
        return []
    clocks = []
    for entry in value[:MAX_TIMING_CLOCKS]:
        if not isinstance(entry, dict):
            continue
        name = entry.get("clock")
        if not isinstance(name, str) or not CLOCK_NAME.fullmatch(name):
            continue
        clocks.append(
            {
                "clock": name,
                **{
                    key: _clamp_float(entry.get(key), -1000, 1000)
                    for key in ("wns_ns", "whs_ns", "wpws_ns")
                },
            }
        )
    return clocks


def _vivado_cdc(value: Any) -> dict[str, Any] | None:
    """Re-check the CDC summary: rule IDs, counts and clock names only."""
    from .vivado_handling.vivado_diagnostics import (
        CDC_CLOCK,
        CDC_RULE,
        MAX_CDC_CLOCK_PAIRS,
        MAX_CDC_RULES,
    )

    if not isinstance(value, dict) or not isinstance(value.get("rules"), dict):
        return None
    rules = {
        rule: _clamp_count(count, 10000000, 1)
        for rule, count in list(value["rules"].items())[:MAX_CDC_RULES]
        if isinstance(rule, str) and CDC_RULE.fullmatch(rule) and type(count) is int
    }
    if not rules:
        return None
    pairs = []
    for pair in value.get("clock_pairs") or []:
        if len(pairs) == MAX_CDC_CLOCK_PAIRS:
            break
        if not isinstance(pair, dict):
            continue
        src, dst, ids = pair.get("from"), pair.get("to"), pair.get("rules")
        if not (
            isinstance(src, str)
            and isinstance(dst, str)
            and CDC_CLOCK.fullmatch(src)
            and CDC_CLOCK.fullmatch(dst)
            and isinstance(ids, list)
        ):
            continue
        ids = sorted(
            {i for i in ids if isinstance(i, str) and CDC_RULE.fullmatch(i)}
        )[:MAX_CDC_RULES]
        if ids:
            pairs.append(
                {
                    "from": src,
                    "to": dst,
                    "rules": ids,
                    "excepted": pair.get("excepted") is True,
                }
            )
    return {"rules": rules, "clock_pairs": pairs}


def _report_context() -> dict[str, Any]:
    os_id, os_version = _os_release()
    arch = platform.machine()
    # Optional: added in 0.24.8, and the Worker accepts reports without it.
    requester = {"requester": dict(_requester)} if _requester else {}
    return {
        **requester,
        "schema": SCHEMA_VERSION,
        "install_id": _install_id(),
        "version": _version(),
        "python": f"{sys.version_info.major}.{sys.version_info.minor}",
        "os_id": os_id,
        "os_version": os_version,
        "arch": arch if _ARCH.fullmatch(arch) else "unknown",
        "command": _context["command"],
        "stage": _context["stage"],
        "board": _probe(_known_board),
        "mode": _context["mode"],
        "in_container": os.environ.get("PCILEECH_CONTAINER_MODE") == "true",
        "env": _environment(),
        "paths": _paths(),
        "options": {**_options, "datastore": _probe(_datastore_state, "unknown")},
    }


def build_report(exc: BaseException) -> dict[str, Any]:
    """Assemble the allowlisted report from the exception and local probes."""
    # "raise ... from None" hides context that may contain donor values.
    cause = _visible_cause(exc)
    report = _report_context()
    report.update(
        kind="error", outcome=None, vivado=_probe(lambda: _vivado_report(exc))
    )
    report["error"] = {
        "kind": _kind(exc),
        "cause_kind": _kind(cause) if cause is not None else None,
        "message": scrub_message(_message(exc)),
        "cause_message": (
            scrub_message(_message(cause)) if cause is not None else None
        ),
        "frames": _frames(exc),
    }
    return report


def _build_success_report(
    final_stage: str, duration_seconds: float, diagnostics: VivadoDiagnostics | None
) -> dict[str, Any]:
    if final_stage not in {"collect", "template", "vivado"}:
        raise ValueError("Invalid final build stage")
    return {
        **_report_context(),
        "command": "build",
        "stage": final_stage,
        "kind": "success",
        "error": None,
        "vivado": _probe(lambda: _vivado_report(None, diagnostics)),
        "outcome": {
            "final_stage": final_stage,
            "duration_bucket": _duration_bucket(duration_seconds),
        },
    }


def _endpoint() -> Optional[str]:
    url = os.environ.get("PCILEECH_TELEMETRY_URL", DEFAULT_ENDPOINT)
    # https only: the report crosses the internet, and urllib would also
    # follow file:// or ftp:// if handed one.
    return url if url.startswith("https://") else None


def _send(report: dict[str, Any]) -> Optional[str]:
    url = _endpoint()
    if url is None:
        return None
    body = json.dumps(report, separators=(",", ":")).encode("utf-8")
    request = urllib.request.Request(  # noqa: S310 - scheme checked above
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "User-Agent": f"pcileechfwgenerator/{report['version']}",
        },
    )
    # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected
    with urllib.request.urlopen(  # nosec B310 - https enforced in _endpoint
        request, timeout=_TIMEOUT_SECONDS
    ) as response:
        if response.status != 202:
            return None
        payload = json.loads(response.read(4096) or b"{}")
    report_id = payload.get("id") if isinstance(payload, dict) else None
    return report_id if isinstance(report_id, str) and len(report_id) <= 64 else None


def _send_with_deadline(
    build: Callable[[], dict[str, Any]],
    deadline: Optional[float] = None,
) -> tuple[Optional[str], str]:
    """Build and send the report on a daemon thread; stop after *deadline* seconds.

    *deadline* defaults to _DEADLINE_SECONDS, read at call time.

    Building is inside the deadline too: its probes touch disks and run
    podman/vivado, any of which can hang.

    Returns (report_id, failure_kind). A hung send is abandoned, not joined:
    the daemon thread dies with the process.
    """
    outcome: dict[str, Any] = {}

    def run() -> None:
        try:
            outcome["id"] = _send(build())
        except Exception as error:  # noqa: BLE001 - reported as a kind only
            outcome["failure"] = type(error).__name__

    worker = threading.Thread(target=run, name="pcileech-report", daemon=True)
    worker.start()
    worker.join(_DEADLINE_SECONDS if deadline is None else deadline)
    if worker.is_alive():
        return None, "timeout"
    if "failure" in outcome:
        return None, outcome["failure"]
    return outcome.get("id"), "" if outcome.get("id") else "rejected"


def _log_quietly(log: Any, message: str) -> None:
    """Log without letting a broken handler escape into the caller."""
    try:
        log(logger, message, prefix="REPORT")
    except Exception:  # noqa: BLE001 - must never mask the real error
        pass


def report_exception(exc: BaseException) -> Optional[str]:
    """Report ``exc`` when enabled; return the report ID if sent.

    Never raises (Ctrl-C during the send included): a reporting failure must
    not mask the original error, and the send gives up after a few seconds.
    """
    if isinstance(exc, (KeyboardInterrupt, SystemExit)):
        return None
    try:
        report_id, failure = _submit(lambda: build_report(exc))
        if report_id:
            _log_quietly(
                log_debug_safe,
                safe_format(
                    "Error report sent. Quote this ID when asking for help: {id}",
                    id=report_id,
                ),
            )
        elif failure:
            _log_quietly(
                log_debug_safe,
                safe_format("Could not send error report ({kind})", kind=failure),
            )
        return report_id
    except KeyboardInterrupt:
        return None
    except Exception as error:  # noqa: BLE001 - must never mask the real error
        _log_quietly(
            log_debug_safe,
            safe_format(
                "Could not send error report ({kind})", kind=type(error).__name__
            ),
        )
        return None


def _submit(
    build: Callable[[], dict[str, Any]], deadline: Optional[float] = None
) -> tuple[Optional[str], str]:
    if not is_enabled():
        return None, ""
    if _env_setting() == "preview":
        print(json.dumps(build(), indent=2), file=sys.stderr)
        return None, ""
    return _send_with_deadline(build, deadline)


def report_success(
    final_stage: str,
    duration_seconds: float,
    diagnostics: VivadoDiagnostics | None = None,
) -> Optional[str]:
    """Report a completed build, without affecting the build result."""
    try:
        report_id, _ = _submit(
            lambda: _build_success_report(final_stage, duration_seconds, diagnostics),
            _SUCCESS_DEADLINE_SECONDS,
        )
        return report_id
    except BaseException:
        return None
