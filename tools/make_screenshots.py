#!/usr/bin/env python3
"""Take the pictures for the README and the store listing: preview.png and docs/*.png.

    python3 tools/make_screenshots.py [--out FOLDER] [--keep-raw FOLDER]

A tool for developers; FocusGuard itself needs none of this. It needs an Omarchy
system (for /usr/share/omarchy: the real shell and its Tokyo Night
theme) with bubblewrap, sway, grim, chromium, gcc, mesa, dbus, Python with
Pillow, and the JetBrainsMono Nerd Font. Omarchy has most of them already.

What is in the pictures is real, only the data is invented:

* tools/make_demo_data.py makes up the config and the history.
* The popup is Panel.qml in Omarchy's own shell and bar, fed by the real daemon.
* The Dashboard is the real server and page in a headless Chromium.

It all runs in a sandbox (bubblewrap): no network, an empty home folder, its own
processes, no access to the graphics card, the sound, or the session bus. The shell
draws to a sway without a screen. So nothing can show up on the desktop, and
nothing of the user's can get into a picture. Hyprland cannot run like that, so
FakeHyprland answers for it: one screen, a few workspaces, one window in front.
The clock is moved for the programs in the sandbox only (CLOCK_SHIM), never for
the system. The plugin's id is read from its files, so renaming it is fine.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zlib
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
OMARCHY = Path("/usr/share/omarchy")
THEME = "tokyo-night"
NOW = "2026-12-10T16:40"  # A Thursday. The clock starts here and runs on.
PORT = 47699
SCREEN = (1280, 800)  # Of the pretend desktop, at twice the pixels.
PAGE_WIDTH = 1280
SCALE = 2
MARGIN = 24  # Under the last thing on a page, and less than the space before the next.
# Dashboard pages: the address, and what each picture ends after.
PAGES = {
    "today": ("#today", "#view-today .columns > *"),
    "trends": ("#trends", "#view-trends .columns.even > *"),
    "teach": ("#teach", "#view-teach .columns.even > *"),
    "limits": ("#settings/limits", "#view-settings .rules ~ .actions .btn"),
}
WINDOW = {"class": "code", "title": "route_planner.py - trail-map"}  # In front; the last one in the demo data.
NEEDS = ("bwrap", "sway", "grim", "chromium", "gcc", "dbus-run-session", "quickshell", "hyprctl")

# Moves the clock of the programs it is loaded into; timers keep running as usual.
CLOCK_SHIM = r"""
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdlib.h>
#include <sys/time.h>
#include <time.h>
static long offset(void) { const char *s = getenv("DEMO_CLOCK_OFFSET"); return s ? atol(s) : 0; }
int clock_gettime(clockid_t id, struct timespec *t) {
  static int (*real)(clockid_t, struct timespec *);
  if (!real) real = dlsym(RTLD_NEXT, "clock_gettime");
  int r = real(id, t);
  if (!r && (id == CLOCK_REALTIME || id == CLOCK_REALTIME_COARSE)) t->tv_sec += offset();
  return r;
}
int gettimeofday(struct timeval *restrict t, void *restrict z) {
  struct timespec n; (void)z;
  int r = clock_gettime(CLOCK_REALTIME, &n);
  if (!r && t) { t->tv_sec = n.tv_sec; t->tv_usec = n.tv_nsec / 1000; }
  return r;
}
time_t time(time_t *out) {
  struct timespec n; clock_gettime(CLOCK_REALTIME, &n);
  if (out) *out = n.tv_sec;
  return n.tv_sec;
}
"""

FONTS = """<?xml version="1.0"?><!DOCTYPE fontconfig SYSTEM "fonts.dtd"><fontconfig>
<include>/etc/fonts/fonts.conf</include>
<match target="pattern"><test name="family"><string>monospace</string></test>
<edit name="family" mode="assign" binding="strong"><string>JetBrainsMono Nerd Font</string></edit></match></fontconfig>
"""


# ---------------------------------------------------------------- outside the sandbox


def run_sandbox(out: Path) -> None:
    missing = [name for name in NEEDS if not shutil.which(name)]
    if missing or not (OMARCHY / "shell" / "shell.qml").exists():
        raise SystemExit("This needs an Omarchy system with: " + ", ".join(missing or [str(OMARCHY)]))
    python = "/usr/bin/python3"
    cmd = ["bwrap", "--unshare-all", "--unshare-user", "--die-with-parent", "--new-session", "--hostname", "demo", "--clearenv"]
    for path in ("/usr", "/etc", "/opt"):
        cmd += ["--ro-bind-try", path, path]
    for link in ("bin", "sbin", "lib", "lib64"):
        cmd += ["--symlink", "usr/" + ("bin" if "bin" in link else "lib"), "/" + link]
    cmd += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/dev/shm", "--tmpfs", "/tmp", "--dir", "/home/demo",
            "--ro-bind-try", "/var/cache/fontconfig", "/var/cache/fontconfig",
            "--perms", "0700", "--dir", "/run/demo", "--ro-bind", str(ROOT), "/plugin", "--bind", str(out), "/out"]
    env = {
        "HOME": "/home/demo", "USER": "demo", "LANG": "C.UTF-8", "TZ": "UTC0", "PATH": f"{OMARCHY}/bin:/usr/bin",
        "XDG_RUNTIME_DIR": "/run/demo", "OMARCHY_PATH": str(OMARCHY), "PYTHONDONTWRITEBYTECODE": "1",
        "FONTCONFIG_FILE": "/home/demo/fonts.conf",
        # Mesa on the processor, so the graphics card is neither needed nor used.
        "__EGL_VENDOR_LIBRARY_FILENAMES": "/usr/share/glvnd/egl_vendor.d/50_mesa.json", "LIBGL_ALWAYS_SOFTWARE": "1",
    }
    for key, value in env.items():
        cmd += ["--setenv", key, value]
    cmd += ["dbus-run-session", "--", python, "/plugin/tools/make_screenshots.py", "--inside"]
    with open(out / "log.txt", "w", encoding="utf-8") as log:  # Much of it is services that a sandbox does not have.
        failed = subprocess.run(cmd, stdout=log, stderr=log, check=False).returncode
    if failed:
        raise SystemExit("\n".join((out / "log.txt").read_text(errors="replace").splitlines()[-40:]) + f"\nIt failed. The whole log: {out / 'log.txt'}")


# ---------------------------------------------------------------- inside the sandbox


class FakeHyprland:
    """Hyprland's two sockets, as far as the bar, hyprctl, and the daemon ask."""

    def __init__(self, runtime: Path) -> None:
        folder = runtime / "hypr" / "demo"
        folder.mkdir(parents=True)
        self._events: List[socket.socket] = []
        for name, answer in ((".socket.sock", self._answer), (".socket2.sock", self._events.append)):
            server = socket.socket(socket.AF_UNIX)
            server.bind(str(folder / name))
            server.listen(32)
            threading.Thread(target=self._serve, args=(server, answer), daemon=True).start()

    @staticmethod
    def _serve(server: socket.socket, answer: Callable[[socket.socket], Any]) -> None:
        while True:
            answer(server.accept()[0])

    def _answer(self, conn: socket.socket) -> None:
        with conn:
            request = conn.recv(8192).decode("utf-8", "replace")
            batch = "[[BATCH]]" in request
            parts = request.split("[[BATCH]]", 1)[-1].split(";") if batch else [request]
            conn.sendall(("\n\n\n" if batch else "").join(self._reply(part.strip()) for part in parts).encode())

    @staticmethod
    def _reply(request: str) -> str:
        words = request.split("/", 1)[-1].split()
        name, args = (words[0] if words else ""), words[1:]
        place = {"id": 1, "name": "1"}
        client = {
            "address": "0x1", "mapped": True, "hidden": False, "at": [10, 40], "size": [1260, 750], "workspace": place, "floating": False,
            "monitor": 0, **WINDOW, "initialClass": WINDOW["class"], "initialTitle": WINDOW["title"], "pid": 1, "xwayland": False,
            "pinned": False, "fullscreen": 0, "fullscreenClient": 0, "grouped": [], "tags": [], "focusHistoryID": 0,
        }
        spaces = [{"id": n, "name": str(n), "monitor": "HEADLESS-1", "monitorID": 0, "windows": 1, "hasfullscreen": False,
                   "lastwindow": "0x1", "lastwindowtitle": ""} for n in (1, 2, 3)]
        options = {"decoration:rounding": {"int": 0}, "general:gaps_out": {"css": "10 10 10 10"}, "animations:enabled": {"bool": True}}
        answers: Dict[str, Any] = {
            "monitors": [{
                "id": 0, "name": "HEADLESS-1", "description": "Demo", "make": "", "model": "", "serial": "",
                "width": SCREEN[0] * SCALE, "height": SCREEN[1] * SCALE, "refreshRate": 60.0, "x": 0, "y": 0, "activeWorkspace": place,
                "specialWorkspace": {"id": 0, "name": ""}, "reserved": [0, 0, 0, 0], "scale": float(SCALE), "transform": 0,
                "focused": True, "dpmsStatus": True, "vrr": False, "disabled": False, "availableModes": [],
            }],
            "workspaces": spaces, "activeworkspace": spaces[0], "clients": [client], "activewindow": client,
            "devices": {"mice": [], "keyboards": [], "tablets": [], "touch": [], "switches": []}, "version": {"tag": "v0.0.0"},
            "getoption": {"option": args[0] if args else "", "set": True, **options.get(args[0] if args else "", {"int": 0})},
        }
        return json.dumps(answers[name]) if name in answers else "ok"


