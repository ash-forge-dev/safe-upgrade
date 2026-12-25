"""Sorts thousands of packages into a short list a person can read."""
import configparser
import re
from pathlib import Path

from .ages import is_ubuntu
from .common import ASK, AUTO, NEVER, run, short

# id, name, source projects, main package, recommended, what it is, if it goes wrong
GROUPS = [
    ("kernel", "Linux kernel", r"linux(?!-(firmware|base|atm|sound-base)\b)(-.*)?",
     r"linux-image-(generic|lowlatency|virtual|aws|azure|gcp|oem).*", ASK,
     "The core of Ubuntu, with the drivers for most hardware. Needs a restart.",
     "pick the old version under Advanced options in the boot menu"),
    ("startup", "Startup files",
     r"grub2.*|shim.*|systemd|initramfs-tools|dracut.*|cryptsetup|lvm2|mdadm|zfs-linux|dkms|"
     r"(intel|amd64)-microcode|efibootmgr|linux-base", r"systemd", ASK,
     "What the computer needs to start up.", "it may not start without a repair disk"),
    ("nvidia", "NVIDIA driver", r"nvidia-graphics-drivers.*|nvidia-(settings|prime|persistenced).*",
     r"nvidia-driver-\d+.*", NEVER, "Driver updates often break working setups.",
     "the screen may not start, or GPU programs may stop working"),
    ("nvidia-containers", "NVIDIA containers", r"libnvidia-container|nvidia-container-toolkit",
     r"nvidia-container-toolkit", NEVER, "Lets Docker use NVIDIA cards. Goes with the driver.",
     "containers may lose the graphics card"),
    ("cuda", "CUDA", r"nvidia-cuda.*|cuda.*|libcu(blas|dart|fft|file|pti|rand|solver|sparse).*|libnpp.*|"
     r"libnv(fatbin|jitlink|jpeg|ptxcompiler|vm).*|nsight-.*|nvidia-(fs|gds).*",
     r"nvidia-cuda-toolkit|cuda|cuda-toolkit-\d+-\d+", NEVER,
     "GPU programs can depend on the exact version.", "GPU programs may stop working"),
    ("intel-compute", "Intel GPU compute",
     r"intel-compute-runtime.*|intel-graphics-compiler.*|intel-gmmlib|level-zero.*",
     r"libze-intel-gpu1|intel-opencl-icd", NEVER,
     "What GPU programs use on Intel cards. They can depend on the exact version.",
     "GPU programs may stop working"),
    ("amd-compute", "AMD GPU compute", r"rocm.*|rocr.*|hsa.*|amdgpu.*", r"rocm.*|amdgpu-dkms", NEVER,
     "What GPU programs use on AMD cards. They can depend on the exact version.",
     "GPU programs may stop working"),
    ("graphics", "Graphics support",
     r"mesa.*|libdrm|xwayland|xorg-server|egl-.*|libglvnd|vulkan-.*|linux-firmware|"
     r"intel-media-driver.*|wayland", r"libdrm2", ASK, "Helps draw everything on your screen.",
     "the screen could glitch or stay black"),
    ("kde", "KDE desktop",
     r"kwin.*|plasma-.*|sddm.*|kscreen.*|qt6-.*|kf6-.*|breeze.*|layer-shell-qt|powerdevil|"
     r"libplasma|kde-cli.*|systemsettings|polkit-kde.*", r"plasma-desktop", ASK,
     "Updating it while you are logged in can break the lock screen until you restart.",
     "restart the computer"),
    ("gnome", "GNOME desktop", r"gnome-shell.*|mutter|gdm3|gnome-session|gnome-settings-daemon|gjs",
     r"gnome-shell", ASK, "Updating it while you are logged in can break the desktop until you restart.",
     "restart the computer"),
    ("desktop", "Desktop", r"xfce4.*|xfwm4|cinnamon.*|mate-.*|marco|lxqt-.*|budgie-.*|lightdm.*",
     r"xfce4-session|cinnamon|mate-session-manager|lxqt-session|budgie-core", ASK,
     "Updating it while you are logged in can break the desktop until you restart.",
     "restart the computer"),
    ("network", "Network and SSH",
     r"network-manager.*|openssh|wpa|netplan.*|dnsmasq|ufw|nftables|iptables|iproute2|modemmanager",
     r"network-manager|openssh-server", ASK,
     "What keeps the computer reachable.", "you could be cut off from a machine you are not sitting at"),
    ("containers", "Docker", r"docker.*|containerd.*|runc.*|podman|buildah",
     r"docker\.io|docker-ce|podman", ASK, "Updating it can restart your containers.",
     "containers may need starting by hand"),
    ("vms", "Virtual machines", r"qemu|libvirt|edk2|virt-manager|seabios",
     r"qemu-system-x86|libvirt-daemon", ASK, "Updating it can affect running virtual machines.",
     "restart the virtual machines"),
    ("databases", "Databases", r"postgresql.*|mysql.*|mariadb.*|redis|valkey|mongodb.*",
     r"postgresql|mysql-server|mariadb-server|redis-server|valkey-server", ASK,
     "Updating it restarts the database.", "programs using it may need a restart"),
    ("sharing", "File sharing", r"samba|nfs-utils", r"samba|nfs-kernel-server|samba-libs", ASK,
     "Updating it can briefly drop shared folders.", "reconnect the shared folders"),
]
GROUPS = [(i, n, re.compile(s), re.compile(m), *rest) for i, n, s, m, *rest in GROUPS]

