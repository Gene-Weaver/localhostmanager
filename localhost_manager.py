#!/usr/bin/python3
"""Localhost Manager: see which local ports are serving something, and stop them.

Standard library only (tkinter + /proc + the `ss` command that ships with Ubuntu).

    manager               open the window
    manager PORT          open the window with that port selected
    manager --list        print the table in the terminal
    manager --list --all  include editor/tool internals and system ports
    manager --stop PORT   gracefully stop whatever of yours listens on PORT
    manager --update      check GitHub for a newer release and install it
    manager --version     print the version
"""
import datetime
import http.client
import io
import json
import os
import pwd
import queue
import re
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
import webbrowser

__version__ = "1.0.102"
REPO = "Gene-Weaver/localhostmanager"

APP_DIR = os.path.dirname(os.path.abspath(__file__))
ME = os.getuid()
CLK = os.sysconf("SC_CLK_TCK")
PAGE = os.sysconf("SC_PAGE_SIZE")
HOME = os.path.expanduser("~")
CONFIG_PATH = os.path.join(HOME, ".config", "localhost_manager.json")
REFRESH_SECONDS = 2.0

# Programs whose listening ports are internals, not servers you launched.
TOOL_NAMES = {
    "code", "code-insiders", "cursor", "windsurf", "claude", "agy", "dropbox",
    "chrome", "chromium", "chromium-browse", "firefox", "firefox-bin", "brave",
    "slack", "discord", "Discord", "spotify", "zoom", "zotero", "zotero-bin",
    "teams", "thunderbird", "signal-desktop", "steam", "anydesk", "teamviewerd",
    "gnome-shell", "kdeconnectd", "cupsd", "sshd", "rygel", "gvfsd",
}
TOOL_PATH_HINTS = ("/.vscode/", "/.vscode-server/", "/usr/share/code/",
                   "/.cursor/", "/snap/code/", "/.dropbox-dist/")
# Never signaled, even when they are children of a server (a server that
# opened a browser window must not take the browser down with it).
PROTECTED = TOOL_NAMES | {"systemd", "gnome-terminal-", "Xorg", "gnome-session-b"}

SHELLS = {"sh", "bash", "dash", "zsh", "fish"}
LAUNCHERS = {"uv", "uvx", "npm", "npx", "yarn", "pnpm", "nohup", "timeout",
             "conda", "make", "setsid", "poetry", "pipenv", "hatch", "just"}
TERMINALS = {"gnome-terminal-": "GNOME Terminal", "kitty": "kitty",
             "alacritty": "Alacritty", "konsole": "Konsole", "xterm": "xterm",
             "tilix": "Tilix", "terminator": "Terminator",
             "wezterm-gui": "WezTerm", "ptyxis": "Ptyxis"}


# ----------------------------------------------------------------- /proc ---

def read_stat(pid):
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            s = f.read().decode("utf-8", "replace")
    except OSError:
        return None
    left, right = s.find("("), s.rfind(")")
    rest = s[right + 2:].split()
    try:
        return {
            "pid": int(pid), "comm": s[left + 1:right], "state": rest[0],
            "ppid": int(rest[1]), "pgrp": int(rest[2]), "sid": int(rest[3]),
            "tty": int(rest[4]), "ticks": int(rest[11]) + int(rest[12]),
            "threads": int(rest[17]), "start": int(rest[19]),
            "rss": int(rest[21]) * PAGE,
        }
    except (IndexError, ValueError):
        return None


def read_proc_table():
    procs = {}
    for name in os.listdir("/proc"):
        if name.isdigit():
            st = read_stat(name)
            if st:
                procs[st["pid"]] = st
    return procs


def children_map(procs):
    kids = {}
    for p in procs.values():
        kids.setdefault(p["ppid"], []).append(p["pid"])
    return kids


def descendants(pid, kids, procs):
    """All descendants of pid, skipping protected programs and their subtrees."""
    out, stack = [], list(kids.get(pid, []))
    while stack:
        p = stack.pop()
        if procs.get(p, {}).get("comm") in PROTECTED:
            continue
        out.append(p)
        stack.extend(kids.get(p, []))
    return out


def proc_uid(pid):
    try:
        return os.stat(f"/proc/{pid}").st_uid
    except OSError:
        return None


def proc_cmdline(pid):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            raw = f.read()
    except OSError:
        return []
    return [a.decode("utf-8", "replace") for a in raw.split(b"\0") if a]


def proc_link(pid, name):
    try:
        return os.readlink(f"/proc/{pid}/{name}")
    except OSError:
        return ""


def proc_env(pid, wanted):
    try:
        with open(f"/proc/{pid}/environ", "rb") as f:
            raw = f.read()
    except OSError:
        return {}
    env = {}
    for item in raw.split(b"\0"):
        k, _, v = item.partition(b"=")
        k = k.decode("utf-8", "replace")
        if k in wanted:
            env[k] = v.decode("utf-8", "replace")
    return env


def ignores_signal(pid, sig):
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("SigIgn:"):
                    return bool(int(line.split()[1], 16) >> (sig - 1) & 1)
    except (OSError, ValueError):
        pass
    return False


def tty_name(tty_nr):
    if not tty_nr:
        return ""
    major = (tty_nr >> 8) & 0xFFF
    minor = (tty_nr & 0xFF) | ((tty_nr >> 12) & 0xFFF00)
    if 136 <= major <= 143:
        return f"pts/{minor + (major - 136) * 256}"
    if major == 4:
        return f"tty{minor}"
    return f"tty({major},{minor})"


def boot_time():
    with open("/proc/stat") as f:
        for line in f:
            if line.startswith("btime"):
                return int(line.split()[1])
    return time.time()


BOOT = boot_time()


# ------------------------------------------------------------ formatting ---

