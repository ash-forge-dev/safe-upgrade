#!/usr/bin/env bash
# The guided bot setup, answered the way people do. See container.sh.
. "$(dirname "$0")/lib.sh"
deb nvidia-driver-580 1 "Source: nvidia-graphics-drivers-580"; deb foo 1; publish 10
apt-get update -qq; apt-get install -y -qq nvidia-driver-580 foo >/dev/null 2>&1
useradd -m -s /bin/bash person; useradd -m -s /bin/bash boss; usermod -aG sudo boss
/src/install.sh --yes >/tmp/out 2>&1
answer() { printf '%b' "$1" | safe-upgrade allow-bot >/tmp/out 2>&1; }
ok "stopping changes nothing" "answer '3\n' && [ ! -e /etc/sudoers.d/safe-upgrade-bot ]"
ok "so does running out of answers" "! answer '1\nupdatebot\n' && ! id updatebot 2>/dev/null && [ ! -e /etc/sudoers.d/safe-upgrade-bot ]"
ok "and saying no at the end" "answer '1\nupdatebot\ny\nn\n' && ! id updatebot 2>/dev/null && ! safe-upgrade list | grep -q 'no bots'"
ok "wrong answers are asked again" "answer 'what\n1\nBad Name!\nperson\nupdatebot\nmaybe\ny\ny\n' && id updatebot >/dev/null"
ok "the new account has no password and no admin rights" "passwd -S updatebot | grep -q ' L' && ! id -nG updatebot | grep -qw sudo"
ok "it can use the bot command" "sudo -iu updatebot sudo -n safe-upgrade-bot set foo never --why test >/dev/null"
ok "and no other command" "! sudo -iu updatebot sudo -n id 2>/dev/null && ! sudo -iu updatebot sudo -n safe-upgrade unlock nvidia 2>/dev/null"
ok "what was on Never got locked" "! sudo -iu updatebot sudo -n safe-upgrade-bot set 'NVIDIA driver' auto --why test 2>/dev/null"
ok "an existing name isn't taken over" "! answer '2\n1\nupdatebot\n' && grep -q 'already an account' /tmp/out"
ok "an admin account comes with a warning" "answer '2\n2\nboss\ny\ny\n' && grep -q 'admin account' /tmp/out && grep -q '^boss ' /etc/sudoers.d/safe-upgrade-bot"
echo 'person ALL=(ALL) NOPASSWD: ALL' >/etc/sudoers.d/person
ok "and a passwordless one with a stronger one" "answer '2\n2\nperson\nn\n' && grep -q 'only be a suggestion' /tmp/out && grep -q '^boss ' /etc/sudoers.d/safe-upgrade-bot"
ok "a name that doesn't exist is explained" "! safe-upgrade allow-bot nobodyhere >/tmp/out 2>&1 && grep -q 'without a name' /tmp/out"
ok "Enter leaves it alone" "answer '\n' && grep -q '^boss ' /etc/sudoers.d/safe-upgrade-bot"
ok "it can be turned off from the menu" "answer '3\n' && [ ! -e /etc/sudoers.d/safe-upgrade-bot ]"
safe-upgrade allow-bot updatebot >/dev/null
ok "turning it off says how to delete the account" "safe-upgrade allow-bot --off | grep -q 'deluser --remove-home updatebot'"

# The installer itself, with someone at the keyboard. talk ANSWER... types each one when asked.
userdel -r updatebot 2>/dev/null
cat >/tmp/talk.py <<'P'
import os, pty, sys, time
pid, fd = pty.fork()
if pid == 0:
    os.environ.update(TERM="xterm", SUDO_USER="person"); os.execvp("/src/install.sh", ["/src/install.sh"])
import fcntl, struct, termios
fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 100, 0, 0))
answers, text, since, end = sys.argv[1:], "", "", time.time() + 90
while time.time() < end:
    try: data = os.read(fd, 4096).decode(errors="replace")
    except OSError: break
    text += data; since += data
    if answers and (since.endswith(("> ", "] ", "updatebot: ")) or "Q close" in since):
        time.sleep(.3)
        if "Q close" in since: open("/tmp/who", "w").write(os.popen("ps -eo user:20,args | grep '[u]sr/local/bin/safe-upgrade$'").read())
        os.write(fd, (answers.pop(0)).encode()); since = ""
open("/tmp/out", "w").write(text)
P
talk() { python3 /tmp/talk.py "$@"; }
E='
'
talk "$E" "$E" "$E" "n$E"
ok "Enter at the bot question skips it" "[ ! -e /etc/sudoers.d/safe-upgrade-bot ] && grep -q 'Set that up now' /tmp/out && grep -q 'Open it now' /tmp/out"
talk "$E" "$E" "y$E" "$E" "$E" "$E" "$E" "q"
ok "saying yes walks through it" "id updatebot >/dev/null && grep -q '^updatebot ' /etc/sudoers.d/safe-upgrade-bot"
ok "and opens the app, not as root" "grep -q 'Waiting for you' /tmp/out && grep -q '^person' /tmp/who"
safe-upgrade allow-bot --off >/dev/null; userdel -r updatebot 2>/dev/null
cat >/tmp/esc.py <<'P'
import os, pty, sys, time
pid, fd = pty.fork()
if pid == 0: os.execvp("safe-upgrade", ["safe-upgrade", "allow-bot"])
time.sleep(1.5)
for key in sys.argv[1].encode().decode("unicode_escape").split("|"): os.write(fd, key.encode()); time.sleep(.6)
text = ""
while True:
    try: text += os.read(fd, 4096).decode(errors="replace")
    except OSError: break
print(text)
P
esc() { timeout 20 python3 /tmp/esc.py "$1" >/tmp/out; }
for at in 'x1b' 'r|x1b' 'r|r|x1b' '2|r|x1b'; do
    keys=$(echo "$at" | sed 's/x1b/\\x1b/g; s/\br\b/\\r/g')
    ok "Esc stops it ($at)" "esc '$keys' && grep -q 'Stopped. Nothing was changed' /tmp/out && [ ! -e /etc/sudoers.d/safe-upgrade-bot ] && ! id updatebot 2>/dev/null"
done
ok "arrows and backspace don't" "esc '\\x1b[A|3|\\x7f|1|\\r|\\x1b' && grep -q 'What should it be called' /tmp/out"
safe-upgrade allow-bot person >/dev/null
talk "$E" "$E" "n$E"
ok "installing again doesn't ask about the bot twice" "grep -q 'can already manage' /tmp/out && ! grep -q 'Set that up now' /tmp/out"
[ $bad = 0 ] && echo "ALL OK" || echo "SOMETHING FAILED"
exit $bad