class Browser:
    """Headless Chromium, driven through its debugging pipe."""

    def __init__(self, env: Dict[str, str]) -> None:
        to_read, self._out = os.pipe()
        self._in, to_write = os.pipe()

        def pipes() -> None:  # Chromium reads commands from 3 and answers on 4.
            a, b = os.dup(to_read), os.dup(to_write)
            os.dup2(a, 3)
            os.dup2(b, 4)

        self.process = subprocess.Popen(
            ["chromium", "--headless=new", "--no-sandbox", "--remote-debugging-pipe", "--user-data-dir=/tmp/chromium", "--disable-gpu",
             "--hide-scrollbars", "--no-first-run", "--password-store=basic", "--font-render-hinting=none", "about:blank"],
            env=env, preexec_fn=pipes, close_fds=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.close(to_read)
        os.close(to_write)
        self._rest, self._id, self._session = b"", 0, None
        page = next(t for t in self.call("Target.getTargets")["targetInfos"] if t["type"] == "page")
        self._session = self.call("Target.attachToTarget", targetId=page["targetId"], flatten=True)["sessionId"]

    def call(self, method: str, **params: Any) -> Dict[str, Any]:
        self._id += 1
        message = {"id": self._id, "method": method, "params": params, **({"sessionId": self._session} if self._session else {})}
        data = json.dumps(message).encode() + b"\0"
        while data:
            data = data[os.write(self._out, data):]
        while True:
            while b"\0" not in self._rest:
                chunk = os.read(self._in, 1 << 20)
                if not chunk:
                    raise RuntimeError("Chromium stopped.")
                self._rest += chunk
            raw, self._rest = self._rest.split(b"\0", 1)
            answer = json.loads(raw)
            if answer.get("id") == self._id:
                if "error" in answer:
                    raise RuntimeError(f"{method}: {answer['error']}")
                return answer["result"]

    def run(self, script: str) -> Any:
        out = self.call("Runtime.evaluate", expression=script, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in out:
            raise RuntimeError(out["exceptionDetails"]["exception"].get("description", script))
        return out["result"].get("value")

    def wait(self, script: str) -> None:
        wait_for(lambda: self.run(script), script)

    def shot(self, path: Path, height: float) -> None:
        clip = {"x": 0, "y": 0, "width": PAGE_WIDTH, "height": height, "scale": 1}
        path.write_bytes(base64.b64decode(self.call("Page.captureScreenshot", clip=clip, captureBeyondViewport=True)["data"]))


def wait_for(check: Callable[[], Any], what: str, seconds: float = 40) -> Any:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        found = check()
        if found:
            return found
        time.sleep(0.15)
    raise SystemExit(f"Waited {seconds:.0f} seconds in vain for: {what}")


def draw_backdrop(path: Path, width: int = 960, height: int = 600) -> None:
    """A plain dusk gradient, made here so that the pictures hold nobody else's work."""
    corners = ((30, 32, 58), (64, 52, 104), (38, 58, 98), (122, 78, 122))  # top left, top right, bottom left, bottom right
    rows = bytearray()
    for y in range(height):
        rows.append(0)
        v = y / (height - 1)
        for x in range(width):
            u = x / (width - 1)
            for a, b, c, d in zip(*corners):
                rows.append(round((a * (1 - u) + b * u) * (1 - v) + (c * (1 - u) + d * u) * v))
    part = lambda kind, data: struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))  # noqa: E731
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
                     + part(b"IDAT", zlib.compress(bytes(rows), 9)) + part(b"IEND", b""))


