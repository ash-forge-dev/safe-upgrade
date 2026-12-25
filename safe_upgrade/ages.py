"""How old is an update?"""
import http.client
import json
import re
import subprocess
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from . import VERSION
from .common import AGES, DAY, read_json, write_json

LAUNCHPAD = "https://api.launchpad.net/1.0"
UBUNTU = f"{LAUNCHPAD}/ubuntu/+archive/primary"
STALE = timedelta(days=3 * 365)       # repository dates older than this prove nothing
KEYRING = "/usr/share/keyrings/ubuntu-archive-keyring.gpg"
MIRRORS = set()                       # other addresses proven to carry Ubuntu's own packages


def launchpad_archive(url):
    """The Launchpad archive behind a repository address, or None. Only
    Ubuntu's own hosts and signed copies of them count, so no other repository
    can borrow its dates."""
    u = urllib.parse.urlsplit(url)
    host, path = u.hostname or "", u.path.strip("/").split("/")
    if url in MIRRORS or re.fullmatch(r"([a-z0-9-]+\.)*(archive|security|ports)\.ubuntu\.com", host):
        return UBUNTU
    if host in ("ppa.launchpadcontent.net", "ppa.launchpad.net") and len(path) >= 2:
        owner, ppa = (urllib.parse.quote(p, safe="") for p in path[:2])
        return f"{LAUNCHPAD}/~{owner}/+archive/ubuntu/{ppa}"
    return None


def launchpad_date(archive, name, version, series, native):
    bare, _, arch = name.partition(":")
    query = urllib.parse.urlencode({
        "ws.op": "getPublishedBinaries", "binary_name": bare, "version": version,
        "exact_match": "true",
        "distro_arch_series": f"{LAUNCHPAD}/ubuntu/{series}/{arch or native}"})
    request = urllib.request.Request(f"{archive}?{query}",
                                     headers={"User-Agent": f"safe-upgrade/{VERSION}"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=20) as r:
                entries = json.load(r).get("entries", [])
            dates = [datetime.fromisoformat(e["date_published"]) for e in entries
                     if e.get("date_published") and e.get("pocket") != "Proposed"
                     and e.get("binary_package_version") == version]
            return min(dates, default=None)
        except (OSError, ValueError, KeyError, AttributeError, TypeError, http.client.HTTPException):
            time.sleep(attempt + 1)
    return None


def is_ubuntu(urls):
    return any(launchpad_archive(u) == UBUNTU or
               urllib.parse.urlsplit(u).hostname == "esm.ubuntu.com" for u in urls)


def release_files(url, suite, lists):
    """Where apt keeps a repository's signed index."""
    base = re.sub(r"^[a-z+]+:/+", "", url).strip("/")
    path = f"{base}/dists/{suite}" if suite and suite.strip("./") else base
    stem = re.sub(r"[^A-Za-z0-9./:+~-]", lambda c: f"%{ord(c[0]):02x}", path).replace("/", "_")
    return [f for lead in ("", "_") for end in ("_InRelease", "_._InRelease", "_Release")
            if (f := lists / f"{lead}{stem}{end}").is_file()]


def find_mirrors(origins, lists):
    """Recognizes copies of Ubuntu's archive by Ubuntu's signature, not by name."""
    for url, suite in origins:
        if is_ubuntu([url]):
            continue
        for file in release_files(url, suite, lists):
            if file.name.endswith("InRelease") and subprocess.run(
                    ["gpgv", "--keyring", KEYRING, str(file)], capture_output=True).returncode == 0:
                MIRRORS.add(url)


def newest_date(lists):
    """The latest date any repository gives, to notice a clock that is behind."""
    dates = []
    for file in lists.glob("*Release"):
        if m := re.search(r"^Date: *(.+)$", file.read_text(errors="replace"), re.M):
            try:
                dates.append(parsedate_to_datetime(m[1]).timestamp())
            except ValueError:
                pass
    return max(dates, default=0)


def release_date(url, suite, lists):
    """When a repository last changed, from the copy apt already verified.
    Everything in it is at least that old."""
    for file in release_files(url, suite, lists):
        try:
            text = file.read_text(errors="replace")
        except OSError:
            continue
        if m := re.search(r"^Date: *(.+)$", text, re.M):
            try:
                date = parsedate_to_datetime(m[1])
            except ValueError:
                return None
            date = date if date.tzinfo else date.replace(tzinfo=timezone.utc)
            return date if datetime.now(timezone.utc) - date < STALE else None
    return None


def apt_date(name, version, origins, series, native, lists):
    """Publish time of a version. With several origins the youngest counts,
    and one unknown origin makes it unknown."""
    dates = []
    for url, suite in origins:
        archive = launchpad_archive(url)
        dates.append(launchpad_date(archive, name, version, series, native)
                     if archive else release_date(url, suite, lists))
    return max(dates).timestamp() if dates and all(dates) else None


def snap_date(info, revision):
    """The day a revision was released. Only the day is known, so count from
    its end."""
    days = re.findall(rf"(\d{{4}}-\d\d-\d\d) \({re.escape(revision)}\)", info)
    if not days:
        return None
    return datetime.fromisoformat(max(days)).replace(tzinfo=timezone.utc).timestamp() + DAY


class Ages:
    """Remembers when each version was published or, failing that, first seen
    here. Also since when each item has had an update it did not get."""

    def __init__(self, path=AGES):
        self.path, self.now = path, time.time()
        data = read_json(path, {})
        self.versions = {k: v for k, v in data.get("versions", {}).items()
                         if isinstance(v, dict) and isinstance(v.get("seen"), (int, float))}
        self.pending = dict(data.get("pending", {}))

    def published(self, key):
        return self.versions.get(key, {}).get("published")

    def start(self, key, published):
        """The moment from which a version's waiting time counts."""
        v = self.versions.setdefault(key, {"seen": self.now, "published": None})
        v["seen"] = min(v["seen"], self.now)      # in case the clock was ahead
        if published and (not v["published"] or published < v["published"]):
            v["published"] = published
        return min(v["seen"], v["published"] or v["seen"])

    def track(self, pending):
        """pending: ids of items that have an update they did not get."""
        self.pending = {i: self.pending.get(i, self.now) for i in pending}

    def save(self):
        self.versions = {k: v for k, v in self.versions.items()
                         if self.now - v["seen"] < 180 * DAY}
        write_json(self.path, {"versions": self.versions, "pending": self.pending})
