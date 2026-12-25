"""Finds updates, decides which may go in, and installs them."""
import calendar
import contextlib
import http.client
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import VERSION, projects
from .ages import Ages, apt_date, find_mirrors, is_ubuntu, newest_date, snap_date
from .catalog import SELF, Catalog, Item, app_names, desktop_name, pretty
from .common import (ASK, AUTO, DAY, ENV, LISTS, LOCK, NEVER, STATE, STATUS, UNATTENDED, Problem,
                     clean, hold, host, plural, read_json, run, short, write_json, write_text)
from .rules import AUTOMATIC, OWNER, Rules, editing, log

PREFS = Path("/etc/apt/preferences")
UPGRADE = ["--with-new-pkgs", "upgrade"]          # never removes anything
QUIET = ["-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold"]


class Refused(Problem):
    """apt can't do what was asked in this combination."""


def parse_simulation(text):
    """({(package, version): installed version or None}, [packages removed])"""
    found = {(m[1], m[3]): m[2] for m in
             re.finditer(r"^Inst (\S+) (?:\[([^\]]*)\] )?\((\S+) ", text, re.M)}
    return found, re.findall(r"^Remv (\S+)", text, re.M)


def parse_policy(text):
    """({(package, version): [(url, suite)]}, {package: installed version})"""
    found, installed, name, version = {}, {}, None, None
    for line in text.splitlines():
        if line and not line[0].isspace():
            name, version = line.rstrip().removesuffix(":"), None
        elif m := re.match(r"^ (\*\*\*|   ) (\S+) -?\d+(?: |$)", line):
            version = m[2]
            if m[1] == "***":
                installed[name] = version
        elif version and (m := re.match(
                r"^\s+-?\d+ ([a-z+]+:/\S+)(?: (\S+))?(?: \S+)? +Packages$", line)):
            suite = (m[2] or "").rpartition("/")[0]
            found.setdefault((name, version), []).append((m[1], suite))
    return found, installed


def parse_candidates(text):
    """{package: the version apt would pick}, without the ones Ubuntu is still
    handing out to a few computers at a time."""
    found, phased, name = {}, set(), None
    for line in text.splitlines():
        if line and not line[0].isspace():
            name = line.rstrip().removesuffix(":")
        elif m := re.match(r"^  Candidate: (\S+)", line):
            found[name] = m[1]
        elif m := re.match(r"^ (?:\*\*\*|   ) (\S+) -?\d+ \(phased (\d+)%\)", line):
            if int(m[2]) < 100:
                phased.add((name, m[1]))
    return {n: v for n, v in found.items() if (n, v) not in phased and v != "(none)"}


def preferences(blocked):
    """Makes exactly these versions uninstallable. Ours come first, because apt
    obeys the first entry it finds for a package."""
    ours = "\n".join(f"Package: {name}\nPin: version {version}\nPin-Priority: -1\n"
                     for name, version in sorted(blocked))
    return ours + ("\n" + PREFS.read_text() if PREFS.exists() else "")


class Steady:
    """Output that carries on when the terminal is closed."""

    def __init__(self, stream):
        self.stream = stream

    def write(self, text):
        with contextlib.suppress(OSError, ValueError):
            self.stream.write(text)
        return len(text)

    def flush(self):
        with contextlib.suppress(OSError, ValueError):
            self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)


@contextlib.contextmanager
def only_one():
    """One run at a time, which closing the terminal doesn't cut short."""
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    sys.stdout = Steady(sys.stdout)
    try:
        with hold(LOCK, wait=False):
            yield
    finally:
        sys.stdout = sys.stdout.stream


@contextlib.contextmanager
def uninterrupted():
    """Ctrl-C in here would leave packages half installed, so it does nothing."""
    before = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, before)


def system_series():
    release = dict(re.findall(r'^(\w+)="?([^"\n]*)"?$', Path("/etc/os-release").read_text(), re.M))
    series = release.get("UBUNTU_CODENAME") or release.get("VERSION_CODENAME")
    if not series:
        raise Problem("This only works on Ubuntu and systems based on it.")
    return series


