#!/usr/bin/env bash
# Real installs in a throwaway system, against a made-up repository.
#   docker run --rm -v "$PWD:/src:ro" ubuntu:26.04 bash /src/tests/container.sh
# It changes the system it runs in, so it refuses to run outside a container.
. "$(dirname "$0")/lib.sh"

deb foo 1; deb bar 1; deb pinned 1; deb fails 1
deb linux-image-generic-hwe-24.04 7.0.0-48.48 "Source: linux-meta-hwe-7.0"
deb linux-modules-nvidia-580-7.0.0-48-generic 1 "Source: linux-restricted-modules-hwe-7.0"
deb needs 1; deb victim 1
publish 30
apt-get update -qq; apt-get install -y -qq foo bar pinned fails needs victim linux-image-generic-hwe-24.04 >/dev/null 2>&1

useradd -m helper
ok "installs" "/src/install.sh --yes >/tmp/out 2>&1 && safe-upgrade allow-bot helper >/tmp/out 2>&1"
ok "sets up the schedule" "grep -q 'enable safe-upgrade.timer' /tmp/systemctllog"
T=/etc/systemd/system/safe-upgrade.timer
ok "updates every day unless told otherwise" "grep -Eq '^OnCalendar=[*]-[*]-[*] [0-9]{2}:[0-9]{2}\$' $T && safe-upgrade schedule | grep -q 'every day'"
ok "every week, on a day of its own" "safe-upgrade schedule weekly >/tmp/out && grep -Eq '^OnCalendar=[A-Z][a-z]{2} ' $T && safe-upgrade schedule daily >/dev/null"
ok "a bot can't change the schedule" "! safe-upgrade-bot schedule off 2>/dev/null"
ok "holds snaps" "grep -q 'refresh --hold' /tmp/snaplog"
for p in foo bar pinned fails needs; do safe-upgrade set $p auto >/tmp/out || echo "FAIL  set $p"; done

deb foo 2; deb linux-image-generic-hwe-24.04 7.0.0-56.56 "Source: linux-meta-hwe-7.0"; publish 10; auto
ok "installs an old enough update" "[ $(have foo) = 2 ]"
ok "1  an HWE kernel waits" "[ $(have linux-image-generic-hwe-24.04) = 7.0.0-48.48 ] && [ '$(state 'Linux kernel')' = ready ]"
ok "logs it" "safe-upgrade log | grep -q 'automatic run: updated foo 2'"
ok "says so at login" "/etc/update-motd.d/97-safe-upgrade | grep -q 'Linux kernel.*Run: safe-upgrade'"
ok "a snap that asks waits" "! grep -q 'refresh blender' /tmp/snaplog && [ '$(state blender)' = ready ]"
ok "an open app is not called a problem" "[ '$(state viewer)' = open ] && ! safe-upgrade login | grep -q problem"

deb foo 3; publish 0; auto
ok "a new update waits" "[ $(have foo) = 2 ] && [ '$(state foo)' = new ]"
safe-upgrade install foo >/tmp/out 2>&1
ok "install respects the waiting time" "[ $(have foo) = 2 ]"
safe-upgrade install foo --now >/tmp/out 2>&1
ok "install --now doesn't wait" "[ $(have foo) = 3 ]"

printf 'Package: pin*\nPin: version 2*\nPin-Priority: 900\n' >/etc/apt/preferences
deb pinned 2; publish 0; auto
ok "3  the owner's pins don't beat the waiting time" "[ $(have pinned) = 1 ]"
rm /etc/apt/preferences

deb fails 2 "" "exit 1"; publish 10; auto
ok "2  a failed install is reported" "safe-upgrade login | grep -q 'half installed'"
ok "13 and not counted as installed" "! safe-upgrade log | grep -q 'fails 2'"
auto
ok "2  and still reported a week later" "safe-upgrade login | grep -q 'half installed'"
sed -i 's/exit 1/exit 0/' /var/lib/dpkg/info/fails.postinst; auto
ok "2  and finished once it can be" "! safe-upgrade login | grep -q problem && [ '$(dpkg-query -W -f '${db:Status-Status}' fails)' = installed ]"

deb bar 2; publish 10
python3 -c '
import fcntl,time
f=open("/var/lib/dpkg/lock-frontend","w"); fcntl.lockf(f,fcntl.LOCK_EX); print("held",flush=True); time.sleep(14)' >/tmp/held &
sleep 1; safe-upgrade run >/tmp/out 2>&1 & job=$!
sleep 8; deb bar 3; publish 0; apt-get update -qq; wait $job
ok "6  a version published meanwhile can't slip in" "[ $(have bar) = 2 ]"

python3 -c '
import fcntl,time
f=open("/var/lib/apt/lists/lock","w"); fcntl.lockf(f,fcntl.LOCK_EX); time.sleep(3)' &
sleep .5; auto
ok "9  waits for another program using apt" "! safe-upgrade login | grep -q problem"

touch /tmp/snapbroken; deb foo 4; publish 10; rm -f pool/bar_3.deb; publish 10; auto
ok "8  a broken snap store doesn't stop the rest" "[ $(have foo) = 4 ] && safe-upgrade login | grep -q 'snap store'"
rm /tmp/snapbroken

deb needs 2 "Depends: linux-image-generic-hwe-24.04 (>= 7.0.0-56)"; publish 10; auto
ok "14 something held up by another update is shown" "[ $(have needs) = 1 ] && [ '$(state needs)' = stuck ]"

