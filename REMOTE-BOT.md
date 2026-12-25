# One bot for several computers

Your bot can live on one computer and manage updates on the others over SSH. The bot and its API key only need to be on that one.

Below, "the bot's computer" is where the bot runs, and "the server" is any other computer it should manage. `server` in the commands is the server's name or IP address.

## 1. Make a key

On the bot's computer, logged in as the account the bot runs as:

    ssh-keygen -t ed25519 -f ~/.ssh/updates -N ""
    cat ~/.ssh/updates.pub

The last command prints one line that starts with `ssh-ed25519`. Copy it.

Make a new key just for this, so you can take it away later without breaking anything else.

## 2. Let it in on each server

Install safe-upgrade on the server first. Then:

    sudo safe-upgrade allow-bot

Pick the new account it suggests, `updatebot`. It has no password, so the key is the only way in. Then give it the key, with your copied line in place of `PASTE-HERE`:

    sudo -u updatebot mkdir -p -m 700 /home/updatebot/.ssh
    echo 'restrict PASTE-HERE' | sudo -u updatebot tee -a /home/updatebot/.ssh/authorized_keys

Keep the word `restrict`. It limits the key to running commands, so it can't be used to tunnel into the rest of your network.

If the server can't be reached over SSH yet: `sudo apt install openssh-server`

## 3. Try it

On the bot's computer:

    ssh -i ~/.ssh/updates updatebot@server safe-upgrade-bot list

The first time, it asks if you trust the server. Type `yes`. Do this yourself for each server, because the bot can't answer it.

If you see the list of updates, it works.

## 4. Tell your bot

Give it something like this, with your own server names:

> You manage updates on these computers: server1, server2.
> Reach them with: ssh -i ~/.ssh/updates updatebot@NAME "COMMAND"
> Start by running this on one of them: safe-upgrade-bot guide

Changes need `sudo` in front, and quotes around the whole thing:

    ssh -i ~/.ssh/updates updatebot@server "sudo safe-upgrade-bot set firefox ask --why 'reported hacked'"

## What could go wrong

If someone gets into the bot's computer, or steals the key, they can:

- change update settings on every server that has the key
- install waiting updates early
- run ordinary commands as `updatebot`, without admin rights

They can't change anything you locked. Press L under Rules on anything that really matters.

So put the bot on a computer you trust, and don't use it for much else.

## Stop it

On the server, this stops the bot from changing anything:

    sudo safe-upgrade allow-bot --off

The key can still log in after that. To remove the account, the key and its files as well:

    sudo deluser --remove-home updatebot