def prepare_home(home: Path) -> str:
    """The demo user's home folder: theme, plugin, bar, and data. Returns the plugin's id."""
    (home / "fonts.conf").write_text(FONTS)
    state = home / ".local/state/omarchy/current"
    state.mkdir(parents=True)
    shutil.copytree(OMARCHY / "themes" / THEME, state / "next-theme")
    subprocess.run(["omarchy-theme-set-templates"], check=True)
    (state / "next-theme").rename(state / "theme")
    (state / "theme.name").write_text(THEME + "\n")
    draw_backdrop(state / "background.png")
    (state / "background").symlink_to(state / "background.png")

    plugin = json.loads(Path("/plugin/manifest.json").read_text())["id"]
    plugins = home / ".config/omarchy/plugins"
    plugins.mkdir(parents=True)
    # Only what a user would have, so nothing else in the working copy matters.
    (plugins / plugin).mkdir()
    for name in ("manifest.json", "default-config.json", "Service.qml", "Panel.qml", "Mark.qml", "Shared.js", "assets", "i18n", "bin", "sounds", "web"):
        source = Path("/plugin") / name
        (shutil.copytree if source.is_dir() else shutil.copy)(source, plugins / plugin / name)
    bar = {
        "position": "top", "background": "none",
        "layout": {"left": [{"id": "omarchy.menu"}, {"id": "omarchy.workspaces"}], "centerBegin": [], "centerEnd": [],
                   "center": [{"id": "omarchy.clock", "format": "dddd HH:mm"}], "right": [{"id": plugin}]},
    }
    shell = {"version": 1, "idle": {"screensaver": 0, "lock": 0}, "bar": bar, "plugins": [{"id": plugin}]}
    (home / ".config/omarchy/shell.json").write_text(json.dumps(shell))

    demo = Path("/tmp/demo")
    subprocess.run([sys.executable, "/plugin/tools/make_demo_data.py", str(demo), "--now", NOW], check=True)
    for name, folder in (("config.json", ".config/focusguard"), ("activity.db", ".local/share/focusguard"), ("applications", ".local/share")):
        (home / folder).mkdir(parents=True, exist_ok=True)
        shutil.move(demo / name, home / folder / name)
    return plugin


