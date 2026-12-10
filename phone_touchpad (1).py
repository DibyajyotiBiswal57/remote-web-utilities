#!/usr/bin/env python3
"""Local browser touchpad, shortcut deck, full keyboard, clipboard/file transfer, and live stats via evdev."""

from __future__ import annotations

import base64
import html
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


from evdev import UInput, ecodes as e

HOST = os.environ.get("TOUCHPAD_HOST", "0.0.0.0")
PORT = int(os.environ.get("TOUCHPAD_PORT", "8123"))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_DIR = os.path.join(os.path.expanduser("~"), ".config", "remote-web-utilities")
MACROS_PATH = os.environ.get(
    "TOUCHPAD_MACROS", os.path.join(CONFIG_DIR, "macros.json")
)
UPLOAD_DIR = os.environ.get(
    "TOUCHPAD_UPLOAD_DIR",
    os.path.join(os.path.expanduser("~"), "Downloads", "remote-web-utilities"),
)


MAX_BODY_BYTES = 16384
MAX_UPLOAD_BYTES = 500 * 1024 * 1024  # 500 MB max file transfer
MAX_BATCH = 128
MAX_DELTA = 2000

TAP_HOLD_S = 0.008      # gap between press and release of a click / key tap
COMBO_HOLD_S = 0.02     # gap between pressing and releasing a key combo
WHEEL_NOTCH = 120       # hi-res wheel units per legacy wheel notch
STATS_INTERVAL_S = 2.0
THERMAL_BASE = "/sys/class/thermal"
CPU_ZONE_HINTS = ("cpu", "x86_pkg", "k10temp", "coretemp", "soc")

# --------------------------------------------------------------------------- #
# Input device description
# --------------------------------------------------------------------------- #

KEY_MAP: dict[str, int] = {
    # Digits & punctuation
    "0": e.KEY_0, "1": e.KEY_1, "2": e.KEY_2, "3": e.KEY_3, "4": e.KEY_4,
    "5": e.KEY_5, "6": e.KEY_6, "7": e.KEY_7, "8": e.KEY_8, "9": e.KEY_9,
    "GRAVE": e.KEY_GRAVE, "`": e.KEY_GRAVE,
    "-": e.KEY_MINUS, "=": e.KEY_EQUAL,
    "[": e.KEY_LEFTBRACE, "]": e.KEY_RIGHTBRACE, "\\": e.KEY_BACKSLASH,
    ";": e.KEY_SEMICOLON, "'": e.KEY_APOSTROPHE,
    ",": e.KEY_COMMA, ".": e.KEY_DOT, "/": e.KEY_SLASH,
    # Letters
    "A": e.KEY_A, "B": e.KEY_B, "C": e.KEY_C, "D": e.KEY_D, "E": e.KEY_E,
    "F": e.KEY_F, "G": e.KEY_G, "H": e.KEY_H, "I": e.KEY_I, "J": e.KEY_J,
    "K": e.KEY_K, "L": e.KEY_L, "M": e.KEY_M, "N": e.KEY_N, "O": e.KEY_O,
    "P": e.KEY_P, "Q": e.KEY_Q, "R": e.KEY_R, "S": e.KEY_S, "T": e.KEY_T,
    "U": e.KEY_U, "V": e.KEY_V, "W": e.KEY_W, "X": e.KEY_X, "Y": e.KEY_Y,
    "Z": e.KEY_Z,
    # Function keys
    "F1": e.KEY_F1, "F2": e.KEY_F2, "F3": e.KEY_F3, "F4": e.KEY_F4,
    "F5": e.KEY_F5, "F6": e.KEY_F6, "F7": e.KEY_F7, "F8": e.KEY_F8,
    "F9": e.KEY_F9, "F10": e.KEY_F10, "F11": e.KEY_F11, "F12": e.KEY_F12,
    # Navigation & editing
    "ESC": e.KEY_ESC, "TAB": e.KEY_TAB, "CAPSLOCK": e.KEY_CAPSLOCK,
    "ENTER": e.KEY_ENTER, "KPENTER": e.KEY_KPENTER,
    "BACKSPACE": e.KEY_BACKSPACE, "DELETE": e.KEY_DELETE,
    "INSERT": e.KEY_INSERT, "HOME": e.KEY_HOME, "END": e.KEY_END,
    "PAGEUP": e.KEY_PAGEUP, "PAGEDOWN": e.KEY_PAGEDOWN,
    "SPACE": e.KEY_SPACE,
    "LEFT": e.KEY_LEFT, "RIGHT": e.KEY_RIGHT, "UP": e.KEY_UP, "DOWN": e.KEY_DOWN,
    "SYSRQ": e.KEY_SYSRQ, "PRINTSCREEN": e.KEY_SYSRQ,
    # Modifiers
    "LEFTALT": e.KEY_LEFTALT, "RIGHTALT": e.KEY_RIGHTALT,
    "LEFTCTRL": e.KEY_LEFTCTRL, "RIGHTCTRL": e.KEY_RIGHTCTRL,
    "LEFTSHIFT": e.KEY_LEFTSHIFT, "RIGHTSHIFT": e.KEY_RIGHTSHIFT,
    "LEFTMETA": e.KEY_LEFTMETA, "RIGHTMETA": e.KEY_RIGHTMETA,
    "MENU": e.KEY_COMPOSE, "FN": e.KEY_FN,
    # Media & brightness
    "PLAYPAUSE": e.KEY_PLAYPAUSE, "MUTE": e.KEY_MUTE,
    "VOLUMEDOWN": e.KEY_VOLUMEDOWN, "VOLUMEUP": e.KEY_VOLUMEUP,
    "BRIGHTNESSDOWN": e.KEY_BRIGHTNESSDOWN, "BRIGHTNESSUP": e.KEY_BRIGHTNESSUP,
}

DEFAULT_MACROS = [
    {"label": "← Back", "type": "nav", "dir": "back"},
    {"label": "Forward →", "type": "nav", "dir": "fwd"},
    {"label": "Alt+Tab", "type": "combo", "keys": ["LEFTALT", "TAB"]},
    {"label": "Undo", "type": "combo", "keys": ["LEFTCTRL", "Z"]},
    {"label": "Play/Pause", "type": "key", "key": "PLAYPAUSE"},
    {"label": "Vol -", "type": "key", "key": "VOLUMEDOWN"},
    {"label": "Vol +", "type": "key", "key": "VOLUMEUP"},
    {"label": "Mute", "type": "key", "key": "MUTE"},
    {"label": "Screenshot", "type": "key", "key": "SYSRQ"},
]

# High-resolution wheel gives smooth scrolling on modern libinput stacks.
HIRES_V = getattr(e, "REL_WHEEL_HI_RES", None)
HIRES_H = getattr(e, "REL_HWHEEL_HI_RES", None)
HAS_HIRES = HIRES_V is not None and HIRES_H is not None

_REL_CAPS = [e.REL_X, e.REL_Y, e.REL_WHEEL, e.REL_HWHEEL]
if HAS_HIRES:
    _REL_CAPS += [HIRES_V, HIRES_H]

CAPABILITIES = {
    e.EV_REL: _REL_CAPS,
    e.EV_KEY: sorted({e.BTN_LEFT, e.BTN_RIGHT, e.BTN_SIDE, e.BTN_EXTRA, *KEY_MAP.values()}),
}

WHEEL_AXES = {
    "x": (e.REL_HWHEEL, HIRES_H if HAS_HIRES else None),
    "y": (e.REL_WHEEL, HIRES_V if HAS_HIRES else None),
}


