"""The commands."""
import argparse
import json
import os
import pwd
import sys
from pathlib import Path

from . import VERSION
from .common import LABEL, Problem, clean, plural
from .rules import AUTOMATIC, OWNER, Rules, editing, find, log, parse_setting, valid_actor

ABOUT = """Update Ubuntu, but on your terms.

Run it without anything to open the screen."""


def need_root():
    if os.geteuid() != 0:
        raise Problem("This needs sudo.")


def parser(bot):
    p = argparse.ArgumentParser(prog="safe-upgrade-bot" if bot else "safe-upgrade", description=ABOUT,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"safe-upgrade {VERSION}")
    sub = p.add_subparsers(dest="command", metavar="command", required=bot)

    def add(name, help_text=None, **kw):
        return sub.add_parser(name, **({"help": help_text} if help_text else {}), **kw)

    c = add("list", "show everything and its setting")
    c.add_argument("--json", action="store_true", help="for programs and bots")
    c.add_argument("--all", action="store_true", help="include what is inside Everything else")
    c = add("log", "show who changed or updated what, and why")
    c.add_argument("--json", action="store_true")
    c = add("set", "change a setting: safe-upgrade set blender ask")
    c.add_argument("name")
    c.add_argument("setting", help="auto, ask or ignore")
    c.add_argument("--why", default="", help="a note about the reason")
    c = add("install", "update something now: safe-upgrade install blender")
    c.add_argument("names", nargs="+", metavar="name")
    c.add_argument("--now", action="store_true", help="don't wait until it is old enough")
    c.add_argument("--why", default="", help="a note about the reason")
    add("check", "only look for updates")
    add("guide", "explain this program to a bot")
    if bot:
        for name in ("set", "install"):
            sub.choices[name].add_argument("--by", default="bot", help="your name, for the log")
        return p
    for name, text in (("lock", "stop bots from changing something"), ("unlock", "allow it again")):
        add(name, text).add_argument("name")
    c = add("wait", "how old an update must be, in hours: safe-upgrade wait 48")
    c.add_argument("hours", type=float)
    c = add("schedule", "how often updates go in by themselves")
    c.add_argument("every", nargs="?", choices=["daily", "weekly", "off"])
    c.add_argument("--quiet", action="store_true", help=argparse.SUPPRESS)
    c = add("popups", "turn the pop-ups on or off")
    c.add_argument("choice", choices=["on", "off"])
    c = add("project", "add something from GitHub: safe-upgrade project add")
    c.add_argument("action", choices=["add", "remove"])
    c.add_argument("address", nargs="?", help="like https://github.com/owner/name, or its name to remove it")
    c.add_argument("--name", help="what to call it")
    c.add_argument("--folder", help="where it is on this computer, if it is a git folder")
    c.add_argument("--run", help="the command that updates it; use $VERSION, the version that was checked")
    c.add_argument("--user", help="the account that runs the command (default: you)")
    c.add_argument("--have", help="the version you have now, if there is no folder")
    c = add("allow-bot", "let an AI agent manage updates; asks what it needs")
    c.add_argument("user", nargs="?", help="the account it runs as, if you already know")
    c.add_argument("--off", action="store_true", help="stop allowing it")
    add("run", "update everything on Auto Update that's ready").add_argument(
        "--automatic", action="store_true", help=argparse.SUPPRESS)
    sub.choices["install"].add_argument("--now-only", action="append", default=[], help=argparse.SUPPRESS)
    for hidden in ("login", "notify", "apply"):
        add(hidden)
    return p


def confirm_removal(removed, installed):
    """A different word than 'y', so a habit can't remove anything."""
    print(f"\nThis would install: {', '.join(clean(n) for n in installed)}")
    print(f"and REMOVE: {', '.join(clean(n) for n in removed)}")
    try:
        return input("Type 'remove' to go ahead: ").strip().lower() == "remove"
    except EOFError:
        return False


def change(name, setting, by, why):
    from .engine import share_never
    from .views import current
    with editing() as rules:
        status, _, rows, _ = current()
        if not status:
            raise Problem("Nothing checked yet. Run: sudo safe-upgrade check")
        item_id, label = find(name, status)
        row = next((r for r in rows if r["id"] == item_id), None)
        if row and row["setting"] is None:
            raise Problem(f"{label} was installed by hand from a file, so there is nothing to set.")
        inside = item_id.startswith("src:") and item_id[4:] in status["projects"]
        rest = next((r["setting"] for r in rows if r["id"] == "rest"), "auto")
        before, recommended = (row["setting"], row["recommended"]) if row else (rest, "auto")
        rules.change(item_id, label, before, setting, by, clean(why), recommended, inside)
    share_never()
    print(f"{label}: {LABEL[before]} -> {LABEL[setting]}")


