# Launcher protocol

How to add an app to the Localhost Manager's `LAUNCHER` tab. Written for AI
coding agents: when the user says "add this to the Localhost Manager" (or
"to the launcher"), follow this file.

## The short version

Run one command. It validates the input, converts the icon, and writes the
launcher file. Running it again with the same `--id` updates that launcher.

```sh
manager --add-launcher \
    --name "Photo Viewer" \
    --cwd /abs/path/to/project \
    --command "./.venv/bin/python server.py --port 8000" \
    --kind web --port 8000 \
    --icon /abs/path/to/project/logo.png \
    --description "One line on what this is"
```

If `manager` is not on PATH, call the app directly:
`/usr/bin/python3 /path/to/Localhost_Manager/localhost_manager.py --add-launcher ...`

Check the result with `manager --launchers`, and test it with
`manager --launch ID` (then stop it again unless the user wants it running).
An open manager window picks up new launchers within a couple of seconds.

## Fields

| Flag | Required | Meaning |
| --- | --- | --- |
| `--name` | yes | Label under the tile. |
| `--cwd` | yes | Folder the command runs in. Must exist. |
| `--command` | yes | Shell command, run with `bash -c` from `--cwd`. |
| `--id` | no | File name and handle. Defaults to a slug of the name. |
| `--kind` | no | `electron`, `web`, or `other` (default). |
| `--port` | no | Port the app listens on. Enables the running dot and "open in browser". |
| `--url` | no | Page to open. Defaults to `http://localhost:PORT`. |
| `--icon` | no | Image to use (PNG, SVG, ICO, ICNS, JPG). Copied and resized to 64 px. |
| `--letters` | no | Two letters for the tile when there is no icon. Defaults to initials. |
| `--favorite` | no | Put it in the favorites row. Only when the user asks. |
| `--description` | no | Shown in the status bar on hover. |

## Rules for the command

1. **It must work from a bare shell.** The launcher does not load `.bashrc`,
   conda, nvm, or a virtualenv. Use the interpreter's path, relative to
   `--cwd` or absolute: `./.venv/bin/python app.py`, not `python app.py`.
2. **Pin the port** with the app's own flag and pass the same number as
   `--port`. Pick one that no other launcher uses (`manager --launchers`).
3. **Do not have it open a browser itself** if there is a flag to prevent it
   (`--no-browser`, `--server.headless true`). The manager opens the page for
   `web` launchers once the port answers.
4. **Prefer the direct server command** over wrapper scripts that install
   packages or pull from git before starting.
5. **Electron apps:** call the binary directly so node is not needed:
   `env -u ELECTRON_RUN_AS_NODE ./node_modules/electron/dist/electron . --no-sandbox`
   (`--no-sandbox` is needed on Ubuntu 24 unless `chrome-sandbox` is set up
   as root.) Use `--kind electron`.
6. Never put secrets (API keys, tokens) in the command or description.

## Icons

Look for the project's own icon first: `build/icon.png`, `assets/icon.*`,
`static/icon*.png`, `favicon.svg`, a logo in `img/`. If there is none, skip
`--icon` and choose sensible `--letters`. Do not invent or download artwork.

## Where it is stored

```
Localhost_Manager/local/            private: git-ignored, untouched by updates
    launchers/<id>.json             one file per launcher
    icons/<id>.png                  converted icons
~/.cache/localhost_manager/logs/<id>.log    output of each launch
```

The CLI is the supported way in, but the files are plain JSON and may be
edited by hand:

```json
{
  "name": "Photo Viewer",
  "command": "./.venv/bin/python server.py --port 8000",
  "cwd": "/abs/path/to/project",
  "kind": "web",
  "port": 8000,
  "icon": "icons/photo-viewer.png",
  "description": "One line on what this is",
  "favorite": true,
  "open_browser": false
}
```

`icon` is relative to `local/` or absolute, and must be a PNG. `open_browser`
(file-only) overrides whether the page is opened after launch; it defaults to
true for `web` and false otherwise.

## Other commands

```sh
manager --launchers            # list, with [running] markers
manager --launch ID            # start one
manager --remove-launcher ID   # delete the entry (never the app)
```

Nothing in `local/` belongs in git. Do not commit it or copy its contents
into the repository.
