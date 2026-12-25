#!/usr/bin/env bash
# Install or update:                       sudo ./install.sh
# The same, saying yes to every question:  sudo ./install.sh --yes
# Remove:                                  sudo ./install.sh --uninstall
set -euo pipefail
umask 022
cd "$(dirname "$(readlink -f "$0")")"

LIB=/usr/local/lib/safe-upgrade
BIN=/usr/local/bin
CONF=/etc/safe-upgrade
SNAPMARK=$CONF/snaps-held
SUDOERS=/etc/sudoers.d/safe-upgrade-bot
MOTD=/etc/update-motd.d/97-safe-upgrade
ICON=/usr/share/applications/safe-upgrade.desktop
NOTIFY="safe-upgrade-notify.path safe-upgrade-notify.service"

usage() { echo "usage: sudo ./install.sh [--yes | --uninstall]" >&2; exit 2; }

ask() {
    [ "$yes" = 1 ] && return 0
    local answer
    read -rp "$1 [Y/n] " answer || { echo; echo "Nobody to ask. Use --yes." >&2; exit 1; }
    [[ ! "$answer" =~ ^[Nn] ]]
}

remove_background() {
    systemctl disable --now safe-upgrade.timer >/dev/null 2>&1 || true
    # shellcheck disable=SC2086
    systemctl --global disable $NOTIFY >/dev/null 2>&1 || true
    rm -f /etc/systemd/system/safe-upgrade.{service,timer} /etc/systemd/user/safe-upgrade-notify.{path,service} "$MOTD"
    systemctl daemon-reload >/dev/null 2>&1 || true
}

release_snaps() {
    if [ -e "$SNAPMARK" ]; then
        snap refresh --unhold >/dev/null 2>&1 || true
        rm -f "$SNAPMARK"
        echo "  Snaps update on their own again."
    fi
}

yes=0 uninstall=0
for option in "$@"; do
    case "$option" in
        --yes) yes=1 ;;
        --uninstall) uninstall=1 ;;
        *) usage ;;
    esac
done
[ "$(id -u)" -eq 0 ] || { echo "Run it with sudo:  sudo ./install.sh" >&2; exit 1; }

if [ "$uninstall" = 1 ]; then
    remove_background
    release_snaps
    rm -rf "$LIB" /var/lib/safe-upgrade
    rm -f "$BIN"/safe-upgrade "$BIN"/safe-upgrade-bot "$ICON" "$SUDOERS" /etc/apt/apt.conf.d/52safe-upgrade
    echo "Removed. Your rules are still in $CONF, in case you come back."
    exit 0
fi

command -v apt-get >/dev/null || { echo "This needs Ubuntu (apt was not found)." >&2; exit 1; }
command -v python3 >/dev/null || { echo "This needs python3:  sudo apt install python3" >&2; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))' ||
    { echo "This needs Ubuntu 24.04 or newer." >&2; exit 1; }

desktop=0
if compgen -G "/usr/share/xsessions/*.desktop" >/dev/null || compgen -G "/usr/share/wayland-sessions/*.desktop" >/dev/null; then
    desktop=1
fi

rm -rf "$LIB.new"
install -d -m 755 "$LIB.new/safe_upgrade" "$CONF"
install -m 644 safe_upgrade/*.py safe_upgrade/guide.md "$LIB.new/safe_upgrade/"
git -c safe.directory="$PWD" config --get remote.origin.url 2>/dev/null |
    sed -E 's#//[^/@]*@#//#' >"$LIB.new/safe_upgrade/origin" || true
rm -rf "$LIB"
mv "$LIB.new" "$LIB"
install -m 755 system/safe-upgrade system/safe-upgrade-bot "$BIN/"
if [ "$desktop" = 1 ]; then
    python3 -c 'from gi.repository import Gio' 2>/dev/null || apt-get install -y -qq python3-gi >/dev/null
    install -m 644 system/safe-upgrade.desktop "$ICON"
fi
echo "Installed $("$BIN"/safe-upgrade --version)."
echo

before=$("$BIN"/safe-upgrade schedule --quiet 2>/dev/null || true)
every=${before:-daily}
if [ "$yes" = 0 ]; then
    echo "How often should updates go in by themselves? Risky ones still wait for you."
    echo "  1  Every day (recommended)"
    echo "  2  Every week"
    echo "  3  Never, I'll do it myself"
    while :; do
        read -rp "> " answer || { echo; echo "Nobody to ask. Use --yes." >&2; exit 1; }
        case "$answer" in
            1 | "") every=daily; break ;;
            2) every=weekly; break ;;
            3) every=off; break ;;
            *) echo "Type 1, 2 or 3." ;;
        esac
    done
fi
if [ "$every" = off ]; then
    remove_background
    "$BIN"/safe-upgrade schedule off
else
    install -m 644 system/safe-upgrade.service /etc/systemd/system/
    [ -d /etc/update-motd.d ] && install -m 755 system/97-safe-upgrade "$MOTD"
    if [ "$desktop" = 1 ]; then
        install -d -m 755 /etc/systemd/user
        install -m 644 system/safe-upgrade-notify.* /etc/systemd/user/
        # shellcheck disable=SC2086
        systemctl --global enable $NOTIFY >/dev/null 2>&1 || true
    fi
    "$BIN"/safe-upgrade schedule "$every" || true
fi
if command -v snap >/dev/null; then
    if ask "Stop snaps updating on their own, so they follow your rules too?"; then
        if snap refresh --hold >/dev/null 2>&1; then
            touch "$SNAPMARK"
            echo "  Snaps now only update through safe-upgrade."
        else
            echo "  That didn't work, so snaps still update on their own."
        fi
    else
        release_snaps
    fi
fi

echo
"$BIN"/safe-upgrade check || echo "The first check didn't work. Try again with: sudo safe-upgrade check"
# Questions about extras, only when someone is there to answer.
if [ "$yes" = 0 ] && [ -t 0 ] && [ -t 1 ]; then
    echo
    if [ -e "$SUDOERS" ]; then
        echo "A bot can already manage updates here. Press B in the app to change that."
    else
        echo "Do you have an AI agent that should manage updates for you? You can also do this later."
        read -rp "Set that up now? [y/N] " answer || answer=n
        if [[ "$answer" =~ ^[Yy] ]]; then
            "$BIN"/safe-upgrade allow-bot || true
        fi
    fi
    echo
    echo "Done. To open it later, run safe-upgrade$([ "$desktop" = 1 ] && echo ", or open Updates from your app menu")."
    [ "$desktop" = 1 ] && echo "Pop-ups start the next time you log in."
    read -rp "Open it now? [Y/n] " answer || answer=n
    if [[ ! "$answer" =~ ^[Nn] ]]; then
        # As the person who ran this, not as root.
        if [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != root ]; then
            exec runuser -u "$SUDO_USER" -- "$BIN"/safe-upgrade
        fi
        exec "$BIN"/safe-upgrade
    fi
else
    echo
    echo "Done. To see it, run: safe-upgrade"
fi
exit 0
