"""Letting an AI agent manage updates, one careful question at a time."""
import grp
import os
import pwd
import re
import select
import shutil
import subprocess
import sys
import tempfile
import termios
import tty
from pathlib import Path

from .common import NEVER, Problem, clean
from .rules import OWNER, editing, log

SUDOERS = Path("/etc/sudoers.d/safe-upgrade-bot")
PROGRAM = "/usr/local/bin/safe-upgrade-bot"
NAME = re.compile(r"[a-z_][a-z0-9_-]{0,30}")

INTRO = """
Let a bot manage your updates

  It can      change settings, install updates that are waiting,
              and rush in an urgent one
  It can't    touch anything you locked, add or remove software,
              or do anything else as admin

Everything it does is listed under History, with its reason.
Press Esc at any question to stop. Nothing changes until the last one.
"""


def allowed_now():
    """The account that has access, or None."""
    try:
        m = re.search(r"^(\S+) ALL=", SUDOERS.read_text(), re.M)
        return m[1] if m else None
    except OSError:
        return None


def warnings(user):
    """What someone should know before using this account, or an empty list."""
    account, found = pwd.getpwnam(user), []
    listed = subprocess.run(["sudo", "-n", "-l", "-U", user], capture_output=True, text=True).stdout
    if account.pw_uid == 0 or re.search(r"NOPASSWD:\s*ALL\b", listed):
        found.append(f"{user} can do anything as admin without a password. A bot there could undo your locks, "
                     "so they would only be a suggestion.")
    elif any(user in g.gr_mem for g in grp.getgrall() if g.gr_name in ("sudo", "admin", "wheel")):
        found.append(f"{user} is an admin account. Your locks still hold, but if the bot gets hacked, it could "
                     "trick you into typing your password. An account of its own is safer.")
    return found


def grant(user):
    if not NAME.fullmatch(user):
        raise Problem("That account name won't work here.")
    if not shutil.which("visudo"):
        raise Problem("This needs sudo to be installed.")
    new = SUDOERS.with_name(".safe-upgrade-bot.new")
    with tempfile.NamedTemporaryFile("w") as f:
        f.write(f"# Lets bots running as {user} use this one program without a password.\n"
                f"# Made by safe-upgrade. To undo: sudo safe-upgrade allow-bot --off\n"
                f"{user} ALL=(root) NOPASSWD: {PROGRAM}\n")
        f.flush()
        if subprocess.run(["visudo", "-cf", f.name], capture_output=True).returncode:
            raise Problem("sudo didn't accept the new rule, so nothing was changed.")
        shutil.copyfile(f.name, new)
    os.chmod(new, 0o440)
    os.replace(new, SUDOERS)
    log(OWNER, "allowed", name=f"bots running as {user}")


def make_account(name):
    """An ordinary account without a password or admin rights. Nobody can log in
    to it; only an admin can start something as it."""
    p = subprocess.run(["/usr/sbin/useradd", "--create-home", "--shell", "/bin/bash", "--comment", "Update bot", name],
                       capture_output=True, text=True)
    if p.returncode:
        raise Problem(f"Couldn't make the account: {clean(p.stderr)[-200:]}")


def turn_off():
    user = allowed_now()
    if user:
        log(OWNER, "turned off", name=f"bot access for {user}")
    SUDOERS.unlink(missing_ok=True)
    print("Bots can't change or install anything any more.")
    if user and pwd_exists(user) and pwd.getpwnam(user).pw_gecos.startswith("Update bot"):
        print(f"The account {user} is still there. To delete it and its files: sudo deluser --remove-home {user}")


def pwd_exists(name):
    try:
        return bool(pwd.getpwnam(name))
    except KeyError:
        return False


def give_to(user):
    """The short way, for someone who already knows which account."""
    if not pwd_exists(user):
        raise Problem(f"There is no account called '{clean(user)}'. "
                      "To make one, run this without a name: sudo safe-upgrade allow-bot")
    grant(user)
    for w in warnings(user):
        print(f"Careful: {w}\n")
    how_to_use(user)


def how_to_use(user):
    print(f"Done. Bots running as {user} can manage updates now.\n\n"
          f"  Tell your bot to run:       safe-upgrade-bot guide\n"
          f"  To start your bot as {user}:\n"
          f"                              sudo -iu {user} YOUR-BOT-COMMAND\n"
          f"  To take the access back:    sudo safe-upgrade allow-bot --off")


def stop():
    print()
    raise Problem("Stopped. Nothing was changed.")