def apply(data):
    """Saves what was changed on the screen, all of it or nothing."""
    from .engine import share_never
    from .views import current
    edits = json.loads(data)
    with editing() as rules:
        status, _, rows, _ = current()
        by_id = {r["id"]: r for r in rows}
        for item_id in edits["items"]:
            if item_id not in by_id and not (item_id.startswith("src:") and item_id[4:] in status["projects"]):
                raise Problem(f"'{clean(item_id)}' is not on the list any more.")
        for item_id, edit in edits["items"].items():
            row = by_id.get(item_id)
            name = row["name"] if row else item_id[4:]
            if "setting" in edit:
                rules.change(item_id, name, row["setting"] if row else "auto", parse_setting(edit["setting"]))
            if "locked" in edit:
                rules.lock(item_id, name, bool(edit["locked"]))
        if edits.get("wait_hours") is not None:
            rules.wait_hours = check_hours(float(edits["wait_hours"]))
        if edits.get("every"):
            from . import schedule
            schedule.apply(edits["every"])
            rules.every = edits["every"]
    share_never()


def check_hours(hours):
    if not 0 <= hours <= 8760:
        raise Problem("The waiting time must be between 0 and 8760 hours.")
    return hours


def project(args):
    """Adds or removes a project. Asks for whatever wasn't given."""
    from . import projects
    from .engine import check
    known = projects.load()
    if args.action == "remove":
        wanted = (args.address or "").lower()
        hits = [i for i, p in known.items() if wanted in (p["name"].lower(), p["repo"].lower(), i.lower())]
        if len(hits) != 1:
            raise Problem("Which one? You have: " + (", ".join(clean(p["name"]) for p in known.values()) or "none"))
        with editing() as rules:
            known = projects.load()
            name = known.pop(hits[0])["name"]
            projects.save(known)
            rules.items.pop(hits[0], None)
        log(OWNER, "removed", item=hits[0], name=name)
        print(f"Removed {clean(name)} from the list. The program itself is still there.")
    else:
        asking = not args.address and sys.stdin.isatty()

        def answer(given, question):
            return given if given or not asking else input(f"{question}\n> ").strip()

        address = answer(args.address, "Its GitHub address:")
        repo = projects.parse_address(address or "")
        user = args.user or os.environ.get("SUDO_USER") or "root"
        try:
            pwd.getpwnam(user)
        except KeyError:
            raise Problem(f"There is no account called '{clean(user)}'.") from None
        found = projects.releases(repo)
        folder = answer(args.folder, "\nIs it a git folder on this computer? Type where, or press Enter to skip:")
        entry = {"name": clean(args.name or repo.split("/")[1]), "repo": repo, "user": user,
                 "folder": projects.check_folder(folder, user) if folder else ""}
        entry["command"] = answer(args.run, "\nThe command that updates it. $VERSION is the new version.\n"
                                  "Use it, or you could get something newer than what was checked. For example:\n"
                                  '  git fetch --tags && git checkout "$VERSION" && ./install.sh\n'
                                  "Press Enter to only be told about updates:") or ""
        have = projects.installed_version(entry) or args.have or (found[0][0] if found else "")
        entry["have"] = clean(have)
        with editing() as rules:
            known = projects.load()
            known[f"project:{repo.lower()}"] = entry
            projects.save(known)
            setting = rules.effective(f"project:{repo.lower()}", "ask")
        log(OWNER, "added", item=f"project:{repo.lower()}", name=entry["name"])
        print(f"\nAdded {entry['name']}, now at {entry['have'] or 'an unknown version'}. It is set to {LABEL[setting]}."
              + (f" Its command runs as {user}." if entry["command"] else ""))
    check()


