"""Paths and small helpers shared by everything else."""
import contextlib
import fcntl
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

RULES = Path("/etc/safe-upgrade/rules.json")
STATE = Path("/var/lib/safe-upgrade")
STATUS = STATE / "status.json"        # what the screen, pop-up and bots read
AGES = STATE / "ages.json"            # when each version was published or first seen
HISTORY = STATE / "history.jsonl"     # who did what, when and why
LISTS = Path("/var/lib/apt/lists")
UNATTENDED = Path("/etc/apt/apt.conf.d/52safe-upgrade")
LOCK = Path("/run/safe-upgrade.lock")
TIMER = Path("/etc/systemd/system/safe-upgrade.timer")

AUTO, ASK, NEVER = "auto", "ask", "never"
LABEL = {AUTO: "Auto Update", ASK: "Ask me", NEVER: "Ignore"}
DAY = 86400
ENV = {**os.environ, "LC_ALL": "C", "LANGUAGE": "C"}


class Problem(Exception):
    """Something the owner should be told about, in words they can use."""


def run(*cmd, check=True):
    p = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", env=ENV)
    if check and p.returncode:
        raise Problem(f"'{' '.join(cmd[:3])}' failed: {(p.stderr or p.stdout).strip()[-300:]}")
    return p.stdout


def read_json(path, default):
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, type(default)) else default
    except (OSError, ValueError):
        return default


def write_text(path, text):
    """Replaces the file in one step, so a reader never sees half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(name, 0o644)
    os.replace(name, path)


def write_json(path, data):
    write_text(path, json.dumps(data, indent=1))


@contextlib.contextmanager
def hold(path, wait):
    """One program at a time. Only root can open the file, so nobody else can
    block it."""
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        os.fchmod(fd, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            raise Problem("safe-upgrade is already running. Try again when it's done.") from None
        yield
    finally:
        os.close(fd)


def short(version):
    """1:8.18.0-1ubuntu2.9 -> 8.18.0, and 0+git.90575829 -> git.90575829"""
    version = version.split(":", 1)[-1]
    first, *rest = re.split(r"[-+~]", version)
    return first if first != "0" or not rest else rest[0]


def host(url):
    return re.sub(r"^[a-z+]+:/*", "", url).split("/")[0]


def plural(n, one, many=None):
    return f"{n} {one if n == 1 else many or one + 's'}"


def clean(text):
    """Text from packages or bots, made safe to print in a terminal."""
    return "".join(c if c.isprintable() else " " for c in str(text)).strip()
