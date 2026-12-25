"""What the owner, or a bot, decided about each item."""
import contextlib
import json
import re
import time

from .common import ASK, AUTO, HISTORY, LABEL, NEVER, RULES, Problem, clean, hold, write_json

SETTINGS = {"auto": AUTO, "auto update": AUTO, "ask": ASK, "ask me": ASK, "ignore": NEVER, "never": NEVER}
OWNER = "you"
AUTOMATIC = "automatic run"


def log(by, action, why="", **details):
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    with open(HISTORY, "a") as f:
        f.write(json.dumps({"when": time.time(), "by": by, "action": action,
                            "why": why, **details}) + "\n")
    HISTORY.chmod(0o644)


def history(limit=200):
    try:
        lines = HISTORY.read_text().splitlines()[-limit:]
    except OSError:
        return []
    entries = []
    for line in lines:
        try:
            entries.append(json.loads(line))
        except ValueError:
            pass
    return entries


@contextlib.contextmanager
def editing():
    """Reads, changes and saves the rules with nobody else in between."""
    RULES.parent.mkdir(parents=True, exist_ok=True)
    with hold(RULES.parent / ".lock", wait=True):
        rules = Rules()
        yield rules
        rules.save()


class Rules:
    def __init__(self, path=RULES):
        self.path = path
        try:
            raw = path.read_text()
        except FileNotFoundError:
            raw = "{}"
        try:
            data = json.loads(raw)
            self.items = dict(data.get("items", {}))
            self.wait_hours = float(data.get("wait_hours", 48))
            self.popups = bool(data.get("popups", True))
            self.every = data.get("every", "daily")
            if not all(e["setting"] in LABEL for e in self.items.values() if "setting" in e):
                raise ValueError("unknown setting")
        except (ValueError, TypeError, AttributeError) as e:
            # Guessing here could update something meant to be left alone.
            raise Problem(f"{path} is damaged ({e}). Fix it, or delete it to start over.") from e

    @classmethod
    def empty(cls):
        rules = cls.__new__(cls)
        rules.path, rules.items, rules.wait_hours, rules.popups, rules.every = RULES, {}, 48.0, True, "daily"
        return rules

    def save(self):
        write_json(self.path, {"wait_hours": self.wait_hours, "popups": self.popups, "every": self.every,
                               "items": self.items})

    def get(self, item_id):
        return self.items.get(item_id, {})

    def effective(self, item_id, recommended):
        """The setting that counts. Something taken out of Everything else only
        to lock it keeps the setting it had in there."""
        if "setting" in self.get(item_id):
            return self.get(item_id)["setting"]
        if item_id.startswith("src:") and recommended == AUTO:
            return self.get("rest").get("setting", recommended)
        return recommended

    def setting(self, item):
        return self.effective(item.id, item.recommended)

    def move(self, old, new):
        """A rule follows its package when that shows up under another name. If
        both have one, the stricter setting and any lock win."""
        a, b = self.items.pop(old), self.items.get(new, {})
        order = [AUTO, ASK, NEVER]
        winner = a if "setting" not in b or ("setting" in a and order.index(a["setting"]) >
                                             order.index(b["setting"])) else b
        merged = dict(winner)
        if a.get("locked") or b.get("locked"):
            merged["locked"] = True
        self.items[new] = merged

    def locked(self, item_id):
        return bool(self.get(item_id).get("locked"))

    def own_projects(self):
        return {i[4:] for i in self.items if i.startswith("src:")}

    def off_limits(self, item_id, inside_rest):
        """Whether the owner locked this, or all of Everything else around it."""
        return self.locked(item_id) or (inside_rest and self.locked("rest"))

    def change(self, item_id, name, before, setting, by=OWNER, why="", recommended=None, inside_rest=False):
        """setting None goes back to the recommended one."""
        if by != OWNER:
            if self.off_limits(item_id, inside_rest):
                raise Problem(f"{name} is locked by the owner, so a bot can't change it.")
            if not why:
                raise Problem("Say why, with --why. Nothing was changed.")
        entry = dict(self.get(item_id))
        locked = entry.get("locked", False)
        if setting is None and by == OWNER:
            entry = {}
        else:
            entry = {"setting": setting or recommended, "before": before, "by": by,
                     "why": why, "when": time.time()}
        if locked:
            entry["locked"] = True
        if entry:
            self.items[item_id] = entry
        else:
            self.items.pop(item_id, None)
        log(by, "set", why, item=item_id, name=name, before=before, after=setting or "recommended")

    def lock(self, item_id, name, locked):
        entry = self.items.setdefault(item_id, {})
        if locked:
            entry["locked"] = True
        else:
            entry.pop("locked", None)
            if not entry:
                del self.items[item_id]
        log(OWNER, "lock" if locked else "unlock", item=item_id, name=name)


def parse_setting(text):
    try:
        return SETTINGS[text.lower()]
    except KeyError:
        raise Problem(f"'{clean(text)}' isn't a setting. Use auto, ask or ignore.") from None


def find(text, status):
    """Turns what someone typed into an item: (id, name). Accepts an id, a name
    on the list, a package, or a project inside 'Everything else'."""
    wanted = text.strip().lower()
    items = status.get("items", [])
    for test in (lambda i: i["id"].lower() == wanted, lambda i: i["name"].lower() == wanted,
                 lambda i: i["id"].lower().partition(":")[2] == wanted):
        hits = [i for i in items if test(i)]
        if len(hits) > 1:
            raise Problem(f"There is more than one '{clean(text)}'. Use one of these: "
                          + ", ".join(i["id"] for i in hits))
        if hits:
            return hits[0]["id"], hits[0]["name"]
    projects = status.get("projects", {})
    source = status.get("sources", {}).get(wanted, wanted)
    if source in projects:
        return f"src:{source}", source
    for i in items:
        if wanted in i["packages"] and i["id"].startswith(("app:", "src:")):
            return i["id"], i["name"]
        if wanted in i["packages"]:
            raise Problem(f"{wanted} is part of '{i['name']}'. Use that name to change the whole group.")
    close = [i["name"] for i in items if wanted in i["name"].lower()]
    close += [p for p in projects if wanted in p]
    hint = f" Did you mean: {', '.join(close[:8])}?" if close else ""
    raise Problem(f"Nothing here is called '{clean(text)}'.{hint}")


def valid_actor(name):
    name = " ".join(name.split(" ")).strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,30}", name):
        raise Problem("Bot names can use letters, numbers, spaces, dots and dashes.")
    if re.sub(r"[ ._-]+", " ", name.lower()).strip() in (OWNER, AUTOMATIC, "owner", "root"):
        raise Problem("That name is taken. Pick one that says which bot you are.")
    return name
