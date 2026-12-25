#!/usr/bin/env bash
# Rules, locks, bots and bad days, in a throwaway system. See container.sh.
. "$(dirname "$0")/lib.sh"
# A second repository that passes for Ubuntu's own, so its packages land in "Everything else".
fill() { mkdir -p "$1/dists/x/main/binary-amd64" "$1/pool"; }
rm /etc/apt/sources.list.d/test.list; fill /web/ubuntu; fill /other
echo "127.0.0.1 archive.ubuntu.com" >>/etc/hosts
(cd /web && python3 -m http.server 80 --bind 127.0.0.1 >/dev/null 2>&1) &
(cd /other && exec python3 -m http.server 8001 --bind 127.0.0.1 >/dev/null 2>&1) & other=$!
echo "deb [trusted=yes] http://archive.ubuntu.com/ubuntu x main" >/etc/apt/sources.list.d/ubuntu.list
echo "deb [trusted=yes] http://127.0.0.1:8001 x main" >/etc/apt/sources.list.d/other.list
to() { rm -f /repo/pool/*.deb; "${@:2}"; mv /repo/pool/*.deb "$1/pool/"; }          # to PLACE deb NAME VERSION ...
all() { for d in /web/ubuntu /other; do cd $d && publish 10; done; rm -f /var/lib/apt/lists/archive*; cd /; }
aged() { python3 - <<'P'
import json,time
p="/var/lib/safe-upgrade/ages.json"; d=json.load(open(p))
for v in d["versions"].values(): v["seen"]=min(v["seen"],time.time()-9*86400)
json.dump(d,open(p,"w"))
P
}
fresh() { all; safe-upgrade check >/tmp/out 2>&1; aged; }     # Launchpad doesn't know these, so make them old by hand
U=/web/ubuntu
for p in curlish cmakeish osslish wasnt; do to $U deb $p 1; done
MENU=Gimpish to $U deb gimpish 1 "Source: gimpish"; to $U deb libgimpish 1 "Source: gimpish"
to $U deb linux-base 1; to $U deb linux-image-generic 7.0.0-1.1 "Source: linux-meta"; to $U deb moving 1
MENU=Appish to /other deb appish 1; to /other deb wild 1; to /other deb heldish 1
all; apt-get update -qq; apt-get install -y -qq curlish cmakeish osslish wasnt gimpish libgimpish linux-base linux-image-generic moving appish wild heldish >/dev/null 2>&1
useradd -m helper; useradd -m stranger
/src/install.sh --yes >/tmp/out 2>&1; safe-upgrade allow-bot helper >/dev/null
bot() { sudo -u helper sudo -n safe-upgrade-bot "$@" >/tmp/out 2>&1; }
ok "everything is on a line" "[ \$(safe-upgrade list | grep -c Gimpish) = 1 ] && safe-upgrade list | grep -q 'wild '"

safe-upgrade set gimpish never >/dev/null; safe-upgrade lock gimpish >/dev/null
ok "1  a bot can't get around a lock through a library" "! bot set libgimpish auto --why x && grep -q locked /tmp/out"
to $U deb gimpish 2 "Source: gimpish"; to $U deb libgimpish 2 "Source: gimpish"; fresh; auto
ok "1  and it stays put" "[ $(have gimpish) = 1 ] && [ $(have libgimpish) = 1 ]"

safe-upgrade lock cmakeish >/dev/null; to $U deb cmakeish 2; to $U deb curlish 2; fresh
bot install "Everything else" --now --why x
ok "2  a lock inside Everything else holds" "[ $(have cmakeish) = 1 ] && [ $(have curlish) = 2 ]"
safe-upgrade lock "Everything else" >/dev/null; to $U deb curlish 3; fresh
ok "2  a lock on Everything else covers what's inside" "! bot set curlish never --why x && ! bot install curlish --now --why x && [ $(have curlish) = 2 ]"
safe-upgrade unlock "Everything else" >/dev/null; safe-upgrade unlock cmakeish >/dev/null

to $U deb osslish 2; all
ok "10 rushing in one small package" "bot install osslish --now --why 'being attacked' && [ \$(have osslish) = 2 ]"
to $U deb osslish 3; all; safe-upgrade install osslish >/tmp/out 2>&1
ok "10 or saying why not" "[ $(have osslish) = 2 ] && grep -q 'too new' /tmp/out"

to $U deb linux-base 2; to $U deb linux-image-generic 7.0.0-2.2 "Source: linux-meta\nDepends: linux-base (>= 2)"; to /other deb appish 2; fresh
safe-upgrade install "linux kernel" appish >/tmp/out 2>&1
ok "11 what can go in goes in" "[ $(have appish) = 2 ] && [ $(have linux-image-generic) = 7.0.0-1.1 ]"
ok "11 and the rest says what it needs" "grep -q 'Linux kernel also needs: Startup files' /tmp/out"
safe-upgrade install kernel startup >/tmp/out 2>&1
ok "11 together they work" "[ $(have linux-image-generic) = 7.0.0-2.2 ]"

to /other deb appish 3; to /other deb wild 2; fresh; to /other deb appish 4; to /other deb wild 3; cd /other && publish 0; cd /
safe-upgrade install appish wild --now-only src:wild >/tmp/out 2>&1
ok "5  'now' counts only for the one it was said for" "[ $(have wild) = 3 ] && [ $(have appish) != 4 ]"

safe-upgrade set wasnt never >/dev/null
ok "6  Never reaches Ubuntu's updater at once" "apt-config dump | grep -q '\"^wasnt\\$\"'"
safe-upgrade set wasnt auto >/dev/null
ok "6  and so does taking it back" "! apt-config dump | grep -q '\"^wasnt\\$\"'"

for i in 1 2 3; do for p in curlish cmakeish osslish wasnt moving wild; do safe-upgrade set $p ask >/dev/null 2>&1 & done; wait %4 %5 %6 %7 %8 %9 2>/dev/null; sleep 2; done
ok "7  changes at the same time all count" "[ \$(grep -c '\"setting\": \"ask\"' /etc/safe-upgrade/rules.json) -ge 6 ]"
for p in curlish cmakeish osslish wasnt moving; do safe-upgrade set $p auto >/dev/null; done

to $U deb curlish 4; fresh; safe-upgrade run >/tmp/out 2>&1
ok "updating by hand is logged as you" "[ $(have curlish) = 4 ] && safe-upgrade log | grep -q 'you: installed.*curlish 4'"

to /other deb moving 9; fresh; auto
ok "9  another repository can't take over an Ubuntu package" "[ $(have moving) = 1 ] && [ '$(state moving)' = ready ]"

to $U deb curlish 5; to /other deb wild 5; safe-upgrade set wild auto >/dev/null; fresh; kill $other; sleep .5; auto
ok "8  one dead repository doesn't stop the rest" "[ $(have curlish) = 5 ] && [ $(have wild) = 3 ] && safe-upgrade login | grep -q 'problem'"
(cd /other && exec python3 -m http.server 8001 --bind 127.0.0.1 >/dev/null 2>&1) & sleep .5

apt-mark hold heldish >/dev/null; to /other deb heldish 2; to /other deb wild 6; fresh
safe-upgrade install heldish wild >/tmp/out 2>&1
ok "15 a held package is left out, and said so" "[ $(have wild) = 6 ] && [ $(have heldish) = 1 ] && grep -q 'apt-mark unhold heldish' /tmp/out && [ '$(state heldish)' = held ]"

to /other deb dup 1; all; apt-get update -qq; apt-get install -y -qq dup >/dev/null 2>&1; safe-upgrade check >/dev/null 2>&1; safe-upgrade set dup auto >/dev/null
to /other deb dup 2; to /other deb dup 3; cd /other && publish 0; cd /; safe-upgrade check >/dev/null 2>&1
seen() { python3 - "$1" "$2" <<'P'
import json,sys,time
p="/var/lib/safe-upgrade/ages.json"; d=json.load(open(p)); hits=[k for k in d["versions"] if k.startswith("dup|%s|"%sys.argv[1])]
for k in hits: d["versions"][k]={"seen":time.time()-float(sys.argv[2])*86400,"published":None}
assert hits; json.dump(d,open(p,"w"))
P
}
seen 2 2.5; seen 3 1.5; auto
ok "1.2 hacked and replaced by 1.3 within the wait: neither goes in yet" "[ $(have dup) = 1 ] && [ '$(state dup)' = new ]"
seen 2 9; seen 3 1; auto
ok "but a version that stood long enough does" "[ $(have dup) = 2 ]"
seen 3 3; auto
ok "and then its successor, in turn" "[ $(have dup) = 3 ]"

sudo -u stranger sh -c 'exec 9</run/safe-upgrade.lock && flock 9 sleep 20' 2>/dev/null &
sleep .5; safe-upgrade check >/tmp/out 2>&1
ok "12 a stranger can't block it" "! grep -q 'already running' /tmp/out"

ok "24 bots can't sign as someone else" "! bot set curlish ask --by 'you ' --why x && ! bot set curlish ask --by 'automatic run' --why x"

to $U deb curlish 6; to $U deb zslow 1; fresh
script -qc "safe-upgrade install curlish" /dev/null >/dev/null 2>&1 & sleep 4; pkill -HUP -f 'safe-upgrade install' ; pkill script; for _ in $(seq 40); do pgrep -f 'safe-upgrade install' >/dev/null || break; sleep .5; done
ok "25 closing the terminal doesn't cut it short" "[ $(have curlish) = 6 ] && safe-upgrade log | grep -q 'you: installed curlish 6'"

cp /etc/safe-upgrade/rules.json /tmp/good; echo '{' >/etc/safe-upgrade/rules.json
ok "18 damaged rules show at login" "safe-upgrade login | grep -q damaged"
cp /tmp/good /etc/safe-upgrade/rules.json
rm /var/lib/safe-upgrade/status.json; echo '{' >/etc/safe-upgrade/rules.json; auto; cp /tmp/good /etc/safe-upgrade/rules.json
ok "19 a failed first run doesn't break the list" "safe-upgrade list | grep -q PROBLEM"
fresh
printf 'Description-x: \xff\xfe\n' >>/web/ubuntu/dists/x/main/binary-amd64/Packages
ok "17 odd bytes do no harm" "safe-upgrade check >/tmp/out 2>&1 || ! grep -q Traceback /tmp/out"
ok "works without colors" "script -qc 'stty rows 30 cols 100; TERM=vt100 timeout --foreground 3 safe-upgrade' /dev/null </dev/null | grep -q 'Waiting for you'"
ok "works in an old locale" "LC_ALL=en_US.ISO-8859-1 PYTHONIOENCODING=latin-1 safe-upgrade list >/dev/null"

# Never and locks have to survive a package moving to another line.
to $U deb office 1 "Source: office"; MENU=Writer to $U deb officew 1 "Source: office"; MENU=Paint to $U deb paint 1; to $U deb lockme 1; all; apt-get update -qq
apt-get install -y -qq office paint lockme >/dev/null 2>&1; safe-upgrade check >/dev/null 2>&1
safe-upgrade set office never >/dev/null; safe-upgrade lock office >/dev/null; safe-upgrade set paint never >/dev/null
apt-get install -y -qq officew >/dev/null 2>&1; apt-mark auto paint >/dev/null
to $U deb office 2 "Source: office"; to $U deb officew 2 "Source: office"; MENU=Paint to $U deb paint 2; fresh; auto
ok "Never follows a project that became an app" "[ $(have office) = 1 ] && [ $(have officew) = 1 ] && safe-upgrade list | grep 'Writer' | grep Never | grep -q 'no bots'"
ok "and the lock does too" "! bot set Writer auto --why x"
ok "Never follows an app that became a small package" "[ $(have paint) = 1 ] && safe-upgrade list | grep 'paint' | grep -q Never"
safe-upgrade set "Everything else" never >/dev/null; safe-upgrade lock lockme >/dev/null; to $U deb lockme 2; fresh; auto
ok "locking something keeps the setting it had" "[ $(have lockme) = 1 ] && apt-config dump | grep -q '\"^lockme\\$\"'"
safe-upgrade set "Everything else" auto >/dev/null; safe-upgrade unlock lockme >/dev/null

to $U deb shifty 1; all; apt-get update -qq; apt-get install -y -qq shifty >/dev/null 2>&1; to /other deb shifty 10; all; bot install "Everything else" --now --why x
ok "a bot can't take a package from another repository" "[ $(have shifty) = 1 ] && grep -q 'Ask the owner' /tmp/out"

to $U deb slow 1; all; apt-get update -qq; apt-get install -y -qq slow >/dev/null 2>&1; to $U deb slow 2 "" "sleep 4; touch /tmp/slowdone"; fresh
python3 - <<'P' >/dev/null
import os, pty, time
pid, fd = pty.fork()
if pid == 0: os.execvp("safe-upgrade", ["safe-upgrade", "install", "slow"])
text, sent, end = b"", 0, time.time() + 60
while time.time() < end:
    try: data = os.read(fd, 4096)
    except OSError: break
    text += data
    if b"Setting up slow" in text and sent < 3: time.sleep(.5); os.write(fd, b"\x03"); sent += 1
P
ok "Ctrl-C doesn't leave it half installed" "[ -e /tmp/slowdone ] && [ $(have slow) = 2 ] && [ -z \"\$(dpkg --audit)\" ]"

# Projects from GitHub, answered by a stand-in.
cat >/tmp/github.py <<'P'
import hashlib, http.server, json, os
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if not os.path.exists("/tmp/github.json"):
            self.send_response(503); self.end_headers(); return
        everything, path = json.load(open("/tmp/github.json")), self.path.split("?")[0]
        data = everything.get(path)
        if data is None and "/commits/" in path:
            ref = path.rsplit("/", 1)[1]
            data = {"sha": everything.get("shas", {}).get(ref) or hashlib.sha1(ref.encode()).hexdigest()}
        self.send_response(200 if data is not None else 404); self.end_headers()
        self.wfile.write(json.dumps(data if data is not None else {}).encode())
    def log_message(self, *a): pass
http.server.HTTPServer(("127.0.0.1", 9000), H).serve_forever()
P
python3 /tmp/github.py & export SAFE_UPGRADE_GITHUB=http://127.0.0.1:9000
echo 'Defaults env_keep += "SAFE_UPGRADE_GITHUB"' >/etc/sudoers.d/test      # only so the test's bot sees the stand-in
release() { python3 -c '
import json,os,sys,time
days=lambda d: time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime(time.time()-float(d)*86400))
json.dump({"/me/tool/releases":[{"tag_name":v,"published_at":days(d),"assets":[{"updated_at":days(a)}]} for v,d,a in (x.split(",") for x in sys.argv[1:])],
 "shas":json.load(open("/tmp/shas.json")) if os.path.exists("/tmp/shas.json") else {},
 "/me/plain/releases":[],"/me/plain/commits":[{"sha":"abcdef0123456789"}]},open("/tmp/github.json","w"))' "$@"; }
release v1,30,30
ok "adds a project" "safe-upgrade project add me/tool --user stranger --have v1 --run 'echo \$VERSION \$(id -un) >/tmp/ran' >/tmp/out 2>&1 && [ -z \"\$(state tool)\" ]"
ok "and refuses nonsense" "! safe-upgrade project add 'https://evil.example/a/b' >/dev/null 2>&1 && ! safe-upgrade project add me/missing >/dev/null 2>&1"
release v2,9,9 v1,30,30; safe-upgrade check >/tmp/out 2>&1
ok "a project asks first" "[ '$(state tool)' = ready ] && [ ! -e /tmp/ran ]"
release v3,0,0 v2,9,9 v1,30,30; safe-upgrade set tool auto >/dev/null; auto
ok "takes the newest that is old enough, as the right user" "[ \"\$(cat /tmp/ran)\" = 'v2 stranger' ] && safe-upgrade log | grep -q 'installed tool v2'"
release v5,1.5,1.5 v4,2.5,2.5 v2,9,9; auto
ok "a project version that was quickly replaced is skipped" "[ \"\$(cat /tmp/ran)\" = 'v2 stranger' ]"
release v3,9,0 v2,9,9; auto
ok "files swapped later start the wait again" "[ \"\$(cat /tmp/ran)\" = 'v2 stranger' ]"
ok "a bot can rush one in" "bot install tool --now --why x && [ \"\$(cat /tmp/ran)\" = 'v3 stranger' ]"
ok "a bot can't add or change projects" "! bot project add me/plain && ! sudo -u helper sudo -n safe-upgrade project add me/plain 2>/dev/null"
safe-upgrade project add me/plain --user stranger --have old >/dev/null 2>&1; safe-upgrade install plain --now >/tmp/out 2>&1
ok "without a command, ticking it means you did it" "grep -q 'Noted that you have plain' /tmp/out && [ -z \"\$(state plain)\" ]"
release v2.9.1,9,9 v3.0,30,30; safe-upgrade project add me/tool --user stranger --have v3.0 --run 'echo $VERSION >/tmp/older' >/dev/null 2>&1; safe-upgrade set tool auto >/dev/null; auto
ok "a fix for an older line isn't an update" "[ ! -e /tmp/older ]"
as() { sudo -u stranger -H bash -c "$1"; }
as 'git init -q -b main ~/up; cd ~/up; git config user.email a@example.com; git config user.name a; for v in w1 w2; do echo $v >f; git add f; git commit -qm $v; git tag $v; done; echo later >f; git commit -qam later; git clone -q ~/up ~/mine; cd ~/mine; git checkout -q w1'
as 'cd ~/up; for v in w1 w2; do echo "$v $(git rev-parse $v)"; done' | python3 -c 'import json,sys; json.dump(dict(l.split() for l in sys.stdin),open("/tmp/shas.json","w"))'
release w2,9,9 w1,30,30; safe-upgrade project add me/tool --user stranger --folder '~/mine' --run 'git checkout -q "$VERSION" && echo ran >>/tmp/count' >/dev/null 2>&1
touch /tmp/count; chmod 666 /tmp/count; auto; auto
ok "a git folder gets the checked version, once" "[ \"\$(as 'cat ~/mine/f')\" = w2 ] && [ \$(wc -l </tmp/count) = 1 ] && [ -z \"\$(state tool)\" ]"
as 'cd ~/mine; git checkout -q w1'; python3 -c 'import json; p="/tmp/shas.json"; d=json.load(open(p)); d["w2"]="f"*40; json.dump(d,open(p,"w"))'; release w2,9,9 w1,30,30; auto
ok "a version that was swapped for something else waits again" "[ \"\$(as 'cat ~/mine/f')\" = w1 ] && [ '$(state tool)' = new ]"
as 'cd ~/up; for v in w1 w2; do echo "$v $(git rev-parse $v)"; done' | python3 -c 'import json,sys; json.dump(dict(l.split() for l in sys.stdin),open("/tmp/shas.json","w"))'; release w2,9,9 w1,30,30
as 'cd ~/mine; git checkout -q main'; safe-upgrade check >/dev/null 2>&1
ok "being ahead of the release counts as up to date" "[ -z \"\$(state tool)\" ]"
userdel stranger; to $U deb curlish 7; fresh; auto
ok "a project whose account is gone doesn't stop the rest" "[ $(have curlish) = 7 ] && safe-upgrade login | grep -q 'no account called stranger'"
useradd stranger; cp /etc/safe-upgrade/projects.json /tmp/pj; echo '{' >/etc/safe-upgrade/projects.json; safe-upgrade check >/tmp/out 2>&1
ok "damaged projects are reported and not overwritten" "grep -q damaged /tmp/out && ! safe-upgrade project add me/plain >/dev/null 2>&1 && [ \"\$(cat /etc/safe-upgrade/projects.json)\" = '{' ]"
cp /tmp/pj /etc/safe-upgrade/projects.json; rm -f /tmp/shas.json; release v3,9,0 v2,9,9
safe-upgrade project add me/tool --user stranger --have v1 --run 'exit 3' >/dev/null 2>&1; safe-upgrade install tool --now >/tmp/out 2>&1
ok "a failing command is a problem, not an update" "grep -q 'failed (code 3)' /tmp/out && [ '$(state tool)' != '' ]"
rm /tmp/github.json; to $U deb curlish 8; fresh; auto
ok "GitHub being down doesn't stop the rest" "[ $(have curlish) = 8 ] && safe-upgrade login | grep -q 'problem'"
ok "removes a project" "safe-upgrade project remove tool >/dev/null 2>&1; [ \$(state tool) = gone ]"
[ $bad = 0 ] && echo "ALL OK" || echo "SOMETHING FAILED"
exit $bad