def fmt_bytes(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024


def fmt_duration(seconds):
    seconds = int(max(0, seconds))
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    if d:
        return f"{d}d {h}h"
    if h:
        return f"{h}h {m}m"
    if m:
        return f"{m}m {s}s"
    return f"{s}s"


def short_path(p):
    return "~" + p[len(HOME):] if p == HOME or p.startswith(HOME + "/") else p


def friendly_name(comm, argv):
    """A short human label: 'http.server 8000', 'server.py', 'uvicorn app:app'."""
    if not argv:
        return comm
    if len(argv) == 1 and " -" in argv[0]:  # Chromium-style rewritten title
        argv = [argv[0].split(" -")[0]]
    base = os.path.basename(argv[0])[:48]
    interpreters = ("node", "bun", "deno", "ruby", "php", "perl", "Rscript")
    if re.match(r"python[\d.]*$", base) or base in interpreters:
        i = 1
        while i < len(argv):
            a = argv[i]
            if a == "-m" and i + 1 < len(argv):
                extra = [x for x in argv[i + 2:i + 4] if not x.startswith("-")]
                return " ".join([argv[i + 1]] + extra)[:48]
            if a in ("-c", "-e"):
                return f"{base} {a} …"
            if a in ("-W", "-X", "-r", "--require"):
                i += 2
                continue
            if a.startswith("-"):
                i += 1
                continue
            name = os.path.basename(a)
            if "." not in name:  # entry point such as uvicorn, flask, streamlit
                extra = [x for x in argv[i + 1:i + 3] if not x.startswith("-")]
                name = " ".join([name] + [os.path.basename(x) for x in extra])
            return name[:48]
        return base
    return base or comm


# ------------------------------------------------------------- scanning ---

def run(cmd, timeout=4):
    try:
        return subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def split_addr(local):
    addr, _, port = local.rpartition(":")
    addr = addr.strip("[]").split("%")[0]
    return addr, port


def listening_sockets():
    """{port: {"addrs": set, "pids": set}} for every listening TCP socket."""
    ports = {}
    for line in run(["ss", "-tlnpH"]).splitlines():
        cols = line.split()
        if len(cols) < 5:
            continue
        addr, port = split_addr(cols[3])
        if not port.isdigit():
            continue
        entry = ports.setdefault(int(port), {"addrs": set(), "pids": set()})
        entry["addrs"].add(addr)
        entry["pids"].update(int(p) for p in re.findall(r"pid=(\d+)", line))
    return ports


def established_counts():
    counts = {}
    for line in run(["ss", "-tnH", "state", "established"]).splitlines():
        for tok in line.split():
            if ":" in tok:
                _, port = split_addr(tok)
                if port.isdigit():
                    counts[int(port)] = counts.get(int(port), 0) + 1
                break
    return counts


def gpu_memory():
    if not shutil.which("nvidia-smi"):
        return {}
    out = run(["nvidia-smi", "--query-compute-apps=pid,used_memory",
               "--format=csv,noheader,nounits"])
    usage = {}
    for line in out.splitlines():
        parts = [x.strip() for x in line.split(",")]
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            usage[int(parts[0])] = usage.get(int(parts[0]), 0) + int(parts[1])
    return usage


def is_local(addr):
    return addr.startswith("127.") or addr == "::1"


def load_config():
    try:
        with open(CONFIG_PATH) as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        cfg = {}
    cfg.setdefault("hidden_names", [])
    return cfg


def save_config(cfg):
    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    with open(CONFIG_PATH, "w") as f:
        json.dump(cfg, f, indent=2)


def launched_by(chain, env, tty):
    comms = [c for _, c in chain]
    parts = []
    if "claude" in comms or env.get("CLAUDECODE"):
        parts.append("Claude Code")
    for c in comms:
        if c in TERMINALS:
            parts.append(TERMINALS[c])
            break
    if any(c.startswith("tmux") for c in comms):
        parts.append("tmux")
    if "screen" in comms:
        parts.append("screen")
    if "sshd" in comms:
        parts.append("an SSH session")
    if "code" in comms or env.get("TERM_PROGRAM") == "vscode":
        parts.append("VS Code")
    if "electron" in comms:
        parts.append("an Electron app")
    text = ", inside ".join(parts) if parts else ""
    detached = len(chain) <= 1 or all(c == "systemd" for c in comms)
    if detached:
        note = "detached (its parent already exited, so it runs in the background)"
        text = f"{text}; now {note}" if text else note[0].upper() + note[1:]
    elif not text:
        text = f"{comms[0]}" + (f" on {tty}" if tty else "")
    return text


class Scanner:
    def __init__(self):
        self.prev_ticks = {}
        self.prev_time = None
        self.gpu = {}
        self.gpu_time = 0
        self.config = load_config()

    def scan(self):
        now = time.time()
        procs = read_proc_table()
        kids = children_map(procs)
        socks = listening_sockets()
        conns = established_counts()
        if now - self.gpu_time > 6:
            self.gpu, self.gpu_time = gpu_memory(), now
        dt = (now - self.prev_time) if self.prev_time else None
        hidden = set(self.config.get("hidden_names", []))

        ports_by_pid = {}
        for port, s in socks.items():
            for pid in s["pids"]:
                ports_by_pid.setdefault(pid, set()).add(port)

        entries = []
        for port in sorted(socks):
            s = socks[port]
            addrs = sorted(s["addrs"])
            base = {"port": port, "addrs": addrs,
                    "local_only": all(is_local(a) for a in addrs),
                    "conns": conns.get(port, 0)}
            try:
                base["service"] = socket.getservbyport(port, "tcp")
            except OSError:
                base["service"] = ""
            holders = {p for p in s["pids"] if p in procs}
            if not holders:
                entries.append(dict(base, key=f"{port}:0", pid=0, category="system",
                                    label=base["service"] or "system service",
                                    cpu=None, rss=0))
                continue
            # The owner is the holder that has no other holder above it.
            tops = []
            for pid in sorted(holders):
                p, top = procs[pid]["ppid"], True
                while p > 1 and p in procs:
                    if p in holders:
                        top = False
                        break
                    p = procs[p]["ppid"]
                if top:
                    tops.append(pid)
            for pid in tops:
                entries.append(self._describe(dict(base), pid, procs, kids,
                                              holders, ports_by_pid, hidden, dt))
        self.prev_ticks = {p["pid"]: (p["start"], p["ticks"]) for p in procs.values()}
        self.prev_time = now
        return entries

    def _describe(self, e, pid, procs, kids, holders, ports_by_pid, hidden, dt):
        st = procs[pid]
        argv = proc_cmdline(pid)
        exe = proc_link(pid, "exe")
        uid = proc_uid(pid)
        try:
            user = pwd.getpwuid(uid).pw_name
        except (KeyError, TypeError):
            user = str(uid)
        tree = [pid] + descendants(pid, kids, procs)
        tree = [p for p in tree if p in procs]

        cpu = None
        if dt:
            delta = 0
            for p in tree:
                prev = self.prev_ticks.get(p)
                if prev and prev[0] == procs[p]["start"]:
                    delta += procs[p]["ticks"] - prev[1]
            cpu = 100.0 * delta / CLK / dt

        chain, p = [], st["ppid"]
        while p > 0 and p in procs and len(chain) < 30:
            chain.append((p, procs[p]["comm"]))
            p = procs[p]["ppid"]

        env = proc_env(pid, {"CONDA_DEFAULT_ENV", "VIRTUAL_ENV", "CLAUDECODE",
                             "TERM_PROGRAM"}) if uid == ME else {}
        tty = tty_name(st["tty"])
        comm = st["comm"]
        haystack = exe + " " + " ".join(argv[:2])
        if uid != ME:
            category = "system"
        elif (comm in TOOL_NAMES or comm in hidden
              or any(h in haystack for h in TOOL_PATH_HINTS)):
            category = "apps"
        else:
            category = "servers"

        others = set()
        for p in tree:
            others |= ports_by_pid.get(p, set())
        others.discard(e["port"])

        e.update(
            key=f"{e['port']}:{pid}", pid=pid, category=category, comm=comm,
            argv=argv, label=friendly_name(comm, argv), exe=exe, uid=uid,
            user=user, cwd=proc_link(pid, "cwd"), start=st["start"],
            started=BOOT + st["start"] / CLK, state=st["state"], tty=tty,
            env=env, stdout=proc_link(pid, "fd/1"), stderr=proc_link(pid, "fd/2"),
            tree=[(p, procs[p]["comm"], friendly_name(procs[p]["comm"],
                   proc_cmdline(p)), procs[p]["rss"]) for p in tree],
            cpu=cpu, rss=sum(procs[p]["rss"] for p in tree),
            threads=sum(procs[p]["threads"] for p in tree),
            gpu=sum(self.gpu.get(p, 0) for p in tree), chain=chain,
            launched_by=launched_by(chain, env, tty),
            other_ports=sorted(others), holders=sorted(holders),
        )
        return e


# ------------------------------------------------------------- stopping ---

def _alive(targets):
    out = []
    for pid, start in targets.items():
        st = read_stat(pid)
        if st and st["start"] == start and st["state"] not in "ZX":
            out.append(pid)
    return out


def _wait_gone(targets, seconds):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if not _alive(targets):
            return True
        time.sleep(0.1)
    return not _alive(targets)


def _is_wrapper(pid, comm):
    if comm in LAUNCHERS:
        return True
    return comm in SHELLS and "-c" in proc_cmdline(pid)[1:4]


def stop_entry(e, force=False, progress=lambda text: None):
    """Stop a server the way a terminal would: Ctrl+C first, then escalate.

    Signals go to the listening process and its children. Returns (ok, message).
    """
    name = f":{e['port']} ({e.get('label', '?')})"
    pid = e.get("pid")
    if not pid:
        return False, f"{name} belongs to the system; its owner is not visible."
    if e.get("uid") != ME:
        return False, (f"{name} belongs to user {e.get('user')}. "
                       f"Use: sudo kill {pid}")
    if pid == os.getpid():
        return False, "That is this window."
    procs = read_proc_table()
    if pid not in procs or procs[pid]["start"] != e["start"]:
        return True, f"{name} had already exited."
    kids = children_map(procs)
    targets = {p: procs[p]["start"]
               for p in [pid] + descendants(pid, kids, procs)
               if p in procs and proc_uid(p) == ME and p != os.getpid()}

    wrappers, p = [], procs[pid]["ppid"]
    while p > 1 and p in procs and proc_uid(p) == ME:
        if not _is_wrapper(p, procs[p]["comm"]):
            break
        wrappers.append((p, procs[p]["start"]))
        p = procs[p]["ppid"]

    if force:
        steps = [("SIGKILL", signal.SIGKILL, 3)]
    else:
        steps = [("Ctrl+C (SIGINT)", signal.SIGINT, 3),
                 ("SIGTERM", signal.SIGTERM, 4),
                 ("SIGKILL", signal.SIGKILL, 3)]
    used, error = None, None
    for label, sig, wait in steps:
        live = _alive(targets)
        if not live:
            break
        if sig == signal.SIGINT:
            # Background jobs of a non-interactive shell ignore Ctrl+C.
            live = [p for p in live if not ignores_signal(p, sig)]
            if not live:
                continue
        progress(f"Stopping {name}: sent {label} to {len(live)} process"
                 f"{'es' if len(live) != 1 else ''}…")
        for p in live:
            try:
                os.kill(p, sig)
                if sig == signal.SIGTERM:
                    os.kill(p, signal.SIGCONT)  # wake it if it was suspended
            except ProcessLookupError:
                pass
            except PermissionError as exc:
                error = str(exc)
        used = label
        if _wait_gone(targets, wait):
            break

    left = _alive(targets)
    if left:
        return False, (f"Could not stop {name}: PID "
                       f"{', '.join(map(str, left))} still running"
                       + (f" ({error})" if error else "") + ".")

    # A launcher (bash -c, uv run, npm …) normally exits with its child. If one
    # lingers with nothing left to run, end it too.
    for wpid, wstart in wrappers:
        if not _wait_gone({wpid: wstart}, 1.0):
            table = read_proc_table()
            if children_map(table).get(wpid):
                break
            try:
                os.kill(wpid, signal.SIGTERM)
            except OSError:
                break
            if not _wait_gone({wpid: wstart}, 1.0):
                break
    if used is None:
        return True, f"{name} had already exited."
    how = "cleanly with " + used if used != "SIGKILL" else "with SIGKILL (forced)"
    return True, f"Stopped {name} {how}."


def http_probe(port, addrs):
    host = "127.0.0.1"
    if addrs and not any(a in ("0.0.0.0", "*", "::", "") or is_local(a) for a in addrs):
        host = addrs[0]
    elif addrs and all(":" in a or a == "*" for a in addrs) and "::1" in addrs:
        host = "::1"
    try:
        conn = http.client.HTTPConnection(host, port, timeout=1.5)
        conn.request("GET", "/", headers={"User-Agent": "localhost-manager"})
        resp = conn.getresponse()
        body = resp.read(65536).decode("utf-8", "replace")
        conn.close()
    except Exception as exc:  # anything at all means "not plain HTTP"
        return {"ok": False, "error": type(exc).__name__}
    m = re.search(r"<title[^>]*>(.*?)</title>", body, re.I | re.S)
    return {"ok": True, "status": f"{resp.status} {resp.reason}",
            "server": resp.getheader("Server") or "",
            "type": (resp.getheader("Content-Type") or "").split(";")[0],
            "title": re.sub(r"\s+", " ", m.group(1)).strip()[:120] if m else ""}


# -------------------------------------------------------------- updates ---

def parse_version(text):
    return tuple(int(n) for n in re.findall(r"\d+", text)[:3])


def _fetch(url, timeout=15):
    req = urllib.request.Request(url, headers={
        "User-Agent": "localhost-manager",
        "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def check_update():
    """Ask GitHub for the latest release. Nothing is contacted until this runs."""
    try:
        data = json.loads(_fetch(
            f"https://api.github.com/repos/{REPO}/releases/latest"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise RuntimeError("No releases have been published yet.")
        raise RuntimeError(f"GitHub answered with HTTP {exc.code}.")
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Could not reach GitHub ({exc}).")
    tag = data.get("tag_name", "")
    return {"tag": tag, "ref": f"refs/tags/{tag}",
            "notes": (data.get("body") or "").strip(),
            "url": data.get("html_url", ""),
            "newer": parse_version(tag) > parse_version(__version__)}


def apply_update(release, app_dir=None):
    """Bring the app folder up to the release. Returns a short description.

    A git checkout is fast-forwarded with git. Any other copy has its files
    replaced from the release archive.
    """
    app_dir = app_dir or APP_DIR
    if not os.access(app_dir, os.W_OK):
        raise RuntimeError(f"No permission to write to {app_dir}.")
    if os.path.isdir(os.path.join(app_dir, ".git")) and shutil.which("git"):
        try:
            done = subprocess.run(["git", "-C", app_dir, "pull", "--ff-only"],
                                  capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(f"git pull failed ({exc}).")
        if done.returncode != 0:
            lines = (done.stderr or done.stdout).strip().splitlines()
            raise RuntimeError("git pull failed: " + (lines[-1] if lines else "?"))
        return "updated with git pull"

    try:
        blob = _fetch(f"https://github.com/{REPO}/archive/{release['ref']}.tar.gz",
                      timeout=30)
    except OSError as exc:
        raise RuntimeError(f"Download failed ({exc}).")
    files = []
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as archive:
        for member in archive.getmembers():
            if not member.isfile() or "/" not in member.name:
                continue
            rel = os.path.normpath(member.name.split("/", 1)[1])
            if rel.startswith(("..", "/")) or rel.startswith("screenshots"):
                continue
            files.append((rel, archive.extractfile(member).read(), member.mode))
    if not any(rel == "localhost_manager.py" for rel, _, _ in files):
        raise RuntimeError("The release archive does not contain the app.")
    for rel, content, mode in files:
        target = os.path.join(app_dir, rel)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        tmp = target + ".new"
        with open(tmp, "wb") as f:
            f.write(content)
        os.chmod(tmp, 0o755 if mode & 0o100 else 0o644)
        os.replace(tmp, target)
    return f"installed {len(files)} files from the release"


def refresh_launcher():
    """After an update, rewrite the `manager` command if it points at this copy.

    The command and menu entry are generated by install.sh, so a new release
    can only change them by running it again. The dock is left alone.
    """
    launcher = os.path.join(HOME, "bin", "manager")
    script = os.path.join(APP_DIR, "install.sh")
    try:
        with open(launcher) as f:
            if APP_DIR not in f.read():
                return
        subprocess.run(["sh", script, "--refresh"], capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        pass


def cli_update():
    try:
        release = check_update()
        if not release["newer"]:
            print(f"Up to date (v{__version__}; latest release is {release['tag']}).")
            return 0
        print(f"Updating v{__version__} to {release['tag']}…")
        print("Done: " + apply_update(release) + ".")
        return 0
    except RuntimeError as exc:
        print(f"Update failed: {exc}")
        return 1


# ------------------------------------------------------------------ CLI ---

def cli_scan():
    scanner = Scanner()
    scanner.scan()
    time.sleep(0.3)
    return scanner.scan()


def cli_list(show_all):
    entries = cli_scan()
    if not show_all:
        entries = [e for e in entries if e["category"] == "servers"]
    if not entries:
        print("No servers of yours are listening." if not show_all
              else "Nothing is listening.")
        return 0
    print(f"{'PORT':>6}  {'PID':>7}  {'CPU':>5}  {'MEM':>9}  {'UP':>8}  WHAT")
    for e in entries:
        if not e["pid"]:
            print(f"{e['port']:>6}  {'-':>7}  {'-':>5}  {'-':>9}  {'-':>8}  "
                  f"[system] {e['label']}")
            continue
        tag = "" if e["category"] == "servers" else f"[{e['category']}] "
        where = f"  ({short_path(e['cwd'])})" if e["cwd"] else ""
        print(f"{e['port']:>6}  {e['pid']:>7}  {e['cpu'] or 0:>4.0f}%  "
              f"{fmt_bytes(e['rss']):>9}  "
              f"{fmt_duration(time.time() - e['started']):>8}  "
              f"{tag}{e['label']}{where}")
    return 0


def cli_stop(port):
    matches = [e for e in cli_scan() if e["port"] == port]
    if not matches:
        print(f"Nothing is listening on port {port}.")
        return 1
    code = 0
    for e in matches:
        ok, msg = stop_entry(e, progress=print)
        print(msg)
        code = code or (0 if ok else 1)
    return code


# ------------------------------------------------------------------ GUI ---

def instance_socket_path():
    base = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    return os.path.join(base, f"localhost-manager-{ME}.sock")


def raise_existing_instance():
    path = instance_socket_path()
    try:
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(1)
        s.connect(path)
        s.sendall(b"raise")
        s.close()
        return True
    except OSError:
        return False


def run_gui(select_port=None):
    import tkinter as tk
    from tkinter import font as tkfont
    from tkinter import messagebox, ttk

    if raise_existing_instance():
        return 0

    # Black everywhere; color only where it means something.
    BG, PANEL, INK, MUTED = "#000000", "#000000", "#a8a8a8", "#6e6e6e"
    LINE, ACCENT, DANGER, WARN, GOOD = "#262626", "#00e676", "#ff4040", "#ffb000", "#00e676"
    DIM, SELECT = "#3a3a3a", "#0b2a17"

    root = tk.Tk(className="Localhost-manager")
    root.title("Localhost Manager")
    root.geometry("1120x680")
    root.minsize(820, 460)
    root.configure(bg=BG)
    try:
        root._icon = tk.PhotoImage(file=os.path.join(APP_DIR, "icon.png"))
        root.iconphoto(True, root._icon)
    except tk.TclError:
        pass

    families = set(tkfont.families())
    sans = next((f for f in ("Ubuntu", "Cantarell", "DejaVu Sans") if f in families),
                "TkDefaultFont")
    mono = next((f for f in ("Ubuntu Mono", "DejaVu Sans Mono") if f in families),
                "TkFixedFont")
    F = lambda size, *style: (sans, size) + style
    for name in ("TkDefaultFont", "TkTextFont", "TkHeadingFont"):
        tkfont.nametofont(name).configure(family=sans, size=10)

    style = ttk.Style()
    style.theme_use("clam")
    style.configure(".", background=BG, foreground=INK, font=F(10))
    style.configure("TFrame", background=BG)
    style.configure("TLabel", background=BG)
    style.configure("TCheckbutton", background=BG, foreground=MUTED,
                    indicatorbackground=BG, indicatorforeground=ACCENT,
                    upperbordercolor=DIM, lowerbordercolor=DIM)
    style.map("TCheckbutton", background=[("active", BG)],
              foreground=[("active", INK)],
              indicatorbackground=[("active", BG), ("selected", BG)])
    style.configure("TButton", padding=(12, 6), background=BG, foreground=INK,
                    bordercolor=DIM, lightcolor=BG, darkcolor=BG, relief="raised",
                    borderwidth=1, focuscolor=BG)
    style.map("TButton", background=[("disabled", BG), ("active", BG)],
              foreground=[("disabled", DIM), ("active", ACCENT)],
              bordercolor=[("disabled", LINE), ("active", ACCENT)])
    style.configure("Danger.TButton", background=BG, foreground=DANGER,
                    bordercolor=DANGER, lightcolor=BG, darkcolor=BG)
    style.map("Danger.TButton",
              background=[("disabled", BG), ("active", DANGER)],
              foreground=[("disabled", DIM), ("active", "#000000")],
              bordercolor=[("disabled", LINE), ("active", DANGER)],
              lightcolor=[("disabled", BG), ("active", DANGER)],
              darkcolor=[("disabled", BG), ("active", DANGER)])
    style.configure("Horizontal.TScale", background=DIM, troughcolor="#141414",
                    bordercolor=BG, lightcolor=DIM, darkcolor=DIM)
    style.map("Horizontal.TScale", background=[("active", ACCENT)],
              lightcolor=[("active", ACCENT)], darkcolor=[("active", ACCENT)])
    root.option_add("*Dialog.msg.font", F(10))
    style.configure("Treeview", background=PANEL, fieldbackground=PANEL,
                    foreground=INK, rowheight=30, borderwidth=0, font=F(10),
                    bordercolor=PANEL, lightcolor=PANEL, darkcolor=PANEL)
    style.configure("Treeview.Heading", background=BG, foreground=MUTED,
                    relief="flat", font=F(9), padding=(6, 4))
    style.map("Treeview", background=[("selected", SELECT)],
              foreground=[("selected", ACCENT)])
    style.map("Treeview.Heading", background=[("active", BG)])
    style.configure("Vertical.TScrollbar", background=LINE, troughcolor=PANEL,
                    bordercolor=PANEL, lightcolor=LINE, darkcolor=LINE,
                    arrowcolor=MUTED, relief="flat", width=12)
    style.map("Vertical.TScrollbar", background=[("active", DIM)],
              lightcolor=[("active", DIM)], darkcolor=[("active", DIM)])

    state = {"entries": [], "by_key": {}, "selected": None, "rendered": None,
             "rows": None, "stopping": {}, "http": {}, "scanned": False,
             "preselect": select_port}
    events = queue.Queue()
    wake = threading.Event()
    scanner = Scanner()
    show_all = tk.BooleanVar(value=False)

    # --- layout
    top = ttk.Frame(root, padding=(16, 12, 16, 8))
    top.pack(fill="x")
    ttk.Label(top, text="Localhost Manager", font=F(15, "bold")).pack(side="left")
    summary = ttk.Label(top, text="Scanning…", foreground=ACCENT)
    summary.pack(side="left", padx=14, pady=(4, 0))
    stop_all_btn = ttk.Button(top, text="Stop all my servers")
    stop_all_btn.pack(side="right")
    ttk.Button(top, text="Refresh", command=wake.set).pack(side="right", padx=8)
    ttk.Checkbutton(top, text="Show all ports",
                    variable=show_all).pack(side="right", padx=8)

    # See-through window, like a transparent terminal. Remembered between runs.
    try:
        start_alpha = float(scanner.config.get("opacity", 0.9))
    except (TypeError, ValueError):
        start_alpha = 0.9
    opacity = tk.DoubleVar(value=min(1.0, max(0.25, start_alpha)))

    def apply_opacity(*_):
        root.attributes("-alpha", opacity.get())
        opacity_label.configure(text=f"Opacity {opacity.get() * 100:.0f}%")

    def save_opacity(_event=None):
        scanner.config["opacity"] = round(opacity.get(), 2)
        save_config(scanner.config)

    def nudge_opacity(step):
        opacity.set(min(1.0, max(0.25, opacity.get() + step)))
        apply_opacity()
        save_opacity()

    opacity_scale = ttk.Scale(top, from_=0.25, to=1.0, variable=opacity,
                              command=apply_opacity, length=110)
    opacity_scale.pack(side="right", padx=(4, 12))
    opacity_scale.bind("<ButtonRelease-1>", save_opacity)
    opacity_label = ttk.Label(top, text="", foreground=MUTED)
    opacity_label.pack(side="right")
    root.bind("<Control-bracketleft>", lambda ev: nudge_opacity(-0.05))
    root.bind("<Control-bracketright>", lambda ev: nudge_opacity(0.05))
    apply_opacity()
    # The window manager ignores opacity set before the window is on screen,
    # so apply it again once it is mapped.
    root.bind("<Map>", lambda ev: apply_opacity() if ev.widget is root else None)
    for delay in (100, 400, 1200):
        root.after(delay, apply_opacity)

    style.configure("Link.TButton", padding=(8, 2), font=F(9), foreground=MUTED,
                    borderwidth=0, relief="flat")
    style.map("Link.TButton", foreground=[("disabled", DIM), ("active", ACCENT)])
    bottom = tk.Frame(root, bg=BG)
    bottom.pack(fill="x", side="bottom")
    update_btn = ttk.Button(bottom, style="Link.TButton",
                            text=f"v{__version__}   ·   Check for updates")
    update_btn.pack(side="right", padx=(0, 10), pady=4)
    status = tk.Label(bottom, text="", anchor="w", bg=BG, fg=MUTED, font=F(9),
                      padx=16, pady=6)
    status.pack(fill="x", side="left", expand=True)

    panes = tk.PanedWindow(root, orient="horizontal", bg=BG, sashwidth=8, bd=0)
    panes.pack(fill="both", expand=True, padx=16)

    left = tk.Frame(panes, bg=PANEL, highlightbackground=LINE, highlightcolor=LINE, highlightthickness=1)
    cols = ("port", "what", "cpu", "mem", "stop")
    tree = ttk.Treeview(left, columns=cols, show="headings", selectmode="browse")
    for cid, text, width, anchor, stretch in (
            ("port", "Port", 64, "e", False), ("what", "Serving", 170, "w", True),
            ("cpu", "CPU", 54, "e", False), ("mem", "Memory", 78, "e", False),
            ("stop", "", 88, "center", False)):
        tree.heading(cid, text=text, anchor=anchor)
        tree.column(cid, width=width, minwidth=width if not stretch else 120,
                    anchor=anchor, stretch=stretch)
    tree.tag_configure("group", foreground=MUTED, background="#0d0d0d", font=F(9, "bold"))
    tree.tag_configure("note", foreground=MUTED)
    tree.tag_configure("busy", foreground=DIM)
    tree.tag_configure("exposed", foreground=WARN)
    lscroll = ttk.Scrollbar(left, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=lscroll.set)
    lscroll.pack(side="right", fill="y")
    tree.pack(fill="both", expand=True)
    panes.add(left, minsize=380, width=500)

    right = tk.Frame(panes, bg=PANEL, highlightbackground=LINE, highlightcolor=LINE, highlightthickness=1)
    buttons = tk.Frame(right, bg=PANEL, padx=14, pady=10)
    buttons.pack(fill="x", side="bottom")
    tk.Frame(right, bg=LINE, height=1).pack(fill="x", side="bottom")
    open_btn = ttk.Button(buttons, text="Open in browser")
    copy_btn = ttk.Button(buttons, text="Copy info")
    kill_btn = ttk.Button(buttons, text="Force kill")
    stop_btn = ttk.Button(buttons, text="Stop server", style="Danger.TButton")
    open_btn.pack(side="left")
    copy_btn.pack(side="left", padx=8)
    stop_btn.pack(side="right")
    kill_btn.pack(side="right", padx=8)
    detail = tk.Text(right, wrap="word", bd=0, highlightthickness=0, bg=PANEL,
                     fg=INK, padx=18, pady=14, font=F(10), cursor="arrow",
                     selectbackground=SELECT, selectforeground=ACCENT,
                     inactiveselectbackground=SELECT, insertbackground=ACCENT,
                     spacing1=2, spacing3=2, tabs=(140,))
    dscroll = ttk.Scrollbar(right, orient="vertical", command=detail.yview)
    detail.configure(yscrollcommand=dscroll.set, state="disabled")
    dscroll.pack(side="right", fill="y")
    detail.pack(fill="both", expand=True)
    detail.tag_configure("title", font=F(16, "bold"), spacing3=2, foreground="#bcbcbc")
    detail.tag_configure("sub", foreground=MUTED, spacing3=8)
    detail.tag_configure("section", font=F(9, "bold"), foreground=MUTED,
                         spacing1=14, spacing3=4)
    detail.tag_configure("row", lmargin2=140)
    detail.tag_configure("key", foreground=MUTED)
    detail.tag_configure("mono", font=(mono, 10), wrap="char")
    detail.tag_configure("cw", wrap="char")
    detail.tag_configure("warn", foreground=WARN)
    detail.tag_configure("good", foreground=GOOD)
    detail.tag_configure("empty", foreground=MUTED, justify="center", spacing1=120)
    panes.add(right, minsize=360)

    # --- helpers
    def set_status(text):
        status.configure(text=text)

    def visible_entries():
        ents = state["entries"]
        if show_all.get():
            return ents
        return [e for e in ents if e["category"] == "servers"]

    def url_for(e):
        return f"http://localhost:{e['port']}"

    def detail_segments(e):
        seg = []
        add = lambda text, *tags: seg.append((text, tags))

        def row(key, value, *tags):
            if value in ("", None):
                return
            add(f"{key}\t", "row", "key", *(("cw",) if "mono" in tags else ()))
            add(f"{value}\n", "row", *tags)

        add(f":{e['port']}  {e['label']}\n", "title")
        if not e["pid"]:
            add("A system service. Its owning process is hidden from your user.\n", "sub")
            row("Listening on", ", ".join(e["addrs"]))
            row("Known as", e["service"])
            row("To inspect", f"sudo ss -tlnp 'sport = :{e['port']}'", "mono")
            return seg
        add(f"{url_for(e)}   ·   up {fmt_duration(time.time() - e['started'])}\n", "sub")
        if e["key"] in state["stopping"]:
            add(state["stopping"][e["key"]] + "\n", "warn")

        add("NETWORK\n", "section")
        if e["local_only"]:
            row("Listening on", ", ".join(e["addrs"]) + "   (this computer only)")
        else:
            row("Listening on", ", ".join(e["addrs"])
                + "   (reachable from other machines on the network)", "warn")
        row("Open connections", str(e["conns"]))
        probe = state["http"].get((e["key"], e["start"]))
        if probe is None:
            row("HTTP", "checking…")
        elif not probe["ok"]:
            row("HTTP", f"no plain HTTP answer ({probe['error']})")
        else:
            row("HTTP", probe["status"] + (f"   ·   {probe['type']}" if probe["type"] else ""),
                "good")
            row("Page title", probe["title"])
            row("Server header", probe["server"])
        if e["other_ports"]:
            row("Also listening on", ", ".join(f":{p}" for p in e["other_ports"]))

        add("PROCESS\n", "section")
        row("PID", f"{e['pid']}   ({e['comm']}, user {e['user']})")
        row("Command", " ".join(e["argv"]) or e["comm"], "mono")
        row("Working folder", short_path(e["cwd"]), "mono")
        row("Program", short_path(e["exe"]), "mono")
        started = datetime.datetime.fromtimestamp(e["started"])
        row("Started", started.strftime("%a %b %-d, %-I:%M %p"))
        if e["state"] == "T":
            row("State", "suspended (Ctrl+Z)", "warn")
        env = e["env"]
        if env.get("VIRTUAL_ENV"):
            row("Virtual env", short_path(env["VIRTUAL_ENV"]), "mono")
        if env.get("CONDA_DEFAULT_ENV"):
            row("Conda env", env["CONDA_DEFAULT_ENV"])

        add("WHERE IT CAME FROM\n", "section")
        row("Launched by", e["launched_by"])
        row("Terminal", e["tty"] or "none attached")
        out = e["stdout"]
        if out.startswith("/") and not out.startswith("/dev/"):
            row("Output goes to", short_path(out), "mono")
        elif out.startswith("pipe:") or out.startswith("socket:"):
            row("Output goes to", "a pipe read by its parent")
        elif out == "/dev/null":
            row("Output goes to", "/dev/null (discarded)")
        err = e["stderr"]
        if err != out and err.startswith("/") and not err.startswith("/dev/"):
            row("Errors go to", short_path(err), "mono")
        if e["chain"]:
            row("Parent chain", "  ←  ".join(f"{c} ({p})" for p, c in e["chain"][:8]))

        add("RESOURCES\n", "section")
        row("CPU", "measuring…" if e["cpu"] is None else f"{e['cpu']:.1f} %")
        row("Memory", fmt_bytes(e["rss"]))
        if e["gpu"]:
            row("GPU memory", f"{e['gpu']:,} MiB", "warn")
        row("Threads", str(e["threads"]))
        if len(e["tree"]) > 1:
            add(f"PROCESSES ({len(e['tree'])})\n", "section")
            for pid, comm, label, rss in e["tree"][:25]:
                row(str(pid), f"{label}   ·   {fmt_bytes(rss)}")
        if e["uid"] != ME:
            add("\nThis belongs to another user, so it cannot be stopped from here. "
                f"Use: sudo kill {e['pid']}\n", "warn")
        return seg

    def render_detail(force=False):
        e = state["by_key"].get(state["selected"])
        if e is None:
            n = sum(1 for x in state["entries"] if x["category"] == "servers")
            if not state["scanned"]:
                msg = "Scanning…"
            elif n:
                msg = "Select a port on the left to see what is behind it."
            else:
                msg = "None of your servers are running.\nNothing to clean up."
            seg = [(msg, ("empty",))]
        else:
            seg = detail_segments(e)
        if seg != state["rendered"] or force:
            state["rendered"] = seg
            y = detail.yview()[0]
            detail.configure(state="normal")
            detail.delete("1.0", "end")
            for text, tags in seg:
                detail.insert("end", text, tags)
            detail.configure(state="disabled")
            detail.yview_moveto(y)
        mine = bool(e and e["pid"] and e.get("uid") == ME)
        busy = bool(e and e["key"] in state["stopping"])
        for b, ok in ((open_btn, bool(e)), (copy_btn, bool(e)),
                      (stop_btn, mine and not busy), (kill_btn, mine)):
            b.state(["!disabled"] if ok else ["disabled"])

    def render_list():
        rows = []
        ents = visible_entries()
        groups = (("servers", "YOUR SERVERS"), ("apps", "EDITOR AND TOOL INTERNALS"),
                  ("system", "SYSTEM"))
        for cat, title in groups:
            members = [e for e in ents if e["category"] == cat]
            if cat != "servers" and not members:
                continue
            if show_all.get():
                rows.append((f"group:{cat}", ("", f"{title}  ({len(members)})", "", "", ""),
                             ("group",)))
            if cat == "servers" and not members and state["scanned"]:
                rows.append(("none", ("", "None of your servers are running", "", "", ""),
                             ("note",)))
            for e in members:
                cwd = e.get("cwd", "") or ""
                where = "" if cwd in (HOME, "/") else os.path.basename(cwd)
                what = e["label"] + (f"   ·   {where}" if where else "")
                busy = e["key"] in state["stopping"]
                can_stop = e["pid"] and e.get("uid") == ME
                tags = ("busy",) if busy else (() if e["local_only"] else ("exposed",))
                rows.append((e["key"], (
                    e["port"], what,
                    "" if e["cpu"] is None else f"{e['cpu']:.0f}%",
                    fmt_bytes(e["rss"]) if e["pid"] else "",
                    "stopping…" if busy else ("✕  Stop" if can_stop else "")), tags))
        ids = [r[0] for r in rows]
        if ids == state["rows"]:
            for iid, values, tags in rows:
                tree.item(iid, values=values, tags=tags)
        else:
            y = tree.yview()[0]
            tree.delete(*tree.get_children())
            for iid, values, tags in rows:
                tree.insert("", "end", iid=iid, values=values, tags=tags)
            state["rows"] = ids
            if state["selected"] in ids:
                tree.selection_set(state["selected"])
            else:
                state["selected"] = None
            tree.yview_moveto(y)

    def render_summary():
        servers = [e for e in state["entries"] if e["category"] == "servers"]
        if not servers:
            summary.configure(text="No servers of yours are running")
        else:
            rss = sum(e["rss"] for e in servers)
            cpu = sum(e["cpu"] or 0 for e in servers)
            gpu = sum(e["gpu"] for e in servers)
            text = (f"{len(servers)} server{'s' if len(servers) != 1 else ''} running"
                    f"   ·   {fmt_bytes(rss)}   ·   {cpu:.0f}% CPU")
            if gpu:
                text += f"   ·   {gpu:,} MiB GPU"
            summary.configure(text=text)
        stop_all_btn.state(["!disabled"] if servers else ["disabled"])

    def render_all():
        render_list()
        render_summary()
        render_detail()

    def start_probe(e):
        key = (e["key"], e["start"])
        if not e["pid"] or key in state["http"]:
            return
        state["http"][key] = None

        def work():
            events.put(("http", key, http_probe(e["port"], e["addrs"])))
        threading.Thread(target=work, daemon=True).start()

    def on_select(_event=None):
        sel = tree.selection()
        key = sel[0] if sel else None
        if key and key not in state["by_key"]:
            tree.selection_remove(key)
            key = None
        if key != state["selected"]:
            state["selected"] = key
            detail.yview_moveto(0)
        if key:
            start_probe(state["by_key"][key])
        render_detail()

    def stop_keys(keys, force=False):
        todo = [state["by_key"][k] for k in keys
                if k in state["by_key"] and (force or k not in state["stopping"])]
        for e in todo:
            state["stopping"][e["key"]] = "Force killing…" if force else "Stopping…"
        render_all()

        def work():
            for e in todo:
                def progress(text, e=e):
                    events.put(("progress", e["key"], text))
                try:
                    ok, msg = stop_entry(e, force=force, progress=progress)
                except Exception as exc:
                    ok, msg = False, f"Error stopping :{e['port']}: {exc}"
                events.put(("stopped", e["key"], ok, msg))
        if todo:
            threading.Thread(target=work, daemon=True).start()

    def request_stop(key, force=False):
        e = state["by_key"].get(key)
        if not e or not e["pid"] or e.get("uid") != ME:
            return
        if e["category"] != "servers":
            if not messagebox.askyesno(
                    "Stop this program?",
                    f"Port {e['port']} belongs to “{e['comm']}” (PID {e['pid']}), "
                    "which looks like an application rather than a server you "
                    "launched.\n\nStopping it may close that application. Continue?",
                    icon="warning", parent=root):
                return
        elif force and not messagebox.askyesno(
                "Force kill?",
                f"Kill :{e['port']} ({e['label']}) immediately with SIGKILL?\n\n"
                "It gets no chance to clean up. “Stop server” tries the "
                "graceful way first and only forces if needed.",
                icon="warning", parent=root):
            return
        stop_keys([key], force=force)

    def stop_all():
        servers = [e for e in state["entries"] if e["category"] == "servers"]
        if not servers:
            return
        names = "\n".join(f"  :{e['port']}   {e['label']}" for e in servers)
        if messagebox.askyesno("Stop all my servers?",
                               f"Gracefully stop these {len(servers)}?\n\n{names}",
                               parent=root):
            stop_keys([e["key"] for e in servers])

    def on_tree_click(event):
        iid = tree.identify_row(event.y)
        if iid and tree.identify_column(event.x) == f"#{len(cols)}":
            if iid in state["by_key"] and tree.set(iid, "stop").startswith("✕"):
                request_stop(iid)

    def on_tree_motion(event):
        iid = tree.identify_row(event.y)
        hot = (iid and tree.identify_column(event.x) == f"#{len(cols)}"
               and tree.set(iid, "stop").startswith("✕"))
        tree.configure(cursor="hand2" if hot else "")

    def copy_info():
        text = detail.get("1.0", "end").strip()
        root.clipboard_clear()
        root.clipboard_append(text)
        set_status("Copied to the clipboard.")

    def open_selected(_event=None):
        e = state["by_key"].get(state["selected"])
        if e:
            webbrowser.open(url_for(e))

    def toggle_hidden(key):
        e = state["by_key"].get(key)
        if not e or not e["pid"]:
            return
        hidden = scanner.config["hidden_names"]
        if e["comm"] in hidden:
            hidden.remove(e["comm"])
        else:
            hidden.append(e["comm"])
        save_config(scanner.config)
        wake.set()

    menu = tk.Menu(root, tearoff=0, bg="#0d0d0d", fg=INK, bd=0, relief="flat",
                   activebackground=SELECT, activeforeground=ACCENT,
                   activeborderwidth=0)

    def on_right_click(event):
        iid = tree.identify_row(event.y)
        e = state["by_key"].get(iid)
        if not e:
            return
        tree.selection_set(iid)
        menu.delete(0, "end")
        menu.add_command(label=f"Open {url_for(e)}", command=open_selected)
        menu.add_command(label="Copy info", command=copy_info)
        if e["pid"] and e.get("uid") == ME:
            menu.add_separator()
            menu.add_command(label="Stop (graceful)", command=lambda: request_stop(iid))
            menu.add_command(label="Force kill", command=lambda: request_stop(iid, True))
            menu.add_separator()
            if e["comm"] in scanner.config["hidden_names"]:
                menu.add_command(label=f"Treat “{e['comm']}” as a server again",
                                 command=lambda: toggle_hidden(iid))
            elif e["category"] == "servers":
                menu.add_command(label=f"Always file “{e['comm']}” under tool internals",
                                 command=lambda: toggle_hidden(iid))
        menu.tk_popup(event.x_root, event.y_root)

    tree.bind("<<TreeviewSelect>>", on_select)
    tree.bind("<ButtonRelease-1>", on_tree_click)
    tree.bind("<Motion>", on_tree_motion)
    tree.bind("<Button-3>", on_right_click)
    tree.bind("<Double-1>", lambda ev: open_selected()
              if tree.identify_column(ev.x) != f"#{len(cols)}" else None)
    tree.bind("<Delete>", lambda ev: request_stop(state["selected"]))
    open_btn.configure(command=open_selected)
    copy_btn.configure(command=copy_info)
    stop_btn.configure(command=lambda: request_stop(state["selected"]))
    kill_btn.configure(command=lambda: request_stop(state["selected"], True))
    stop_all_btn.configure(command=stop_all)
    show_all.trace_add("write", lambda *a: render_all())
    root.bind("<F5>", lambda ev: wake.set())
    root.bind("<Control-r>", lambda ev: wake.set())
    root.bind("<Control-q>", lambda ev: root.destroy())
    root.bind("<Control-w>", lambda ev: root.destroy())

    # --- background work
    def scan_loop():
        while True:
            try:
                events.put(("scan", scanner.scan()))
            except Exception as exc:
                events.put(("error", f"Scan failed: {exc}"))
            wake.wait(REFRESH_SECONDS)
            wake.clear()

    def instance_loop():
        path = instance_socket_path()
        try:
            if os.path.exists(path):
                os.unlink(path)
            srv = socket.socket(socket.AF_UNIX)
            srv.bind(path)
            srv.listen(2)
        except OSError:
            return
        while True:
            try:
                conn, _ = srv.accept()
                conn.close()
                events.put(("raise",))
            except OSError:
                return

    def pump():
        try:
            while True:
                ev = events.get_nowait()
                kind = ev[0]
                if kind == "scan":
                    state["entries"] = ev[1]
                    state["by_key"] = {e["key"]: e for e in ev[1]}
                    state["scanned"] = True
                    for k in [k for k in state["stopping"] if k not in state["by_key"]]:
                        del state["stopping"][k]
                    live = {(e["key"], e.get("start")) for e in ev[1]}
                    for k in [k for k in state["http"] if k not in live]:
                        del state["http"][k]
                    render_all()
                    if state["preselect"]:
                        want = [e["key"] for e in ev[1] if e["port"] == state["preselect"]]
                        state["preselect"] = None
                        if want:
                            tree.selection_set(want[0])
                            tree.see(want[0])
                elif kind == "http":
                    if ev[1] in state["http"]:
                        state["http"][ev[1]] = ev[2]
                        render_detail()
                elif kind == "progress":
                    if ev[1] in state["stopping"]:
                        state["stopping"][ev[1]] = ev[2]
                    set_status(ev[2])
                    render_detail()
                elif kind == "stopped":
                    state["stopping"].pop(ev[1], None)
                    set_status(ev[3])
                    status.configure(fg=GOOD if ev[2] else DANGER)
                    root.after(6000, lambda: status.configure(fg=MUTED))
                    wake.set()
                elif kind == "error":
                    set_status(ev[1])
                elif kind == "update_checked":
                    update_checked(ev[1], ev[2])
                elif kind == "update_done":
                    update_btn.state(["!disabled"])
                    if ev[1]:
                        messagebox.showinfo(
                            "Updated", f"Update complete ({ev[2]}).\n\n"
                            "Localhost Manager will now restart.", parent=root)
                        restart()
                    else:
                        flash(ev[2], False)
                elif kind == "raise":
                    root.deiconify()
                    root.lift()
                    root.attributes("-topmost", True)
                    root.after(300, lambda: root.attributes("-topmost", False))
                    root.focus_force()
        except queue.Empty:
            pass
        root.after(120, pump)

    def on_close():
        try:
            os.unlink(instance_socket_path())
        except OSError:
            pass
        root.destroy()

    def flash(text, ok=True):
        set_status(text)
        status.configure(fg=GOOD if ok else DANGER)
        root.after(8000, lambda: status.configure(fg=MUTED))

    def restart():
        on_close()
        os.execv(sys.executable, [sys.executable, os.path.abspath(__file__)])

    def start_update_check():
        update_btn.state(["disabled"])
        set_status("Checking GitHub for a newer release…")

        def work():
            try:
                events.put(("update_checked", check_update(), None))
            except Exception as exc:
                events.put(("update_checked", None, str(exc)))
        threading.Thread(target=work, daemon=True).start()

    def update_checked(release, error):
        if error:
            update_btn.state(["!disabled"])
            flash(f"Update check failed: {error}", False)
            return
        if not release["newer"]:
            update_btn.state(["!disabled"])
            flash(f"You are up to date (v{__version__}).")
            return
        notes = release["notes"][:600]
        if not messagebox.askyesno(
                "Update available",
                f"Version {release['tag'].lstrip('v')} is available "
                f"(you have {__version__})."
                + (f"\n\n{notes}" if notes else "")
                + "\n\nUpdate now? Your running servers are not affected.",
                parent=root):
            update_btn.state(["!disabled"])
            set_status(f"Update to {release['tag']} skipped.")
            return
        set_status(f"Updating to {release['tag']}…")

        def work():
            try:
                events.put(("update_done", True, apply_update(release)))
            except Exception as exc:
                events.put(("update_done", False, f"Update failed: {exc}"))
        threading.Thread(target=work, daemon=True).start()

    update_btn.configure(command=start_update_check)
    # Confirm a version change (first run or just after an update).
    if scanner.config.get("last_version") != __version__:
        scanner.config["last_version"] = __version__
        save_config(scanner.config)
        refresh_launcher()
        flash(f"Now running v{__version__}.")
    root.protocol("WM_DELETE_WINDOW", on_close)
    threading.Thread(target=scan_loop, daemon=True).start()
    threading.Thread(target=instance_loop, daemon=True).start()
    render_all()
    pump()
    root.mainloop()
    return 0


def main(argv):
    if "-h" in argv or "--help" in argv:
        print(__doc__.strip())
        return 0
    if "--version" in argv:
        print(f"Localhost Manager {__version__}")
        return 0
    if "--update" in argv:
        return cli_update()
    if "--list" in argv:
        return cli_list("--all" in argv)
    if "--stop" in argv:
        i = argv.index("--stop")
        if i + 1 >= len(argv) or not argv[i + 1].isdigit():
            print("usage: manager --stop PORT")
            return 2
        return cli_stop(int(argv[i + 1]))
    ports = [int(a) for a in argv if a.isdigit()]
    return run_gui(ports[0] if ports else None)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