def shell_ipc(env: Dict[str, str], *args: str) -> str:
    done = subprocess.run(["omarchy-shell", *args], env=env, capture_output=True, text=True, check=False)
    return done.stdout.strip() if done.returncode == 0 else ""


def shoot_popup(env: Dict[str, str], plugin: str, out: Path) -> Dict[str, Any]:
    """Omarchy's shell on a sway without a screen: the desktop with the popup closed, then open."""
    Path("/tmp/sway.conf").write_text(
        f"output * mode {SCREEN[0] * SCALE}x{SCREEN[1] * SCALE}\noutput * scale {SCALE}\nseat * hide_cursor 1\nxwayland disable\n")
    log = open("/tmp/shell.log", "w", encoding="utf-8")
    sway = subprocess.Popen(["sway", "-c", "/tmp/sway.conf"], stdout=log, stderr=log,
                            env={**env, "WLR_BACKENDS": "headless", "WLR_RENDERER": "pixman", "WLR_LIBINPUT_NO_DEVICES": "1"})
    display = wait_for(lambda: next((p.name for p in Path(env["XDG_RUNTIME_DIR"]).glob("wayland-*") if p.suffix != ".lock"), None), "sway")
    env = {**env, "WAYLAND_DISPLAY": display, "QT_QPA_PLATFORM": "wayland", "HYPRLAND_INSTANCE_SIGNATURE": "demo", "XDG_CURRENT_DESKTOP": "Hyprland",
           "QS_DISABLE_FILE_WATCHER": "1", "QS_NO_RELOAD_POPUP": "1", "QS_DISABLE_CRASH_HANDLER": "1"}
    shell = subprocess.Popen(["quickshell", "-n", "-p", str(OMARCHY / "shell")], env=env, stdout=log, stderr=log)
    try:
        def status() -> Dict[str, Any]:
            text = shell_ipc(env, "focusguard", "status")
            return json.loads(text) if text.startswith("{") else {}

        try:
            wait_for(lambda: status().get("active", {}).get("app") == WINDOW["class"], "the daemon to see the window")
        except SystemExit:
            print(Path("/tmp/shell.log").read_text()[-6000:], file=sys.stderr)
            raise
        time.sleep(3)  # The backdrop fades in.
        subprocess.run(["grim", str(out / "desktop.png")], env=env, check=True)
        target = re.search(r'ipcTarget:\s*"([^"]+)"', Path("/plugin/Panel.qml").read_text())
        subprocess.run(["omarchy-shell", target.group(1) if target else plugin, "open"], env=env, check=True)
        time.sleep(1.5)
        subprocess.run(["grim", str(out / "popup.png")], env=env, check=True)
        seen = status()
    finally:
        # The daemon stores what it counted when it is told to stop.
        subprocess.run(["pkill", "-TERM", "-f", "focusguard-daemon.py"], check=False)
        time.sleep(1)
        for process in (shell, sway):
            process.terminate()
            process.wait(10)
        log.close()
        shutil.copy("/tmp/shell.log", out / "shell.log")
    return seen


