"""How often updates go in by themselves."""
import random
import subprocess

from .common import TIMER, Problem, write_text

DAILY, WEEKLY, OFF = "daily", "weekly", "off"
TEXT = {DAILY: "every day", WEEKLY: "every week", OFF: "never by itself"}
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def timer(every):
    """A time of this computer's own, so there is no moment when everyone who
    uses this is known to be updating, or known to be behind."""
    day = f"{random.choice(DAYS)} " if every == WEEKLY else ""
    at = f"{random.randrange(24):02}:{random.randrange(60):02}"
    return f"""# Written by safe-upgrade. Change it with: sudo safe-upgrade schedule
[Unit]
Description=Install updates that are ready

[Timer]
OnCalendar={day}*-*-* {at}
RandomizedDelaySec=1h
# If the computer was off, run when it is next on.
Persistent=true

[Install]
WantedBy=timers.target
"""


def systemctl(*args):
    try:
        return subprocess.run(["systemctl", *args], capture_output=True).returncode == 0
    except OSError:
        return False


def apply(every):
    if every not in TEXT:
        raise Problem("Choose daily, weekly or off.")
    if every == OFF:
        systemctl("disable", "--now", "safe-upgrade.timer")
        TIMER.unlink(missing_ok=True)
        systemctl("daemon-reload")
        return
    write_text(TIMER, timer(every))
    systemctl("daemon-reload")
    if not (systemctl("enable", "safe-upgrade.timer") and systemctl("restart", "safe-upgrade.timer")):
        TIMER.unlink(missing_ok=True)
        raise Problem("The schedule couldn't be set, so nothing installs by itself. You can still update by hand.")