class Apt:
    """apt, looking at a private copy of the package lists. Nothing published
    after the check can slip in, because this copy doesn't change."""

    def __init__(self, snapshot):
        self.lists, self.options = LISTS, []
        if snapshot:
            self.lists = STATE / "lists"
            shutil.rmtree(self.lists, ignore_errors=True)
            (self.lists / "partial").mkdir(parents=True)
            for f in LISTS.iterdir():
                if f.is_file() and f.name != "lock":
                    try:
                        os.link(f, self.lists / f.name)
                    except OSError:
                        shutil.copy2(f, self.lists / f.name)
            self.options = ["-o", f"Dir::State::lists={self.lists}/",
                            "-o", f"Dir::Cache::pkgcache={STATE}/pkgcache.bin",
                            "-o", f"Dir::Cache::srcpkgcache={STATE}/srcpkgcache.bin"]
            for cache in STATE.glob("*pkgcache.bin"):
                cache.unlink()
        self.native = run("dpkg", "--print-architecture").strip()

    @contextlib.contextmanager
    def blocking(self, blocked):
        with tempfile.NamedTemporaryFile("w", prefix="safe-upgrade-", suffix=".pref") as f:
            f.write(preferences(blocked))
            f.flush()
            os.chmod(f.name, 0o644)
            yield [*self.options, "-o", f"Dir::Etc::Preferences={f.name}"]

    def simulate(self, blocked, command):
        with self.blocking(blocked) as options:
            p = subprocess.run(["apt-get", "-s", *options, *command], capture_output=True,
                               encoding="utf-8", errors="replace", env=ENV)
        if p.returncode:
            raise Refused(f"apt can't do this: {clean(p.stderr)[-300:]}")
        return parse_simulation(p.stdout)

    def policy(self, names):
        return parse_policy(run("apt-cache", *self.options, "policy", *names)) if names else ({}, {})

    def sources(self, names):
        found, name = {}, None
        if names:
            for line in run("apt-cache", *self.options, "show", "--no-all-versions", *names,
                            check=False).splitlines():
                if line.startswith("Package: "):
                    name = line.split()[1]
                    found.setdefault(name, name)
                elif line.startswith("Source: ") and name:
                    found[name] = line.split()[1]
        return found


def installed_packages():
    """{package: (source, version)}, packages for a second architecture left out."""
    found = {}
    for line in run("dpkg-query", "-W", "-f",
                    "${db:Status-Status}|${binary:Package}|${source:Package}|${Version}\n").splitlines():
        status, name, source, version = line.split("|")
        if status != "not-installed" and status != "config-files":
            found.setdefault(name.split(":")[0], (source, version))
    return found


def versions_now(names):
    text = run("dpkg-query", "-W", "-f", "${db:Status-Status}|${binary:Package}|${Version}\n",
               *names, check=False) if names else ""
    found = {}
    for line in text.splitlines():
        status, name, version = line.split("|")
        if status == "installed":
            found[name] = version
            found.setdefault(name.split(":")[0], version)
    return found


def snap_facts():
    """[(name, version, menu name, held)], or None when snapd can't be asked."""
    if not Path("/run/snapd.socket").exists() or not shutil.which("snap"):
        return []
    try:
        rows = [line.split() for line in run("snap", "list").splitlines()[1:]]
    except Problem:
        return None
    facts = []
    for row in rows:
        files = sorted(Path("/var/lib/snapd/desktop/applications").glob(f"{row[0]}_*.desktop"))
        menu = next((n for f in files if (n := desktop_name(f))), None)
        facts.append((row[0], row[1], menu, "held" in row[-1].split(",")))
    return facts