def shoot_dashboard(env: Dict[str, str], out: Path) -> Dict[str, Any]:
    server = subprocess.Popen([sys.executable, "/plugin/bin/focusguard-dashboard.py", "--serve", "--no-auto-exit", "--port", str(PORT)], env=env)
    base = f"http://127.0.0.1:{PORT}"

    def get(path: str) -> Any:
        try:
            with urllib.request.urlopen(base + path, timeout=5) as answer:
                return json.load(answer)
        except OSError:
            return None

    wait_for(lambda: get("/api/health"), "the Dashboard's server")
    browser = Browser(env)
    cuts: Dict[str, float] = {}
    try:
        for name, (address, last) in PAGES.items():
            browser.call("Emulation.setDeviceMetricsOverride", width=PAGE_WIDTH, height=900, deviceScaleFactor=SCALE, mobile=False)
            browser.call("Page.navigate", url="about:blank")
            browser.call("Page.navigate", url=f"{base}/{address}")
            view = "#view-" + address[1:].split("/")[0]
            browser.wait(f"document.readyState === 'complete' && !!document.querySelector('{view}:not([hidden]) h1, {view}:not([hidden]) h2')"
                         f" && !document.querySelector('{view} .loading, {view}[aria-busy]')")
            if name == "trends":
                browser.run("[...document.querySelectorAll('#view-trends .segmented button, #view-trends [data-value]')].find((b) => b.dataset.value === '30').click()")
                browser.wait("document.querySelector('#view-trends .cols-chart') && !document.querySelector('#view-trends[aria-busy]')")
            # The room kept for a scroll bar would be an empty strip in the picture.
            browser.run("document.documentElement.style.scrollbarGutter = 'auto'; document.activeElement?.blur();"
                        "document.fonts.ready.then(() => new Promise((done) => setTimeout(done, 400)))")
            bottom = "Math.max(...[...document.querySelectorAll('%s')].map((n) => n.getBoundingClientRect().bottom + scrollY))"
            browser.shot(out / f"{name}.png", browser.run(bottom % last) + MARGIN)
            if name == "today":  # Beside the popup there is room down to "Show by category".
                cuts["today"] = browser.run("document.querySelector('#view-today details').getBoundingClientRect().top + scrollY")
        return {"overview": get("/api/overview?range=today"), "cuts": cuts}
    finally:
        browser.process.kill()
        server.terminate()