BROWSER = (AUTO, "Browsers need security fixes quickly.")
KNOWN = {
    "firefox": BROWSER, "brave-browser": BROWSER, "google-chrome-stable": BROWSER,
    "chromium": BROWSER, "microsoft-edge-stable": BROWSER, "vivaldi-stable": BROWSER,
    "thunderbird": (AUTO, "It opens email from strangers, so it needs security fixes quickly."),
    "blender": (ASK, "New versions can break add-ons and older projects."),
    "godot-4": (ASK, "New versions can change how projects open."),
    "obs-studio": (ASK, "New versions can break plugins."),
}
SNAP_PARTS = re.compile(r"core\d*|bare|snapd(-.*)?|gnome-(\d|core).*|kf\d.*|mesa-\d.*|(gtk|icon)-.*theme.*")
REST = ("rest", "Everything else", AUTO,
        "Small Ubuntu updates that rarely break anything. Press Enter to look inside.")
SECTIONS = ["Apps", "Your projects", "System", "Your own rules", "Not updated by this"]
SELF = ("self", "safe-upgrade (this app)", ASK, "The updater itself.")


def pretty(item_id, version):
    """Kernels are told apart by the number after the dash: 7.0.0-48"""
    m = re.match(r"\d+\.\d+\.\d+-\d+", version) if item_id == "kernel" else None
    return m[0] if m else short(version)


class Item:
    """One line on the Rules page."""

    def __init__(self, id, name, section, recommended, about, wrong="", snap=None):
        self.id, self.name, self.section = id, name, section
        self.recommended, self.about, self.wrong, self.snap = recommended, about, wrong, snap
        self.packages, self.version = [], ""


def desktop_name(path):
    parser = configparser.RawConfigParser(strict=False, interpolation=None)
    try:
        parser.read(path, encoding="utf-8")
        entry = parser["Desktop Entry"]
        return None if entry.get("NoDisplay", "").lower() == "true" else entry.get("Name")
    except (OSError, UnicodeDecodeError, configparser.Error, KeyError):
        return None


def app_names(folder=Path("/usr/share/applications")):
    """{package: the name in its menu entry}"""
    files = [str(f) for f in sorted(folder.glob("*.desktop"))]
    names = {}
    if files:
        for line in run("dpkg", "-S", *files, check=False).splitlines():
            owner, _, file = line.rpartition(": ")
            if name := desktop_name(file):
                names.setdefault(owner.split(",")[0].split(":")[0], name)
    return names