class Run:
    """One look at the system: what is installed, what is new, what may go in."""

    def __init__(self, rules, live):
        self.rules, self.live, self.problems = rules, live, []
        self.series, self.ages = system_series(), Ages()
        self.previous = read_json(STATUS, {})
        self.rows, self.blocked, self.snap_rows, self.removes = {}, set(), {}, []
        self.held_kernel = False
        self.unreachable, self.why_not, self.last_start = set(), {}, {}

    # --- getting ready ---

    def prepare(self):
        """Finishes anything a crash or power cut left half done."""
        if self.audit():
            with uninterrupted():
                subprocess.run(["dpkg", "--configure", "-a", "--force-confdef", "--force-confold"],
                               env={**os.environ, "DEBIAN_FRONTEND": "noninteractive"})
            if broken := self.audit():
                self.problems.append(broken)

    @staticmethod
    def audit():
        bad = run("dpkg", "--audit", check=False)
        names = re.findall(r"^ (\S+)", bad, re.M)
        return (f"{plural(len(names), 'package')} only half installed ({', '.join(names[:4])}). "
                "Run: sudo dpkg --configure -a") if bad.strip() else ""

    def refresh(self, patient):
        """Fetches the package lists. The automatic run tries for a while, since the
        network may not be up yet, or another program may be using apt."""
        tries = 6 if patient else 1
        for attempt in range(tries):
            # Without this option apt calls it a success when a repository is unreachable.
            p = subprocess.run(["apt-get", "update", "-qq", "-o", "APT::Update::Error-Mode=any"],
                               capture_output=True, encoding="utf-8", errors="replace", env=ENV)
            if p.returncode == 0:
                return
            if attempt + 1 < tries:
                time.sleep(int(os.environ.get("SAFE_UPGRADE_RETRY", 60)))
        error = p.stderr.strip()
        if "lock" in error.lower():
            self.problems.append("Another program was using apt the whole time, so updates weren't checked.")
        else:
            hosts = sorted(set(re.findall(r"https?://([^/\s]+)", error)))
            self.problems.append("Couldn't check for updates at " +
                                 (", ".join(hosts[:3]) or "every repository") + ".")

    # --- looking ---

    def look(self):
        if newest_date(LISTS) > self.ages.now + DAY:
            raise Problem("This computer's clock is behind, so nothing can be judged by its age. "
                          "Set the date and time first.")
        self.apt = Apt(snapshot=self.live)
        self.installed = installed_packages()
        text = run("apt-cache", *self.apt.options, "policy", *sorted(self.installed))
        self.policy, self.versions = parse_policy(text)
        find_mirrors({o for found in self.policy.values() for o in found}, self.apt.lists)
        self.behind = {n: v for n, v in parse_candidates(text).items()
                       if self.versions.get(n) and v != self.versions[n] and self.newer(v, self.versions[n])}
        self.offers = {}              # {package: every repository that has it}
        for (name, _), found in self.policy.items():
            self.offers.setdefault(name, set()).update(u for u, _ in found)
        origins = {n: [u for u, _ in self.policy.get((n, v), [])] or sorted(self.offers.get(n, ()))
                   for n, v in self.versions.items()}
        # Where outside software came from, for when that version is no longer offered.
        self.came_from = {n: u for n, u in self.previous.get("came_from", {}).items() if n in self.installed}
        for n, v in self.versions.items():
            if urls := [u for u, _ in self.policy.get((n, v), [])]:
                self.came_from.pop(n, None)
                if not is_ubuntu(urls):
                    self.came_from[n] = urls
        self.held = {n.split(":")[0] for n in run("apt-mark", "showhold").split()}
        chosen = {n.split(":")[0] for n in run("apt-mark", "showmanual").split()}
        snaps = snap_facts()
        if snaps is None:
            self.problems.append("Couldn't check the snaps.")
        self.snaps_installed = {s[0]: s[1] for s in snaps or ()}
        facts = (self.installed, origins, chosen, app_names())
        self.catalog = Catalog(*facts, self.rules.own_projects(), snaps or ())
        if self.follow_packages():
            self.catalog = Catalog(*facts, self.rules.own_projects(), snaps or ())
        self.projects, self.project_rows = {}, {}
        try:
            self.projects = projects.load()
        except Problem as e:
            self.problems.append(str(e))
        for i, p in self.projects.items():
            item = Item(i, p["name"], "Your projects", ASK, f"From github.com/{p['repo']}." + (
                "" if p.get("command") else " Update it yourself, then tick it here so it stops waiting."))
            self.catalog.add(item, None, "")
            try:
                item.version = projects.installed_version(p)
            except Problem as e:
                self.problems.append(str(e))
        me = self.catalog.add(Item(*SELF[:2], "Apps", *SELF[2:]), None, VERSION)
        me.version = VERSION

    def follow_packages(self):
        """Keeps rules attached to their packages. Installing an app someone only
        had pieces of, or the other way round, changes the line it is on, and
        Never or a lock must not get lost over that."""
        def moves(rules):
            for old in list(rules.items):
                kind, _, name = old.partition(":")
                if kind == "app" and old not in self.catalog.items and name in self.installed:
                    line = self.catalog.line[name]
                    new = line.id if line.id.startswith("app:") else f"src:{self.installed[name][0]}"
                elif kind == "src" and name in self.catalog.of_source:
                    new = self.catalog.of_source[name].id
                else:
                    continue
                yield old, new

        if not list(moves(self.rules)):
            return False
        if not self.live:
            for old, new in list(moves(self.rules)):
                self.rules.move(old, new)
            return True
        with editing() as rules:
            for old, new in list(moves(rules)):
                rules.move(old, new)
        self.rules = rules
        return True

    def moved(self, name, urls):
        """Whether an update comes from somewhere else than the installed version,
        such as another repository offering a higher number of an Ubuntu package."""
        if not urls or is_ubuntu(urls) or name not in self.installed:
            return False
        now = [u for u, _ in self.policy.get((name, self.versions.get(name)), [])]
        known = now or self.came_from.get(name, [])
        return not set(known) & set(urls) if known else is_ubuntu(self.offers.get(name, ()))

    def ready(self, row):
        """Old enough, and not replaced before it was. A version that needed a
        quick successor may have been hacked or broken, so it is skipped for good."""
        wait = self.rules.wait_hours * 3600
        return self.ages.now - row["start"] >= wait and not self.replaced(row)

    def replaced(self, row):
        after = row.get("next_start")
        return after is not None and after - row["start"] < self.rules.wait_hours * 3600

    def plan(self, command, may_install):
        """Asks apt again and again, blocking every version that may not go in,
        until its plan holds only versions that may."""
        while True:
            found, removed = self.apt.simulate(self.blocked, command)
            if bad := found.keys() & self.blocked:
                raise Problem(f"apt wants to install {sorted(bad)[0][0]} although it is held back. "
                              "Check the files in /etc/apt/preferences.d. Nothing was installed.")
            new = sorted(found.keys() - self.rows.keys())
            if new:
                self.learn(new, found)
            block = {k for k in found if not may_install(self.rows[k])}
            if not block:
                if self.kernel_without_driver(found):
                    continue
                return found, removed
            self.blocked |= block

    def learn(self, new, found):
        names = sorted({n for n, _ in new})
        policy, _ = self.apt.policy(names)
        sources = self.apt.sources(sorted({n.split(":")[0] for n in names}))

        def date(key):
            name, version = key
            origins = policy.get(key, [])
            memory = "|".join((name, version, *sorted({u for u, _ in origins})))
            return memory, self.ages.published(memory) or apt_date(
                name, version, origins, self.series, self.apt.native, self.apt.lists)

        with ThreadPoolExecutor(4) as pool:
            dates = list(pool.map(date, new))
        for key, (memory, published) in zip(new, dates):
            name = key[0].split(":")[0]
            source = sources.get(name) or self.installed.get(name, (name,))[0]
            urls = [u for u, _ in policy.get(key, [])]
            self.rows[key] = {"item": self.catalog.classify(name, source, urls).id,
                              "source": self.installed.get(name, (source,))[0], "urls": urls,
                              "package": name, "moved": self.moved(name, urls), "held": name in self.held,
                              "old": found[key], "start": self.ages.start(memory, published),
                              # apt offers newer versions first, so the last one seen is the successor
                              "next_start": self.last_start.get(key[0])}
        for key in new:
            self.last_start[key[0]] = self.rows[key]["start"]

    def kernel_without_driver(self, found):
        """Computers with Ubuntu's ready-made NVIDIA driver need the matching piece
        for each new kernel. If it isn't coming along, the kernel has to wait."""
        have = {m[1]: m[2] for n in self.installed
                if (m := re.fullmatch(r"linux-modules-nvidia-(.+)-\d+\.\d+\.\d+-\d+-(\w+)", n))}
        names = {n for n, _ in found}
        for name in names:
            m = re.fullmatch(r"linux-image-(?:unsigned-)?(\d+\.\d+\.\d+-\d+)-(\w+)", name)
            if m and have and not any(
                    f"linux-modules-nvidia-{branch}-{m[1]}-{m[2]}" in names | self.installed.keys()
                    for branch, flavor in have.items() if flavor == m[2]):
                self.blocked |= {k for k in found if self.rows[k]["item"] == "kernel"}
                self.held_kernel = True
                return True
        return False

    def look_for_updates(self):
        """Fills in every pending version, then forgets the blocks again."""
        self.plan(["full-upgrade"], lambda row: self.choice(row) != NEVER and self.ready(row))
        # apt keeps quiet about updates it can't fit in. Those must show up too.
        seen = {n for n, _ in self.rows}
        lost = {(n, v): self.versions[n] for n, v in self.behind.items() if n not in seen}
        if lost:
            self.learn(sorted(lost), lost)
        self.blocked = set()
        _, self.removes = self.plan(["full-upgrade"], self.allowed())
        self.blocked, self.held_kernel = set(), False
        self.plan_snaps()
        self.plan_projects()

    def plan_projects(self):
        for i, p in self.projects.items():
            try:
                found = projects.newer(p, projects.releases(p["repo"]), self.ages)
            except Problem as e:
                self.problems.append(str(e))
                continue
            rows = [{"item": i, "version": v, "commit": c, "old": self.catalog.items[i].version, "start": s}
                    for v, c, s in found]
            for row, successor in zip(rows[1:], rows):
                row["next_start"] = successor["start"]
            if rows:                      # the newest that is old enough, else the newest
                self.project_rows[i] = (next((r for r in rows if self.ready(r)), rows[0]), rows[0])

    def project_install(self, may_install, now=()):
        done = []
        for i, (aged, newest) in self.project_rows.items():
            row = newest if i in now else aged
            if not may_install(row):
                continue
            if problem := projects.update(self.projects[i], row["version"], row["commit"]):
                self.problems.append(problem)
                continue
            self.projects[i]["have"] = row["version"]
            projects.note_version(i, row["version"])
            row["done"] = True
            done.append((i, row["old"], row["version"]))
        return done

    def plan_snaps(self):
        if not self.snaps_installed:
            return
        try:
            lines = run("snap", "refresh", "--list").splitlines()[1:]
            for name, version, revision, *_ in map(str.split, lines):
                key = f"snap|{name}|{revision}"
                published = self.ages.published(key) or snap_date(run("snap", "info", name), revision)
                self.snap_rows[name] = {"item": self.catalog.of_snap[name], "version": version,
                                        "revision": revision, "old": self.snaps_installed.get(name),
                                        "start": self.ages.start(key, published)}
        except (Problem, ValueError, KeyError):
            self.problems.append("Couldn't check the snap store for updates.")

    def setting(self, item_id):
        item = self.catalog.items.get(item_id)
        return self.rules.setting(item) if item else ASK

    def choice(self, row):
        """The setting that counts for one update. A rule for the project counts
        even if it is younger than the list, and an update from a new place asks."""
        settings = [self.rules.get(i)["setting"] for i in self.other_names(row) if "setting" in self.rules.get(i)]
        if row["item"] != "rest" or not settings:
            settings.append(self.setting(row["item"]))
        setting = max(settings, key=[AUTO, ASK, NEVER].index)
        by_hand = row["item"] in self.projects and not self.projects[row["item"]].get("command")
        return ASK if setting == AUTO and (row.get("moved") or by_hand) else setting

    @staticmethod
    def other_names(row):
        return [f"src:{row['source']}", f"app:{row['package']}"] if "package" in row else []

    # --- installing ---

    def picked(self, row, ids):
        return row["item"] in ids or f"src:{row.get('source')}" in ids

    def allowed(self, chosen=(), now=(), bot=False):
        def test(row):
            if self.picked(row, chosen) and not (bot and self.off_limits(row)):
                # Something that changed hands has to be asked for by name.
                if row.get("moved") and (bot or (row["item"] == "rest" and f"src:{row['source']}" not in chosen)):
                    return False
                return self.picked(row, now) or self.ready(row)
            return self.choice(row) == AUTO and self.ready(row)
        return test

    def off_limits(self, row):
        return any(self.rules.locked(i) for i in [row["item"], *self.other_names(row)])

    def apt_install(self, command, may_install, ask=None):
        """Returns [(package, old, new)] that really went in."""
        for _ in range(5):
            wanted, removed = self.plan(command, may_install)
            if self.held_kernel:
                self.problems.append("The new kernel has no matching NVIDIA driver yet, so it has to wait.")
                self.held_kernel = False
            if not wanted:
                return []
            if removed and not ask:
                raise Problem(f"This would remove {', '.join(removed[:6])}. Nothing was installed.")
            if self.download(command, wanted, removed):
                break
        else:
            raise Problem("Couldn't download the updates. Nothing was installed.")
        if removed and not ask(removed, sorted({n.split(":")[0] for n, _ in wanted})):
            raise Problem("Nothing was installed.")
        started = versions_now([n for n, _ in wanted])
        inhibit = ["systemd-inhibit", "--what=shutdown:sleep", "--who=safe-upgrade",
                   "--why=Installing updates"] if Path("/run/systemd/system").exists() \
            and shutil.which("systemd-inhibit") else []
        with self.apt.blocking(self.blocked) as options, uninterrupted():
            code = subprocess.run([*inhibit, *self.apt_get(removed), *options, *command], env=self.calm()).returncode
        ended = versions_now([n for n, _ in wanted])
        done = [(n, started.get(n), v) for n, v in sorted(wanted) if ended.get(n) == v and started.get(n) != v]
        if broken := self.audit():
            self.problems.append(broken)
        elif code or any(ended.get(n) != v for n, v in wanted):
            missing = sorted({n.split(":")[0] for n, v in wanted if ended.get(n) != v})
            self.problems.append(f"{plural(len(missing), 'package')} failed to install: "
                                 f"{', '.join(missing[:5])}.")
        return done

    @staticmethod
    def apt_get(removed):
        return ["apt-get", "-y", *([] if removed else ["--no-remove"]), *QUIET, "-o", "DPkg::Lock::Timeout=600"]

    @staticmethod
    def calm():
        """Nobody may be there to answer questions."""
        return {**os.environ, "DEBIAN_FRONTEND": "noninteractive", "NEEDRESTART_SUSPEND": "1"}

    def download(self, command, wanted, removed):
        """Fetches everything first. If a repository can't be reached, its updates
        are left out, so the rest can still go in. False means: plan again."""
        with self.apt.blocking(self.blocked) as options:
            p = subprocess.run([*self.apt_get(removed), "--download-only", *options, *command], env={
                **self.calm(), "LC_ALL": "C", "LANGUAGE": "C"}, stderr=subprocess.PIPE, encoding="utf-8", errors="replace")
        if p.returncode == 0:
            return True
        hosts = {host(u) for u in re.findall(r"Failed to fetch (\S+)", p.stderr)}
        out = {k for k in wanted if hosts & {host(u) for u in self.rows[k]["urls"]}}
        if not out:
            raise Problem(f"Couldn't download the updates: {clean(p.stderr)[-200:]}")
        for h in sorted(hosts - self.unreachable):
            self.problems.append(f"Couldn't download from {clean(h)}, so its updates have to wait.")
        self.unreachable |= hosts
        self.blocked |= out
        return False

    def apt_pick(self, ids, now, bot, ask):
        """Installs the chosen items. If they don't go together, tries them one at
        a time, and says what is missing for the ones that can't."""
        names = {n for (n, _), row in self.rows.items() if row["old"] and self.picked(row, ids)}
        held = {n.split(":")[0] for n in names} & self.held
        if held:
            self.problems.append(f"{', '.join(sorted(held)[:4])}: held with apt-mark. To release: "
                                 f"sudo apt-mark unhold {' '.join(sorted(held)[:4])}")
        names = sorted(n for n in names if n.split(":")[0] not in held)
        if not names:
            return []
        self.blocked = set()
        try:
            return self.apt_install(["--only-upgrade", "install", *names], self.allowed(ids, now, bot), ask)
        except Refused as e:
            if len(ids) > 1:
                return [d for i in sorted(ids) for d in self.apt_pick({i}, now & {i}, bot, ask)]
            name = self.name_of(next(iter(ids)))
            others = self.also_needed(names, ids, now)
            self.problems.append(f"{name} also needs: {', '.join(others)}. Install them together."
                                 if others else f"{name} can't be installed right now. {e}")
            return []

    def name_of(self, item_id):
        item = self.catalog.items.get(item_id)
        return item.name if item else item_id.partition(":")[2]

    def also_needed(self, names, ids, now):
        """What else an item would pull in if everything that is old enough could go."""
        chosen = self.allowed(ids, now)
        self.blocked = set()
        try:
            found, _ = self.plan(["--only-upgrade", "install", *names],
                                 lambda row: chosen(row) or (self.choice(row) != NEVER and self.ready(row)))
        except Problem:
            return []
        return sorted({self.name_of(self.rows[k]["item"]) for k in found if not chosen(self.rows[k])})

    def explain_leftovers(self):
        """After an automatic run: why something on Auto Update still didn't go in."""
        self.why_not = {}
        left = {}
        now = versions_now({n for n, _ in self.rows})
        for (name, version), row in self.rows.items():
            if row["old"] and self.choice(row) == AUTO and self.ready(row) and not row["held"] \
                    and now.get(name) != version and not self.newer(now.get(name), version):
                left.setdefault(row["item"], []).append((name, row))
        for item_id, found in list(left.items())[:8]:
            names = sorted({n for n, _ in found})
            away = {host(u) for _, r in found for u in r["urls"]} & self.unreachable
            if away:
                self.why_not[item_id] = f"{clean(sorted(away)[0])} couldn't be reached. It is tried again at the next run."
                continue
            self.blocked, reason = set(), ""
            try:
                _, removed = self.plan(["--only-upgrade", "install", *names], self.allowed({item_id}))
                if removed:
                    reason = f"It would remove {', '.join(removed[:4])}. Tick it to decide."
            except Problem:
                if others := self.also_needed(names, {item_id}, ()):
                    reason = f"It needs {' and '.join(others[:3])} first. Install them together."
            self.why_not[item_id] = reason or "apt couldn't fit it in this time. It is tried again at the next run."

    def why_nothing(self, ids):
        rows = [row for row in [*self.rows.values(), *self.snap_rows.values(),
                             *(p[0] for p in self.project_rows.values())] if self.picked(row, ids)]
        if not rows:
            return "There is no update for this. If you expected one, its repository may not have it yet."
        left = min((row["start"] for row in rows if not self.replaced(row)), default=self.ages.now) + self.rules.wait_hours * 3600 - self.ages.now
        return f"The update is too new. It is ready in {left / 3600:.0f} hours, or use --now." if left > 0 \
            else "apt found nothing it could install."

    def snap_install(self, may_install):
        """Snaps can't be told which version to take, so look again right before."""
        done = []
        for name, row in self.snap_rows.items():
            if not may_install(row):
                continue
            offers = {f[0]: f[2] for f in map(str.split, run(
                "snap", "refresh", "--list", check=False).splitlines()[1:]) if len(f) > 2}
            if offers.get(name) != row["revision"]:
                print(f"{name}: a newer version just came out, so it waits again.")
                continue
            print(f"Updating {name}...", flush=True)
            with uninterrupted():
                p = subprocess.run(["snap", "refresh", name], capture_output=True, encoding="utf-8", errors="replace")
            if p.returncode == 0:
                row["done"] = True
                done.append((name, row["old"], row["version"]))
            elif "running apps" in p.stderr or "has running" in p.stderr:
                row["open"] = True
            else:
                self.problems.append(f"{name} was not updated: {clean(p.stderr)[-160:]}")
        return done

    def record(self, done, by, why):
        """Notes what went in, grouped by the names people know."""
        groups = {}
        for name, old, new in done:
            row = next((r for (n, v), r in self.rows.items() if n == name and v == new), None) \
                or self.snap_rows.get(name) or {"item": name}
            item = self.catalog.items[row["item"]]
            label = row.get("source", item.name) if item.id == "rest" else item.name
            brief = clean if item.section == "Your projects" else lambda v: pretty(item.id, v)
            groups.setdefault(label, (brief(old or ""), brief(new)))
        if groups:
            log(by, "installed", why, items=[[n, *v] for n, v in groups.items()])
        return len(groups)

    # --- telling ---

    def write_status(self, auto=False, count=0, announce=False):
        names = sorted({n for n, _ in self.rows})
        now = versions_now(names)
        pending, projects = {}, {}
        for (name, version), row in self.rows.items():
            if now.get(name) == version or self.newer(now.get(name), version):
                continue
            if now.get(name) is None and not row["old"] and not name.startswith("linux-image-"):
                continue               # a new helper package, not an update by itself
            pending.setdefault(row["item"], []).append((name, version, row))
        items = []
        for item in self.catalog.ordered():
            versions = pending.get(item.id, [])
            snaps = [(n, r) for n, r in self.snap_rows.items() if r["item"] == item.id and not r.get("done")]
            items.append(self.describe(item, versions, snaps))
        for name, version, row in pending.get("rest", []):
            if self.replaced(row):
                continue
            p = projects.setdefault(row["source"], {"new": short(version), "start": row["start"]})
            p["start"] = min(p["start"], row["start"])
        self.ages.track([i["id"] for i in items if i["new"]])
        self.ages.save()
        for i in items:
            i["since"] = self.ages.pending.get(i["id"])
        count_before = self.previous.get("installed", [])
        entry = [{"when": time.time(), "count": count}] if count else []
        write_json(STATUS, {
            "format": 1, "app": VERSION, "host": os.uname().nodename, "checked": self.ages.now,
            "auto_ran": self.ages.now if auto else self.previous.get("auto_ran", 0),
            "announced": time.time() if announce else self.previous.get("announced", 0),
            "problems": self.problems, "removes": sorted({n.split(":")[0] for n in self.removes}),
            "items": items, "installed": (count_before + entry)[-100:],
            "projects": {s: {**p, **projects.get(s, {})} for s, p in self.catalog.projects.items()},
            "sources": {n: s for s, p in self.catalog.projects.items() for n in p["packages"] if n != s},
            "came_from": self.came_from})
        STATE.chmod(0o755)
        share_never()

    @staticmethod
    def newer(have, than):
        return bool(have) and subprocess.run(
            ["dpkg", "--compare-versions", have, "gt", than]).returncode == 0

    def describe(self, item, versions, snaps):
        """The facts about one item. Whether it is ready is worked out when it is
        shown, because that depends on the time and on the current setting."""
        new, start, targets = "", None, {}
        if versions:
            newest = {}
            for v in versions:             # what apt offered first
                newest.setdefault(v[0], v)
            aged = [v for v in versions if self.ready(v[2])] or list(newest.values())
            main = next((v for v in aged if v[0].split(":")[0] == next(
                (p for p in item.packages if pretty(item.id, self.installed[p][1]) == item.version), None)), None)
            image = next((v for v in aged if v[0].startswith("linux-image-")), None)
            pick = (image or main) if item.id == "kernel" else main
            sources = {v[2]["source"] for v in aged}
            if item.id == "rest":
                new = plural(len({v[2]["source"] for v in versions}), "small update")
            else:
                new = pretty(item.id, pick[1]) if pick else plural(len(sources), "update")
                if new == item.version:
                    new = "newer build"
            start = max(v[2]["start"] for v in aged) if self.ready(aged[0][2]) else min(
                v[2]["start"] for v in aged)
            for name, version, _ in aged:
                targets.setdefault(name, version)
        for name, row in snaps:
            new = short(row["version"]) if item.id != "snap-parts" else plural(len(snaps), "update")
            new = "newer build" if new == item.version else new
            start = row["start"]
        if item.id in self.project_rows and not any(r.get("done") for r in self.project_rows[item.id]):
            new, start = self.project_rows[item.id][0]["version"], self.project_rows[item.id][0]["start"]
        elif item.id in self.project_rows:
            item.version = self.projects[item.id]["have"]
        moved = [v for v in versions if v[2]["moved"]]
        if item.id == "self":
            new, start = self.own_update()
        return {"id": item.id, "name": item.name, "section": item.section, "have": item.version,
                "new": new, "start": start, "targets": targets,
                "recommended": item.recommended, "about": item.about, "wrong": item.wrong,
                "open": any(r.get("open") for _, r in snaps), "packages": item.packages,
                "held": bool(versions) and all(v[2]["held"] for v in versions),
                "why_not": self.why_not.get(item.id, ""), "by_hand": item.id in self.projects and not self.projects[item.id].get("command"),
                "moved": f"{moved[0][2]['package']} from {host(moved[0][2]['urls'][0])}" if moved else ""}

    def own_update(self):
        """A newer release of this app, if it came from GitHub."""
        try:
            origin = (Path(__file__).parent / "origin").read_text().strip()
            m = re.search(r"github\.com[/:]([\w.-]+/[\w.-]+?)(?:\.git)?$", origin)
            request = urllib.request.Request(f"https://api.github.com/repos/{m[1]}/releases/latest",
                                             headers={"User-Agent": f"safe-upgrade/{VERSION}"})
            with urllib.request.urlopen(request, timeout=10) as r:
                release = json.load(r)
            latest = release["tag_name"].lstrip("v")
            number = lambda v: [int(x) for x in v.split(".")]
            if number(latest) > number(VERSION):
                published = time.strptime(release["published_at"], "%Y-%m-%dT%H:%M:%SZ")
                return latest, calendar.timegm(published)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException):
            pass
        return "", None


