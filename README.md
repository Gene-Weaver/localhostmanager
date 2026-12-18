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

In the window: click a row for details, click `✕ Stop` on a row to stop it,
right-click for more options, `F5` to refresh, `Ctrl+[` and `Ctrl+]` to
change opacity.

## Notes

- Only processes owned by your user can be stopped. Ports owned by root are
  listed (under "Show all ports") but their process is not visible without
  `sudo`.
- Settings are stored in `~/.config/localhost_manager.json`.
