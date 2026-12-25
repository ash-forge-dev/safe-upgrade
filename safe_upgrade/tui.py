"""The screen. It only reads; changes go through sudo when they are saved."""
import curses
import json
import os
import subprocess
import textwrap
import time

from .common import ASK, AUTO, LABEL, NEVER, Problem, clean
from .projects import parse_address
from .rules import AUTOMATIC, history
from .schedule import DAILY, OFF, TEXT, WEEKLY
from .views import ago, change, current, next_run, problems, reason

NOTE = {"held": lambda r: "held", "new": lambda r: f"ready in {r['ready_in']:.0f}h", "later": lambda r: "next run",
        "stuck": lambda r: "couldn't install", "open": lambda r: "close it first", "ready": lambda r: "waiting for you"}
PAGES = ["Waiting for you", "Rules", "History"]


class Screen:
    def __init__(self, scr):
        self.scr, self.page, self.at, self.top, self.note = scr, 0, 0, 0, ""
        self.ticked, self.edits, self.wait_edit, self.every_edit = set(), {}, None, None
        curses.set_escdelay(25)
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        self.colors = [0] * 5
        try:                               # not every terminal has colors
            curses.use_default_colors()
            for i, c in enumerate((curses.COLOR_CYAN, curses.COLOR_GREEN, curses.COLOR_YELLOW, curses.COLOR_RED), 1):
                curses.init_pair(i, c, -1)
            self.colors = [curses.color_pair(i) for i in range(5)]
        except curses.error:
            pass
        self.paint = {AUTO: self.colors[2], ASK: self.colors[3], NEVER: self.colors[4], None: curses.A_DIM}
        self.background = next_run()
        self.reload()

    def reload(self):
        self.status, self.rules, self.rows, self.waiting = current()

    def key(self):
        """One key press. Some terminals send arrows as Esc, [, A, which must not
        look like someone pressing Esc."""
        try:
            k = self.scr.getch()
        except KeyboardInterrupt:
            return 3
        if k != 27:
            return k
        self.scr.timeout(30)
        rest = ""
        while len(rest) < 8 and (c := self.scr.getch()) != -1:
            rest += chr(c) if c < 256 else ""
            if rest[-1:].isalpha() and rest != "O" or rest.endswith("~"):
                break
        self.scr.timeout(-1)
        arrows = {"A": curses.KEY_UP, "B": curses.KEY_DOWN, "C": curses.KEY_RIGHT, "D": curses.KEY_LEFT,
                  "5~": curses.KEY_PPAGE, "6~": curses.KEY_NPAGE, "Z": curses.KEY_BTAB}
        return arrows.get(rest[1:], 0) if rest else 27

    def unsaved(self):
        return len(self.edits) + (self.wait_edit is not None) + (self.every_edit is not None)

    # --- drawing ---

    def put(self, y, x, text, look=0):
        h, w = self.scr.getmaxyx()
        if 0 <= y < h and 0 <= x < w - 1:
            try:
                self.scr.addnstr(y, x, text, w - x - 1, look)
            except curses.error:
                pass

    def line(self, y):
        self.put(y, 0, "\u2500" * self.scr.getmaxyx()[1], curses.A_DIM)

    def small(self):
        h, w = self.scr.getmaxyx()
        if h >= 20 and w >= 72:
            return False
        self.scr.erase()
        self.put(0, 0, "Make this window a bit bigger.")
        self.scr.refresh()
        return True

    def setting(self, row):
        return self.edits.get(row["id"], {}).get("setting", row["setting"])

    def is_locked(self, row):
        return self.edits.get(row["id"], {}).get("locked", row["locked"])

    def listing(self):
        """The rows of this page; a string is a heading."""
        if self.page == 0:
            return self.waiting
        if self.page == 1:
            rows, section = [], None
            for r in self.rows + self.new_rules():
                if r["section"] != section:
                    section = r["section"]
                    rows.append(section)
                rows.append(r)
            return rows
        lines = []
        for e in reversed(history()):
            day = time.strftime("%b %-d", time.localtime(e["when"]))
            who = "You" if e["by"] == "you" else clean(e["by"])
            if e["action"] == "installed":
                names = ", ".join(clean(f"{n} {new}") for n, _, new in e["items"])
                what = f"installed {names}"
            elif e["action"] == "set":
                what = f"set {clean(e['name'])} to {LABEL.get(e['after'], e['after'])}"
            else:
                done = {"lock": "locked", "unlock": "unlocked"}.get(e["action"], e["action"])
                what = f"{done} {clean(e['name'])}"
            why = f": {clean(e['why'])}" if e.get("why") else ""
            who = who if e["by"] != AUTOMATIC else "Automatic run"
            lines += textwrap.wrap(f"{day:<8}{who} {what}{why}", max(30, self.scr.getmaxyx()[1] - 6),
                                   subsequent_indent=" " * 8)
        return lines or ["Nothing has happened yet."]

    def new_rules(self):
        known = {r["id"] for r in self.rows}
        return [{"id": i, "name": i[4:], "section": "Your own rules", "setting": e["setting"], "recommended": AUTO,
                 "locked": False, "have": self.status["projects"].get(i[4:], {}).get("have", ""), "new": "",
                 "state": "", "about": "You gave this its own rule.", "by": None, "why": "", "wrong": ""}
                for i, e in self.edits.items() if i not in known and "setting" in e]

    def draw(self, rows):
        self.scr.erase()
        h, w = self.scr.getmaxyx()
        x = 2
        for i, name in enumerate(PAGES):
            label = f" {name}{f' ({len(self.waiting)})' if i == 0 else ''} "
            self.put(1, x, label, curses.A_REVERSE | curses.A_BOLD if i == self.page else curses.A_DIM)
            x += len(label) + 1
        hours = self.wait_edit if self.wait_edit is not None else self.rules.wait_hours
        every = self.every_edit or self.rules.every
        wait = "Nothing goes in by itself" if every == OFF else \
            f"Updates go in {TEXT.get(every, every)}, once {hours:g} hours old"
        if x + len(wait) >= w - 3:
            wait = "off" if every == OFF else f"{every}, {hours:g}h old"
        if x + len(wait) < w - 3:
            self.put(1, w - len(wait) - 3, wait, curses.A_BOLD if self.page == 1 else curses.A_DIM)
        self.line(2)
        broken = [t for p in problems(self.status) for t in textwrap.wrap(f"Problem: {p}", w - 6)][:4]
        first = 3 + len(broken)
        for y, text in enumerate(broken):
            self.put(3 + y, 2, text, self.colors[4] | curses.A_BOLD)
        space = h - first - 9
        self.at = max(0, min(self.at, len(rows) - 1))
        if self.page == 2:
            self.top = max(0, min(self.at, len(rows) - space))
        else:
            self.top = max(0, min(max(self.top, self.at - space + 1), self.at - 1 if self.at else 0))
        if not self.status:
            self.put(first + 1, 3, "Nothing checked yet. Press C to check now.")
        elif not rows:
            self.put(first + 1, 3, f"Nothing is waiting for you. Last check: {ago(self.status['checked'])}.")
        for y, i in enumerate(range(self.top, min(len(rows), self.top + space))):
            row, look = rows[i], curses.A_REVERSE if i == self.at and self.page < 2 else 0
            if isinstance(row, str):
                self.put(first + y, 2, row, curses.A_BOLD | curses.A_UNDERLINE if self.page == 1 else 0)
            elif self.page == 0:
                tick = "x" if row["id"] in self.ticked else " "
                note = NOTE[row["state"]](row) if row["state"] != "ready" else ""
                self.put(first + y, 2, f" [{tick}] {clean(row['name'])[:28]:<29}{change(row)[:w - 54]:<{w - 54}}{note:<15}", look)
            else:
                setting = self.setting(row)
                name = 26 if w >= 98 else 24
                self.put(first + y, 2, f" {clean(row['name'])[:name]:<{name + 1}}", look)
                self.put(first + y, name + 4, f"{LABEL.get(setting, '-'):<12}", self.paint[setting] | look | curses.A_BOLD)
                note = NOTE[row["state"]](row) if row["state"] in NOTE else ""
                if row["id"] in self.edits:
                    note = "not saved yet"
                text = ("[no bots]  " if self.is_locked(row) else "") + change(row)
                room = w - name - 17 - len(note) - 4
                self.put(first + y, name + 17, text[:room], curses.A_DIM)
                self.put(first + y, w - len(note) - 2, note, self.colors[3] if row["id"] in self.edits else curses.A_DIM)
        if len(rows) > space:
            count = f" {self.top + 1}-{min(len(rows), self.top + space)} of {len(rows)} "
            self.put(h - 8, w - len(count) - 2, count, curses.A_DIM)
        self.line(h - 7)
        row = rows[self.at] if rows and self.page < 2 else None
        if isinstance(row, dict):
            lines = textwrap.wrap(f"{clean(row['name'])}: {reason(row)}", w - 6)[:2]
            if row["wrong"] and self.page == 0 and len(lines) < 3:
                lines += textwrap.wrap(f"If it goes wrong: {clean(row['wrong'])}.", w - 6)[:1]
            elif self.page == 1 and self.setting(row) and self.setting(row) != row["recommended"]:
                lines = lines[:2] + [f"Recommended: {LABEL[row['recommended']]}"]
            for y, text in enumerate(lines[:3]):
                self.put(h - 6 + y, 3, text, self.colors[3] if text.startswith("If it goes") else 0)
        if self.note:
            self.put(h - 7, 3, f" {self.note} ", self.colors[2] | curses.A_BOLD)
        self.put(h - 3, 2, self.background, curses.A_DIM)
        unsaved, project = self.unsaved(), isinstance(row, dict) and row["section"] == "Your projects"
        first = ["1 Auto Update", "2 Ask me", "3 Never"] if self.page < 2 else []
        second = [f"S save {unsaved}"] if unsaved else []
        if self.page == 0:
            second += ["Space tick", "Enter install"]
        elif self.page == 1:
            first += ["R recommended", "L lock from bots", "+/- wait", "E how often"]
            second += ["D remove"] * project + ["G add GitHub project", "B bot access"]
        second += ["Tab next", "C check", "U update now", "Q close"]
        for y, keys in ((h - 2, first), (h - 1, second)):
            gap = "   " if len("   ".join(keys)) < w - 4 else "  "
            text = gap.join(keys)
            if len(text) > w - 4:          # narrow window
                for long, brief in (("Auto Update", "Auto"), ("Ask me", "Ask"), ("recommended", "reset"),
                                    ("lock from bots", "lock"), ("add GitHub project", "GitHub"), ("bot access", "bot"),
                                    ("Enter install", "Enter go"), ("update now", "update")):
                    text = text.replace(long, brief)
            self.put(y, 2, text, self.colors[1])
        self.scr.refresh()

    # --- doing ---

    def edit(self, row, **values):
        if row["setting"] is None:
            self.note = "Installed by hand from a file, so there is nothing to set."
            return
        entry = {**self.edits.get(row["id"], {}), **values}
        if entry.get("setting") == row["setting"]:
            del entry["setting"]
        if entry.get("locked") == row["locked"]:
            del entry["locked"]
        if entry:
            self.edits[row["id"]] = entry
        else:
            self.edits.pop(row["id"], None)
        self.note = f"{clean(row['name'])}: {LABEL[self.setting(row)]}" if "setting" in values else \
            f"{clean(row['name'])}: {'bots can\'t change or install it now. It still follows its setting' if self.is_locked(row) else 'bots can change it again'}"

    def outside(self, *command, data=None, pause=False):
        """Runs something in the normal terminal, where sudo can ask for a password."""
        curses.def_prog_mode()
        curses.endwin()
        command = [*([] if os.geteuid() == 0 else ["sudo"]), "safe-upgrade", *command]
        try:
            code = subprocess.run(command, input=data, text=True).returncode
        except (KeyboardInterrupt, OSError):
            code = 1
        if pause or code:
            try:
                input("\nPress Enter to go back.")
            except (EOFError, KeyboardInterrupt, OSError):
                pass
        curses.reset_prog_mode()
        self.scr.clear()
        self.reload()
        return code == 0

    def save(self):
        if not self.unsaved():
            self.note = "Nothing to save."
            return True
        data = json.dumps({"items": self.edits, "wait_hours": self.wait_edit, "every": self.every_edit})
        if self.outside("apply", data=data):
            self.edits, self.wait_edit, self.every_edit, self.note = {}, None, None, "Saved."
            self.background = next_run()
            return True
        self.note = "Not saved."
        return False

    def update_now(self):
        """What the automatic run does, right away."""
        if (self.unsaved()) and not self.save():
            return
        ready = [clean(r["name"]) for r in self.rows if r["setting"] == AUTO and r["state"] in ("later", "ready", "stuck")]
        text = ", ".join(ready[:3]) + (f" and {len(ready) - 3} more" if len(ready) > 3 else "")
        if self.ask(f"Install {text or 'whatever is ready on Auto Update'} now?"):
            self.outside("run", pause=True)

    def install(self):
        picked = [r for r in self.waiting if r["id"] in self.ticked]
        if not picked:
            self.note = "Nothing ticked. Press Space on the ones you want."
            return
        if (self.unsaved()) and not self.save():
            return
        if any(r["id"] == "self" for r in picked):
            picked = [r for r in picked if r["id"] != "self"]
            if not picked:
                self.note = "To update this app, get the new version and run its install.sh again."
                return
        ids, now = [r["id"] for r in picked], []
        for r in picked:
            if r["ready_in"] > 0:
                if not self.ask(f"{clean(r['name'])} is newer than your waiting time. Install anyway?"):
                    return
                now += ["--now-only", r["id"]]
        self.ticked = set()
        self.outside("install", *now, *ids, pause=True)

    def ask(self, question):
        h, w = self.scr.getmaxyx()
        self.put(h - 7, 3, f" {question} (y/n) ", curses.A_REVERSE | curses.A_BOLD)
        self.scr.refresh()
        while (k := self.key()) not in (ord("y"), ord("Y"), ord("n"), ord("N"), 27, 3, -1):
            pass
        return k in (ord("y"), ord("Y"))

    def inside(self):
        """Search the small stuff, and give one thing its own rule."""
        find, at, top, note = "", 0, 0, ""
        projects = self.status.get("projects", {})
        while True:
            if self.small():
                if self.key() in (27, -1):
                    return
                continue
            hits = [p for p in sorted(projects, key=lambda p: (not projects[p].get("new"), p)) if find in p]
            h, w = self.scr.getmaxyx()
            space = h - 8
            at = max(0, min(at, len(hits) - 1))
            top = max(0, min(max(top, at - space + 1), at))
            self.scr.erase()
            self.put(1, 2, " Everything else ", curses.A_REVERSE | curses.A_BOLD)
            self.put(1, 22, f"Search: {find}_", curses.A_BOLD)
            self.put(1, w - 16, f"{len(hits)} found", curses.A_DIM)
            self.line(2)
            for y, p in enumerate(hits[top:top + space]):
                own = self.edits.get(f"src:{p}", {}).get("setting")
                self.put(3 + y, 2, f" {p[:34]:<35}", curses.A_REVERSE if top + y == at else 0)
                self.put(3 + y, 39, LABEL.get(own, "with the rest"), self.paint[own] | curses.A_BOLD if own else curses.A_DIM)
                self.put(3 + y, 54, change({"have": projects[p].get("have", ""), "new": projects[p].get("new", "")}),
                         curses.A_DIM)
            self.line(h - 4)
            self.put(h - 3, 3, note, self.colors[2] | curses.A_BOLD)
            self.put(h - 1, 2, "Type to search   Enter change its setting   Esc back", self.colors[1])
            self.scr.refresh()
            k, note = self.key(), ""
            if k in (27, 3, -1):
                return
            if k in (curses.KEY_BACKSPACE, 127, 8):
                find, at = find[:-1], 0
            elif k in (curses.KEY_DOWN, curses.KEY_UP, curses.KEY_NPAGE, curses.KEY_PPAGE):
                at += {curses.KEY_DOWN: 1, curses.KEY_UP: -1, curses.KEY_NPAGE: space, curses.KEY_PPAGE: -space}[k]
            elif k in (10, 13, curses.KEY_ENTER) and hits:
                key, cycle = f"src:{hits[at]}", [None, ASK, NEVER, AUTO]
                now = self.edits.get(key, {}).get("setting")
                then = cycle[(cycle.index(now) + 1) % 4]
                if then:
                    self.edits[key] = {**self.edits.get(key, {}), "setting": then}
                    note = f"{hits[at]}: {LABEL[then]}. It gets its own line under Rules once you save."
                else:
                    self.edits.pop(key, None)
                    note = f"{hits[at]}: goes with the rest"
            elif 32 < k < 127:
                find, at = find + chr(k).lower(), 0

    FORM = [
        ("address", "GitHub address", "https://github.com/someone/cooltool",
         "The project's main page. Its releases page works too."),
        ("folder", "Folder (optional)", "~/src/cooltool",
         "Where it is on this computer, if you got it with git clone. The app reads your version from it. "
         "Leave it empty if you installed it another way."),
        ("run", "Update command (optional)", 'git fetch --tags && git checkout "$VERSION" && ./install.sh',
         "What you would type to update it. It runs as you, in that folder. Keep $VERSION in it, so you get the "
         "version that waited and not a newer one. Leave it empty to only be told about new versions."),
    ]

    def add_project(self):
        """A small form. Nothing happens until Enter on the last line."""
        values, at, note = {key: "" for key, *_ in self.FORM}, 0, ""
        while True:
            if self.small():
                if self.key() in (27, 3, -1):
                    return
                continue
            h, w = self.scr.getmaxyx()
            self.scr.erase()
            self.put(1, 2, " Add a GitHub project ", curses.A_REVERSE | curses.A_BOLD)
            self.line(2)
            self.put(3, 3, "For programs that come from GitHub. It gets its own line, with the same", 0)
            self.put(4, 3, "settings and the same waiting time as everything else. It starts on Ask me.", 0)
            for i, (key, label, *_) in enumerate(self.FORM):
                self.put(6 + i * 2, 3, f"{label:<26}", curses.A_BOLD if i == at else 0)
                room = w - 34
                text = values[key][-(room - 2):] + ("_" if i == at else "")
                self.put(6 + i * 2, 30, f"{text:<{room}}", curses.A_REVERSE if i == at else curses.A_UNDERLINE)
            self.put(12, 3, "[ Add it ]", curses.A_REVERSE | curses.A_BOLD if at == 3 else curses.A_BOLD)
            help_text = self.FORM[at][3] if at < 3 else "Press Enter to add it. You may be asked for your password."
            y = 14
            for part in textwrap.wrap(help_text, w - 6):
                self.put(y, 3, part)
                y += 1
            if y + 5 < h - 2:
                self.put(y + 1, 3, "A filled-in example:", curses.A_DIM)
                for i, (_, label, example, _) in enumerate(self.FORM):
                    self.put(y + 2 + i, 5, f"{label.removesuffix(' (optional)'):<18}{example}",
                             self.colors[3] if i == at else curses.A_DIM)
            if note:
                self.put(h - 2, 3, note, self.colors[4] | curses.A_BOLD)
            self.put(h - 1, 2, "Up/Down move   Enter next   Esc back without adding", self.colors[1])
            self.scr.refresh()
            k, note = self.key(), ""
            if k in (27, 3, -1):
                self.note = "Nothing was added."
                return
            if k in (curses.KEY_DOWN, 9):
                at = min(3, at + 1)
            elif k in (curses.KEY_UP, curses.KEY_BTAB):
                at = max(0, at - 1)
            elif k in (10, 13, curses.KEY_ENTER) and at < 3:
                at += 1
            elif k in (10, 13, curses.KEY_ENTER):
                try:
                    parse_address(values["address"])
                except Problem as e:
                    note, at = str(e), 0
                    continue
                if (self.unsaved()) and not self.save():
                    return
                options = [x for key in ("folder", "run") if values[key].strip() for x in (f"--{key}", values[key].strip())]
                self.note = "Added." if self.outside("project", "add", values["address"].strip(), *options) else "Not added."
                return
            elif at < 3 and k in (curses.KEY_BACKSPACE, 127, 8):
                values[self.FORM[at][0]] = values[self.FORM[at][0]][:-1]
            elif at < 3 and 32 <= k < 127:
                values[self.FORM[at][0]] += chr(k)

    def step(self, rows, by):
        self.at = max(0, min(len(rows) - 1, self.at + by))
        while 0 <= self.at < len(rows) and self.page == 1 and isinstance(rows[self.at], str):
            self.at += 1 if by > 0 or self.at == 0 else -1

    def loop(self):
        while True:
            if self.small():
                if self.key() in (ord("q"), 27, -1):
                    return
                continue
            rows = self.listing()
            if self.page == 1 and rows and isinstance(rows[min(self.at, len(rows) - 1)], str):
                self.step(rows, 1)
            self.draw(rows)
            k, self.note = self.key(), ""
            row = rows[self.at] if rows and self.page < 2 and isinstance(rows[self.at], dict) else None
            char = chr(k).lower() if 0 < k < 256 else ""
            if k == -1:
                return
            if k == 3:
                self.note = "Press Q to close. Updates keep running in the background either way."
                continue
            if char == "q" or k == 27:
                if (self.unsaved()) and self.ask("Save your changes first?") and not self.save():
                    continue
                return
            if k in (9, curses.KEY_RIGHT, curses.KEY_LEFT, curses.KEY_BTAB):
                self.page = (self.page + (1 if k in (9, curses.KEY_RIGHT) else -1)) % 3
                self.at = self.top = 0
            elif k in (curses.KEY_DOWN, curses.KEY_UP, curses.KEY_NPAGE, curses.KEY_PPAGE):
                self.step(rows, {curses.KEY_DOWN: 1, curses.KEY_UP: -1, curses.KEY_NPAGE: 10, curses.KEY_PPAGE: -10}[k])
            elif char == "c":
                self.outside("check")
            elif char == "u":
                self.update_now()
            elif char == "s":
                self.save()
            elif char == "b" and self.page == 1:
                if not self.unsaved() or self.save():
                    self.outside("allow-bot", pause=True)
            elif char == "g" and self.page == 1:
                self.add_project()
            elif row and char == "d" and self.page == 1 and row["section"] == "Your projects":
                if self.ask(f"Take {clean(row['name'])} off the list? The program itself stays."):
                    self.edits.pop(row["id"], None)
                    self.outside("project", "remove", row["id"])
            elif row and char in ("1", "2", "3") and row["id"] != "removals":
                self.edit(row, setting={"1": AUTO, "2": ASK, "3": NEVER}[char])
            elif row and self.page == 0 and char == " ":
                self.ticked ^= {row["id"]}
            elif self.page == 0 and k in (10, 13, curses.KEY_ENTER):
                self.install()
            elif row and self.page == 1:
                if char == "r":
                    self.edit(row, setting=row["recommended"])
                elif char == "l":
                    self.edit(row, locked=not self.is_locked(row))
                elif char == "e":
                    order = [DAILY, WEEKLY, OFF]
                    now = self.every_edit or self.rules.every
                    then = order[(order.index(now) + 1) % 3 if now in order else 0]
                    self.every_edit = None if then == self.rules.every else then
                    self.note = "Nothing goes in by itself." if then == OFF else f"Updates go in {TEXT[then]}."
                elif char in ("+", "=", "-"):
                    hours = self.wait_edit if self.wait_edit is not None else self.rules.wait_hours
                    hours = max(0, min(8760, hours + (-24 if char == "-" else 24)))
                    self.wait_edit = None if hours == self.rules.wait_hours else hours
                elif k in (10, 13, curses.KEY_ENTER) and row["id"] == "rest":
                    self.inside()


def main():
    current()                              # damaged rules stop here, with a readable message
    try:
        curses.wrapper(lambda scr: Screen(scr).loop())
    except curses.error as e:
        raise Problem(f"This terminal can't show the screen ({e}). Try: safe-upgrade list") from None