def clamp_delta(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("movement must be numeric")
    return max(-MAX_DELTA, min(MAX_DELTA, int(round(value))))


def load_macros() -> list[dict]:
    try:
        with open(MACROS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        items = data.get("macros", data) if isinstance(data, dict) else data
        if not isinstance(items, list):
            return DEFAULT_MACROS
        valid = []
        for item in items:
            if not isinstance(item, dict):
                continue
            label = str(item.get("label", "")).strip()
            mtype = item.get("type")
            if not label or mtype not in ("key", "combo", "nav"):
                continue
            if mtype == "key" and str(item.get("key", "")).upper() in KEY_MAP:
                valid.append({"label": label, "type": "key", "key": str(item["key"]).upper()})
            elif mtype == "combo" and isinstance(item.get("keys"), list):
                keys = [str(k).upper() for k in item["keys"] if str(k).upper() in KEY_MAP]
                if 0 < len(keys) <= 4:
                    valid.append({"label": label, "type": "combo", "keys": keys})
            elif mtype == "nav" and item.get("dir") in ("back", "fwd"):
                valid.append({"label": label, "type": "nav", "dir": item["dir"]})
        return valid if valid else DEFAULT_MACROS
    except (OSError, ValueError):
        return DEFAULT_MACROS


class Injector:
    """Turns decoded browser events into evdev events. Thread-safe."""

    def __init__(self, ui: UInput) -> None:
        self.ui = ui
        self.lock = threading.Lock()
        self._wheel_rem = {"x": 0, "y": 0}
        self._held_keys: set[int] = set()
        self._handlers = {
            "m": self._move,
            "s": self._scroll,
            "d": self._button_down,
            "u": self._button_up,
            "c": self._click,
            "nav": self._nav,
            "key": self._key,
            "kd": self._key_down,
            "ku": self._key_up,
            "combo": self._combo,
            "zoom": self._zoom,
        }

    def apply(self, events: list[dict]) -> None:
        with self.lock:
            for ev in events:
                handler = self._handlers.get(ev.get("t"))
                if handler is None:
                    raise ValueError("unknown event")
                handler(ev)

    def _press(self, code: int) -> None:
        self.ui.write(e.EV_KEY, code, 1)
        self.ui.syn()

    def _release(self, code: int) -> None:
        self.ui.write(e.EV_KEY, code, 0)
        self.ui.syn()

    def _tap(self, code: int) -> None:
        self._press(code)
        time.sleep(TAP_HOLD_S)
        self._release(code)

    @staticmethod
    def _button(ev: dict) -> int:
        return e.BTN_RIGHT if ev.get("b") == "r" else e.BTN_LEFT

    def _move(self, ev: dict) -> None:
        dx, dy = clamp_delta(ev.get("dx")), clamp_delta(ev.get("dy"))
        if dx:
            self.ui.write(e.EV_REL, e.REL_X, dx)
        if dy:
            self.ui.write(e.EV_REL, e.REL_Y, dy)
        self.ui.syn()

    def _wheel(self, axis: str, value: int) -> None:
        if not value:
            return
        legacy, hires = WHEEL_AXES[axis]
        if hires is not None:
            self.ui.write(e.EV_REL, hires, value)
        total = self._wheel_rem[axis] + value
        notches = int(total / WHEEL_NOTCH)
        self._wheel_rem[axis] = total - notches * WHEEL_NOTCH
        if notches:
            self.ui.write(e.EV_REL, legacy, notches)

    def _scroll(self, ev: dict) -> None:
        self._wheel("x", clamp_delta(ev.get("dx")))
        self._wheel("y", clamp_delta(ev.get("dy")))
        self.ui.syn()

    def _zoom(self, ev: dict) -> None:
        dy = clamp_delta(ev.get("dy"))
        if not dy:
            return
        ctrl_was_held = e.KEY_LEFTCTRL in self._held_keys
        if not ctrl_was_held:
            self._press(e.KEY_LEFTCTRL)
        self._wheel("y", dy)
        self.ui.syn()
        if not ctrl_was_held:
            self._release(e.KEY_LEFTCTRL)

    def _button_down(self, ev: dict) -> None:
        self._press(self._button(ev))

    def _button_up(self, ev: dict) -> None:
        self._release(self._button(ev))

    def _click(self, ev: dict) -> None:
        self._tap(self._button(ev))

    def _nav(self, ev: dict) -> None:
        direction = ev.get("dir")
        if direction not in ("back", "fwd"):
            raise ValueError("invalid navigation direction")
        self._tap(e.BTN_SIDE if direction == "back" else e.BTN_EXTRA)

    def _key(self, ev: dict) -> None:
        code = KEY_MAP.get(str(ev.get("key", "")).upper())
        if code is None:
            raise ValueError("unknown key")
        self._tap(code)

    def _key_down(self, ev: dict) -> None:
        code = KEY_MAP.get(str(ev.get("key", "")).upper())
        if code is None:
            raise ValueError("unknown key")
        self._held_keys.add(code)
        self._press(code)

    def _key_up(self, ev: dict) -> None:
        code = KEY_MAP.get(str(ev.get("key", "")).upper())
        if code is None:
            raise ValueError("unknown key")
        self._held_keys.discard(code)
        self._release(code)

    def _combo(self, ev: dict) -> None:
        raw = ev.get("keys")
        if not isinstance(raw, list) or not 0 < len(raw) <= 4:
            raise ValueError("invalid combo")
        codes = [KEY_MAP.get(str(k).upper()) for k in raw]
        if any(c is None for c in codes):
            raise ValueError("unknown combo key")
        for c in codes:
            self._press(c)
        time.sleep(COMBO_HOLD_S)
        for c in reversed(codes):
            self._release(c)


# --------------------------------------------------------------------------- #
# Clipboard helpers (Wayland wl-clipboard -> X11 xclip -> xsel fallback)
# --------------------------------------------------------------------------- #


def _clipboard_env() -> dict[str, str]:
    env = os.environ.copy()
    uid = os.getuid()
    runtime = f"/run/user/{uid}"
    env.setdefault("XDG_RUNTIME_DIR", runtime)
    if "WAYLAND_DISPLAY" not in env and os.path.isdir(runtime):
        for name in sorted(os.listdir(runtime)):
            if name.startswith("wayland-") and not name.endswith(".lock"):
                env["WAYLAND_DISPLAY"] = name
                break
    env.setdefault("DISPLAY", ":0")
    return env


def get_clipboard_text() -> tuple[bool, str]:
    env = _clipboard_env()
    commands = []
    if shutil.which("wl-paste"):
        commands.append(["wl-paste", "--no-newline"])
    if shutil.which("xclip"):
        commands.append(["xclip", "-o", "-selection", "clipboard"])
    if shutil.which("xsel"):
        commands.append(["xsel", "--clipboard", "--output"])

    if not commands:
        return False, "Install wl-clipboard or xclip on the host for clipboard sync."

    for cmd in commands:
        try:
            res = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=2.5)
            if res.returncode == 0:
                return True, res.stdout
        except (OSError, subprocess.SubprocessError):
            continue
    return False, "Clipboard is empty or unavailable."


def set_clipboard_text(text: str) -> tuple[bool, str]:
    env = _clipboard_env()
    commands = []
    if shutil.which("wl-copy"):
        commands.append(["wl-copy"])
    if shutil.which("xclip"):
        commands.append(["xclip", "-i", "-selection", "clipboard"])
    if shutil.which("xsel"):
        commands.append(["xsel", "--clipboard", "--input"])

    if not commands:
        return False, "Install wl-clipboard or xclip on the host for clipboard sync."

    for cmd in commands:
        try:
            proc = subprocess.Popen(
                cmd,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            assert proc.stdin is not None
            proc.stdin.write(text.encode("utf-8"))
            proc.stdin.close()
            # wl-copy forks into the background to serve paste requests; don't block forever
            try:
                rc = proc.wait(timeout=0.35)
                if rc == 0:
                    return True, "Copied to host clipboard."
            except subprocess.TimeoutExpired:
                return True, "Copied to host clipboard."
        except OSError:
            continue
    return False, "Failed to write to host clipboard."


# --------------------------------------------------------------------------- #
# Live stats (sampled once in the background, served from cache)
# --------------------------------------------------------------------------- #


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as f:
        return f.read().strip()


def find_temp_path() -> str | None:
    try:
        entries = sorted(os.listdir(THERMAL_BASE))
    except OSError:
        return None
    fallback = None
    for entry in entries:
        if not entry.startswith("thermal_zone"):
            continue
        zone = os.path.join(THERMAL_BASE, entry)
        temp = os.path.join(zone, "temp")
        if not os.path.exists(temp):
            continue
        fallback = fallback or temp
        try:
            ztype = _read_text(os.path.join(zone, "type")).lower()
        except OSError:
            continue
        if any(hint in ztype for hint in CPU_ZONE_HINTS):
            return temp
    return fallback


class StatsSampler(threading.Thread):
    def __init__(self) -> None:
        super().__init__(name="stats", daemon=True)
        self._prev_cpu: tuple[int, int] | None = None
        self._temp_path = find_temp_path()
        self._snapshot = b"{}"
        self._update()

    def snapshot(self) -> bytes:
        return self._snapshot

    def run(self) -> None:
        delay = 0.5
        while True:
            time.sleep(delay)
            self._update()
            delay = STATS_INTERVAL_S

    def _update(self) -> None:
        self._snapshot = json.dumps(
            {
                "cpu_pct": self._cpu_pct(),
                "ram_pct": self._ram_pct(),
                "temp_c": self._temp_c(),
            },
            separators=(",", ":"),
        ).encode("utf-8")

    def _cpu_pct(self) -> int | None:
        try:
            nums = [int(x) for x in _read_text("/proc/stat").splitlines()[0].split()[1:]]
        except (OSError, ValueError, IndexError):
            return None
        if len(nums) < 4:
            return None
        idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
        total = sum(nums[:8])
        prev, self._prev_cpu = self._prev_cpu, (total, idle)
        if prev is None:
            return None
        dt, di = total - prev[0], idle - prev[1]
        if dt <= 0:
            return None
        return max(0, min(100, round((dt - di) * 100 / dt)))

    @staticmethod
    def _ram_pct() -> int | None:
        mem: dict[str, int] = {}
        try:
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                for line in f:
                    key, _, val = line.partition(":")
                    if key in ("MemTotal", "MemAvailable"):
                        mem[key] = int(val.split()[0])
                        if len(mem) == 2:
                            break
        except (OSError, ValueError, IndexError):
            return None
        total, avail = mem.get("MemTotal", 0), mem.get("MemAvailable", 0)
        if total <= 0:
            return None
        return max(0, min(100, round((total - avail) * 100 / total)))

    def _temp_c(self) -> float | None:
        if not self._temp_path:
            return None
        try:
            raw = int(_read_text(self._temp_path))
        except (OSError, ValueError):
            return None
        return round(raw / 1000.0 if raw > 200 else float(raw), 1)


# --------------------------------------------------------------------------- #
# Web UI
# --------------------------------------------------------------------------- #

SHARED_HEAD = r"""<meta charset="utf-8">
<meta name="viewport"
      content="width=device-width, initial-scale=1, maximum-scale=1,
               user-scalable=no, viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="theme-color" content="#111111">
<style>
  :root { color-scheme: dark; }
  *, *::before, *::after { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
  html, body {
    width: 100%; height: 100%; margin: 0; overflow: hidden;
    background: #111; color: #ddd;
    font: 14px -apple-system, BlinkMacSystemFont, sans-serif;
    overscroll-behavior: none; touch-action: manipulation;
    -webkit-user-select: none; user-select: none;
    -webkit-touch-callout: none;
  }
  a.nav-btn, button.ui-btn {
    border: 1px solid #484848; border-radius: 10px;
    padding: 6px 10px; color: #eee; background: #242424;
    font-family: inherit; font-size: 12px; font-weight: 600; line-height: 1.1;
    text-decoration: none;
    display: inline-flex; align-items: center; justify-content: center;
    white-space: nowrap; touch-action: manipulation; cursor: pointer;
  }
  a.nav-btn:active, button.ui-btn:active { background: #3b3b3b; }
  a.nav-btn.active { background: #1e2d24; border-color: #365742; color: #a7e3bc; }
</style>"""

SHARED_JS = r"""
window.sendEvent = (() => {
  'use strict';
  const MAX_BATCH = 100;
  const TIMEOUT_MS = 2500;
  let queue = [];
  let inflight = false;

  function coalesce(list) {
    const out = [];
    for (const ev of list) {
      const last = out[out.length - 1];
      if (last && last.t === ev.t && (ev.t === 'm' || ev.t === 's')) {
        last.dx += ev.dx;
        last.dy += ev.dy;
      } else if (last && last.t === 'zoom' && ev.t === 'zoom') {
        last.dy += ev.dy;
      } else {
        out.push({...ev});
      }
    }
    return out;
  }

  async function pump() {
    if (inflight || !queue.length) return;
    inflight = true;
    queue = coalesce(queue);
    const batch = queue.splice(0, MAX_BATCH);
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), TIMEOUT_MS);
    try {
      await fetch('/ev', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(batch),
        cache: 'no-store',
        signal: ctl.signal
      });
    } catch (_) {}
    clearTimeout(timer);
    inflight = false;
    if (queue.length) pump();
  }

  return ev => { queue.push(ev); pump(); };
})();

document.addEventListener('gesturestart', ev => ev.preventDefault());

window.bindTouchpad = function(pad, opts = {}) {
  'use strict';
  const send = window.sendEvent;
  const CFG = {
    guardTop: opts.guardTop ?? 16,
    guardSide: opts.guardSide ?? 24,
    moveSlop: 8,
    tapMaxMs: 400,
    doubleTapMs: 420,
    clickDelayMs: 430,
    pointerGain: opts.pointerGain ?? 1.35,
    scrollUnitsPerPx: 17,
    zoomUnitsPerPx: 22,
    naturalScroll: true,
    navDistance: 105,
    axisRatio: 1.45,
    pinchThreshold: 14,
  };

  let g = null;
  let pendingClickTimer = 0;
  let pendingClickAt = 0;
  let holding = false;
  let remX = 0, remY = 0;
  let scrX = 0, scrY = 0;
  let zoomRem = 0;

  function centroid(touches) {
    let x = 0, y = 0;
    for (const t of touches) { x += t.clientX; y += t.clientY; }
    return {x: x / touches.length, y: y / touches.length};
  }

  function pinchDist(touches) {
    if (touches.length < 2) return 0;
    return Math.hypot(
      touches[0].clientX - touches[1].clientX,
      touches[0].clientY - touches[1].clientY
    );
  }

  function safeStart(p) {
    const r = pad.getBoundingClientRect();
    return p.y >= r.top + CFG.guardTop &&
           p.x >= r.left + CFG.guardSide &&
           p.x <= r.right - CFG.guardSide;
  }

  function rebase(touches, count) {
    const p = centroid(touches);
    g.count = count;
    g.startX = g.lastX = p.x;
    g.startY = g.lastY = p.y;
    g.axis = null;
    if (count === 2) {
      const d = pinchDist(touches);
      g.startDist = g.lastDist = d;
    } else {
      g.startDist = g.lastDist = 0;
    }
  }

  function releaseHold() {
    if (holding) {
      send({t: 'u', b: 'l'});
      holding = false;
    }
  }

  function cancelPendingClick() {
    if (pendingClickTimer) {
      clearTimeout(pendingClickTimer);
      pendingClickTimer = 0;
    }
  }

  function scheduleSingleClick(now) {
    cancelPendingClick();
    pendingClickAt = now;
    pendingClickTimer = setTimeout(() => {
      pendingClickTimer = 0;
      pendingClickAt = 0;
      send({t: 'c', b: 'l'});
    }, CFG.clickDelayMs);
  }

  pad.addEventListener('touchstart', ev => {
    const n = ev.touches.length;
    if (!n) return;
    const p = centroid(ev.touches);

    if (!g) {
      if (!safeStart(p)) return;
      const now = performance.now();
      const d = n === 2 ? pinchDist(ev.touches) : 0;
      g = {
        count: n, maxFingers: n,
        startX: p.x, startY: p.y, lastX: p.x, lastY: p.y,
        startDist: d, lastDist: d,
        axis: null, navDone: false, moved: false, startedAt: now
      };
      remX = remY = scrX = scrY = zoomRem = 0;

      if (n === 1 && pendingClickTimer && now - pendingClickAt < CFG.doubleTapMs) {
        cancelPendingClick();
        pendingClickAt = 0;
        holding = true;
        send({t: 'd', b: 'l'});
      }
    } else {
      g.maxFingers = Math.max(g.maxFingers, n);
      rebase(ev.touches, n);
      if (n >= 2) releaseHold();
    }
  }, {passive: true});

  pad.addEventListener('touchmove', ev => {
    if (!g) return;
    if (ev.cancelable) ev.preventDefault();

    const n = ev.touches.length;
    const p = centroid(ev.touches);
    if (n !== g.count) { rebase(ev.touches, n); return; }

    const totX = p.x - g.startX;
    const totY = p.y - g.startY;
    const curDist = n === 2 ? pinchDist(ev.touches) : 0;
    const totPinch = n === 2 ? Math.abs(curDist - g.startDist) : 0;

    if (!g.moved) {
      if (Math.hypot(totX, totY) < CFG.moveSlop && totPinch < CFG.pinchThreshold) return;
      g.moved = true;
    }

    const dx = p.x - g.lastX;
    const dy = p.y - g.lastY;
    g.lastX = p.x;
    g.lastY = p.y;

    if (n === 1) {
      if (g.maxFingers > 1) return;
      const fx = dx * CFG.pointerGain + remX;
      const fy = dy * CFG.pointerGain + remY;
      const ix = Math.trunc(fx), iy = Math.trunc(fy);
      remX = fx - ix;
      remY = fy - iy;
      if (ix || iy) send({t: 'm', dx: ix, dy: iy});
      return;
    }

    if (n === 2) {
      const dDist = curDist - g.lastDist;
      g.lastDist = curDist;

      if (!g.axis) {
        if (totPinch >= CFG.pinchThreshold && totPinch > Math.hypot(totX, totY) * 0.9) {
          g.axis = 'pinch';
        } else {
          const ax = Math.abs(totX), ay = Math.abs(totY);
          g.axis = ax > ay * CFG.axisRatio ? 'horizontal'
                 : ay > ax * CFG.axisRatio ? 'vertical' : 'mixed';
        }
      }

      if (g.axis === 'pinch') {
        zoomRem += dDist * CFG.zoomUnitsPerPx;
        const zy = Math.trunc(zoomRem);
        zoomRem -= zy;
        if (zy) send({t: 'zoom', dy: zy});
        return;
      }

      if (g.axis === 'horizontal') {
        if (!g.navDone && Math.abs(totX) >= CFG.navDistance) {
          send({t: 'nav', dir: totX > 0 ? 'back' : 'fwd'});
          g.navDone = true;
        }
        return;
      }

      const dir = CFG.naturalScroll ? 1 : -1;
      scrY += dy * dir * CFG.scrollUnitsPerPx;
      if (g.axis === 'mixed') scrX += -dx * dir * CFG.scrollUnitsPerPx;
      const sx = Math.trunc(scrX), sy = Math.trunc(scrY);
      scrX -= sx;
      scrY -= sy;
      if (sx || sy) send({t: 's', dx: sx, dy: sy});
    }
  }, {passive: false});

  function finish() {
    if (!g) return;
    const now = performance.now();
    const tap = !g.moved && now - g.startedAt < CFG.tapMaxMs;

    if (holding) {
      releaseHold();
      pendingClickAt = 0;
    } else if (tap && g.maxFingers >= 2) {
      cancelPendingClick();
      pendingClickAt = 0;
      send({t: 'c', b: 'r'});
    } else if (tap) {
      scheduleSingleClick(now);
    } else {
      cancelPendingClick();
      pendingClickAt = 0;
    }
    g = null;
  }

  pad.addEventListener('touchend', ev => {
    if (!g) return;
    if (ev.touches.length === 0) finish();
    else rebase(ev.touches, ev.touches.length);
  }, {passive: true});

  pad.addEventListener('touchcancel', () => {
    releaseHold();
    g = null;
    cancelPendingClick();
    pendingClickAt = 0;
  }, {passive: true});

  document.addEventListener('visibilitychange', () => { if (document.hidden) releaseHold(); });
  window.addEventListener('pagehide', releaseHold);
  window.addEventListener('resize', () => { g = null; });
  window.addEventListener('orientationchange', () => { g = null; });
};
"""

# --------------------------------------------------------------------------- #
# Page 1: Fullscreen Touchpad (/)
# --------------------------------------------------------------------------- #

PAD_CSS = r"""
  body { display: flex; flex-direction: column; }
  #top-bar {
    flex: 0 0 auto;
    padding: max(8px, env(safe-area-inset-top)) 10px 8px;
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
    gap: 6px 10px; background: #181818; border-bottom: 1px solid #2d2d2d;
    font-size: 11.5px; line-height: 1.25;
  }
  .bar-group { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
  .clock-box { display: flex; align-items: baseline; gap: 6px; color: #f0f0f0; font-variant-numeric: tabular-nums; }
  #clock-time { font-size: 13px; font-weight: 700; }
  #clock-date { color: #9a9a9a; font-size: 11px; }
  .stats-box { display: flex; flex-wrap: wrap; gap: 8px; color: #9ec5ab; font-variant-numeric: tabular-nums; }
  #status { color: #8fd3a8; }
  #pad {
    flex: 1; min-height: 0; display: flex; align-items: center;
    justify-content: center; padding: 14px; text-align: center;
    color: #8b8b8b; touch-action: none;
  }
  #hint { max-width: 380px; line-height: 1.65; pointer-events: none; }
  #hint strong { color: #ddd; }
  @media (orientation: landscape) and (max-height: 460px) {
    #top-bar { padding-top: 6px; padding-bottom: 6px; }
    #hint { font-size: 12px; line-height: 1.45; }
  }
"""

PAD_BODY = r"""
  <header id="top-bar">
    <div class="bar-group">
      <div class="clock-box">
        <span id="clock-time">--:--:--</span>
        <span id="clock-date">--/--/----</span>
      </div>
      <div class="stats-box">
        <span id="stat-cpu">CPU --%</span>
        <span id="stat-ram">RAM --%</span>
        <span id="stat-temp">Temp --°C</span>
      </div>
    </div>
    <div class="bar-group">
      <span id="status">Awake: ?</span>
      <button id="wake" class="ui-btn" type="button">Keep awake</button>
      <a class="nav-btn" href="/deck">Deck</a>
      <a class="nav-btn" href="/keyboard">Keyboard</a>
      <a class="nav-btn" href="/transfer">Clip &amp; Files</a>
    </div>
  </header>

  <main id="pad" aria-label="Touchpad">
    <div id="hint">
      <strong>1 finger</strong>: move pointer / tap to click<br>
      <strong>2 fingers</strong>: scroll &nbsp;|&nbsp; <strong>2-finger tap</strong>: right-click<br>
      <strong>Pinch (2 fingers)</strong>: zoom in / out<br>
      <strong>2-finger swipe L/R</strong>: back / forward<br>
      <strong>Tap, then tap-and-hold + move</strong>: select text
    </div>
  </main>
"""

PAD_JS = r"""
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const status = $('status');
  const clockTime = $('clock-time');
  const clockDate = $('clock-date');

  window.bindTouchpad($('pad'));

  const pad2 = n => String(n).padStart(2, '0');
  function tickClock() {
    const d = new Date();
    clockTime.textContent = `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
    clockDate.textContent = `${pad2(d.getDate())}/${pad2(d.getMonth() + 1)}/${d.getFullYear()}`;
    setTimeout(tickClock, 1005 - (Date.now() % 1000));
  }

  async function pollStats() {
    if (!document.hidden) {
      try {
        const res = await fetch('/stats', {cache: 'no-store'});
        if (res.ok) {
          const s = await res.json();
          $('stat-cpu').textContent = `CPU ${s.cpu_pct ?? '--'}%`;
          $('stat-ram').textContent = `RAM ${s.ram_pct ?? '--'}%`;
          $('stat-temp').textContent = s.temp_c != null ? `Temp ${s.temp_c}°C` : 'Temp N/A';
        }
      } catch (_) {}
    }
    setTimeout(pollStats, 2000);
  }

  tickClock();
  pollStats();

  let wakeLock = null;
  let wakePending = false;
  let wakeWanted = false;

  async function keepAwake() {
    wakeWanted = true;
    if (!('wakeLock' in navigator)) {
      status.textContent = 'Auto-Lock: Never';
      return;
    }
    if (wakeLock || wakePending || document.visibilityState !== 'visible') return;
    wakePending = true;
    try {
      wakeLock = await navigator.wakeLock.request('screen');
      wakeLock.addEventListener('release', () => {
        wakeLock = null;
        status.textContent = 'Awake: off';
      }, {once: true});
      status.textContent = 'Awake: on';
    } catch (_) {
      status.textContent = 'Auto-Lock: Never';
    } finally {
      wakePending = false;
    }
  }

  $('wake').addEventListener('click', keepAwake);
  document.addEventListener('touchstart', keepAwake, {passive: true});
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && wakeWanted) keepAwake();
  });
  keepAwake();
})();
"""

# --------------------------------------------------------------------------- #
# Page 2: Deck, Numpad & Secondary Mini-Touchpad (/deck)
# --------------------------------------------------------------------------- #

DECK_CSS = r"""
  body { display: flex; flex-direction: column; }
  #top-bar {
    flex: 0 0 auto;
    padding: max(8px, env(safe-area-inset-top)) 10px 8px;
    display: flex; align-items: center; justify-content: space-between; gap: 6px;
    background: #181818; border-bottom: 1px solid #2d2d2d;
  }
  .nav-group { display: flex; gap: 6px; flex-wrap: wrap; }
  #workspace {
    flex: 1; min-height: 0;
    display: grid;
    grid-template-columns: 1fr;
    grid-template-rows: 1fr auto;
    gap: 10px;
    padding: 10px;
    overflow-y: auto;
    -webkit-overflow-scrolling: touch;
  }
  @media (orientation: landscape) {
    #workspace {
      grid-template-columns: 1.15fr 1fr;
      grid-template-rows: 1fr;
    }
  }
  .left-col {
    display: flex; flex-direction: column; gap: 10px; min-height: 0;
  }
  .panel {
    background: #171717; border: 1px solid #2a2a2a; border-radius: 14px;
    padding: 10px; display: flex; flex-direction: column; gap: 8px;
  }
  .panel-header {
    display: flex; align-items: center; justify-content: space-between;
  }
  .panel-title { font-size: 11px; text-transform: uppercase; letter-spacing: 0.06em; color: #8c8c8c; }
  .macro-grid {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 8px;
  }
  #mini-pad-panel {
    flex: 1; min-height: 150px; display: flex; flex-direction: column;
  }
  #mini-pad {
    flex: 1; min-height: 115px;
    background: #131313; border: 1px dashed #343434; border-radius: 10px;
    display: flex; align-items: center; justify-content: center;
    text-align: center; color: #757575; font-size: 12px; padding: 8px;
    touch-action: none;
  }
  .num-grid {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 8px;
    flex: 1;
  }
  button.key-btn {
    border: 1px solid #383838; border-radius: 11px;
    background: #222; color: #f2f2f2;
    font-family: inherit; font-size: 13.5px; font-weight: 600; line-height: 1.2;
    min-height: 42px; padding: 8px 6px;
    touch-action: none; cursor: pointer;
  }
  button.key-btn.accent { background: #1e2d24; border-color: #365742; color: #a7e3bc; }
  button.key-btn:active { background: #3a3a3a; transform: scale(0.98); }
"""

DECK_BODY_TEMPLATE = r"""
  <header id="top-bar">
    <strong style="font-size:13px;">Deck &amp; Numpad</strong>
    <div class="nav-group">
      <a class="nav-btn" href="/">Touchpad</a>
      <a class="nav-btn" href="/keyboard">Keyboard</a>
      <a class="nav-btn" href="/transfer">Clip &amp; Files</a>
    </div>
  </header>

  <main id="workspace">
    <div class="left-col">
      <section class="panel" aria-label="Shortcuts">
        <div class="panel-header">
          <span class="panel-title">Macros (macros.json)</span>
          <button id="reload-macros" class="ui-btn" type="button" style="padding:3px 8px;font-size:11px;">Reload JSON</button>
        </div>
        <div id="macro-grid" class="macro-grid">
          __MACRO_BUTTONS__
        </div>
      </section>

      <section id="mini-pad-panel" class="panel" aria-label="Secondary Touchpad">
        <div class="panel-header">
          <span class="panel-title">Quick Touchpad</span>
          <span style="font-size:10.5px;color:#6c6c6c;">1f move/tap · 2f scroll/pinch/r-click</span>
        </div>
        <div id="mini-pad">Slide or tap here</div>
      </section>
    </div>

    <section class="panel" aria-label="Numpad">
      <div class="panel-title">Numpad</div>
      <div class="num-grid">
        <button class="key-btn" type="button" data-key="/">/</button>
        <button class="key-btn" type="button" data-combo="LEFTSHIFT+8">*</button>
        <button class="key-btn" type="button" data-key="-">-</button>
        <button class="key-btn" type="button" data-key="BACKSPACE">⌫</button>

        <button class="key-btn" type="button" data-key="7">7</button>
        <button class="key-btn" type="button" data-key="8">8</button>
        <button class="key-btn" type="button" data-key="9">9</button>
        <button class="key-btn" type="button" data-combo="LEFTSHIFT+=">+</button>

        <button class="key-btn" type="button" data-key="4">4</button>
        <button class="key-btn" type="button" data-key="5">5</button>
        <button class="key-btn" type="button" data-key="6">6</button>
        <button class="key-btn" type="button" data-key="=">=</button>

        <button class="key-btn" type="button" data-key="1">1</button>
        <button class="key-btn" type="button" data-key="2">2</button>
        <button class="key-btn" type="button" data-key="3">3</button>
        <button class="key-btn accent" type="button" data-key="ENTER">Enter</button>

        <button class="key-btn" type="button" data-key="0" style="grid-column: span 2;">0</button>
        <button class="key-btn" type="button" data-key=".">.</button>
        <button class="key-btn" type="button" data-key="ESC">Esc</button>
      </div>
    </section>
  </main>
"""

DECK_JS = r"""
(() => {
  'use strict';

  const send = window.sendEvent;
  const REPEAT_DELAY_MS = 350;
  const REPEAT_INTERVAL_MS = 65;
  const workspace = document.getElementById('workspace');
  const active = new Map();

  window.bindTouchpad(document.getElementById('mini-pad'), {
    guardTop: 4,
    guardSide: 6,
    pointerGain: 1.45
  });

  function trigger(btn) {
    const d = btn.dataset;
    if (d.nav) send({t: 'nav', dir: d.nav});
    else if (d.combo) send({t: 'combo', keys: d.combo.split('+')});
    else if (d.key) send({t: 'key', key: d.key});
  }

  function stop(id) {
    const a = active.get(id);
    if (!a) return;
    clearTimeout(a.delay);
    clearInterval(a.repeat);
    active.delete(id);
  }

  function stopAll() {
    for (const id of [...active.keys()]) stop(id);
  }

  workspace.addEventListener('contextmenu', ev => ev.preventDefault());

  workspace.addEventListener('pointerdown', ev => {
    const btn = ev.target.closest('button.key-btn');
    if (!btn || active.has(ev.pointerId)) return;
    ev.preventDefault();
    try { btn.setPointerCapture(ev.pointerId); } catch (_) {}

    trigger(btn);

    const a = {delay: 0, repeat: 0};
    active.set(ev.pointerId, a);
    if (btn.dataset.key) {
      a.delay = setTimeout(() => {
        a.repeat = setInterval(() => trigger(btn), REPEAT_INTERVAL_MS);
      }, REPEAT_DELAY_MS);
    }
  });

  for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) {
    workspace.addEventListener(type, ev => stop(ev.pointerId));
  }
  window.addEventListener('blur', stopAll);
  window.addEventListener('pagehide', stopAll);
  document.addEventListener('visibilitychange', () => { if (document.hidden) stopAll(); });

  document.getElementById('reload-macros').addEventListener('click', () => {
    window.location.reload();
  });
})();
"""

# --------------------------------------------------------------------------- #
# Page 3: Dedicated Full Keyboard (/keyboard)
# --------------------------------------------------------------------------- #

KB_CSS = r"""
  body { display: flex; flex-direction: column; }
  #top-bar {
    flex: 0 0 auto;
    padding: max(8px, env(safe-area-inset-top)) 10px 8px;
    display: flex; align-items: center; justify-content: space-between; gap: 6px;
    background: #181818; border-bottom: 1px solid #2d2d2d;
  }
  .nav-group { display: flex; gap: 6px; flex-wrap: wrap; }
  #kb-wrap {
    flex: 1; min-height: 0;
    display: flex; flex-direction: column; justify-content: space-between;
    gap: 5px; padding: 8px;
    overflow-x: auto;
  }
  .kb-row {
    display: flex; gap: 4px; flex: 1; min-height: 36px;
  }
  button.k {
    flex: 1 1 0; min-width: 24px;
    border: 1px solid #383838; border-radius: 8px;
    background: #222; color: #f2f2f2;
    font-family: inherit; font-size: 12.5px; font-weight: 600;
    padding: 4px 2px;
    display: inline-flex; align-items: center; justify-content: center;
    touch-action: none; cursor: pointer;
  }
  button.k.fn { font-size: 11px; background: #1c1c1c; color: #b8c4bc; }
  button.k.mod { background: #1d2228; border-color: #354150; font-size: 11.5px; }
  button.k.mod.latched { background: #264833; border-color: #4ea870; color: #b9f5cf; }
  button.k.wide-15 { flex: 1.5 1 0; }
  button.k.wide-2 { flex: 2 1 0; }
  button.k.space { flex: 4.5 1 0; }
  button.k:active { background: #3b3b3b; }
  #kb-hint {
    text-align: center; font-size: 11px; color: #848484; padding-bottom: 2px;
  }
"""

KB_BODY = r"""
  <header id="top-bar">
    <strong style="font-size:13px;">Full Keyboard</strong>
    <div class="nav-group">
      <a class="nav-btn" href="/">Touchpad</a>
      <a class="nav-btn" href="/deck">Deck</a>
      <a class="nav-btn" href="/transfer">Clip &amp; Files</a>
    </div>
  </header>

  <main id="kb-wrap" aria-label="Full Keyboard">
    <!-- Row 0: Esc + F1..F12 + Del -->
    <div class="kb-row">
      <button class="k fn" data-key="ESC">Esc</button>
      <button class="k fn" data-key="F1">F1</button>
      <button class="k fn" data-key="F2">F2</button>
      <button class="k fn" data-key="F3">F3</button>
      <button class="k fn" data-key="F4">F4</button>
      <button class="k fn" data-key="F5">F5</button>
      <button class="k fn" data-key="F6">F6</button>
      <button class="k fn" data-key="F7">F7</button>
      <button class="k fn" data-key="F8">F8</button>
      <button class="k fn" data-key="F9">F9</button>
      <button class="k fn" data-key="F10">F10</button>
      <button class="k fn" data-key="F11">F11</button>
      <button class="k fn" data-key="F12">F12</button>
      <button class="k fn" data-key="DELETE">Del</button>
    </div>

    <!-- Row 1: Numbers + Backspace -->
    <div class="kb-row">
      <button class="k" data-key="GRAVE">`</button>
      <button class="k" data-key="1">1</button>
      <button class="k" data-key="2">2</button>
      <button class="k" data-key="3">3</button>
      <button class="k" data-key="4">4</button>
      <button class="k" data-key="5">5</button>
      <button class="k" data-key="6">6</button>
      <button class="k" data-key="7">7</button>
      <button class="k" data-key="8">8</button>
      <button class="k" data-key="9">9</button>
      <button class="k" data-key="0">0</button>
      <button class="k" data-key="-">-</button>
      <button class="k" data-key="=">=</button>
      <button class="k wide-15" data-key="BACKSPACE">⌫</button>
    </div>

    <!-- Row 2: Tab + QWERTY -->
    <div class="kb-row">
      <button class="k wide-15" data-key="TAB">Tab</button>
      <button class="k" data-key="Q">Q</button>
      <button class="k" data-key="W">W</button>
      <button class="k" data-key="E">E</button>
      <button class="k" data-key="R">R</button>
      <button class="k" data-key="T">T</button>
      <button class="k" data-key="Y">Y</button>
      <button class="k" data-key="U">U</button>
      <button class="k" data-key="I">I</button>
      <button class="k" data-key="O">O</button>
      <button class="k" data-key="P">P</button>
      <button class="k" data-key="[">[</button>
      <button class="k" data-key="]">]</button>
      <button class="k" data-key="">\</button>
    </div>

    <!-- Row 3: Caps + ASDF + Enter -->
    <div class="kb-row">
      <button class="k wide-15" data-key="CAPSLOCK">Caps</button>
      <button class="k" data-key="A">A</button>
      <button class="k" data-key="S">S</button>
      <button class="k" data-key="D">D</button>
      <button class="k" data-key="F">F</button>
      <button class="k" data-key="G">G</button>
      <button class="k" data-key="H">H</button>
      <button class="k" data-key="J">J</button>
      <button class="k" data-key="K">K</button>
      <button class="k" data-key="L">L</button>
      <button class="k" data-key=";">;</button>
      <button class="k" data-key="'">'</button>
      <button class="k wide-2" data-key="ENTER">Enter</button>
    </div>

    <!-- Row 4: Shift + ZXCV + Up -->
    <div class="kb-row">
      <button class="k mod wide-2" data-mod="LEFTSHIFT">Shift</button>
      <button class="k" data-key="Z">Z</button>
      <button class="k" data-key="X">X</button>
      <button class="k" data-key="C">C</button>
      <button class="k" data-key="V">V</button>
      <button class="k" data-key="B">B</button>
      <button class="k" data-key="N">N</button>
      <button class="k" data-key="M">M</button>
      <button class="k" data-key=",">,</button>
      <button class="k" data-key=".">.</button>
      <button class="k" data-key="/">/</button>
      <button class="k" data-key="UP">↑</button>
      <button class="k mod wide-15" data-mod="RIGHTSHIFT">Shift</button>
    </div>

    <!-- Row 5: Ctrl, Win, Alt, Fn, Space, Arrows -->
    <div class="kb-row">
      <button class="k mod" data-mod="LEFTCTRL">Ctrl</button>
      <button class="k mod" data-mod="LEFTMETA">Win</button>
      <button class="k mod" data-mod="LEFTALT">Alt</button>
      <button class="k mod" data-mod="FN">Fn</button>
      <button class="k space" data-key="SPACE">Space</button>
      <button class="k mod" data-mod="RIGHTALT">AltGr</button>
      <button class="k mod" data-mod="RIGHTCTRL">Ctrl</button>
      <button class="k" data-key="LEFT">←</button>
      <button class="k" data-key="DOWN">↓</button>
      <button class="k" data-key="RIGHT">→</button>
    </div>

    <div id="kb-hint">Tap modifiers (Ctrl, Alt, Win, Shift, Fn) to latch for the next key, or tap again to release.</div>
  </main>
"""

KB_JS = r"""
(() => {
  'use strict';
  const send = window.sendEvent;
  const wrap = document.getElementById('kb-wrap');
  const latched = new Set();
  const activeRepeat = new Map();

  function updateModUI() {
    wrap.querySelectorAll('button.mod').forEach(btn => {
      btn.classList.toggle('latched', latched.has(btn.dataset.mod));
    });
  }

  function releaseAllLatched() {
    if (!latched.size) return;
    for (const mod of latched) {
      send({t: 'ku', key: mod});
    }
    latched.clear();
    updateModUI();
  }

  function stopRepeat(id) {
    const r = activeRepeat.get(id);
    if (!r) return;
    clearTimeout(r.delay);
    clearInterval(r.interval);
    activeRepeat.delete(id);
  }

  wrap.addEventListener('contextmenu', ev => ev.preventDefault());

  wrap.addEventListener('pointerdown', ev => {
    const btn = ev.target.closest('button.k');
    if (!btn) return;
    ev.preventDefault();
    try { btn.setPointerCapture(ev.pointerId); } catch (_) {}

    const mod = btn.dataset.mod;
    if (mod) {
      if (latched.has(mod)) {
        latched.delete(mod);
        send({t: 'ku', key: mod});
      } else {
        latched.add(mod);
        send({t: 'kd', key: mod});
      }
      updateModUI();
      return;
    }

    const key = btn.dataset.key;
    if (!key) return;
    send({t: 'key', key});

    if (latched.size) {
      releaseAllLatched();
      return;
    }

    const entry = {delay: 0, interval: 0};
    activeRepeat.set(ev.pointerId, entry);
    entry.delay = setTimeout(() => {
      entry.interval = setInterval(() => send({t: 'key', key}), 65);
    }, 380);
  });

  for (const evName of ['pointerup', 'pointercancel', 'lostpointercapture']) {
    wrap.addEventListener(evName, ev => stopRepeat(ev.pointerId));
  }
  window.addEventListener('blur', () => {
    for (const id of [...activeRepeat.keys()]) stopRepeat(id);
    releaseAllLatched();
  });
})();
"""

# --------------------------------------------------------------------------- #
# Page 4: Clipboard Sync & File Transfer (/transfer)
# --------------------------------------------------------------------------- #

TRANSFER_CSS = r"""
  body { display: flex; flex-direction: column; overflow-y: auto; }
  #top-bar {
    flex: 0 0 auto;
    padding: max(8px, env(safe-area-inset-top)) 10px 8px;
    display: flex; align-items: center; justify-content: space-between; gap: 6px;
    background: #181818; border-bottom: 1px solid #2d2d2d;
  }
  .nav-group { display: flex; gap: 6px; flex-wrap: wrap; }
  #content {
    flex: 1; padding: 12px; display: flex; flex-direction: column; gap: 12px;
    max-width: 720px; width: 100%; margin: 0 auto;
  }
  .card {
    background: #171717; border: 1px solid #2a2a2a; border-radius: 14px;
    padding: 12px; display: flex; flex-direction: column; gap: 10px;
  }
  .card-title { font-size: 12px; text-transform: uppercase; letter-spacing: 0.06em; color: #9a9a9a; font-weight: 700; }
  textarea {
    width: 100%; min-height: 110px; resize: vertical;
    background: #111; color: #f2f2f2; border: 1px solid #383838; border-radius: 10px;
    padding: 10px; font: 14px -apple-system, BlinkMacSystemFont, sans-serif;
    -webkit-user-select: text; user-select: text;
  }
  .btn-row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  .status-msg { font-size: 12px; color: #8fd3a8; }
  input[type="file"] {
    background: #111; border: 1px solid #383838; border-radius: 10px;
    padding: 8px; color: #ddd; width: 100%;
  }
  progress { width: 100%; height: 10px; border-radius: 6px; overflow: hidden; }
"""

TRANSFER_BODY = r"""
  <header id="top-bar">
    <strong style="font-size:13px;">Clipboard &amp; File Transfer</strong>
    <div class="nav-group">
      <a class="nav-btn" href="/">Touchpad</a>
      <a class="nav-btn" href="/deck">Deck</a>
      <a class="nav-btn" href="/keyboard">Keyboard</a>
    </div>
  </header>

  <main id="content">
    <section class="card">
      <div class="card-title">Two-Way Clipboard Sync</div>
      <textarea id="clip-box" placeholder="Paste or type text here to copy onto your laptop, or fetch your laptop's clipboard..."></textarea>
      <div class="btn-row">
        <button id="clip-send" class="ui-btn" type="button" style="background:#1e2d24;border-color:#365742;color:#a7e3bc;">Send to Laptop Clipboard</button>
        <button id="clip-fetch" class="ui-btn" type="button">Fetch from Laptop</button>
        <button id="clip-copy-phone" class="ui-btn" type="button">Copy Box to Phone</button>
        <button id="clip-clear" class="ui-btn" type="button">Clear</button>
      </div>
      <div id="clip-status" class="status-msg"></div>
    </section>

    <section class="card">
      <div class="card-title">Send Files to Laptop</div>
      <div style="font-size:12px;color:#999;">Saved directly to <code>~/Downloads/remote-web-utilities/</code> on your laptop.</div>
      <input id="file-input" type="file" multiple>
      <div class="btn-row">
        <button id="file-send" class="ui-btn" type="button" style="background:#1e2d24;border-color:#365742;color:#a7e3bc;">Upload Selected Files</button>
      </div>
      <progress id="upload-prog" value="0" max="100" style="display:none;"></progress>
      <div id="file-status" class="status-msg"></div>
    </section>
  </main>
"""

TRANSFER_JS = r"""
(() => {
  'use strict';
  const clipBox = document.getElementById('clip-box');
  const clipStatus = document.getElementById('clip-status');
  const fileInput = document.getElementById('file-input');
  const fileStatus = document.getElementById('file-status');
  const prog = document.getElementById('upload-prog');

  document.getElementById('clip-send').addEventListener('click', async () => {
    clipStatus.textContent = 'Sending...';
    try {
      const res = await fetch('/clipboard', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({text: clipBox.value})
      });
      const data = await res.json();
      clipStatus.textContent = data.message || (res.ok ? 'Copied!' : 'Error');
    } catch (_) {
      clipStatus.textContent = 'Network error sending clipboard.';
    }
  });

  document.getElementById('clip-fetch').addEventListener('click', async () => {
    clipStatus.textContent = 'Fetching...';
    try {
      const res = await fetch('/clipboard', {cache: 'no-store'});
      const data = await res.json();
      if (data.ok) {
        clipBox.value = data.text;
        clipStatus.textContent = 'Fetched from laptop clipboard.';
      } else {
        clipStatus.textContent = data.message || 'Could not read laptop clipboard.';
      }
    } catch (_) {
      clipStatus.textContent = 'Network error fetching clipboard.';
    }
  });

  document.getElementById('clip-copy-phone').addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(clipBox.value);
      clipStatus.textContent = 'Copied to phone clipboard.';
    } catch (_) {
      clipBox.select();
      document.execCommand('copy');
      clipStatus.textContent = 'Selected text — tap Copy on your phone.';
    }
  });

  document.getElementById('clip-clear').addEventListener('click', () => {
    clipBox.value = '';
    clipStatus.textContent = '';
  });

  document.getElementById('file-send').addEventListener('click', async () => {
    const files = fileInput.files;
    if (!files || !files.length) {
      fileStatus.textContent = 'Choose one or more files first.';
      return;
    }
    prog.style.display = 'block';
    prog.value = 0;

    for (let i = 0; i < files.length; i++) {
      const f = files[i];
      fileStatus.textContent = `Uploading (${i + 1}/${files.length}): ${f.name}...`;
      try {
        const res = await fetch('/upload', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/octet-stream',
            'X-Filename': encodeURIComponent(f.name)
          },
          body: f
        });
        const data = await res.json();
        if (!res.ok || !data.ok) {
          fileStatus.textContent = `Failed on ${f.name}: ${data.message || res.status}`;
          return;
        }
        prog.value = Math.round(((i + 1) / files.length) * 100);
      } catch (_) {
        fileStatus.textContent = `Network error uploading ${f.name}.`;
        return;
      }
    }
    fileStatus.textContent = `Uploaded ${files.length} file(s) to laptop!`;
    fileInput.value = '';
  });
})();
"""


def build_page(title: str, css: str, body: str, script: str) -> bytes:
    return (
        '<!doctype html>
<html lang="en">
<head>
'
        + SHARED_HEAD
        + "
<title>" + title + "</title>
<style>" + css + "</style>
</head>
<body>"
        + body
        + "
<script>" + SHARED_JS + script + "</script>
</body>
</html>
"
    ).encode("utf-8")


def render_deck_page() -> bytes:
    macros = load_macros()
    buttons_html = []
    for m in macros:
        lbl = html.escape(m["label"])
        if m["type"] == "nav":
            attr = f'data-nav="{html.escape(m["dir"])}"'
        elif m["type"] == "combo":
            attr = f'data-combo="{html.escape("+".join(m["keys"]))}"'
        else:
            attr = f'data-key="{html.escape(m["key"])}"'
        buttons_html.append(f'<button class="key-btn" type="button" {attr}>{lbl}</button>')
    body = DECK_BODY_TEMPLATE.replace("__MACRO_BUTTONS__", "
          ".join(buttons_html))
    return build_page("Deck &amp; Numpad", DECK_CSS, body, DECK_JS)


PAD_PAGE = build_page("Remote Touchpad", PAD_CSS, PAD_BODY, PAD_JS)
KB_PAGE = build_page("Full Keyboard", KB_CSS, KB_BODY, KB_JS)
TRANSFER_PAGE = build_page("Clipboard &amp; Files", TRANSFER_CSS, TRANSFER_BODY, TRANSFER_JS)

# --------------------------------------------------------------------------- #
# HTTP server
# --------------------------------------------------------------------------- #


def sanitize_filename(raw_name: str) -> str:
    from urllib.parse import unquote
    decoded = os.path.basename(unquote(raw_name)).strip()
    cleaned = re.sub(r"[^\w.\- ()]", "_", decoded)
    return cleaned or f"upload_{int(time.time())}"


class TouchpadServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    injector: Injector
    stats: StatsSampler


class TouchpadHandler(BaseHTTPRequestHandler):
    server_version = "RemoteWebUtilities/5.0"
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True
    timeout = 60
    server: TouchpadServer

    def log_message(self, _format: str, *args: object) -> None:
        pass

    def _send(self, status: int, content_type: str = "text/plain; charset=utf-8",
              body: bytes = b"", close: bool = False) -> None:
        self.send_response(status)
        if status != 204:
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if close:
            self.send_header("Connection", "close")
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _send_json(self, status: int, obj: dict) -> None:
        self._send(status, "application/json; charset=utf-8", json.dumps(obj).encode("utf-8"))

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            self._send(200, "text/html; charset=utf-8", PAD_PAGE)
        elif path in ("/deck", "/shortcuts"):
            # Dynamically re-reads macros.json so edits apply immediately on reload
            self._send(200, "text/html; charset=utf-8", render_deck_page())
        elif path == "/keyboard":
            self._send(200, "text/html; charset=utf-8", KB_PAGE)
        elif path == "/transfer":
            self._send(200, "text/html; charset=utf-8", TRANSFER_PAGE)
        elif path == "/clipboard":
            ok, text = get_clipboard_text()
            self._send_json(200 if ok else 500, {"ok": ok, "text": text if ok else "", "message": "" if ok else text})
        elif path == "/stats":
            self._send(200, "application/json; charset=utf-8", self.server.stats.snapshot())
        elif path == "/favicon.ico":
            self._send(204)
        else:
            self._send(404, body=b"Not found")

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]

        if path == "/clipboard":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 1024 * 1024:
                    raise ValueError("invalid clipboard payload size")
                data = json.loads(self.rfile.read(length))
                text = str(data.get("text", ""))
                ok, msg = set_clipboard_text(text)
                self._send_json(200 if ok else 500, {"ok": ok, "message": msg})
            except (ValueError, TypeError):
                self._send_json(400, {"ok": False, "message": "Bad clipboard request"})
            return

        if path == "/upload":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= MAX_UPLOAD_BYTES:
                    self._send_json(400, {"ok": False, "message": "File is empty or exceeds 500MB limit."})
                    return
                fname = sanitize_filename(self.headers.get("X-Filename", "upload.bin"))
                os.makedirs(UPLOAD_DIR, exist_ok=True)
                dest = os.path.join(UPLOAD_DIR, fname)
                if os.path.exists(dest):
                    stem, ext = os.path.splitext(fname)
                    dest = os.path.join(UPLOAD_DIR, f"{stem}_{int(time.time())}{ext}")

                remaining = length
                with open(dest, "wb") as out:
                    while remaining > 0:
                        chunk = self.rfile.read(min(65536, remaining))
                        if not chunk:
                            break
                        out.write(chunk)
                        remaining -= len(chunk)
                self._send_json(200, {"ok": True, "path": dest})
            except OSError as exc:
                self._send_json(500, {"ok": False, "message": f"Save failed: {exc}"})
            return

        if path != "/ev":
            self._send(404, body=b"Not found", close=True)
            return

        try:
            if not self.headers.get("Content-Type", "").lower().startswith("application/json"):
                raise ValueError("unsupported content type")
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_BODY_BYTES:
                raise ValueError("invalid request size")

            payload = json.loads(self.rfile.read(length))
            events = payload if isinstance(payload, list) else [payload]
            if not events or len(events) > MAX_BATCH or not all(isinstance(ev, dict) for ev in events):
                raise ValueError("invalid event batch")

            self.server.injector.apply(events)

        except (ValueError, TypeError, KeyError):
            self._send(400, body=b"Bad request", close=True)
            return
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
            return
        except OSError:
            self._send(500, body=b"Input device error", close=True)
            return

        self._send(204)


def get_lan_ip() -> str:
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("8.8.8.8", 80))
        return probe.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        probe.close()


def main() -> None:
    if not os.path.exists(MACROS_PATH):
        try:
            os.makedirs(os.path.dirname(os.path.abspath(MACROS_PATH)), exist_ok=True)
            with open(MACROS_PATH, "w", encoding="utf-8") as f:
                json.dump({"macros": DEFAULT_MACROS}, f, indent=2)
        except OSError:
            pass

    sampler = StatsSampler()
    sampler.start()

    with UInput(CAPABILITIES, name="Remote-Web-Touchpad") as ui:
        server = TouchpadServer((HOST, PORT), TouchpadHandler)
        server.injector = Injector(ui)
        server.stats = sampler

        shown_host = get_lan_ip() if HOST in ("0.0.0.0", "") else HOST
        print(f"Open in mobile browser: http://{shown_host}:{PORT}")
        print("Routes: / (Touchpad) | /deck (Macros + Numpad + Mini-Pad) | /keyboard | /transfer")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nStopping remote-web-utilities…")
        finally:
            server.server_close()


if __name__ == "__main__":
    main()
