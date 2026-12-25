"""Turns the stored facts into what people and bots see."""
import os
import subprocess
import time
from pathlib import Path

from .common import ASK, AUTO, DAY, LABEL, NEVER, STATUS, TIMER, Problem, clean, plural, read_json
from .catalog import SECTIONS
from .rules import OWNER, Rules

OVERDUE = 15 * DAY                    # this long without a finished check means it's broken
STUCK = 14 * DAY                      # an Auto update that never gets old enough


def load():
    status = read_json(STATUS, {})
    return {"checked": 0, "problems": [], "items": [], "projects": {}, **status} if status else {}


def outdated(targets):
    """The waiting versions that are still not installed. Something else, such as
    Ubuntu's own security updates, may have put them in since the last check."""
    if not targets:
        return {}
    text = subprocess.run(["dpkg-query", "-W", "-f",
                           "${db:Status-Status}|${binary:Package}|${Version}\n", *targets],
                          capture_output=True, text=True).stdout
    have = {}
    for line in text.splitlines():
        status, name, version = line.split("|")
        if status == "installed":
            have[name] = have[name.split(":")[0]] = version
    return {n: v for n, v in targets.items() if have.get(n) != v and (n not in have or subprocess.run(
        ["dpkg", "--compare-versions", have[n], "lt", v]).returncode == 0)}


def rows(status, rules, now=None):
    """Every item with its setting and what is happening with it. state is one of
    '' (nothing new), ready, new (too new yet), later (Auto, goes in at the next
    run), stuck, open (the app has to be closed) or never."""
    now, wait, result = now or time.time(), rules.wait_hours * 3600, []
    known, weekly = set(), TIMER.exists()
    for i in status.get("items", []):
        known.add(i["id"])
        setting, rule = rules.effective(i["id"], i["recommended"]), rules.get(i["id"])
        fixed = i["section"] == "Not updated by this"
        aged = i["start"] is not None and now - i["start"] >= wait
        moved = i.get("moved") and setting == AUTO
        # Passed over by a run that could have taken it, not just set to Auto since.
        ran_since = aged and status.get("auto_ran", 0) >= max(i["start"] + wait, rule.get("when") or 0)
        state = ""
        if i["new"] and not fixed:
            waited = now - (i.get("since") or now)
            if setting == NEVER:
                state = "never"
            elif i.get("held"):
                state = "held"
            elif i.get("open"):
                state = "open"
            elif setting == AUTO and weekly and not moved and not i.get("by_hand"):
                state = "stuck" if (aged and ran_since) or (not aged and waited > STUCK + wait) else \
                    "later" if aged else "new"
            else:
                state = "ready" if aged else "new"
        result.append({**i, "setting": None if fixed else setting, "state": state,
                       "ready_in": 0 if aged or i["start"] is None else (i["start"] + wait - now) / 3600,
                       "locked": rules.locked(i["id"]), "by": rule.get("by"), "why": rule.get("why", ""),
                       "when": rule.get("when"), "before": rule.get("before"),
                       "about": f"This would update {i['moved']}, which is not where the installed version came from. "
                                "Only install it if you expected that." if i.get("moved") else i["about"]})
    # Rules just made for something inside "Everything else" show up right away.
    for item_id, rule in rules.items.items():
        name = item_id[4:]
        if item_id.startswith("src:") and item_id not in known:
            p = status.get("projects", {}).get(name, {})
            aged = p.get("start") is not None and now - p["start"] >= wait
            setting = rules.effective(item_id, AUTO)
            state = ("never" if setting == NEVER else "new" if not aged else
                     "later" if setting == AUTO and weekly else "ready") if p.get("new") else ""
            result.append({"id": item_id, "name": name, "section": "Your own rules", "have": p.get("have", ""),
                           "new": p.get("new", ""), "start": p.get("start"), "recommended": AUTO,
                           "about": "You gave this its own rule.", "wrong": "", "packages": [], "targets": {},
                           "setting": setting, "state": state, "since": None, "open": False,
                           "ready_in": 0 if aged or not p.get("start") else (p["start"] + wait - now) / 3600,
                           "locked": rules.locked(item_id), "by": rule.get("by"),
                           "why": rule.get("why", ""), "when": rule.get("when"), "before": rule.get("before")})
    return sorted(result, key=lambda r: SECTIONS.index(r["section"]))


def waiting(all_rows, status):
    """What needs a person."""
    found = [r for r in all_rows if r["state"] in ("ready", "stuck", "open")]
    if status.get("removes"):
        found.append({"id": "removals", "name": "Updates that remove something", "section": "System",
                      "have": "", "new": "removes " + ", ".join(status["removes"][:3]), "state": "ready",
                      "setting": ASK, "about": "Some updates can only go in if these are removed: "
                      + ", ".join(status["removes"][:12]) + ".", "wrong": "you may lose a program you use",
                      "by": None, "why": "", "locked": False, "targets": {}, "recommended": ASK,
                      "ready_in": 0, "packages": []})
    return found


def change(row):
    have, new = row["have"], row["new"]
    if have and new.endswith(("update", "updates")):
        return clean(f"{have}, {new}")
    return clean(f"{have} \u2192 {new}" if have and new else new or have)


