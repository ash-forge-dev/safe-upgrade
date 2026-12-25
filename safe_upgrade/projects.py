"""Projects from GitHub that the owner added by hand. Each says how it is
updated; safe-upgrade only decides when."""
import calendar
import http.client
import json
import os
import pwd
import re
import signal
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import VERSION
from .common import RULES, Problem, clean, hold, write_json

FILE = RULES.parent / "projects.json"
API = os.environ.get("SAFE_UPGRADE_GITHUB", "https://api.github.com/repos")
LIMIT = 30 * 60                       # seconds an update command may take


def load():
    """{id: {"name", "repo", "user", "folder", "command", "have"}}"""
    try:
        projects = json.loads(FILE.read_text())
        if not all(p["repo"] and p["name"] and p["user"] for p in projects.values()):
            raise ValueError("something is missing")
        return projects
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise Problem(f"{FILE} is damaged ({e}), so your projects weren't checked.") from None


def save(projects):
    write_json(FILE, projects)


def note_version(item_id, version):
    """Changes only this, in case projects were added or removed meanwhile."""
    with hold(RULES.parent / ".lock", wait=True):
        projects = load()
        if item_id in projects:
            projects[item_id]["have"] = version
            save(projects)


def parse_address(text):
    """https://github.com/owner/name, any page under it such as its releases,
    git@github.com:owner/name.git, or owner/name"""
    m = re.fullmatch(r"(?:https?://|git@)?(?:www\.)?github\.com[/:]([\w.-]+)/([\w.-]+?)(?:\.git)?(?:/.*)?",
                     text.strip()) or re.fullmatch(r"([\w.-]+)/([\w.-]+?)(?:\.git)?/?", text.strip())
    if not m or m[1] in (".", "..") or m[2] in (".", ".."):
        raise Problem("That isn't a GitHub project. It should look like https://github.com/someone/cooltool")
    return f"{m[1]}/{m[2]}"


