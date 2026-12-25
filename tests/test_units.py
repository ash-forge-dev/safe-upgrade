"""Fast tests that touch nothing.  python3 -m unittest discover tests"""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from safe_upgrade import ages, catalog, common, engine, rules, schedule, views  # noqa: E402
from safe_upgrade.common import ASK, AUTO, DAY, NEVER, Problem  # noqa: E402

UBUNTU = ("http://archive.ubuntu.com/ubuntu",)


class Folder(unittest.TestCase):
    """Points every file at a temporary folder."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        for module, name in ((rules, "HISTORY"), (views, "STATUS"), (engine, "PREFS"), (engine, "UNATTENDED")):
            patch = mock.patch.object(module, name, self.dir / name)
            patch.start()
            self.addCleanup(patch.stop)

    def rules(self, **items):
        r = rules.Rules(self.dir / "rules.json")
        r.items = {k.replace("_", ":"): v for k, v in items.items()}
        return r


class Reading(unittest.TestCase):
    def test_simulation(self):
        text = ("Inst curl [8.1] (8.2 Ubuntu:26.04/resolute-updates [amd64])\n"
                "Inst linux-image-7 (7.0-56 Ubuntu:26.04 [amd64]) []\n"
                "Inst libc6:i386 [2.1] (2.2 Ubuntu:26.04 [i386]) [libc6:amd64 ]\n"
                "Conf curl (8.2 Ubuntu:26.04 [amd64])\nRemv old-app [1.0]\n")
        self.assertEqual(engine.parse_simulation(text), (
            {("curl", "8.2"): "8.1", ("linux-image-7", "7.0-56"): None, ("libc6:i386", "2.2"): "2.1"}, ["old-app"]))

    def test_policy(self):
        text = ("curl:\n  Installed: 8.1\n  Version table:\n     8.2 500 (phased 20%)\n"
                "        500 http://archive.ubuntu.com/ubuntu resolute-updates/main amd64 Packages\n"
                " *** 8.1 100\n        100 /var/lib/dpkg/status\n"
                "flat:\n  Version table:\n     1.0 500\n        500 https://example.com/deb/amd64  Packages\n")
        found, installed = engine.parse_policy(text)
        self.assertEqual(found, {("curl", "8.2"): [("http://archive.ubuntu.com/ubuntu", "resolute-updates")],
                                 ("flat", "1.0"): [("https://example.com/deb/amd64", "")]})
        self.assertEqual(installed, {"curl": "8.1"})

    def test_candidates_leave_out_phased_updates(self):
        text = ("a:\n  Installed: 1\n  Candidate: 2\n  Version table:\n     2 500 (phased 20%)\n *** 1 100\n"
                "b:\n  Installed: 1\n  Candidate: 2\n  Version table:\n     2 500\n *** 1 100\n"
                "c:\n  Installed: (none)\n  Candidate: (none)\n")
        self.assertEqual(engine.parse_candidates(text), {"b": "2"})

    def test_snap_date_counts_from_end_of_day(self):
        info = "  latest/stable:  1.0  2026-12-08 (2322) 70MB -\n"
        self.assertEqual(ages.snap_date(info, "2322") % DAY, 0)
        self.assertIsNone(ages.snap_date(info, "9"))

    def test_only_real_ubuntu_hosts_use_launchpad(self):
        for good in ("http://archive.ubuntu.com/ubuntu", "http://us.archive.ubuntu.com/ubuntu"):
            self.assertEqual(ages.launchpad_archive(good), ages.UBUNTU)
        for bad in ("https://example.com/ubuntu", "https://archive.ubuntu.com.example.com/ubuntu",
                    "https://example.com/archive.ubuntu.com"):
            self.assertIsNone(ages.launchpad_archive(bad), bad)

    def test_versions_are_readable(self):
        for full, brief in (("1:8.18.0-1ubuntu2.9", "8.18.0"), ("0+git.90575829", "git.90575829"), ("0", "0")):
            self.assertEqual(common.short(full), brief)
        self.assertEqual(views.change({"have": "46.0", "new": "1 update"}), "46.0, 1 update")

    def test_a_cut_off_reply_is_no_date(self):
        import http.client
        with mock.patch.object(ages.urllib.request, "urlopen", side_effect=http.client.IncompleteRead(b"")), \
                mock.patch.object(ages.time, "sleep"):
            self.assertIsNone(ages.launchpad_date(ages.UBUNTU, "a", "1", "x", "amd64"))

    def test_terminal_codes_are_removed(self):
        self.assertEqual(common.clean("ok\x1b[2Jbad\n"), "ok [2Jbad")


class Ages(Folder):
    def test_first_seen_counts_when_there_is_no_date(self):
        a = ages.Ages(self.dir / "ages.json")
        self.assertEqual(a.start("x", None), a.now)
        a.versions["x"]["seen"] -= 3 * DAY
        a.save()
        self.assertLess(ages.Ages(self.dir / "ages.json").start("x", None), a.now - 2 * DAY)

    def test_one_unknown_origin_makes_the_date_unknown(self):
        with mock.patch.object(ages, "launchpad_date", return_value=None):
            self.assertIsNone(ages.apt_date("p", "1", [(UBUNTU[0], "x")], "r", "amd64", self.dir))
        self.assertIsNone(ages.apt_date("p", "1", [], "r", "amd64", self.dir))


class Sorting(unittest.TestCase):
    def build(self, installed, own=(), names=None, chosen=(), origins=None, snaps=()):
        origins = origins or {}
        return catalog.Catalog({p: (s, "1.0-1") for p, s in installed.items()},
                               {p: origins.get(p, UBUNTU) for p in installed}, set(chosen), names or {}, own, snaps)

    def test_kernels_of_every_kind(self):
        for source in ("linux", "linux-meta", "linux-hwe-7.0", "linux-meta-hwe-7.0", "linux-signed-hwe-7.0",
                       "linux-aws", "linux-restricted-modules", "linux-meta-lowlatency"):
            self.assertEqual(catalog.Catalog.group(source)[0], "kernel", source)
        for source, group in (("linux-firmware", "graphics"), ("linux-base", "startup")):
            self.assertEqual(catalog.Catalog.group(source)[0], group)
        self.assertIsNone(catalog.Catalog.group("linuxptp"))
        for source in ("cuda-toolkit-12-8", "libcublas", "libnvjitlink", "nsight-compute-2025.1.1"):
            self.assertEqual(catalog.Catalog.group(source)[0], "cuda", source)
        for source in ("libcurl", "libcups", "libnvme"):
            self.assertIsNone(catalog.Catalog.group(source), source)

    def test_every_package_is_on_exactly_one_line(self):
        installed = {"curl": "curl", "libcurl": "curl", "brave-browser": "brave", "brave-keyring": "brave-k",
                     "docker.io": "docker.io-app", "cmake": "cmake", "tool": "tool", "byhand": "byhand"}
        other = ("https://repo.example.com/deb",)
        c = self.build(installed, own={"cmake"}, names={"brave-browser": "Brave", "byhand": "By Hand"},
                       origins={"brave-browser": other, "brave-keyring": other, "tool": ("https://x.example.org/",),
                                "byhand": ()})
        where = {p: i.name for i in c.items.values() for p in i.packages}
        self.assertEqual(sorted(p for i in c.items.values() for p in i.packages), sorted(installed))
        self.assertEqual(where, {"curl": "Everything else", "libcurl": "Everything else", "brave-browser": "Brave",
                                 "brave-keyring": "Brave", "docker.io": "Docker", "cmake": "cmake",
                                 "tool": "tool", "byhand": "By Hand"})

    def test_unknown_software_from_outside_ubuntu_asks(self):
        c = self.build({"tool": "tool"}, origins={"tool": ("https://x.example.org/",)})
        self.assertEqual(c.items["src:tool"].recommended, ASK)

    def test_snap_and_placeholder_package_of_the_same_name(self):
        c = self.build({"firefox": "firefox", "btop": "btop"}, names={"btop": "btop++"}, chosen={"btop"},
                       snaps=[("firefox", "162.0", "Firefox", False), ("core24", "1", None, False),
                              ("notes", "1", "Notes", True)])
        self.assertEqual(c.items["snap:firefox"].name, "Firefox")
        self.assertEqual(c.items["app:btop"].packages, ["btop"])
        self.assertEqual(c.items["snap:notes"].recommended, ASK)
        self.assertIn("snap-parts", c.items)


class Belonging(unittest.TestCase):
    """What the second review found: rules must hold for everything that belongs together."""
    build = Sorting.build

    def test_a_library_belongs_to_its_app(self):
        c = self.build({"gimp": "gimp", "libgimp": "gimp"}, names={"gimp": "GIMP"}, chosen={"gimp"}, own={"gimp"})
        self.assertEqual({i.id for i in c.items.values()}, {"app:gimp"})
        self.assertEqual(c.items["app:gimp"].packages, ["gimp", "libgimp"])

    def test_two_apps_on_one_host_stay_apart(self):
        c = self.build({"edge": "edge", "shell": "shell"}, names={"edge": "Edge"},
                       origins={"edge": ("https://pkg.example.com/edge",), "shell": ("https://pkg.example.com/prod",)})
        self.assertEqual(c.line["shell"].id, "src:shell")
        c = self.build({"edge": "edge", "shell": "shell"}, names={"edge": "Edge"},
                       origins={"edge": ("https://pkg.example.com/x",), "shell": ("https://pkg.example.com/x",)})
        self.assertEqual(c.line["shell"].recommended, ASK)

    def test_an_update_from_a_renamed_project_keeps_its_line(self):
        c = self.build({"tool": "old"}, own={"old"})
        self.assertEqual(c.classify("tool", "new", UBUNTU).id, "src:old")

    def test_outside_software_keeps_asking_once_it_has_a_rule(self):
        c = self.build({"tool": "tool"}, own={"tool"}, origins={"tool": ("https://x.example.org/",)})
        self.assertEqual(c.items["src:tool"].recommended, ASK)

    def test_an_app_that_looks_like_a_snap_part(self):
        c = self.build({}, snaps=[("gnome-boxes", "1", "Boxes", False), ("gnome-46-2404", "1", None, False),
                                  ("mesa-2404", "1", None, True)])
        self.assertEqual(c.of_snap, {"gnome-boxes": "snap:gnome-boxes", "gnome-46-2404": "snap-parts",
                                     "mesa-2404": "snap:mesa-2404"})

    def test_updates_from_a_new_place_ask(self):
        r = engine.Run.__new__(engine.Run)
        other, third = "https://a.example.com/", "https://b.example.com/"
        r.installed = dict.fromkeys(("vim", "tool", "gone"), ("s", "1"))
        r.versions = dict.fromkeys(r.installed, "1")
        r.policy = {("vim", "1"): [(UBUNTU[0], "x")], ("tool", "1"): [(other, "x")]}
        r.offers, r.came_from = {"vim": {UBUNTU[0], other}, "gone": {UBUNTU[0], other}}, {}
        self.assertTrue(r.moved("vim", [other]))
        self.assertFalse(r.moved("vim", [UBUNTU[0]]))
        self.assertFalse(r.moved("tool", [other]))
        self.assertTrue(r.moved("tool", [third]))
        self.assertTrue(r.moved("gone", [other]))
        r.came_from = {"gone": [other]}
        self.assertFalse(r.moved("gone", [other]))


class Deciding(Folder):
    def test_our_blocks_come_before_the_owners_pins(self):
        engine.PREFS.write_text("Package: foo\nPin: version 2*\nPin-Priority: 900\n")
        text = engine.preferences({("foo", "2.0")})
        self.assertLess(text.index("Pin-Priority: -1"), text.index("Pin-Priority: 900"))

    def test_damaged_rules_stop_everything(self):
        path = self.dir / "rules.json"
        for bad in ("{", "[]", '{"items": {"a": {"setting": "maybe"}}}'):
            path.write_text(bad)
            with self.assertRaises(Problem):
                rules.Rules(path)

    def test_a_blocked_version_in_the_plan_stops_the_run(self):
        r = engine.Run.__new__(engine.Run)
        r.blocked, r.rows = {("foo", "2")}, {("foo", "2"): {}}
        r.apt = mock.Mock(simulate=lambda *_: ({("foo", "2"): "1"}, []))
        with self.assertRaises(Problem):
            r.plan([], lambda row: False)

    def test_a_version_that_was_quickly_replaced_is_skipped(self):
        r = engine.Run.__new__(engine.Run)
        r.ages, r.rules = mock.Mock(now=100 * DAY), self.rules()
        ready = lambda age, successor=None: r.ready({"start": (100 - age) * DAY, "next_start":
                                                     None if successor is None else (100 - successor) * DAY})
        self.assertTrue(ready(3))
        self.assertFalse(ready(2.5, successor=1.5))    # 1.2, replaced by 1.3 a day later
        self.assertFalse(ready(90, successor=89))      # still not, however old it gets
        self.assertTrue(ready(9, successor=1))         # stood for eight days first

    def test_kernel_waits_for_its_nvidia_driver(self):
        r = engine.Run.__new__(engine.Run)
        r.installed = {"linux-modules-nvidia-580-7.0.0-48-generic": ("linux-restricted-modules", "1")}
        r.blocked, r.held_kernel = set(), False
        kernel = ("linux-image-7.0.0-56-generic", "1")
        r.rows = {kernel: {"item": "kernel"}}
        self.assertTrue(r.kernel_without_driver({kernel: None}))
        self.assertIn(kernel, r.blocked)
        driver = ("linux-modules-nvidia-580-7.0.0-56-generic", "1")
        self.assertFalse(r.kernel_without_driver({kernel: None, driver: None}))
        r.installed = {}
        self.assertFalse(r.kernel_without_driver({kernel: None}))


class Bots(Folder):
    def test_a_bot_needs_a_reason_and_respects_locks(self):
        r = self.rules()
        with self.assertRaises(Problem):
            r.change("src:cmake", "cmake", AUTO, ASK, by="bot")
        r.change("src:cmake", "cmake", AUTO, ASK, by="bot", why="hacked")
        self.assertEqual((r.items["src:cmake"]["before"], r.items["src:cmake"]["why"]), (AUTO, "hacked"))
        r.lock("src:cmake", "cmake", True)
        with self.assertRaises(Problem):
            r.change("src:cmake", "cmake", ASK, AUTO, by="bot", why="clean")
        r.change("src:cmake", "cmake", ASK, AUTO)
        self.assertTrue(r.locked("src:cmake"))
        self.assertEqual([e["action"] for e in rules.history()], ["set", "lock", "set"])

    def test_a_bot_cannot_pose_as_the_owner(self):
        for name in ("you", "You", "you ", "you.", "automatic run", "Automatic-Run", "", "a\nb", "\x1b[2J"):
            with self.assertRaises(Problem):
                rules.valid_actor(name)

    def test_locking_everything_else_covers_what_is_inside(self):
        r = self.rules(rest={"locked": True})
        with self.assertRaises(Problem):
            r.change("src:curl", "curl", AUTO, NEVER, by="bot", why="x", inside_rest=True)

    def test_find_never_guesses(self):
        status = {"items": [{"id": "app:firefox", "name": "Firefox", "packages": ["firefox"]},
                            {"id": "snap:firefox", "name": "Firefox", "packages": []}]}
        with self.assertRaisesRegex(Problem, "app:firefox, snap:firefox"):
            rules.find("firefox", status)
        self.assertEqual(rules.find("snap:firefox", status)[0], "snap:firefox")

    def test_find(self):
        status = {"items": [{"id": "kernel", "name": "Linux kernel", "packages": ["linux-generic"]},
                            {"id": "snap:blender", "name": "Blender", "packages": []}],
                  "projects": {"cmake": {}}, "sources": {"cmake-data": "cmake"}}
        for text, item in (("Linux Kernel", "kernel"), ("blender", "snap:blender"), ("cmake", "src:cmake"),
                           ("cmake-data", "src:cmake")):
            self.assertEqual(rules.find(text, status)[0], item)
        for text in ("linux-generic", "nothing"):
            with self.assertRaises(Problem):
                rules.find(text, status)


class Showing(Folder):
    NOW = 1000 * DAY

    def setUp(self):
        super().setUp()
        (self.dir / "timer").touch()
        patch = mock.patch.object(views, "TIMER", self.dir / "timer")
        patch.start()
        self.addCleanup(patch.stop)

    def test_without_a_schedule_everything_waits_for_you(self):
        (self.dir / "timer").unlink()
        self.assertEqual(self.row(AUTO, age=3), "ready")

    def row(self, setting=AUTO, age=0, ran=0, since=0, **kw):
        status = {"auto_ran": self.NOW - ran * DAY, "items": [{
            "id": "x", "name": "X", "section": "Apps", "have": "1", "new": "2", "recommended": setting, "about": "",
            "wrong": "", "packages": [], "targets": {}, "start": self.NOW - age * DAY,
            "since": self.NOW - since * DAY, "open": False, **kw}]}
        return views.rows(status, self.rules(), self.NOW)[0]["state"]

    def test_states(self):
        self.assertEqual(self.row(AUTO, age=1), "new")
        self.assertEqual(self.row(AUTO, age=3, ran=2), "later")
        self.assertEqual(self.row(AUTO, age=9, ran=0), "stuck")            # a run passed it over
        self.assertEqual(self.row(AUTO, age=1, since=20), "stuck")         # new versions keep coming
        self.assertEqual(self.row(ASK, age=3), "ready")
        self.assertEqual(self.row(ASK, age=1), "new")
        self.assertEqual(self.row(NEVER, age=9), "never")
        self.assertEqual(self.row(AUTO, age=9, open=True), "open")
        self.assertEqual(self.row(ASK, new=""), "")
        self.assertEqual(self.row(AUTO, age=9, held=True), "held")
        self.assertEqual(self.row(AUTO, age=3, ran=2, moved="other.example.com"), "ready")

    def message(self, seen, wait=(), **status):
        return views.message({"checked": self.NOW, "announced": self.NOW, "installed": [], **status},
                             list(wait), seen, self.NOW)

    def test_one_message_covers_a_long_absence(self):
        done = [{"when": self.NOW - d * DAY, "count": 10} for d in (21, 14, 7, 0)]
        title, text = self.message(self.NOW - 22 * DAY, [{"name": "Kernel"}, {"name": "Blender"}], installed=done)
        self.assertEqual((title, text), ("2 updates need your OK", "Kernel, Blender. 40 updates installed."))

    def test_quiet_when_nothing_is_new(self):
        self.assertIsNone(self.message(0))
        self.assertIsNone(self.message(self.NOW, [{"name": "Kernel"}]))
        self.assertIsNotNone(self.message(self.NOW - 6 * DAY, [{"name": "Kernel"}]))

    def test_no_pop_up_about_what_you_did_yourself(self):
        self.assertIsNone(self.message(self.NOW - DAY, [{"name": "Kernel"}], announced=self.NOW - 7 * DAY,
                                       auto_ran=self.NOW))

    def test_daily_runs_do_not_mean_daily_pop_ups(self):
        ask = lambda days, **kw: views.message(
            {"checked": self.NOW, "announced": self.NOW, "installed": [], **kw}, [{"name": "Kernel"}],
            self.NOW - DAY, self.NOW, shown=self.NOW - days * DAY)
        self.assertIsNone(ask(1))
        self.assertIsNotNone(ask(7))
        self.assertIsNotNone(ask(1, problems=["broke"]))

    def test_problems_are_loud(self):
        self.assertIn("broke", self.message(self.NOW - 1, problems=["broke"])[1])
        old = views.message({"checked": self.NOW - 20 * DAY}, [], self.NOW - 1, self.NOW)
        self.assertIn("20 days ago", old[1])


class Sharing(Folder):
    def test_never_reaches_ubuntus_own_updater(self):
        status = {"items": [{"id": "nvidia", "section": "System", "recommended": NEVER,
                             "packages": ["libstdc++6", "nvidia-driver-580"]},
                            {"id": "rest", "section": "System", "recommended": AUTO, "packages": ["cmake", "curl"]}],
                  "projects": {"cmake": {"packages": ["cmake"]}}}
        views.STATUS.write_text(json.dumps(status))
        young = self.rules(src_cmake={"setting": NEVER})
        with mock.patch.object(engine, "STATUS", views.STATUS), mock.patch.object(engine, "Rules", lambda: young):
            engine.share_never()
        text = engine.UNATTENDED.read_text()
        for name in ("nvidia-driver-580", "libstdc..6", "cmake"):
            self.assertIn(f'"^{name}$";', text)
        self.assertNotIn("curl", text)


class Schedule(unittest.TestCase):
    def test_every_computer_gets_its_own_time(self):
        for every in (schedule.DAILY, schedule.WEEKLY):
            self.assertGreater(len({schedule.timer(every) for _ in range(50)}), 20)


class Guide(unittest.TestCase):
    def test_both_copies_match(self):
        root = Path(__file__).resolve().parent.parent
        self.assertEqual((root / "AGENTS.md").read_text(), (root / "safe_upgrade/guide.md").read_text())

    def test_every_field_it_names_exists(self):
        with mock.patch.object(views, "current", return_value=({}, mock.Mock(wait_hours=48), [], [])):
            self.assertEqual(json.loads(json.dumps(views.for_bots()))["wait_hours"], 48)


if __name__ == "__main__":
    unittest.main()
