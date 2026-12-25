# safe-upgrade

Updates Ubuntu, but you decide what updates by itself, what asks first, and what never gets touched.

Updates wait 48 hours first. When one gets hacked, someone usually notices within a day or so, and I'd rather not be the one who finds out. If a version gets replaced before its 48 hours are up, it's skipped.

You can also let a bot manage it. If it hears that something got hacked, or that an app started adding ads, it can hold that update back before it reaches you.

```
 Waiting for you (2)   Rules   History
────────────────────────────────────────────────────────────
 Apps
  Blender              Ask me        5.3.1
  Firefox              Auto Update   162.0 → 162.0.1
 System
  Linux kernel         Ask me        7.0.0-48 → 7.0.0-56
  Graphics support     Ask me        newer build
  NVIDIA driver        Ignore        580.196.07
  Everything else      Auto Update   9 small updates
```

## Install

    git clone https://github.com/ash-forge-dev/safe-upgrade
    cd safe-upgrade
    sudo ./install.sh

Needs Ubuntu 24.04 or newer.

## Use

Run `safe-upgrade`, or open **Updates** from your app menu.

- **Auto Update** goes in by itself once it's old enough.
- **Ask me** waits until you tick it.
- **Ignore** is left alone, and it won't ask.

You choose how old, and how often it runs. It all happens in the background, so closing the screen doesn't stop anything.

When something needs you, you get one pop-up that stays until you deal with it. Over SSH, it tells you when you log in.

## Add your own projects

Press G under Rules to add something from GitHub. Give it the command that updates it, and it works like everything else on the list. Without one, it only tells you when there's a new version.

## Let a bot do it

If you have an AI agent that follows security news or the projects you use, it can act on what it finds: hold something back, let it through again, or rush in an urgent fix. It has to say why every time, and you can read it all under History.

The installer offers to set it up, or press B under Rules any time to turn it on or off. Then tell your bot to run `safe-upgrade-bot guide`.

The bot can change any setting, including Ignore. Press L on anything it shouldn't touch.

One bot can also look after several computers over SSH. See [REMOTE-BOT.md](REMOTE-BOT.md).

## Good to know

- It can't tell if an update is bad. It just waits.
- Ubuntu's automatic security updates still run, and don't wait. They leave Ignore alone, but they can install a kernel without asking.
- For repos outside Ubuntu, it goes by the date the repo gives, which could be wrong.
- It asks Launchpad and GitHub how old updates are.
- It doesn't cover pip, npm, Docker images or Flatpak.

## Update or remove it

    git pull && sudo ./install.sh
    sudo ./install.sh --uninstall