def ago(when, now=None):
    if not when:
        return "never"
    days = int(((now or time.time()) - when) // DAY)
    return "today" if days < 1 else "yesterday" if days == 1 else f"{days} days ago"


def reason(row):
    """Why it has this setting: a bot's or the owner's note, else what it is."""
    if row["state"] == "held":
        return "Held with apt-mark, so it stays as it is. To release it: sudo apt-mark unhold, and the package."
    if row["state"] == "stuck":
        return clean(row.get("why_not") or "New versions keep coming out before one is old enough. "
                     "Tick it to take the newest one anyway.")
    if row["state"] == "open":
        return "It is open. Close it, and it updates at the next run, or tick it to update now."
    if row.get("moved") and row["setting"] != NEVER:
        return clean(row["about"])
    if row["by"] and row["why"]:
        who = "You" if row["by"] == OWNER else clean(row["by"])
        return f"{who}, {time.strftime('%b %-d', time.localtime(row['when']))}: {clean(row['why'])}"
    return clean(row["about"])


def problems(status, now=None):
    found = [clean(p) for p in status.get("problems", [])]
    if status.get("checked") and (now or time.time()) - status["checked"] > OVERDUE:
        found.append(f"No finished check since {ago(status['checked'], now)}.")
    return found


def current(strict=True):
    """(status, rules, rows, waiting), leaving out what was installed meanwhile.
    Not strict: damaged rules become a problem to show instead of an error."""
    status = load()
    try:
        rules = Rules()
    except Problem as e:
        if strict:
            raise
        rules = Rules.empty()
        status = {**(status or {"checked": time.time(), "items": [], "projects": {}}), "problems": [str(e)],
                  "failed": status.get("failed", 1)}
    all_rows = rows(status, rules)
    for r in all_rows:
        if r["state"] in ("ready", "stuck", "later", "new", "held") and r["targets"] and not outdated(r["targets"]):
            r.update(state="", new="")
    return status, rules, all_rows, waiting(all_rows, status)


def next_run():
    """What happens by itself, in one sentence."""
    if not TIMER.exists():
        return "Nothing installs by itself right now. Press E to change that."
    try:
        text = subprocess.run(["systemctl", "show", "safe-upgrade.timer", "--value",
                               "--property=NextElapseUSecRealtime"], capture_output=True, text=True, timeout=5).stdout
        day = time.strptime(" ".join(text.split()[1:2]), "%Y-%m-%d")
        return f"Updates run in the background, next on {time.strftime('%A', day)}. This is just the screen."
    except (OSError, ValueError, subprocess.SubprocessError):
        return "Updates run in the background. This is just the screen."


def login_line():
    """At most two lines for someone logging in over SSH."""
    status, _, _, wait = current(strict=False)
    lines = [f"safe-upgrade has a problem: {p}" for p in problems(status)[:1]]
    if wait:
        names = ", ".join(clean(w["name"]) for w in wait[:4]) + (" and more" if len(wait) > 4 else "")
        lines.append(f"{plural(len(wait), 'update needs', 'updates need')} your OK ({names}). Run: safe-upgrade")
    return "\n".join(lines)


def text_list(everything=False):
    status, rules, all_rows, wait = current()
    if not status:
        return "Nothing checked yet. Run: sudo safe-upgrade check"
    out = [f"PROBLEM: {p}" for p in problems(status)]
    section = None
    for r in all_rows:
        if r["section"] != section:
            section = r["section"]
            out.append(f"\n{section}")
        note = {"ready": "waiting for you", "stuck": "couldn't install", "open": "close it to update",
                "held": "held with apt-mark", "new": f"ready in {r['ready_in']:.0f}h", "later": "goes in at the next run"}.get(r["state"], "")
        out.append(f"  {clean(r['name'])[:27]:<28}{LABEL.get(r['setting'], '-'):<13}{change(r):<34}{note}"
                   + ("  [no bots]" if r["locked"] else ""))
    if everything:
        out.append("\nInside Everything else")
        out += [f"  {clean(n):<41}{change({'have': p.get('have', ''), 'new': p.get('new', '')})}"
                for n, p in sorted(status.get("projects", {}).items())]
    out.append(f"\n{plural(len(wait), 'update needs', 'updates need')} your OK. "
               f"Updates wait {rules.wait_hours:g} hours. Last check: {ago(status['checked'])}.")
    return "\n".join(out).strip()


def for_bots(everything=False):
    """The list as data. Numbers of hours and plain words, nothing to decode."""
    status, rules, all_rows, wait = current()
    ids = {w["id"] for w in wait}
    keep = ("id", "name", "section", "setting", "recommended", "locked", "have", "new", "state",
            "about", "by", "why", "before")
    items = [{**{k: r.get(k) for k in keep}, "ready_in_hours": round(r["ready_in"], 1),
              "needs_ok": r["id"] in ids, "set_on": r.get("when")} for r in all_rows + [
                  w for w in wait if w["id"] == "removals"]]
    projects = status.get("projects", {})
    return {"host": status.get("host", os.uname().nodename), "checked": status.get("checked"),
            "wait_hours": rules.wait_hours, "problems": problems(status), "items": items,
            "everything_else": {n: {k: v for k, v in p.items() if k in ("have", "new")}
                                for n, p in projects.items() if everything or p.get("new")}}


def message(status, wait, seen, now=None, shown=0):
    """(title, text) for the one pop-up covering everything since the last one, or
    None. At most one a week, however often updates run, unless they are broken."""
    ran = max(status.get("announced", 0), status.get("failed", 0))
    broken = problems(status, now)
    if broken and (ran > seen or status.get("checked", 0) > seen or
                   (now or time.time()) - status.get("checked", 0) > OVERDUE):
        return "Updates have a problem", broken[0]
    if not ran or ran <= seen or (now or time.time()) - shown < 6 * DAY:
        return None
    done = sum(e["count"] for e in status.get("installed", []) if e["when"] > seen)
    installed = f"{plural(done, 'update')} installed." if done else ""
    if wait:
        names = ", ".join(clean(w["name"]) for w in wait[:3]) + (" and more" if len(wait) > 3 else "")
        return (f"{plural(len(wait), 'update needs', 'updates need')} your OK",
                " ".join(filter(None, [f"{names}.", installed])))
    return ("Updates installed", installed) if done else None