def main(argv=None, bot=False):
    args = parser(bot).parse_args(argv)
    by = valid_actor(args.by) if bot and hasattr(args, "by") else OWNER
    command = args.command

    if command is None:
        if not sys.stdout.isatty():
            from .views import text_list
            print(text_list())
            return 0
        from .tui import main as screen
        screen()
    elif command == "guide":
        print((Path(__file__).parent / "guide.md").read_text().strip())
    elif command == "list":
        from .views import for_bots, text_list
        print(json.dumps(for_bots(args.all), indent=1) if args.json else text_list(args.all))
    elif command == "log":
        from .rules import history
        for e in history() if not args.json else []:
            what = ", ".join(f"{n} {new}" for n, _, new in e["items"]) if e["action"] == "installed" else \
                f"{e['name']} to {LABEL.get(e['after'], e['after'])}" if e["action"] == "set" else e["name"]
            from datetime import datetime
            print(clean(f"{datetime.fromtimestamp(e['when']):%Y-%m-%d %H:%M}  {e['by']}: {'updated' if e['action'] == 'installed' else e['action']} {what}"
                        + (f" ({e['why']})" if e.get("why") else "")))
        if args.json:
            print(json.dumps(history(), indent=1))
    elif command == "login":
        from .views import login_line
        if line := login_line():
            print(line)
    elif command == "notify":
        from .notify import main as notify
        notify()
    elif command == "set":
        need_root()
        change(args.name, parse_setting(args.setting), by, args.why)
    elif command == "apply":
        need_root()
        apply(sys.stdin.read())
    elif command in ("lock", "unlock"):
        need_root()
        from .views import load
        with editing() as rules:
            item_id, label = find(args.name, load())
            rules.lock(item_id, label, command == "lock")
        print(f"{label}: {command}ed")
    elif command == "wait":
        need_root()
        with editing() as rules:
            rules.wait_hours = check_hours(args.hours)
        log(OWNER, "changed", name=f"the waiting time to {args.hours:g} hours")
    elif command == "schedule":
        from . import schedule
        if args.quiet:
            from .common import RULES
            print(Rules().every if RULES.exists() else "")
            return 0
        if not args.every:
            every = Rules().every
            print("Nothing installs by itself." if every == "off" else f"Updates go in {schedule.TEXT.get(every, every)}.")
            return 0
        need_root()
        schedule.apply(args.every)
        with editing() as rules:
            rules.every = args.every
        log(OWNER, "changed", name=f"how often updates go in: {schedule.TEXT[args.every]}")
        print("Nothing installs by itself now." if args.every == "off" else
              f"Updates go in {schedule.TEXT[args.every]}, at a random time picked for this computer.")
    elif command == "popups":
        need_root()
        with editing() as rules:
            rules.popups = args.choice == "on"
    elif command == "project":
        need_root()
        project(args)
    elif command == "allow-bot":
        need_root()
        from . import botsetup
        if args.off:
            botsetup.turn_off()
        elif args.user:
            botsetup.give_to(args.user)
        else:
            botsetup.guided()
    elif command == "check":
        need_root()
        from .engine import check
        problems = check()
        print("\n".join(f"PROBLEM: {p}" for p in problems) or "Checked.")
        return int(bool(problems))
    elif command == "run":
        need_root()
        from .engine import update_all
        count, problems = update_all(AUTOMATIC if args.automatic else OWNER)
        print("\n" + (f"Done: {plural(count, 'update')}." if count else "Nothing on Auto Update was ready."))
        print("\n".join(f"PROBLEM: {p}" for p in problems))
        return int(bool(problems))
    elif command == "install":
        need_root()
        from .engine import install
        from .views import load
        status = load()
        ids = ["removals" if n == "removals" and not bot else find(n, status)[0] for n in args.names]
        if "self" in ids:
            print("To update safe-upgrade itself, get the new version and run its install.sh again.")
            ids = [i for i in ids if i != "self"]
            if not ids:
                return 1
        now = ids if args.now else [] if bot else args.now_only
        count, problems = install(ids, by, clean(args.why), now, None if bot else confirm_removal)
        print("\n" + (f"Done: {plural(count, 'update')}." if count else "Nothing was updated."))
        for p in problems:
            print(f"PROBLEM: {p}")
        if Path("/run/reboot-required").exists():
            print("Restart the computer to finish.")
        return int(bool(problems) or not count)
    return 0


def entry(bot=False):
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")
    try:
        sys.exit(main(bot=bot))
    except Problem as e:
        sys.exit(f"safe-upgrade: {e}")
    except KeyboardInterrupt:
        sys.exit("\nStopped.")
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
        sys.exit(0)
