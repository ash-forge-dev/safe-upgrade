# Shared by the container tests: a made-up repository and stand-ins for snap and systemctl.
[ -e /.dockerenv ] || { echo "Only run this in a throwaway container." >&2; exit 1; }
export DEBIAN_FRONTEND=noninteractive SAFE_UPGRADE_RETRY=1
bad=0
ok() { if eval "$2"; then echo "ok    $1"; else echo "FAIL  $1"; bad=1; [ -f /tmp/out ] && tail -4 /tmp/out | sed 's/^/        /'; fi; }
have() { dpkg-query -W -f '${Version}' "$1" 2>/dev/null; }
state() { python3 -c "import json,subprocess;print(next((i['state'] for i in json.loads(subprocess.run(['safe-upgrade','list','--json'],capture_output=True,text=True).stdout)['items'] if i['name']=='$1'),'gone'))"; }
auto() { safe-upgrade run --automatic >/tmp/out 2>&1; }

apt-get update -qq >/dev/null
apt-get install -y -qq python3 sudo ca-certificates unattended-upgrades procps git >/dev/null 2>&1
# Leave the real Ubuntu packages out of it.
mkdir /tmp/real && mv /etc/apt/sources.list.d/* /tmp/real/
mkdir -p /repo/dists/x/main/binary-amd64 /repo/pool && cd /repo || exit 1

# deb NAME VERSION [CONTROL LINE] [POSTINST]
deb() {
    rm -rf /tmp/b && mkdir -p /tmp/b/DEBIAN "/tmp/b/usr/share/$1"
    echo "$2" >"/tmp/b/usr/share/$1/v"
    [ -n "${MENU:-}" ] && mkdir -p /tmp/b/usr/share/applications && printf "[Desktop Entry]\nType=Application\nName=$MENU\nExec=x\n" >"/tmp/b/usr/share/applications/$1.desktop"
    { echo "Package: $1"; echo "Version: $2"; echo "Architecture: amd64"; echo "Maintainer: x <x@example.com>"
      [ -n "${3:-}" ] && echo -e "$3"; echo "Description: test"; } >/tmp/b/DEBIAN/control
    [ -n "${4:-}" ] && { printf '#!/bin/sh\n%s\n' "$4" >/tmp/b/DEBIAN/postinst; chmod 755 /tmp/b/DEBIAN/postinst; }
    dpkg-deb -b --root-owner-group /tmp/b "/repo/pool/$1_$2.deb" >/dev/null
}
# publish DAYS-OLD: rebuilds the index, dated that many days ago
publish() {
    # apt ignores changes within the same second, and dates that go backwards, so let it forget
    rm -f /var/lib/apt/lists/127.0.0.1*
    : >dists/x/main/binary-amd64/Packages
    for f in pool/*.deb; do
        { dpkg-deb -f "$f"; echo "Filename: $f"; echo "Size: $(stat -c %s "$f")"; echo "SHA256: $(sha256sum "$f" | cut -d' ' -f1)"; echo; } >>dists/x/main/binary-amd64/Packages
    done
    { echo "Origin: test"; echo "Suite: x"; echo "Codename: x"; echo "Architectures: amd64"; echo "Components: main"
      echo "Date: $(date -u -R -d "$1 days ago")"; echo "SHA256:"
      echo " $(sha256sum dists/x/main/binary-amd64/Packages | cut -d' ' -f1) $(stat -c %s dists/x/main/binary-amd64/Packages) main/binary-amd64/Packages"; } >dists/x/Release
}
python3 -m http.server 8000 --bind 127.0.0.1 >/dev/null 2>&1 &
sleep 1
echo "deb [trusted=yes] http://127.0.0.1:8000 x main" >/etc/apt/sources.list.d/test.list

# a stand-in for snap and systemctl
cat >/usr/local/bin/snap <<'S'
#!/bin/sh
echo "$*" >>/tmp/snaplog
case "$1 $2" in
  "list ") printf 'Name Version Rev Tracking Publisher Notes\nblender 5.3.1 10 latest/stable x classic\nviewer 1.0 5 latest/stable x -\n';;
  "refresh --list") [ -e /tmp/snapbroken ] && { echo "error: store is down" >&2; exit 1; }
     [ -e /tmp/snapdone ] && { echo "All snaps up to date." >&2; exit 0; }
     printf 'Name Version Rev Size Publisher Notes\nblender 5.4.0 11 1MB x classic\nviewer 1.1 6 1MB x -\n';;
  "info blender") echo "  latest/stable: 5.4.0 2020-01-01 (11) 1MB classic";;
  "info viewer") echo "  latest/stable: 1.1 2020-01-01 (6) 1MB -";;
  "refresh viewer") echo 'error: cannot refresh "viewer": snap "viewer" has running apps (viewer), pids: 1' >&2; exit 1;;
  "refresh blender") touch /tmp/snapdone;;
esac
S
chmod +x /usr/local/bin/snap
python3 -c 'import socket;s=socket.socket(socket.AF_UNIX);s.bind("/run/snapd.socket")'
printf '#!/bin/sh\necho "$*" >>/tmp/systemctllog\n' >/usr/local/bin/systemctl; chmod +x /usr/local/bin/systemctl