deb linux-image-7.0.0-56-generic 7.0.0-56.56 "Source: linux-signed-hwe-7.0"
deb linux-image-generic-hwe-24.04 7.0.0-57.57 "Source: linux-meta-hwe-7.0\nDepends: linux-image-7.0.0-56-generic"
apt-get install -y -qq linux-modules-nvidia-580-7.0.0-48-generic >/dev/null 2>&1
rm pool/linux-image-generic-hwe-24.04_7.0.0-56.56.deb; publish 10
safe-upgrade install "linux kernel" >/tmp/out 2>&1
ok "4  no kernel without its NVIDIA driver" "[ $(have linux-image-generic-hwe-24.04) = 7.0.0-48.48 ] && grep -q 'no matching NVIDIA driver' /tmp/out"
apt-get remove -y -qq linux-modules-nvidia-580-7.0.0-48-generic >/dev/null 2>&1
safe-upgrade install "linux kernel" >/tmp/out 2>&1
ok "a chosen kernel installs" "[ $(have linux-image-generic-hwe-24.04) = 7.0.0-57.57 ]"

deb foo 5; publish 10; safe-upgrade check >/tmp/out; safe-upgrade set foo ask >/dev/null
ok "5  ready before" "[ '$(state foo)' = ready ]"
apt-get update -qq; apt-get install -y -qq foo >/dev/null 2>&1
ok "5  an update installed another way stops waiting" "[ '$(state foo)' = '' ] && ! safe-upgrade login | grep -q foo"

deb foo 6 "Conflicts: victim"; publish 10; safe-upgrade set foo auto >/dev/null; auto
ok "an update that conflicts with something is held up, not lost" "[ '$(state foo)' = stuck ] && [ $(have victim) = 1 ]"
apt-mark auto victim >/dev/null; auto      # newer apt never offers to remove what was installed on purpose
ok "the automatic run never removes" "[ $(have victim) = 1 ] && [ $(have foo) = 5 ] && safe-upgrade login | grep -q 'remove something'"
echo y | safe-upgrade install removals >/tmp/out 2>&1
ok "'y' doesn't remove" "[ $(have victim) = 1 ]"
echo remove | safe-upgrade install removals >/tmp/out 2>&1
ok "'remove' does" "[ -z '$(have victim)' ] && [ $(have foo) = 6 ]"

safe-upgrade set bar never >/dev/null; deb bar 4; publish 10; auto
ok "never means never" "[ $(have bar) = 2 ]"
safe-upgrade set bar ask >/dev/null; safe-upgrade set bar ignore >/dev/null
ok "and it is called Ignore" "safe-upgrade list --json | grep -q '\"never\"' && safe-upgrade list --all | grep -q Ignore"
ok "15 Ubuntu's own updater knows it too" "apt-config dump | grep -q 'Package-Blacklist:: \"^bar\\$\"'"

bot() { sudo -u helper sudo -n safe-upgrade-bot "$@" >/tmp/out 2>&1; }
ok "a bot can read the guide" "sudo -u helper safe-upgrade-bot guide | grep -q 'for bots'"
ok "a bot needs a reason" "! bot set foo ask && grep -q 'why' /tmp/out"
ok "a bot can hold something back" "bot set foo ask --by watcher --why 'reported hacked' && safe-upgrade log | grep -q 'watcher: set foo to Ask me (reported hacked)'"
ok "and release it" "bot set foo auto --by watcher --why 'clean again'"
ok "a bot can't install what is set to Never" "! bot install bar --why x && [ $(have bar) = 2 ]"
safe-upgrade lock foo >/dev/null; deb foo 7; publish 0
ok "a bot can't touch what is locked" "! bot set foo never --why x && ! bot install foo --now --why x && [ $(have foo) = 6 ]"
safe-upgrade unlock foo >/dev/null
ok "a bot can rush one in" "bot install foo --now --why 'being attacked' && [ \$(have foo) = 7 ]"
ok "a bot gets nothing else" "! sudo -u helper sudo -n safe-upgrade set foo never 2>/dev/null && ! bot unlock foo"
ok "strange names do no harm" "! bot set '../../etc/passwd' never --why x && ! bot set '-o' never --why x"

echo '{' >/etc/safe-upgrade/rules.json.bad; cp /etc/safe-upgrade/rules.json /tmp/good; echo '{' >/etc/safe-upgrade/rules.json
deb foo 8; publish 10; auto
ok "damaged rules install nothing, loudly" "[ $(have foo) = 7 ] && grep -q damaged /tmp/out"
cp /tmp/good /etc/safe-upgrade/rules.json

printf '3\nn\n' | /src/install.sh >/tmp/out 2>&1
ok "10 'no' on reinstall lets snaps go again" "grep -q 'refresh --unhold' /tmp/snaplog && [ ! -e /etc/systemd/system/safe-upgrade.timer ]"
ok "reinstall keeps the rules" "grep -q 'src:bar' /etc/safe-upgrade/rules.json"
ok "a bot can be turned off" "safe-upgrade allow-bot --off >/dev/null && ! sudo -u helper sudo -n safe-upgrade-bot list 2>/dev/null"
ok "uninstalls" "/src/install.sh --uninstall >/tmp/out"
ok "and leaves only the rules" "[ -z \"\$(find /usr/local/bin /usr/local/lib /etc/systemd /etc/update-motd.d /etc/sudoers.d /etc/apt/apt.conf.d /usr/share/applications /var/lib -maxdepth 2 -name '*safe-upgrade*')\" ] && [ -e /etc/safe-upgrade/rules.json ]"
[ $bad = 0 ] && echo "ALL OK" || echo "SOMETHING FAILED"
exit $bad