class Catalog:
    """installed: {package: (source, version)}, origins: {package: urls},
    chosen: packages someone installed on purpose, own: projects with a rule or
    lock of their own, snaps: [(name, version, menu name or None, held)]"""

    def __init__(self, installed, origins, chosen, names, own, snaps=()):
        self.own, self.items = set(own), {}
        self.line = {}                # {package: its item}
        self.of_source = {}           # {source project: the app made from it}
        self.repos = {}               # {repository: apps that come from it}
        self.projects = {}            # what is inside "Everything else"
        self.of_snap = {}
        for package in sorted(names):
            if package not in installed or self.group(installed[package][0]):
                continue
            source, version = installed[package]
            urls = origins.get(package, ())
            if not urls:
                item = Item(f"file:{package}", names[package], "Not updated by this", NEVER,
                            "Installed by hand from a file, so nothing here can update it.")
            elif package in chosen or not is_ubuntu(urls):
                pick, about = KNOWN.get(package, self.outlook(urls))
                item = Item(f"app:{package}", names[package], "Apps", pick, about)
                for url in () if is_ubuntu(urls) else urls:
                    self.repos.setdefault(url, []).append(item)
            else:
                continue
            item = self.add(item, package, version)
            self.of_source.setdefault(source, item)
        for package, (source, version) in sorted(installed.items()):
            if package not in self.line:
                self.classify(package, source, origins.get(package, ()), version)
        for name, version, menu, held in snaps:
            if SNAP_PARTS.fullmatch(name) and not menu and not held:
                item = Item("snap-parts", "Snap parts", "System", AUTO, "Shared pieces that snaps use.", snap="*")
                version = ""
            else:
                pick, about = (ASK, "You already hold this one yourself.") if held else \
                    KNOWN.get(name, (AUTO, "Rarely breaks anything."))
                item = Item(f"snap:{name}", menu or name, "Apps", pick, about,
                            f"run: sudo snap revert {name}", snap=name)
            self.of_snap[name] = self.add(item, None, version).id

    @staticmethod
    def outlook(urls):
        return (AUTO, "Comes from Ubuntu and rarely breaks anything.") if is_ubuntu(urls) else \
            (ASK, "Comes from outside Ubuntu.")

    @staticmethod
    def group(source):
        return next((g for g in GROUPS if g[2].fullmatch(source)), None)

    def add(self, item, package, version):
        item = self.items.setdefault(item.id, item)
        if package:
            item.packages.append(package)
            self.line[package] = item
        item.version = item.version or pretty(item.id, version)
        return item

    def helper_of(self, package, urls):
        """brave-keyring belongs to brave-browser: same repository, same first
        word, and nothing else there it could belong to."""
        for url in urls:
            apps = self.repos.get(url, [])
            if len(apps) == 1 and apps[0].id[4:].split("-")[0] == package.split("-")[0]:
                return apps[0]
        return None

    def classify(self, package, source, urls, version=None):
        """The item a package belongs to. Also works for packages that are not
        installed yet, such as the next kernel."""
        bare = package.split(":")[0]
        if bare in self.line:
            return self.line[bare]    # stays put, even if an update renames its project
        if g := self.group(source):
            item = Item(g[0], g[1], "System", *g[4:])
            if version and not g[3].fullmatch(bare):
                version = ""          # only the main package speaks for the group
        elif source in self.of_source:
            item = self.of_source[source]
        elif source in self.own:
            pick, _ = self.outlook(urls or ("http://archive.ubuntu.com/ubuntu",))
            item = Item(f"src:{source}", source, "Your own rules", pick, "You gave this its own rule.")
        elif urls and not is_ubuntu(urls):
            item = self.helper_of(bare, urls) or Item(
                f"src:{source}", source, "Apps", *self.outlook(urls))
        else:
            item = Item(REST[0], REST[1], "System", *REST[2:])
            if version is not None:
                project = self.projects.setdefault(source, {"have": short(version), "packages": []})
                project["packages"].append(bare)
                version = ""
        if version is None:
            return self.items.setdefault(item.id, item)
        return self.add(item, bare, version)

    def ordered(self):
        order = SECTIONS
        rank = {g[0]: n for n, g in enumerate(GROUPS)}
        return sorted(self.items.values(), key=lambda i: (
            order.index(i.section), rank.get(i.id, 99 if i.id == "rest" else 50)
            if i.section == "System" else 0, i.name.lower()))