def share_never():
    """Makes Ubuntu's automatic security updates respect 'Ignore' as well."""
    status, rules = read_json(STATUS, {}), Rules()
    names, projects = set(), status.get("projects", {})
    for i in status.get("items", []):
        if i["section"] != "Not updated by this" and rules.effective(i["id"], i["recommended"]) == NEVER:
            names |= set(i["packages"])
    for item_id, rule in rules.items.items():       # rules younger than the last check
        packages = set(projects.get(item_id[4:], {}).get("packages", [])) if item_id.startswith("src:") else set()
        names = names | packages if rules.effective(item_id, AUTO) == NEVER else names - packages
    text = ("// Written by safe-upgrade: everything set to Ignore. Changes here are overwritten.\n"
            "Unattended-Upgrade::Package-Blacklist {\n"
            + "".join(f'    "^{re.sub(r"[^a-z0-9-]", ".", n)}$";\n' for n in sorted(names)) + "};\n")
    if UNATTENDED.parent.is_dir() and (not UNATTENDED.exists() or UNATTENDED.read_text() != text):
        write_text(UNATTENDED, text)


def start(rules, patient=False):
    r = Run(rules, live=True)
    r.prepare()
    print("Checking for updates. This can take a minute...", flush=True)
    r.refresh(patient)
    r.look()
    r.look_for_updates()
    r.rules = Rules()                 # someone may have changed them meanwhile
    return r


