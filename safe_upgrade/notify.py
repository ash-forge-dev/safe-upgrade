"""One pop-up on the desktop. It stays until it is clicked or closed, and is
updated in place if something changes meanwhile, so they never pile up."""
import os
import shutil
import subprocess
import time
from pathlib import Path

from .common import STATUS
from .views import current, message

SEEN = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "safe-upgrade-seen"
BUS = "org.freedesktop.Notifications"
OBJECT = "/org/freedesktop/Notifications"


def last_seen():
    """(the run it was about, when it was dealt with)"""
    try:
        about, when = SEEN.read_text().split()
        return float(about), float(when)
    except (OSError, ValueError):
        return 0.0, 0.0


def open_screen(env=None):
    """Opens a terminal with the list of what is waiting."""
    command = ["safe-upgrade"]
    for terminal in (["konsole", "--separate", "--hide-menubar", "--hide-tabbar", "-p", "TerminalColumns=100",
                      "-p", "TerminalRows=40", "-e"], ["ptyxis", "--standalone", "--"],
                     ["gnome-terminal", "--geometry=100x40", "--"], ["xfce4-terminal", "--geometry=100x40", "-x"],
                     ["x-terminal-emulator", "-e"]):
        if shutil.which(terminal[0]):
            # On its own, or systemd closes it together with the pop-up.
            alone = ["systemd-run", "--user", "--scope", "--quiet", "--collect"] \
                if os.environ.get("INVOCATION_ID") and shutil.which("systemd-run") else []
            subprocess.Popen([*alone, *terminal, *command], start_new_session=True, env=env)
            return


def main():
    from gi.repository import Gio, GLib

    shown, env = {"id": 0, "text": None, "until": 0}, dict(os.environ)
    bus, loop = Gio.bus_get_sync(Gio.BusType.SESSION), GLib.MainLoop()
    seen, dealt = last_seen()

    def show():
        status, rules, _, wait = current(strict=False)
        text = message(status, wait, seen, shown=dealt)
        if text and not rules.popups and text[0] != "Updates have a problem":
            text = None
        if not text and shown["id"]:       # dealt with somewhere else
            bus.call_sync(BUS, OBJECT, BUS, "CloseNotification", GLib.Variant("(u)", (shown["id"],)),
                          None, Gio.DBusCallFlags.NONE, 10000, None)
            loop.quit()
        until = max(status.get("checked", 0), status.get("announced", 0), status.get("failed", 0))
        if text and text == shown["text"]:
            shown["until"] = until
        if not text or text == shown["text"]:
            return
        icon = "dialog-warning" if text[0] == "Updates have a problem" else "system-software-update"
        reply = bus.call_sync(BUS, OBJECT, BUS, "Notify", GLib.Variant("(susssasa{sv}i)", (
            "Updates", shown["id"], icon, *text, ["default", "Show", "show", "Show"],
            {"desktop-entry": GLib.Variant("s", "safe-upgrade"), "resident": GLib.Variant("b", False)}, 0)),
            GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE, 10000, None)
        shown.update(id=reply.unpack()[0], text=text,
                     until=until)

    def dealt_with():
        """Only a click or a close counts. After logging out, it comes back."""
        SEEN.parent.mkdir(parents=True, exist_ok=True)
        SEEN.write_text(f"{shown['until']} {time.time()}")

    def on_signal(_bus, _sender, _path, _interface, signal, args):
        values = args.unpack()
        if not shown["id"] or values[0] != shown["id"]:
            return
        if signal == "ActivationToken":    # comes first, and lets the window take focus
            env["XDG_ACTIVATION_TOKEN"] = values[1]
        elif signal == "ActionInvoked":
            dealt_with()
            open_screen(env)
            loop.quit()
        elif signal == "NotificationClosed":
            if values[1] == 2:             # closed by the person, not by the desktop
                dealt_with()
            # Some desktops say "closed" just before they pass on the click.
            GLib.timeout_add(1000, loop.quit)

    bus.signal_subscribe(BUS, BUS, None, OBJECT, None, Gio.DBusSignalFlags.NONE, on_signal)
    for attempt in range(12):
        try:
            show()
            break
        except GLib.Error:                 # the desktop is still starting
            time.sleep(5)
    if not shown["id"]:
        return
    watch = Gio.File.new_for_path(str(STATUS)).monitor_file(Gio.FileMonitorFlags.WATCH_MOVES, None)
    watch.connect("changed", lambda *_: (GLib.timeout_add(500, lambda: show()), None)[1])
    loop.run()