def read_line():
    """One line from the keyboard, where Esc stops everything."""
    if not sys.stdin.isatty():
        return input()
    fd = sys.stdin.fileno()
    before, text = termios.tcgetattr(fd), ""
    try:
        tty.setcbreak(fd)
        while True:
            c = os.read(fd, 1)
            if c == b"\x1b":
                # An arrow key also starts with Esc, but more follows at once.
                if not select.select([fd], [], [], 0.05)[0]:
                    stop()
                while select.select([fd], [], [], 0.01)[0]:
                    os.read(fd, 1)
            elif c in (b"", b"\x04"):
                stop()
            elif c in (b"\r", b"\n"):
                print()
                return text
            elif c in (b"\x7f", b"\x08"):
                if text:
                    text = text[:-1]
                    print("\b \b", end="", flush=True)
            elif 32 <= c[0] < 127:
                text += c.decode()
                print(c.decode(), end="", flush=True)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, before)


def ask(question, default=""):
    print(question, end="", flush=True)
    try:
        return read_line().strip() or default
    except (EOFError, KeyboardInterrupt):
        stop()


def yes(question, default):
    hint = "[Y/n]" if default else "[y/N]"
    while True:
        answer = ask(f"{question} {hint} ").lower()
        if answer in ("", "y", "yes", "n", "no"):
            return default if not answer else answer[0] == "y"
        print("Please type y or n.")


def people():
    return [p.pw_name for p in pwd.getpwall()
            if 1000 <= p.pw_uid < 60000 and NAME.fullmatch(p.pw_name) and not p.pw_shell.endswith(("nologin", "false"))]


def pick_existing():
    names = people()
    if not names:
        raise Problem("There is no ordinary account here yet. Choose 1 to make one.")
    print("\nWhich one?")
    for i, name in enumerate(names, 1):
        print(f"  {i}  {name}")
    while True:
        answer = ask("> ")
        if answer.isdigit() and 1 <= int(answer) <= len(names):
            return names[int(answer) - 1]
        if answer in names:
            return answer
        print("Type one of the numbers above, or press Esc to stop.")


def pick_new():
    while True:
        name = ask("\nWhat should it be called? Press Enter for updatebot: ", "updatebot").lower()
        if not NAME.fullmatch(name):
            print("Use small letters, numbers and dashes, starting with a letter.")
        elif pwd_exists(name):
            print(f"There is already an account called {name}. Pick another name, or press Esc to stop.")
        else:
            return name


def guided():
    """Nothing changes until the last question is answered with yes."""
    print(INTRO)
    if now := allowed_now():
        print(f"Right now, bots running as {now} can do this.\n"
              "  1  Leave it like that\n"
              "  2  Give it to another account instead\n"
              "  3  Turn it off")
        while (choice := ask("> ", "1")) not in ("1", "2", "3"):
            print("Type 1, 2 or 3.")
        if choice == "1":
            print("Nothing was changed.")
            return
        if choice == "3":
            turn_off()
            return
        print()
    print("Which account will the bot use?\n"
          "  1  A new one, just for the bot (recommended)\n"
          "  2  One that is already on this computer\n"
          "  3  None, stop here")
    while (choice := ask("> ", "1")) not in ("1", "2", "3"):
        print("Type 1, 2 or 3.")
    if choice == "3":
        print("Nothing was changed.")
        return
    new = choice == "1"
    user = pick_new() if new else pick_existing()
    if not new:
        for w in warnings(user):
            print(f"\nCareful: {w}")

    from .views import current
    status, _, rows, _ = current()
    never = [r for r in rows if r["setting"] == NEVER and not r["locked"]]
    lock = False
    if never:
        names = ", ".join(clean(r["name"]) for r in never[:4]) + (f" and {len(never) - 4} more" if len(never) > 4 else "")
        print(f"\nThese are set to Ignore: {names}.")
        lock = yes("Lock them, so the bot can't change that?", True)

    print("\nThis will:")
    if new:
        print(f"  - make an account called {user}, without a password or admin rights")
    print(f"  - let {user} use safe-upgrade-bot without a password, and nothing else as admin")
    if lock:
        print(f"  - lock {len(never)} item{'s' * (len(never) > 1)}")
    if not yes("Go ahead?", new):
        print("Nothing was changed.")
        return
    if new:
        make_account(user)
    grant(user)
    if lock:
        with editing() as rules:
            for r in never:
                rules.lock(r["id"], r["name"], True)
    print()
    how_to_use(user)
    if new:
        print(f"\nOne more thing: {user} is a new, empty account, and it can't look into yours.\n"
              "A bot you already use won't be there. Install it again as that account, and log in or\n"
              f"add its API key there once. To open a terminal as {user}:  sudo -iu {user}")