def ask_github(path):
    request = urllib.request.Request(f"{API}/{path}", headers={
        "User-Agent": f"safe-upgrade/{VERSION}", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(request, timeout=15) as r:
        return json.load(r)


def when(text):
    return calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ"))


def releases(repo):
    """[(version, published)], newest first. A release counts from its last
    changed file, since those can be swapped later. A project without releases
    is followed by its commits; anyone can backdate those, so they have no date
    and count from when they were first seen."""
    try:
        found = [(r["tag_name"], max([when(r["published_at"])] + [when(a["updated_at"]) for a in r.get("assets", [])]))
                 for r in ask_github(f"{repo}/releases?per_page=30")
                 if not r.get("draft") and not r.get("prerelease") and r.get("published_at")]
        if not found:
            found = [(c["sha"][:10], None) for c in ask_github(f"{repo}/commits?per_page=30")]
    except urllib.error.HTTPError as e:
        raise Problem(f"GitHub has no public project called {repo}." if e.code == 404 else
                      f"GitHub didn't answer for {repo} (error {e.code}).") from None
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        raise Problem(f"Couldn't reach GitHub to check {repo}.") from None
    # Names end up in a command's environment and on screen, so keep them plain.
    return [(v, t) for v, t in found if re.fullmatch(r"[\w.+@/-]{1,80}", v) and not v.startswith("-")]


def git(project, *command):
    """Runs git in the project's folder, as its own account."""
    try:
        return as_user(project["user"], ["git", "-C", project["folder"], *command], timeout=20)
    except KeyError:
        raise Problem(f"Couldn't check {clean(project['name'])}: there is no account called "
                      f"{clean(project['user'])} any more.") from None
    except (OSError, subprocess.TimeoutExpired):
        raise Problem(f"Couldn't check {clean(project['name'])}: git didn't answer in {clean(project['folder'])}.") from None


def installed_version(project):
    """What is there now: read from its folder if it has one, else what was
    noted at the last update."""
    if project.get("folder"):
        for command in (["describe", "--tags"], ["rev-parse", "--short=10", "HEAD"]):
            code, text = git(project, *command)
            if code == 0 and text.strip():
                return clean(text)
    return project.get("have", "")


def number(version):
    """v2.10.1 -> [2, 10, 1], or None for anything less clear."""
    m = re.fullmatch(r"(?:[A-Za-z][\w.]*[-_/])?v?(\d+(?:\.\d+)+)", version)
    return [int(n) for n in m[1].split(".")] if m else None


def newer(project, found, ages):
    """[(version, commit, start of its wait)] that came out after the installed
    version. If that can't be told, only the newest is offered."""
    have, result, known = installed_version(project), [], False
    for version, published in found[:10]:
        if version == have or version == project.get("have") and not project.get("folder"):
            known = True
            break
        try:
            commit = ask_github(f"{project['repo']}/commits/{urllib.parse.quote(version, safe='')}")["sha"]
        except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
            raise Problem(f"Couldn't reach GitHub to check {project['repo']}.") from None
        if project.get("folder") and re.fullmatch(r"[0-9a-f]{40}", commit) and \
                git(project, "merge-base", "--is-ancestor", commit, "HEAD")[0] == 0:
            known = True                  # the folder already has it, or something later
            break
        if number(version) and number(have) and number(version) < number(have):
            continue                      # a fix for an older line, not an update
        key = f"project|{project['repo']}|{version}|"
        if any(k.startswith(key) and k != key + commit for k in ages.versions):
            published = None              # the same name now means something else
        result.append((version, commit, ages.start(key + commit, published)))
    return result if known else result[:1]


def as_user(user, command, env=(), timeout=LIMIT, show=False):
    """Runs something as the account the project belongs to, never as root
    unless the owner chose root. Returns (exit code, output)."""
    account = pwd.getpwnam(user)
    if os.geteuid() != account.pw_uid:
        command = ["/usr/sbin/runuser", "-u", user, "--", *command]
    env = {"HOME": account.pw_dir, "USER": user, "LOGNAME": user, "SHELL": account.pw_shell or "/bin/sh",
           "PATH": f"{account.pw_dir}/.local/bin:/usr/local/bin:/usr/bin:/bin" if account.pw_uid
           else "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
           "LANG": os.environ.get("LANG", "C.UTF-8"), **dict(env)}
    p = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace",
                         stdout=None if show else subprocess.PIPE, stderr=None if show else subprocess.DEVNULL,
                         start_new_session=True)
    try:
        text, _ = p.communicate(timeout=timeout)
        return p.returncode, text or ""
    except BaseException:
        # Everything it started, not just the first program.
        os.killpg(p.pid, signal.SIGKILL)
        p.communicate()
        raise


def update(project, version, commit):
    """Runs the project's own update command with $VERSION set. Returns a
    problem, or None when it worked. Without a command, the owner is saying
    they did it themselves."""
    name = clean(project["name"])
    if not project.get("command"):
        print(f"Noted that you have {name} {version}.")
        return None
    print(f"Updating {name} to {version}...", flush=True)
    try:
        folder = project.get("folder") or pwd.getpwnam(project["user"]).pw_dir
        code, _ = as_user(project["user"], ["bash", "-c", 'cd "$1" && eval "$2"', "bash", folder, project["command"]],
                          env={"VERSION": version}, show=True)
    except subprocess.TimeoutExpired:
        return f"{name}: its update command took too long and was stopped."
    except (OSError, KeyError) as e:
        return f"{name}: its update command couldn't start ({clean(e)})."
    if code:
        return f"{name}: its update command failed (code {code})."
    if project.get("folder") and git(project, "merge-base", "--is-ancestor", commit, "HEAD")[0]:
        return f"{name}: its update command finished, but {version} isn't in {clean(project['folder'])}."
    return None


def check_folder(folder, user):
    path = Path(folder).expanduser() if not folder.startswith("~") else \
        Path(pwd.getpwnam(user).pw_dir) / folder[1:].lstrip("/")
    if not path.is_absolute() or not path.is_dir():
        raise Problem(f"There is no folder {clean(path)}.")
    return str(path)