def inside() -> None:
    out, home = Path("/out"), Path.home()
    plugin = prepare_home(home)
    Path("/tmp/clock.c").write_text(CLOCK_SHIM)
    subprocess.run(["gcc", "-shared", "-fPIC", "-O2", "-o", "/tmp/clock.so", "/tmp/clock.c", "-ldl"], check=True)
    FakeHyprland(Path(os.environ["XDG_RUNTIME_DIR"]))
    offset = int(datetime.fromisoformat(NOW).timestamp() - time.time())
    env = {**os.environ, "LD_PRELOAD": "/tmp/clock.so", "DEMO_CLOCK_OFFSET": str(offset)}
    facts = {"popup": shoot_popup(env, plugin, out), **shoot_dashboard(env, out)}
    (out / "facts.json").write_text(json.dumps(facts, indent=1))


# ---------------------------------------------------------------- the pictures


def compose(raw: Path, out: Path) -> List[Path]:
    from PIL import Image, ImageChops, ImageDraw, ImageOps

    def load(name: str) -> Any:
        return Image.open(raw / f"{name}.png").convert("RGB")

    def save(image: Any, name: str, most: int) -> Path:
        path = out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        # A new image, so nothing about how it was made goes along. Fewer colours only if it is too large.
        clean = Image.frombytes("RGB", image.size, image.tobytes())
        clean.save(path, optimize=True)
        if path.stat().st_size > most * 1000:
            clean.quantize(256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.FLOYDSTEINBERG).save(path, optimize=True)
        if path.stat().st_size > most * 1000:
            raise SystemExit(f"{path} is {path.stat().st_size // 1000} kB, more than {most}.")
        return path

    facts = json.loads((raw / "facts.json").read_text())
    popup, page = facts["popup"]["today"], facts["overview"]["summary"]
    for key in ("workSec", "playSec"):
        if popup[key] // 60 != page[key] // 60:
            raise SystemExit(f"The popup and the Dashboard do not show the same {key}: {popup[key]} and {page[key]}. Run it again.")

    # The popup is what changed on the desktop below the bar when it opened.
    desktop, opened = load("desktop"), load("popup")
    bar = 28 * SCALE
    area = (0, bar, *opened.size)
    changed = ImageChops.difference(desktop.crop(area), opened.crop(area)).convert("L").point(lambda v: 255 * (v > 24)).getbbox()
    if not changed:
        raise SystemExit("The popup did not open.")
    left, bottom = changed[0], changed[3] + bar
    room = 40 * SCALE
    files = [save(opened.crop((left - room, 0, opened.width, bottom + room)), "docs/popup.png", 500)]

    today = load("today")
    files.append(save(today, "docs/dashboard.png", 500))
    files += [save(load(name), f"docs/{name}.png", 500) for name in ("trends", "teach", "limits")]

    # The desktop as it was, with the Dashboard as a window beside the popup.
    width, height = 1600, 1000
    zoom = width / opened.width
    picture = opened.resize((width, height), Image.Resampling.LANCZOS)
    gap, top = 10, round(bar * zoom) + 4
    wide = round(left * zoom) - 2 * gap
    window = today.crop((0, 0, today.width, round(facts["cuts"]["today"] * SCALE)))
    window = window.resize((wide, round(window.height * wide / window.width)), Image.Resampling.LANCZOS)
    # A little of the page's own background under its last row.
    page_colour = window.getpixel((2, window.height - 2))
    window = ImageOps.expand(window, (0, 0, 0, 10), page_colour).crop((0, 0, wide, min(window.height + 10, height - top - gap)))
    picture.paste(window, (gap, top))
    ImageDraw.Draw(picture).rectangle((gap - 1, top - 1, gap + wide, top + window.height), outline="#414868", width=2)
    files.append(save(picture, "preview.png", 1000))
    return files


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--out", type=Path, default=ROOT, help="where preview.png and docs/ go (default: this plugin)")
    parser.add_argument("--keep-raw", type=Path, help="also keep the uncropped pictures here")
    parser.add_argument("--inside", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.inside:
        inside()
        return 0
    raw = args.keep_raw or Path(tempfile.mkdtemp(prefix="focusguard-shots-"))
    raw.mkdir(parents=True, exist_ok=True)
    run_sandbox(raw.resolve())
    for path in compose(raw, args.out):
        print(f"{path}  {path.stat().st_size // 1000} kB")
    if not args.keep_raw:
        shutil.rmtree(raw)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
