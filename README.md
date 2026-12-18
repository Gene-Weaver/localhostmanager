# Localhost Manager

A small desktop app for Ubuntu that shows which local ports are serving
something, tells you what is behind each one, and lets you stop it.

Built for the "which dev servers did I leave running?" problem, especially
when an AI coding agent started them in the background for you.

![Overview](screenshots/overview.png)

![Details for one server](screenshots/detail.png)

## Features

- Live list of your own listening servers: port, name, folder, CPU, memory.
- Details for each one: URL, HTTP status and page title, full command,
  working folder, conda/venv, start time, who launched it, where its output
  goes, child processes, threads, and GPU memory (if `nvidia-smi` is present).
- Ports reachable from other machines are highlighted.
- Stop a server the way a terminal would: Ctrl+C (SIGINT) first, then
  SIGTERM, then SIGKILL only if it still has not exited. Child processes are
  included.
- Editor, tool, and system ports are hidden unless you ask for them.
- Adjustable window opacity, remembered between runs.

## Requirements

- Ubuntu (or another Linux with `/proc` and `ss` from iproute2)
- Python 3 with Tk: `sudo apt install python3-tk`

There are no other dependencies. The whole app is one Python file that uses
only the standard library.

## Install

```sh
git clone https://github.com/Gene-Weaver/localhostmanager.git
cd localhostmanager
./install.sh
```

This creates a `manager` command in `~/bin` (make sure that is on your
`PATH`), adds an app-menu entry, and pins the icon to the GNOME dock. Run it
again if you move the folder.

To run without installing: `python3 localhost_manager.py`

## Usage

| Command | What it does |
| --- | --- |
| `manager` | Open the window |
| `manager 8000` | Open the window with port 8000 selected |
| `manager --list` | Print your servers in the terminal |
| `manager --list --all` | Include editor, tool, and system ports |
| `manager --stop 8000` | Gracefully stop whatever of yours listens on 8000 |
| `manager --update` | Check GitHub for a newer release and install it |
| `manager --version` | Print the version |
| `manager --launchers` | List your launchers |
| `manager --launch ID` | Start a launcher |
| `manager --add-launcher ...` | Add or update a launcher (see below) |
| `manager --remove-launcher ID` | Remove a launcher |

In the window: click a row for details, click `✕ Stop` on a row to stop it,
right-click for more options, `F5` to refresh, `Ctrl+[` and `Ctrl+]` to
change opacity.

## Launcher tab

The `LAUNCHER` tab is a grid of your own apps: Electron apps, local web
servers, anything you start with a command. Click a tile to start it (web apps
open in the browser once their port answers), right-click to stop it, favorite
it, open its folder, or see its log. Favorites sit above a divider line. A
green dot marks what is running.

Launchers are private to your copy. They live in `local/`, which is
git-ignored and never touched by updates, so nothing about your apps reaches
GitHub.

Add one from the terminal:

```sh
manager --add-launcher --name "My App" --cwd ~/code/my-app \
    --command "./.venv/bin/python server.py --port 8000" \
    --kind web --port 8000 --icon ~/code/my-app/logo.png
```

Without `--icon` the tile shows two letters. [LAUNCHERS.md](LAUNCHERS.md) is
the full protocol, written so an AI coding agent can add a launcher when you
tell it to "add this to the Localhost Manager".

## Updating

Click `Check for updates` in the bottom-right corner of the window, or run
`manager --update`. The app asks GitHub for the latest release and, if it is
newer than what you have, offers to install it and then restarts itself. A git
clone is updated with `git pull --ff-only`; any other copy has its files
replaced from the release archive. Nothing is contacted until you ask.

## Notes

- Only processes owned by your user can be stopped. Ports owned by root are
  listed (under "Show all ports") but their process is not visible without
  `sudo`.
- Settings are stored in `~/.config/localhost_manager.json`.