def check():
    """Looks, installs nothing."""
    with only_one():
        r = start(Rules())
        r.write_status()
        return r.problems


def update_all(by=OWNER):
    """Installs everything on Auto Update that is old enough. The computer
    does this by itself on a schedule; the owner can also do it at any moment."""
    scheduled = by == AUTOMATIC
    try:
        with only_one():
            r = start(Rules(), patient=scheduled)
            done = r.apt_install(UPGRADE, r.allowed())
            r.rules = Rules()
            done += r.snap_install(r.allowed())
            done += r.project_install(r.allowed())
            r.explain_leftovers()
            count = r.record(done, by, "")
            r.write_status(auto=True, count=count, announce=scheduled)
            return count, r.problems
    except Exception as e:
        # A run that fails must be as loud as one that works.
        status = {"checked": 0, "items": [], **read_json(STATUS, {})}
        status["problems"] = [f"The last update run failed: {clean(e)[-300:]}"]
        write_json(STATUS, {**status, "failed": time.time()})
        raise


def install(ids, by=OWNER, why="", now=(), ask=None):
    """Installs the chosen items, and only what they need along with them.
    now: the ones that don't have to be old enough."""
    ids, now, bot = set(ids), set(now), by != OWNER
    with only_one():
        if bot and not why:
            raise Problem("Say why, with --why. Nothing was installed.")
        r = start(Rules())
        if bot:
            for i in ids:
                inside = i.startswith("src:") and i[4:] in r.catalog.projects
                if r.rules.off_limits(i, inside):
                    raise Problem(f"{r.name_of(i)} is locked by the owner, so a bot can't install it.")
                if r.setting("rest" if inside else i) == NEVER:
                    raise Problem(f"{r.name_of(i)} is set to Ignore. Change the setting first.")
        done = []
        if "removals" in ids:
            done += r.apt_install(["full-upgrade"], r.allowed(), ask)
        picked = ids - {"removals"}
        done += r.apt_pick(picked, now, bot, ask) if picked else []
        test = r.allowed(picked, now, bot)
        done += r.snap_install(lambda row: r.picked(row, picked) and test(row))
        done += r.project_install(lambda row: r.picked(row, picked) and test(row), now)
        for row in r.rows.values():
            if row["moved"] and r.picked(row, picked) and (bot or row["item"] == "rest") and \
                    not (f"src:{row['source']}" in picked and not bot):
                note = f"{row['package']} now comes from {host(row['urls'][0])}, so it was left out. "
                note += "Ask the owner first." if bot else \
                    f"If you expected that: sudo safe-upgrade install {row['package']}"
                if note not in r.problems:
                    r.problems.append(note)
        r.problems += [f"{n} is open. Close it and try again." for n, s in r.snap_rows.items() if s.get("open")]
        if not done and not r.problems:
            r.problems.append(r.why_nothing(picked))
        count = r.record(done, by, why)
        problems, r.problems = r.problems, [p for p in r.problems if "half installed" in p]
        r.write_status()
        return count, problems
