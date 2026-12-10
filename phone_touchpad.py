#!/usr/bin/env python3
"""Local browser touchpad, keyboard, shortcut deck, numpad, and live stats via evdev."""

from __future__ import annotations

import base64
import getpass
import hashlib
import hmac
import secrets
import json
import os
import re
import sys
import shutil
import socket
import subprocess
import threading
import time
from email.parser import BytesParser
from email.policy import default as email_policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from evdev import UInput, ecodes as e

HOST = os.environ.get("TOUCHPAD_HOST", "0.0.0.0")
PORT = int(os.environ.get("TOUCHPAD_PORT", "8123"))
MAX_BODY_BYTES = 16384
MAX_BATCH = 128
MAX_DELTA = 2000
MAX_TEXT_LEN = 256
MAX_CLIPBOARD_BYTES = 2 * 1024 * 1024
MAX_UPLOAD_BYTES = 64 * 1024 * 1024
MAX_UPLOAD_BODY_BYTES = MAX_UPLOAD_BYTES + 2 * 1024 * 1024
MAX_UPLOAD_FILES = 20
MAX_MACROS = 64
CONFIG_DIR = Path.home() / ".config" / "remote-web-utilities"
MACROS_PATH = CONFIG_DIR / "macros.json"
LEGACY_MACROS_PATH = Path(__file__).resolve().with_name("macros.json")
UPLOAD_DIR = Path.home() / "Downloads" / "remote-web-utilities"
AUTH_USER = os.environ.get("TOUCHPAD_USER", "touchpad")
AUTH_PASSWORD = os.environ.get("TOUCHPAD_PASSWORD", "")
AUTH_PASSWORD_HASH: tuple[bytes, bytes, int] | None = None
AUTH_CONFIG_PATH = Path(os.environ.get(
    "TOUCHPAD_AUTH_FILE", str(Path.home() / ".config" / "remote-web-utilities" / "auth.json")
)).expanduser()
PASSWORD_HASH_ITERATIONS = 600_000
MIN_PASSWORD_LENGTH = 8

TAP_HOLD_S = 0.008      # gap between press and release of a click / key tap
COMBO_HOLD_S = 0.02     # gap between pressing and releasing a key combo
TYPE_KEY_DELAY_S = 0.0  # key press/release SYN_REPORTs already separate keystrokes
INPUT_BATCH_DELAY_MS = 2
WHEEL_NOTCH = 120       # hi-res wheel units per legacy wheel notch
STATS_INTERVAL_S = 2.0
THERMAL_BASE = "/sys/class/thermal"
CPU_ZONE_HINTS = ("cpu", "x86_pkg", "k10temp", "coretemp", "soc")

# --------------------------------------------------------------------------- #
# Input device description
# --------------------------------------------------------------------------- #

KEY_MAP: dict[str, int] = {
    "0": e.KEY_0, "1": e.KEY_1, "2": e.KEY_2, "3": e.KEY_3, "4": e.KEY_4,
    "5": e.KEY_5, "6": e.KEY_6, "7": e.KEY_7, "8": e.KEY_8, "9": e.KEY_9,
    "A": e.KEY_A, "B": e.KEY_B, "C": e.KEY_C, "D": e.KEY_D, "E": e.KEY_E,
    "F": e.KEY_F, "G": e.KEY_G, "H": e.KEY_H, "I": e.KEY_I, "J": e.KEY_J,
    "K": e.KEY_K, "L": e.KEY_L, "M": e.KEY_M, "N": e.KEY_N, "O": e.KEY_O,
    "P": e.KEY_P, "Q": e.KEY_Q, "R": e.KEY_R, "S": e.KEY_S, "T": e.KEY_T,
    "U": e.KEY_U, "V": e.KEY_V, "W": e.KEY_W, "X": e.KEY_X, "Y": e.KEY_Y,
    "Z": e.KEY_Z,
    ".": e.KEY_DOT, ",": e.KEY_COMMA, "/": e.KEY_SLASH, ";": e.KEY_SEMICOLON,
    "'": e.KEY_APOSTROPHE, "[": e.KEY_LEFTBRACE, "]": e.KEY_RIGHTBRACE,
    "\\": e.KEY_BACKSLASH, "`": e.KEY_GRAVE,
    "-": e.KEY_MINUS, "=": e.KEY_EQUAL,
    "ENTER": e.KEY_ENTER, "KPENTER": e.KEY_KPENTER, "BACKSPACE": e.KEY_BACKSPACE,
    "DELETE": e.KEY_DELETE,
    "ESC": e.KEY_ESC, "SPACE": e.KEY_SPACE, "TAB": e.KEY_TAB,
    "LEFT": e.KEY_LEFT, "RIGHT": e.KEY_RIGHT, "UP": e.KEY_UP, "DOWN": e.KEY_DOWN,
    "LEFTALT": e.KEY_LEFTALT, "LEFTCTRL": e.KEY_LEFTCTRL,
    "LEFTSHIFT": e.KEY_LEFTSHIFT, "LEFTMETA": e.KEY_LEFTMETA,
    "RIGHTALT": getattr(e, "KEY_RIGHTALT", e.KEY_LEFTALT),
    "RIGHTCTRL": getattr(e, "KEY_RIGHTCTRL", e.KEY_LEFTCTRL),
    "RIGHTSHIFT": getattr(e, "KEY_RIGHTSHIFT", e.KEY_LEFTSHIFT),
    "CAPSLOCK": e.KEY_CAPSLOCK,
    "HOME": e.KEY_HOME, "END": e.KEY_END,
    "PAGEUP": e.KEY_PAGEUP, "PAGEDOWN": e.KEY_PAGEDOWN,
    "INSERT": e.KEY_INSERT, "PRINT": e.KEY_SYSRQ,
    "GRAVE": e.KEY_GRAVE,
    "FN": getattr(e, "KEY_FN", 0x1d0),
    "PLAYPAUSE": e.KEY_PLAYPAUSE, "VOLUMEDOWN": e.KEY_VOLUMEDOWN, "VOLUMEUP": e.KEY_VOLUMEUP,
    "MUTE": e.KEY_MUTE,
}
for _function_number in range(1, 13):
    KEY_MAP[f"F{_function_number}"] = getattr(e, f"KEY_F{_function_number}")

# Maps single typed characters to (key_code, needs_shift) for standard US QWERTY.
CHAR_MAP: dict[str, tuple[int, bool]] = {
    "a": (e.KEY_A, False), "b": (e.KEY_B, False), "c": (e.KEY_C, False),
    "d": (e.KEY_D, False), "e": (e.KEY_E, False), "f": (e.KEY_F, False),
    "g": (e.KEY_G, False), "h": (e.KEY_H, False), "i": (e.KEY_I, False),
    "j": (e.KEY_J, False), "k": (e.KEY_K, False), "l": (e.KEY_L, False),
    "m": (e.KEY_M, False), "n": (e.KEY_N, False), "o": (e.KEY_O, False),
    "p": (e.KEY_P, False), "q": (e.KEY_Q, False), "r": (e.KEY_R, False),
    "s": (e.KEY_S, False), "t": (e.KEY_T, False), "u": (e.KEY_U, False),
    "v": (e.KEY_V, False), "w": (e.KEY_W, False), "x": (e.KEY_X, False),
    "y": (e.KEY_Y, False), "z": (e.KEY_Z, False),
    "A": (e.KEY_A, True),  "B": (e.KEY_B, True),  "C": (e.KEY_C, True),
    "D": (e.KEY_D, True),  "E": (e.KEY_E, True),  "F": (e.KEY_F, True),
    "G": (e.KEY_G, True),  "H": (e.KEY_H, True),  "I": (e.KEY_I, True),
    "J": (e.KEY_J, True),  "K": (e.KEY_K, True),  "L": (e.KEY_L, True),
    "M": (e.KEY_M, True),  "N": (e.KEY_N, True),  "O": (e.KEY_O, True),
    "P": (e.KEY_P, True),  "Q": (e.KEY_Q, True),  "R": (e.KEY_R, True),
    "S": (e.KEY_S, True),  "T": (e.KEY_T, True),  "U": (e.KEY_U, True),
    "V": (e.KEY_V, True),  "W": (e.KEY_W, True),  "X": (e.KEY_X, True),
    "Y": (e.KEY_Y, True),  "Z": (e.KEY_Z, True),
    "1": (e.KEY_1, False), "2": (e.KEY_2, False), "3": (e.KEY_3, False),
    "4": (e.KEY_4, False), "5": (e.KEY_5, False), "6": (e.KEY_6, False),
    "7": (e.KEY_7, False), "8": (e.KEY_8, False), "9": (e.KEY_9, False),
    "0": (e.KEY_0, False),
    "!": (e.KEY_1, True),  "@": (e.KEY_2, True),  "#": (e.KEY_3, True),
    "$": (e.KEY_4, True),  "%": (e.KEY_5, True),  "^": (e.KEY_6, True),
    "&": (e.KEY_7, True),  "*": (e.KEY_8, True),  "(": (e.KEY_9, True),
    ")": (e.KEY_0, True),
    "-": (e.KEY_MINUS, False),      "_": (e.KEY_MINUS, True),
    "=": (e.KEY_EQUAL, False),      "+": (e.KEY_EQUAL, True),
    "[": (e.KEY_LEFTBRACE, False),  "{": (e.KEY_LEFTBRACE, True),
    "]": (e.KEY_RIGHTBRACE, False), "}": (e.KEY_RIGHTBRACE, True),
    "\\": (e.KEY_BACKSLASH, False), "|": (e.KEY_BACKSLASH, True),
    ";": (e.KEY_SEMICOLON, False),  ":": (e.KEY_SEMICOLON, True),
    "'": (e.KEY_APOSTROPHE, False), '"': (e.KEY_APOSTROPHE, True),
    "`": (e.KEY_GRAVE, False),      "~": (e.KEY_GRAVE, True),
    ",": (e.KEY_COMMA, False),      "<": (e.KEY_COMMA, True),
    ".": (e.KEY_DOT, False),        ">": (e.KEY_DOT, True),
    "/": (e.KEY_SLASH, False),      "?": (e.KEY_SLASH, True),
    " ": (e.KEY_SPACE, False),
    "\n": (e.KEY_ENTER, False),
    "\r": (e.KEY_ENTER, False),
    "\t": (e.KEY_TAB, False),
}

# High-resolution wheel gives smooth scrolling on modern libinput stacks.
HIRES_V = getattr(e, "REL_WHEEL_HI_RES", None)
HIRES_H = getattr(e, "REL_HWHEEL_HI_RES", None)
HAS_HIRES = HIRES_V is not None and HIRES_H is not None

_REL_CAPS = [e.REL_X, e.REL_Y, e.REL_WHEEL, e.REL_HWHEEL]
if HAS_HIRES:
    _REL_CAPS += [HIRES_V, HIRES_H]

# Derived from KEY_MAP and CHAR_MAP so the capability list can never drift out of sync.
CAPABILITIES = {
    e.EV_REL: _REL_CAPS,
    e.EV_KEY: sorted({
        e.BTN_LEFT, e.BTN_RIGHT, e.BTN_SIDE, e.BTN_EXTRA,
        *KEY_MAP.values(),
        *(code for code, _ in CHAR_MAP.values()),
    }),
}

WHEEL_AXES = {
    "x": (e.REL_HWHEEL, HIRES_H if HAS_HIRES else None),
    "y": (e.REL_WHEEL, HIRES_V if HAS_HIRES else None),
}


def clamp_delta(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("movement must be numeric")
    return max(-MAX_DELTA, min(MAX_DELTA, int(round(value))))


class Injector:
    """Turns decoded browser events into evdev events. Thread-safe."""

    def __init__(self, ui: UInput) -> None:
        self.ui = ui
        self.lock = threading.Lock()
        self._wheel_rem = {"x": 0, "y": 0}
        self._handlers = {
            "m": self._move,
            "s": self._scroll,
            "zoom": self._zoom,
            "d": self._button_down,
            "u": self._button_up,
            "c": self._click,
            "nav": self._nav,
            "key": self._key,
            "combo": self._combo,
            "type": self._type_text,
        }

    def apply(self, events: list[dict]) -> None:
        with self.lock:
            for ev in events:
                handler = self._handlers.get(ev.get("t"))
                if handler is None:
                    raise ValueError("unknown event")
                handler(ev)

    # -- primitives: every press / release gets its OWN SYN_REPORT ---------- #
    # Writing press+release before a single SYN makes the consumer see no
    # state change, so the click is silently dropped.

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

    # -- handlers ----------------------------------------------------------- #

    def _move(self, ev: dict) -> None:
        dx, dy = clamp_delta(ev.get("dx")), clamp_delta(ev.get("dy"))
        if not (dx or dy):
            return
        if dx:
            self.ui.write(e.EV_REL, e.REL_X, dx)
        if dy:
            self.ui.write(e.EV_REL, e.REL_Y, dy)
        self.ui.syn()

    def _wheel(self, axis: str, value: int) -> None:
        """`value` is in hi-res units (120 == one notch)."""
        if not value:
            return
        legacy, hires = WHEEL_AXES[axis]
        if hires is not None:
            self.ui.write(e.EV_REL, hires, value)
        total = self._wheel_rem[axis] + value
        notches = int(total / WHEEL_NOTCH)  # truncates toward zero
        self._wheel_rem[axis] = total - notches * WHEEL_NOTCH
        if notches:
            self.ui.write(e.EV_REL, legacy, notches)

    def _scroll(self, ev: dict) -> None:
        self._wheel("x", clamp_delta(ev.get("dx")))
        self._wheel("y", clamp_delta(ev.get("dy")))
        self.ui.syn()

    def _zoom(self, ev: dict) -> None:
        """Ctrl + high-resolution wheel, used by the two-finger pinch gesture."""
        amount = clamp_delta(ev.get("dy"))
        if not amount:
            return
        self._press(e.KEY_LEFTCTRL)
        self._wheel("y", amount)
        self.ui.syn()
        time.sleep(TAP_HOLD_S)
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

    def _combo(self, ev: dict) -> None:
        raw = ev.get("keys")
        if not isinstance(raw, list) or not 0 < len(raw) <= 8:
            raise ValueError("invalid combo")
        codes = [KEY_MAP.get(str(k).upper()) for k in raw]
        if any(c is None for c in codes):
            raise ValueError("unknown combo key")
        for c in codes:
            self._press(c)
        time.sleep(COMBO_HOLD_S)
        for c in reversed(codes):
            self._release(c)

    def _type_text(self, ev: dict) -> None:
        text = ev.get("text")
        if not isinstance(text, str) or not text or len(text) > MAX_TEXT_LEN:
            raise ValueError("invalid text")
        # Each press/release is separated by SYN_REPORT, so sleeping between
        # characters is unnecessary and makes longer text feel painfully slow.
        for ch in text:
            mapped = CHAR_MAP.get(ch)
            if mapped is None:
                continue
            code, shifted = mapped
            if shifted:
                self._press(e.KEY_LEFTSHIFT)
            self._press(code)
            self._release(code)
            if shifted:
                self._release(e.KEY_LEFTSHIFT)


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
        self._update()  # primes the CPU counters; first CPU value is null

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
                "clock_mhz": self._cpu_mhz(),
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
        total = sum(nums[:8])  # guest columns are already counted in user/nice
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

    @staticmethod
    def _cpu_mhz() -> int | None:
        for path in (
            "/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq",
            "/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_cur_freq",
        ):
            try:
                value = int(_read_text(path))
                if value > 0:
                    return round(value / 1000)
            except (OSError, ValueError):
                pass
        try:
            with open("/proc/cpuinfo", "r", encoding="utf-8") as f:
                for line in f:
                    if line.lower().startswith("cpu mhz"):
                        return round(float(line.partition(":")[2].strip()))
        except (OSError, ValueError):
            pass
        return None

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
    white-space: nowrap; touch-action: manipulation;
  }
  a.nav-btn:active, button.ui-btn:active { background: #3b3b3b; }
</style>"""

# Single ordered, batched, coalescing sender shared by every page.
# Keep requests ordered; movement bursts are coalesced before transmission.
# The 2 ms flush target avoids adding a visible input delay.
SHARED_JS = r"""
window.sendEvent = (() => {
  'use strict';
  const MAX_BATCH = 100;
  const TIMEOUT_MS = 2500;
  const BATCH_DELAY_MS = 2;
  let queue = [];
  let inflight = false;
  let scheduled = false;

  function coalesce(list) {
    const out = [];
    for (const ev of list) {
      const last = out[out.length - 1];
      if (last && last.t === ev.t && (ev.t === 'm' || ev.t === 's')) {
        last.dx += ev.dx;
        last.dy += ev.dy;
      } else {
        out.push({...ev});
      }
    }
    return out;
  }

  function schedule() {
    if (scheduled || inflight || !queue.length) return;
    scheduled = true;
    setTimeout(() => {
      scheduled = false;
      pump();
    }, BATCH_DELAY_MS);
  }

  async function pump() {
    if (inflight || !queue.length) return;
    inflight = true;
    queue = coalesce(queue);
    const batch = queue.splice(0, MAX_BATCH);
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), TIMEOUT_MS);
    try {
      const response = await fetch('/ev', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(batch),
        cache: 'no-store',
        signal: ctl.signal
      });
      if (!response.ok) throw new Error('Input request failed');
    } catch (_) {
      // Keep the UI responsive; a later input event will retry queued events.
    } finally {
      clearTimeout(timer);
      inflight = false;
      schedule();
    }
  }

  return ev => {
    queue.push(ev);
    schedule();
  };
})();

document.addEventListener('gesturestart', ev => ev.preventDefault());
"""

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
  #hint { max-width: 360px; line-height: 1.65; pointer-events: none; }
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
       <span id="stat-clock">Clock -- MHz</span>
      </div>
    </div>
    <div class="bar-group">
      <span id="status">Awake: ?</span>
      <button id="wake" class="ui-btn" type="button">Keep awake</button>
      <a class="nav-btn" href="/deck">Deck</a>
      <a class="nav-btn" href="/keyboard">Keyboard</a>
      <a class="nav-btn" href="/transfer">Transfer</a>
    </div>
  </header>

  <main id="pad" aria-label="Touchpad">
    <div id="hint">
      <strong>1 finger</strong>: move pointer / tap to click<br>
      <strong>2 fingers</strong>: high-resolution scroll &nbsp;|&nbsp; <strong>pinch</strong>: zoom<br>
      <strong>2-finger tap</strong>: right-click &nbsp;|&nbsp; <strong>2-finger swipe L/R</strong>: back / forward<br>
      <strong>Tap, then tap-and-hold + move</strong>: select characters
    </div>
  </main>
"""

PAD_JS = r"""
(() => {
  'use strict';

  const send = window.sendEvent;

  const CFG = {
    guardTop: 16,
    guardSide: 24,
    moveSlop: 8,            // px of travel before a touch stops counting as a tap
    tapMaxMs: 400,
    doubleTapMs: 420,
    clickDelayMs: 430,
    pointerGain: 1.35,
    scrollUnitsPerPx: 17,   // hi-res wheel units per px (120 units = 1 notch)
    naturalScroll: true,    // false = traditional (content follows the wheel)
    navDistance: 105,
    axisRatio: 1.45,
    pinchSlop: 7,
    zoomUnitsPerPx: 22,
  };

  const $ = id => document.getElementById(id);
  const pad = $('pad');
  const status = $('status');
  const clockTime = $('clock-time');
  const clockDate = $('clock-date');

  let g = null;           // active gesture
  let pendingClickTimer = 0;
  let pendingClickAt = 0;
  let holding = false;
  let remX = 0, remY = 0; // sub-pixel pointer remainders
  let scrX = 0, scrY = 0; // sub-unit scroll remainders

  // ---- clock & stats ------------------------------------------------------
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
          $('stat-clock').textContent = s.clock_mhz != null ? `Clock ${s.clock_mhz} MHz` : 'Clock N/A';
        }
      } catch (_) {}
    }
    setTimeout(pollStats, 2000);
  }

  tickClock();
  pollStats();

  // ---- keep awake ---------------------------------------------------------
  let wakeLock = null;
  let wakePending = false;
  let wakeWanted = false;

  async function keepAwake() {
    wakeWanted = true;
    if (!('wakeLock' in navigator)) {
      status.textContent = 'Wake Lock unavailable';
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
      status.textContent = 'Wake Lock unavailable';
    } finally {
      wakePending = false;
    }
  }

  $('wake').addEventListener('click', keepAwake);
  document.addEventListener('touchstart', keepAwake, {passive: true});
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') {
      if (wakeWanted) keepAwake();
    } else {
      releaseHold();
    }
  });
  window.addEventListener('pagehide', () => releaseHold());
  window.addEventListener('resize', () => { g = null; });
  window.addEventListener('orientationchange', () => { g = null; });

  // ---- touch helpers ------------------------------------------------------
  function centroid(touches) {
    let x = 0, y = 0;
    for (const t of touches) { x += t.clientX; y += t.clientY; }
    return {x: x / touches.length, y: y / touches.length};
  }

  function fingerDistance(touches) {
    if (!touches || touches.length < 2) return 0;
    return Math.hypot(touches[0].clientX - touches[1].clientX,
                      touches[0].clientY - touches[1].clientY);
  }

  function safeStart(p) {
    return p.y >= CFG.guardTop &&
           p.x >= CFG.guardSide &&
           p.x <= window.innerWidth - CFG.guardSide;
  }

  // Finger count changed: the centroid jumps, so re-anchor the gesture to it.
  function rebase(p, count, touches) {
    g.count = count;
    g.startX = g.lastX = p.x;
    g.startY = g.lastY = p.y;
    g.axis = null;
    g.pinching = false;
    g.startDistance = g.lastDistance = count === 2 ? fingerDistance(touches) : 0;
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

  // ---- touch handlers -----------------------------------------------------
  pad.addEventListener('touchstart', ev => {
    const n = ev.touches.length;
    if (!n) return;
    const p = centroid(ev.touches);

    if (!g) {
      if (!safeStart(p)) return;
      const now = performance.now();
      g = {
        count: n, maxFingers: n,
        startX: p.x, startY: p.y, lastX: p.x, lastY: p.y,
        axis: null, navDone: false, moved: false, startedAt: now,
        pinching: false,
        startDistance: n === 2 ? fingerDistance(ev.touches) : 0,
        lastDistance: n === 2 ? fingerDistance(ev.touches) : 0,
        zoomRemainder: 0
      };
      remX = remY = scrX = scrY = 0;

      // Convert the second tap into one held mouse press. No double-click
      // reaches the computer, so dragging selects characters, not a word.
      if (n === 1 && pendingClickTimer &&
          now - pendingClickAt < CFG.doubleTapMs) {
        cancelPendingClick();
        pendingClickAt = 0;
        holding = true;
        send({t: 'd', b: 'l'});
      }
    } else {
      g.maxFingers = Math.max(g.maxFingers, n);
      rebase(p, n, ev.touches);
      if (n >= 2) releaseHold();
    }
  }, {passive: true});

  pad.addEventListener('touchmove', ev => {
    if (!g) return;
    if (ev.cancelable) ev.preventDefault();

    const n = ev.touches.length;
    const p = centroid(ev.touches);
    if (n !== g.count) { rebase(p, n, ev.touches); return; }

    const totX = p.x - g.startX;
    const totY = p.y - g.startY;

    // A change in the distance between two fingers is a pinch, not scrolling.
    if (n === 2) {
      const distance = fingerDistance(ev.touches);
      const distanceDelta = distance - g.lastDistance;
      g.lastDistance = distance;
      if (!g.pinching && Math.abs(distance - g.startDistance) >= CFG.pinchSlop) {
        g.pinching = true;
      }
      if (g.pinching) {
        g.moved = true;
        const zoom = distanceDelta * CFG.zoomUnitsPerPx + g.zoomRemainder;
        const units = Math.trunc(zoom);
        g.zoomRemainder = zoom - units;
        if (units) send({t: 'zoom', dy: units});
        return;
      }
    }
    if (!g.moved) {
      if (Math.hypot(totX, totY) < CFG.moveSlop) return;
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

    const ax = Math.abs(totX), ay = Math.abs(totY);
    if (!g.axis) {
      g.axis = ax > ay * CFG.axisRatio ? 'horizontal'
             : ay > ax * CFG.axisRatio ? 'vertical' : 'mixed';
    }
    if (g.axis === 'horizontal') {
      if (!g.navDone && ax >= CFG.navDistance) {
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
  }, {passive: false});

  function finish() {
    if (!g) return;
    const now = performance.now();
    const tap = !g.moved && now - g.startedAt < CFG.tapMaxMs;

    if (holding) {
      // End the single-click drag. This selects text character by character.
      releaseHold();
      pendingClickAt = 0;
    } else if (tap && g.maxFingers >= 2) {
      cancelPendingClick();
      pendingClickAt = 0;
      send({t: 'c', b: 'r'});
    } else if (tap) {
      // Defer click so a quick second touch can become a drag instead.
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
    else rebase(centroid(ev.touches), ev.touches.length, ev.touches);
  }, {passive: true});

  pad.addEventListener('touchcancel', () => {
    releaseHold();
    g = null;
    cancelPendingClick();
    pendingClickAt = 0;
  }, {passive: true});

  keepAwake();
})();
"""

DECK_CSS = r"""
  body { display: flex; flex-direction: column; }
  #top-bar {
    flex: 0 0 auto; padding: max(8px, env(safe-area-inset-top)) 10px 8px;
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px;
    background: #181818; border-bottom: 1px solid #2d2d2d;
  }
  #workspace {
    flex: 1; min-height: 0; display: grid; grid-template-columns: 1fr;
    grid-template-rows: auto auto auto auto; gap: 10px; padding: 10px;
    overflow-y: auto; -webkit-overflow-scrolling: touch;
  }
  @media (orientation: landscape) and (min-width: 700px) {
    #workspace { grid-template-columns: 1.1fr 1fr; grid-template-rows: auto auto auto; }
    .wide { grid-column: 1 / -1; }
  }
  .panel { background: #171717; border: 1px solid #2a2a2a; border-radius: 14px;
    padding: 10px; display: flex; flex-direction: column; gap: 8px; min-width: 0; }
  .panel-title { font-size: 11px; text-transform: uppercase; letter-spacing: .06em; color: #8c8c8c; }
  .kb-row { display: flex; gap: 8px; align-items: stretch; }
  #kb-input, textarea, .transfer-text {
    width: 100%; min-width: 0; border: 1px solid #3c3c3c; border-radius: 11px;
    background: #111; color: #f5f5f5; font: inherit; font-size: 14px; padding: 10px 12px; outline: none;
    -webkit-user-select: text; user-select: text;
  }
  #kb-input:focus, textarea:focus, .transfer-text:focus { border-color: #5b9b73; }
  textarea { min-height: 120px; resize: vertical; font-family: ui-monospace, SFMono-Regular, monospace; font-size: 12px; }
  .macro-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
  .num-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 8px; }
  button.key-btn {
    border: 1px solid #383838; border-radius: 11px; background: #222; color: #f2f2f2;
    font-family: inherit; font-size: 14px; font-weight: 600; line-height: 1.2;
    min-height: 44px; min-width: 0; padding: 8px 6px; touch-action: none;
  }
  button.key-btn.accent { background: #1e2d24; border-color: #365742; color: #a7e3bc; }
  button.key-btn.active-mod { background: #37543f; border-color: #80b991; color: #fff; }
  button.key-btn:active { background: #3a3a3a; transform: scale(.98); }
  #quick-pad { height: 150px; min-height: 120px; border: 1px dashed #555; border-radius: 12px;
    background: radial-gradient(ellipse at center, #202020, #121212); display: flex;
    align-items: center; justify-content: center; color: #888; touch-action: none; }
  .muted { color: #929292; font-size: 12px; line-height: 1.45; }
  .status { min-height: 18px; color: #9ec5ab; font-size: 12px; overflow-wrap: anywhere; }
  .action-row { display: flex; flex-wrap: wrap; gap: 8px; }
  input[type=file] { max-width: 100%; color: #bbb; }
"""

DECK_BODY = r"""
  <header id="top-bar">
    <strong style="font-size:13px;">Shortcut Deck &amp; Numpad</strong>
    <nav class="bar-group">
      <a class="nav-btn" href="/">Touchpad</a>
      <a class="nav-btn" href="/keyboard">Keyboard</a>
      <a class="nav-btn" href="/transfer">Transfer</a>
    </nav>
  </header>
  <main id="workspace">
    <section class="panel">
      <div class="panel-title">Type text</div>
      <div class="kb-row">
        <input id="kb-input" type="text" autocomplete="off" autocorrect="off" autocapitalize="off"
               spellcheck="false" placeholder="Type text, then tap Send…">
        <button id="kb-send" class="key-btn accent" type="button">Send</button>
      </div>
    </section>
    <section class="panel">
      <div class="panel-title">Macros · loaded from macros.json</div>
      <div id="macro-grid" class="macro-grid"><span class="muted">Loading macros…</span></div>
      <details>
        <summary class="muted">Edit macro configuration (JSON)</summary>
        <textarea id="macro-editor" autocapitalize="off" spellcheck="false"></textarea>
        <div class="action-row">
          <button id="macro-save" class="key-btn accent" type="button">Save macros</button>
          <button id="macro-reload" class="key-btn" type="button">Reload</button>
        </div>
        <div id="macro-status" class="status" aria-live="polite"></div>
      </details>
    </section>
    <section class="panel">
      <div class="panel-title">Numpad · hold a key to repeat</div>
      <div id="num-grid" class="num-grid">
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
        <button class="key-btn" type="button" data-key="0" style="grid-column:span 2;">0</button>
        <button class="key-btn" type="button" data-key=".">.</button>
        <button class="key-btn" type="button" data-key="ESC">Esc</button>
      </div>
    </section>
    <section class="panel">
      <div class="panel-title">Quick touchpad</div>
      <div id="quick-pad" role="application" aria-label="Quick touchpad">Move · tap to click · two fingers to scroll</div>
      <div class="muted">A compact pointer area for small adjustments without leaving the deck.</div>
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
  const kbInput = document.getElementById('kb-input');
  const macroGrid = document.getElementById('macro-grid');
  const macroEditor = document.getElementById('macro-editor');
  const active = new Map();

  function submitTypedText() {
    const text = kbInput.value;
    if (!text) return;
    send({t: 'type', text});
    kbInput.value = '';
  }
  document.getElementById('kb-send').addEventListener('click', submitTypedText);
  kbInput.addEventListener('keydown', ev => {
    if (ev.key === 'Enter') { ev.preventDefault(); submitTypedText(); }
  });

  function trigger(btn) {
    const d = btn.dataset;
    if (d.nav) send({t: 'nav', dir: d.nav});
    else if (d.combo) send({t: 'combo', keys: d.combo.split('+')});
    else if (d.type) send({t: 'type', text: d.type});
    else if (d.key) send({t: 'key', key: d.key});
  }

  function stop(id) {
    const a = active.get(id);
    if (!a) return;
    clearTimeout(a.delay);
    clearInterval(a.repeat);
    active.delete(id);
  }
  function stopAll() { for (const id of [...active.keys()]) stop(id); }
  workspace.addEventListener('contextmenu', ev => ev.preventDefault());
  workspace.addEventListener('pointerdown', ev => {
    const btn = ev.target.closest('button.key-btn');
    if (!btn || btn.id === 'kb-send' || active.has(ev.pointerId)) return;
    ev.preventDefault();
    try { btn.setPointerCapture(ev.pointerId); } catch (_) {}
    trigger(btn);
    const a = {delay: 0, repeat: 0};
    active.set(ev.pointerId, a);
    if (btn.dataset.key && btn.dataset.repeat !== 'false' && btn.closest('#num-grid')) {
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

  function renderMacros(macros) {
    macroGrid.replaceChildren();
    for (const macro of macros) {
      const btn = document.createElement('button');
      btn.type = 'button'; btn.className = 'key-btn'; btn.textContent = macro.label;
      if (macro.action === 'key') { btn.dataset.key = macro.key; btn.dataset.repeat = 'false'; }
      if (macro.action === 'combo') { btn.dataset.combo = macro.keys.join('+'); }
      if (macro.action === 'nav') { btn.dataset.nav = macro.dir; }
      if (macro.action === 'type') { btn.dataset.type = macro.text; }
      macroGrid.appendChild(btn);
    }
  }
  async function loadMacros() {
    const status = document.getElementById('macro-status');
    try {
      const response = await fetch('/api/macros', {cache: 'no-store'});
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || 'Could not load macros');
      macroEditor.value = JSON.stringify(data, null, 2);
      renderMacros(data);
      status.textContent = `${data.length} macros loaded.`;
    } catch (error) { status.textContent = error.message; }
  }
  document.getElementById('macro-save').addEventListener('click', async () => {
    const status = document.getElementById('macro-status');
    try {
      const parsed = JSON.parse(macroEditor.value);
      const response = await fetch('/api/macros', {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(parsed)
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || 'Could not save macros');
      renderMacros(data); macroEditor.value = JSON.stringify(data, null, 2);
      status.textContent = 'Saved to macros.json.';
    } catch (error) { status.textContent = error.message; }
  });
  document.getElementById('macro-reload').addEventListener('click', loadMacros);
  loadMacros();

  // Compact touchpad: one finger moves/clicks, two fingers scroll.
  const quickPad = document.getElementById('quick-pad');
  let q = null, qRemX = 0, qRemY = 0, qScrX = 0, qScrY = 0;
  const qCentroid = ts => {
    let x = 0, y = 0; for (const t of ts) { x += t.clientX; y += t.clientY; }
    return {x: x / ts.length, y: y / ts.length};
  };
  quickPad.addEventListener('touchstart', ev => {
    ev.preventDefault();
    const p = qCentroid(ev.touches);
    q = {count: ev.touches.length, x: p.x, y: p.y, startX: p.x, startY: p.y,
         moved: false, started: performance.now()};
  }, {passive: false});
  quickPad.addEventListener('touchmove', ev => {
    ev.preventDefault(); if (!q) return;
    if (ev.touches.length !== q.count) {
      const p = qCentroid(ev.touches); q.count = ev.touches.length;
      q.x = q.startX = p.x; q.y = q.startY = p.y; q.moved = true; return;
    }
    const p = qCentroid(ev.touches), dx = p.x - q.x, dy = p.y - q.y;
    q.x = p.x; q.y = p.y;
    if (Math.hypot(p.x - q.startX, p.y - q.startY) > 7) q.moved = true;
    if (q.count === 1) {
      const fx = dx * 1.4 + qRemX, fy = dy * 1.4 + qRemY;
      const ix = Math.trunc(fx), iy = Math.trunc(fy); qRemX = fx - ix; qRemY = fy - iy;
      if (ix || iy) send({t: 'm', dx: ix, dy: iy});
    } else if (q.count === 2) {
      qScrX += -dx * 17; qScrY += -dy * 17;
      const sx = Math.trunc(qScrX), sy = Math.trunc(qScrY);
      qScrX -= sx; qScrY -= sy;
      if (sx || sy) send({t: 's', dx: sx, dy: sy});
    }
  }, {passive: false});
  quickPad.addEventListener('touchend', ev => {
    if (!q) return;
    if (!ev.touches.length) {
      if (!q.moved && performance.now() - q.started < 400) {
        send({t: 'c', b: q.count >= 2 ? 'r' : 'l'});
      }
      q = null;
    } else {
      const p = qCentroid(ev.touches); q.count = ev.touches.length;
      q.x = q.startX = p.x; q.y = q.startY = p.y; q.moved = true;
    }
  }, {passive: false});
  quickPad.addEventListener('touchcancel', () => { q = null; }, {passive: true});
  quickPad.addEventListener('contextmenu', ev => ev.preventDefault());
})();
"""

KEYBOARD_CSS = DECK_CSS + r"""
  #keyboard-workspace { flex: 1; min-height: 0; overflow: auto; padding: 10px;
    display: flex; flex-direction: column; gap: 8px; -webkit-overflow-scrolling: touch; }
  .key-row { display: flex; gap: 5px; min-width: 720px; }
  .key-row button { flex: 1; min-width: 0; min-height: 47px; padding: 7px 3px; font-size: 12px; }
  .key-row .wide-key { flex: 1.7; }
  .key-row .space-key { flex: 5; }
  #modifier-note { color: #a7e3bc; min-height: 18px; font-size: 12px; }
"""

KEYBOARD_BODY = r"""
  <header id="top-bar">
    <strong style="font-size:13px;">Full QWERTY Keyboard</strong>
    <nav class="bar-group"><a class="nav-btn" href="/">Touchpad</a><a class="nav-btn" href="/deck">Deck</a><a class="nav-btn" href="/transfer">Transfer</a></nav>
  </header>
  <main id="keyboard-workspace" aria-label="Full keyboard">
    <div id="modifier-note">Tap Ctrl, Alt, Win, Shift, Fn or AltGr to latch it for the next key.</div>
    <div class="key-row">
      <button class="key-btn" data-key="ESC">Esc</button>
      <button class="key-btn" data-key="F1">F1</button><button class="key-btn" data-key="F2">F2</button>
      <button class="key-btn" data-key="F3">F3</button><button class="key-btn" data-key="F4">F4</button>
      <button class="key-btn" data-key="F5">F5</button><button class="key-btn" data-key="F6">F6</button>
      <button class="key-btn" data-key="F7">F7</button><button class="key-btn" data-key="F8">F8</button>
      <button class="key-btn" data-key="F9">F9</button><button class="key-btn" data-key="F10">F10</button>
      <button class="key-btn" data-key="F11">F11</button><button class="key-btn" data-key="F12">F12</button>
      <button class="key-btn" data-key="DELETE">Del</button>
    </div>
    <div class="key-row">
      <button class="key-btn" data-key="GRAVE">`</button><button class="key-btn" data-key="1">1</button>
      <button class="key-btn" data-key="2">2</button><button class="key-btn" data-key="3">3</button>
      <button class="key-btn" data-key="4">4</button><button class="key-btn" data-key="5">5</button>
      <button class="key-btn" data-key="6">6</button><button class="key-btn" data-key="7">7</button>
      <button class="key-btn" data-key="8">8</button><button class="key-btn" data-key="9">9</button>
      <button class="key-btn" data-key="0">0</button><button class="key-btn" data-key="-">-</button>
      <button class="key-btn" data-key="=">=</button><button class="key-btn wide-key" data-key="BACKSPACE">Backspace</button>
    </div>
    <div class="key-row">
      <button class="key-btn wide-key" data-key="TAB">Tab</button>
      <button class="key-btn" data-key="Q">Q</button><button class="key-btn" data-key="W">W</button>
      <button class="key-btn" data-key="E">E</button><button class="key-btn" data-key="R">R</button>
      <button class="key-btn" data-key="T">T</button><button class="key-btn" data-key="Y">Y</button>
      <button class="key-btn" data-key="U">U</button><button class="key-btn" data-key="I">I</button>
      <button class="key-btn" data-key="O">O</button><button class="key-btn" data-key="P">P</button>
      <button class="key-btn" data-key="[">[</button><button class="key-btn" data-key="]">]</button>
      <button class="key-btn" data-key="&#92;">\</button>
    </div>
    <div class="key-row">
      <button class="key-btn wide-key" data-key="CAPSLOCK">Caps</button>
      <button class="key-btn" data-key="A">A</button><button class="key-btn" data-key="S">S</button>
      <button class="key-btn" data-key="D">D</button><button class="key-btn" data-key="F">F</button>
      <button class="key-btn" data-key="G">G</button><button class="key-btn" data-key="H">H</button>
      <button class="key-btn" data-key="J">J</button><button class="key-btn" data-key="K">K</button>
      <button class="key-btn" data-key="L">L</button><button class="key-btn" data-key=";">;</button>
      <button class="key-btn" data-key="'">'</button><button class="key-btn wide-key" data-key="ENTER">Enter</button>
    </div>
    <div class="key-row">
      <button class="key-btn wide-key" data-modifier="LEFTSHIFT">Shift</button>
      <button class="key-btn" data-key="Z">Z</button><button class="key-btn" data-key="X">X</button>
      <button class="key-btn" data-key="C">C</button><button class="key-btn" data-key="V">V</button>
      <button class="key-btn" data-key="B">B</button><button class="key-btn" data-key="N">N</button>
      <button class="key-btn" data-key="M">M</button><button class="key-btn" data-key=",">,</button>
      <button class="key-btn" data-key=".">.</button><button class="key-btn" data-key="/">/</button>
      <button class="key-btn wide-key" data-modifier="RIGHTSHIFT">Shift</button>
    </div>
    <div class="key-row">
      <button class="key-btn" data-modifier="LEFTCTRL">Ctrl</button>
      <button class="key-btn" data-modifier="LEFTMETA">Win</button>
      <button class="key-btn" data-modifier="LEFTALT">Alt</button>
      <button class="key-btn" data-modifier="FN">Fn</button>
      <button class="key-btn space-key" data-key="SPACE">Space</button>
      <button class="key-btn" data-modifier="RIGHTALT">AltGr</button>
      <button class="key-btn" data-key="LEFT">←</button>
      <button class="key-btn" data-key="DOWN">↓</button>
      <button class="key-btn" data-key="UP">↑</button>
      <button class="key-btn" data-key="RIGHT">→</button>
    </div>
    <div class="key-row">
      <button class="key-btn" data-key="HOME">Home</button><button class="key-btn" data-key="END">End</button>
      <button class="key-btn" data-key="PAGEUP">PgUp</button><button class="key-btn" data-key="PAGEDOWN">PgDn</button>
      <button class="key-btn" data-key="INSERT">Ins</button><button class="key-btn" data-key="PRINT">PrtSc</button>
    </div>
  </main>
"""

KEYBOARD_JS = r"""
(() => {
  'use strict';
  const workspace = document.getElementById('keyboard-workspace');
  const note = document.getElementById('modifier-note');
  const modifiers = new Set();
  const labels = {LEFTCTRL:'Ctrl', LEFTALT:'Alt', LEFTMETA:'Win', LEFTSHIFT:'Shift',
                  RIGHTSHIFT:'Right Shift', RIGHTALT:'AltGr', FN:'Fn'};
  function updateModifiers() {
    workspace.querySelectorAll('[data-modifier]').forEach(btn => {
      btn.classList.toggle('active-mod', modifiers.has(btn.dataset.modifier));
    });
    note.textContent = modifiers.size
      ? `Latched: ${[...modifiers].map(k => labels[k] || k).join(' + ')} · tap a key to use them`
      : 'Tap Ctrl, Alt, Win, Shift, Fn or AltGr to latch it for the next key.';
  }
  workspace.addEventListener('contextmenu', ev => ev.preventDefault());
  workspace.addEventListener('pointerdown', ev => {
    const btn = ev.target.closest('button[data-key], button[data-modifier]');
    if (!btn) return;
    ev.preventDefault();
    if (btn.dataset.modifier) {
      const key = btn.dataset.modifier;
      if (modifiers.has(key)) modifiers.delete(key); else modifiers.add(key);
      updateModifiers();
      return;
    }
    const key = btn.dataset.key;
    const combo = [...modifiers, key];
    if (modifiers.size) window.sendEvent({t:'combo', keys:combo});
    else window.sendEvent({t:'key', key});
    modifiers.clear(); updateModifiers();
  });
  window.addEventListener('blur', () => { modifiers.clear(); updateModifiers(); });
  window.addEventListener('pagehide', () => { modifiers.clear(); });
})();
"""

TRANSFER_CSS = DECK_CSS + r"""
  #transfer-workspace { flex: 1; min-height: 0; overflow: auto; padding: 10px;
    display: grid; grid-template-columns: 1fr; gap: 10px; -webkit-overflow-scrolling: touch; }
  @media (min-width: 760px) { #transfer-workspace { grid-template-columns: 1fr 1fr; align-content: start; } }
  .transfer-text { min-height: 220px; resize: vertical; font-family: ui-monospace, SFMono-Regular, monospace; }
  .file-drop { padding: 14px; border: 1px dashed #555; border-radius: 12px; }
"""

TRANSFER_BODY = r"""
  <header id="top-bar">
    <strong style="font-size:13px;">Clipboard &amp; File Transfer</strong>
    <nav class="bar-group"><a class="nav-btn" href="/">Touchpad</a><a class="nav-btn" href="/deck">Deck</a><a class="nav-btn" href="/keyboard">Keyboard</a></nav>
  </header>
  <main id="transfer-workspace">
    <section class="panel">
      <div class="panel-title">Two-way clipboard sync</div>
      <textarea id="clipboard-text" class="transfer-text" placeholder="Text to send to or fetch from the laptop clipboard…"></textarea>
      <div class="action-row">
        <button id="clipboard-send" class="key-btn accent" type="button">Send to laptop</button>
        <button id="clipboard-fetch" class="key-btn" type="button">Fetch from laptop</button>
        <button id="clipboard-copy" class="key-btn" type="button">Copy on phone</button>
      </div>
      <div id="clipboard-status" class="status" aria-live="polite"></div>
      <div class="muted">Uses wl-clipboard on Wayland or xclip/xsel on X11. Clipboard tools must be installed on the laptop.</div>
    </section>
    <section class="panel">
      <div class="panel-title">Wireless file upload</div>
      <div class="file-drop">
        <input id="upload-files" type="file" multiple>
        <p class="muted">Files are saved under ~/Downloads/remote-web-utilities/ on the laptop. Maximum 64 MB per request, up to 20 files.</p>
      </div>
      <div class="action-row"><button id="upload-send" class="key-btn accent" type="button">Upload files</button></div>
      <div id="upload-status" class="status" aria-live="polite"></div>
    </section>
  </main>
"""

TRANSFER_JS = r"""
(() => {
  'use strict';
  const text = document.getElementById('clipboard-text');
  const status = document.getElementById('clipboard-status');
  async function responseJson(response) {
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || `Request failed (${response.status})`);
    return data;
  }
  document.getElementById('clipboard-send').addEventListener('click', async () => {
    status.textContent = 'Sending…';
    try {
      const data = await responseJson(await fetch('/api/clipboard', {
        method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({text:text.value})
      }));
      status.textContent = `Laptop clipboard updated (${data.backend}).`;
    } catch (error) { status.textContent = error.message; }
  });
  document.getElementById('clipboard-fetch').addEventListener('click', async () => {
    status.textContent = 'Fetching…';
    try {
      const data = await responseJson(await fetch('/api/clipboard', {cache:'no-store'}));
      text.value = data.text; status.textContent = `Fetched from ${data.backend}.`;
    } catch (error) { status.textContent = error.message; }
  });
  document.getElementById('clipboard-copy').addEventListener('click', async () => {
    try {
      if (!navigator.clipboard?.writeText) throw new Error('Phone browser clipboard API unavailable; select and copy the text manually.');
      await navigator.clipboard.writeText(text.value); status.textContent = 'Copied on phone.';
    } catch (error) { status.textContent = error.message; }
  });
  document.getElementById('upload-send').addEventListener('click', async () => {
    const files = [...document.getElementById('upload-files').files];
    const out = document.getElementById('upload-status');
    if (!files.length) { out.textContent = 'Choose at least one file first.'; return; }
    const total = files.reduce((sum, file) => sum + file.size, 0);
    if (total > 64 * 1024 * 1024) { out.textContent = 'Selected files exceed the 64 MB total request limit.'; return; }
    const body = new FormData(); files.forEach(file => body.append('files', file, file.name));
    out.textContent = `Uploading ${files.length} file(s)…`;
    try {
      const data = await responseJson(await fetch('/upload', {method:'POST', body}));
      out.textContent = data.saved.map(item => `${item.name} (${item.bytes} bytes)`).join(' · ')
        + ` — saved to ${data.directory}`;
      document.getElementById('upload-files').value = '';
    } catch (error) { out.textContent = error.message; }
  });
})();
"""



def build_page(title: str, css: str, body: str, script: str) -> bytes:
    return (
        '<!doctype html>\n<html lang="en">\n<head>\n'
        + SHARED_HEAD
        + "\n<title>" + title + "</title>\n<style>" + css + "</style>\n</head>\n<body>"
        + body
        + "\n<script>" + SHARED_JS + script + "</script>\n</body>\n</html>\n"
    ).encode("utf-8")


PAD_PAGE = build_page("Browser Touchpad", PAD_CSS, PAD_BODY, PAD_JS)
DECK_PAGE = build_page("Shortcut Deck & Numpad", DECK_CSS, DECK_BODY, DECK_JS)
KEYBOARD_PAGE = build_page("Full QWERTY Keyboard", KEYBOARD_CSS, KEYBOARD_BODY, KEYBOARD_JS)
TRANSFER_PAGE = build_page("Clipboard & File Transfer", TRANSFER_CSS, TRANSFER_BODY, TRANSFER_JS)

PAGES = {
    "/": PAD_PAGE,
    "/index.html": PAD_PAGE,
    "/deck": DECK_PAGE,
    "/shortcuts": DECK_PAGE,
    "/keyboard": KEYBOARD_PAGE,
    "/transfer": TRANSFER_PAGE,
}

# --------------------------------------------------------------------------- #
# Macro configuration, clipboard backends, and file receiving
# --------------------------------------------------------------------------- #

DEFAULT_MACROS: list[dict] = [
    {"label": "← Back", "action": "nav", "dir": "back"},
    {"label": "Forward →", "action": "nav", "dir": "fwd"},
    {"label": "Alt + Tab", "action": "combo", "keys": ["LEFTALT", "TAB"]},
    {"label": "Copy", "action": "combo", "keys": ["LEFTCTRL", "C"]},
    {"label": "Paste", "action": "combo", "keys": ["LEFTCTRL", "V"]},
    {"label": "Undo", "action": "combo", "keys": ["LEFTCTRL", "Z"]},
    {"label": "Redo", "action": "combo", "keys": ["LEFTCTRL", "Y"]},
    {"label": "Select all", "action": "combo", "keys": ["LEFTCTRL", "A"]},
    {"label": "Play / Pause", "action": "key", "key": "PLAYPAUSE"},
    {"label": "Volume −", "action": "key", "key": "VOLUMEDOWN"},
    {"label": "Volume +", "action": "key", "key": "VOLUMEUP"},
    {"label": "Mute", "action": "key", "key": "MUTE"},
]


def validate_macros(value: object) -> list[dict]:
    if not isinstance(value, list) or len(value) > MAX_MACROS:
        raise ValueError(f"macros must be a JSON array with at most {MAX_MACROS} entries")
    clean: list[dict] = []
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            raise ValueError(f"macro {index + 1} must be an object")
        label = item.get("label")
        action = item.get("action")
        if not isinstance(label, str) or not label.strip() or len(label) > 24:
            raise ValueError(f"macro {index + 1}: label must be 1–24 characters")
        macro = {"label": label.strip(), "action": action}
        if action == "key":
            key = str(item.get("key", "")).upper()
            if key not in KEY_MAP:
                raise ValueError(f"macro {index + 1}: unknown key {key!r}")
            macro["key"] = key
        elif action == "combo":
            keys = item.get("keys")
            if not isinstance(keys, list) or not 1 <= len(keys) <= 4:
                raise ValueError(f"macro {index + 1}: combo keys must contain 1–4 entries")
            normalized = [str(key).upper() for key in keys]
            if any(key not in KEY_MAP for key in normalized):
                raise ValueError(f"macro {index + 1}: combo contains an unknown key")
            macro["keys"] = normalized
        elif action == "nav":
            direction = item.get("dir")
            if direction not in ("back", "fwd"):
                raise ValueError(f"macro {index + 1}: nav dir must be back or fwd")
            macro["dir"] = direction
        elif action == "type":
            text = item.get("text")
            if not isinstance(text, str) or not text or len(text) > MAX_TEXT_LEN:
                raise ValueError(f"macro {index + 1}: text must contain 1–{MAX_TEXT_LEN} characters")
            macro["text"] = text
        else:
            raise ValueError(f"macro {index + 1}: action must be key, combo, nav, or type")
        clean.append(macro)
    return clean


def save_macros(value: object) -> list[dict]:
    macros = validate_macros(value)
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(CONFIG_DIR, 0o700)
    except OSError:
        pass
    temporary = MACROS_PATH.with_name(MACROS_PATH.name + f".{threading.get_ident()}.tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(macros, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
        os.replace(temporary, MACROS_PATH)
        try:
            os.chmod(MACROS_PATH, 0o600)
        except OSError:
            pass
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
    return macros


def load_macros() -> list[dict]:
    if not MACROS_PATH.exists():
        # One-time migration from older releases that kept macros beside the script.
        if LEGACY_MACROS_PATH.exists():
            try:
                raw = json.loads(LEGACY_MACROS_PATH.read_text(encoding="utf-8"))
                return save_macros(raw)
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                raise RuntimeError(f"Cannot migrate legacy macros.json: {exc}") from exc
        return save_macros(DEFAULT_MACROS)
    try:
        raw = json.loads(MACROS_PATH.read_text(encoding="utf-8"))
        return validate_macros(raw)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        raise RuntimeError(f"Cannot read macros.json: {exc}") from exc


def clipboard_backend() -> tuple[str, list[str], list[str]]:
    """Return backend name plus safe argv lists for read and write."""
    choices = []
    if os.environ.get("WAYLAND_DISPLAY"):
        choices.append(("wl-clipboard", ["wl-paste", "--no-newline"], ["wl-copy"]))
    if os.environ.get("DISPLAY"):
        choices.extend([
            ("xclip", ["xclip", "-selection", "clipboard", "-o"], ["xclip", "-selection", "clipboard", "-i"]),
            ("xsel", ["xsel", "--clipboard", "--output"], ["xsel", "--clipboard", "--input"]),
        ])
    # Also permit a found Wayland utility when environment variables are managed by a wrapper.
    choices.extend([
        ("wl-clipboard", ["wl-paste", "--no-newline"], ["wl-copy"]),
        ("xclip", ["xclip", "-selection", "clipboard", "-o"], ["xclip", "-selection", "clipboard", "-i"]),
        ("xsel", ["xsel", "--clipboard", "--output"], ["xsel", "--clipboard", "--input"]),
    ])
    seen = set()
    for name, read_cmd, write_cmd in choices:
        if name in seen:
            continue
        seen.add(name)
        if shutil.which(read_cmd[0]) and shutil.which(write_cmd[0]):
            return name, read_cmd, write_cmd
    raise RuntimeError("No clipboard utility found. Install wl-clipboard (Wayland) or xclip/xsel (X11).")


def read_system_clipboard() -> tuple[str, str]:
    name, read_cmd, _ = clipboard_backend()
    result = subprocess.run(read_cmd, check=True, capture_output=True, timeout=5)
    if len(result.stdout) > MAX_CLIPBOARD_BYTES:
        raise RuntimeError("Laptop clipboard is larger than the 2 MB transfer limit.")
    return result.stdout.decode("utf-8", errors="replace"), name


def write_system_clipboard(text: str) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) > MAX_CLIPBOARD_BYTES:
        raise ValueError("Clipboard text exceeds the 2 MB limit")
    name, _, write_cmd = clipboard_backend()
    subprocess.run(write_cmd, input=encoded, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
    return name


def save_uploaded_files(content_type: str, body: bytes) -> list[dict]:
    envelope = (
        b"MIME-Version: 1.0\r\nContent-Type: "
        + content_type.encode("ascii", errors="strict")
        + b"\r\n\r\n"
        + body
    )
    message = BytesParser(policy=email_policy).parsebytes(envelope)
    if not message.is_multipart():
        raise ValueError("Expected multipart file upload")
    parts = [part for part in message.iter_parts()
             if part.get_content_disposition() == "form-data" and part.get_filename()]
    if not parts or len(parts) > MAX_UPLOAD_FILES:
        raise ValueError(f"Choose between 1 and {MAX_UPLOAD_FILES} files")
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    prepared: list[tuple[str, bytes]] = []
    total_bytes = 0
    for part in parts:
        raw_name = part.get_filename() or "upload"
        name = os.path.basename(raw_name.replace("\\", "/"))
        name = "".join(ch for ch in name if ch.isprintable() and ch not in "/\\")
        name = name.strip(" .")[:180] or "upload"
        data = part.get_payload(decode=True) or b""
        total_bytes += len(data)
        if total_bytes > MAX_UPLOAD_BYTES:
            raise ValueError("Selected files exceed the 64 MB total upload limit")
        prepared.append((name, data))

    saved: list[dict] = []
    for name, data in prepared:
        candidate = UPLOAD_DIR / name
        stem, suffix = os.path.splitext(name)
        counter = 1
        while True:
            try:
                fd = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                break
            except FileExistsError:
                candidate = UPLOAD_DIR / f"{stem} ({counter}){suffix}"
                counter += 1
        try:
            with os.fdopen(fd, "wb") as output:
                output.write(data)
        except Exception:
            try:
                candidate.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        saved.append({"name": candidate.name, "bytes": len(data)})
    return saved


# --------------------------------------------------------------------------- #
# HTTP server
# --------------------------------------------------------------------------- #


class TouchpadServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    injector: Injector
    stats: StatsSampler


class TouchpadHandler(BaseHTTPRequestHandler):
    server_version = "BrowserTouchpad/5.0"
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
        self.send_header("X-Content-Type-Options", "nosniff")
        if close:
            self.send_header("Connection", "close")
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _send_json(self, status: int, payload: object) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send(status, "application/json; charset=utf-8", body)

    def _is_authorized(self) -> bool:
        header = self.headers.get("Authorization", "")
        scheme, separator, encoded = header.partition(" ")
        if not separator or scheme.lower() != "basic":
            return False
        try:
            decoded = base64.b64decode(encoded, validate=True).decode("utf-8")
            username, separator, password = decoded.partition(":")
        except (ValueError, UnicodeDecodeError):
            return False
        return bool(separator) and hmac.compare_digest(username, AUTH_USER) and verify_login_password(password)

    def _require_auth(self) -> bool:
        if self._is_authorized():
            return True
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="Remote Touchpad", charset="UTF-8"')
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()
        return False

    def _origin_is_local(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True  # command-line clients may omit Origin
        try:
            return urlsplit(origin).netloc.lower() == self.headers.get("Host", "").lower()
        except ValueError:
            return False

    def _read_json_body(self, max_bytes: int) -> object:
        if not self.headers.get("Content-Type", "").lower().startswith("application/json"):
            raise ValueError("Content-Type must be application/json")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ValueError("Invalid Content-Length") from exc
        if not 0 < length <= max_bytes:
            raise ValueError("Invalid request size")
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ValueError("Incomplete request body")
        return json.loads(raw)

    def do_GET(self) -> None:
        if not self._require_auth():
            return
        path = self.path.split("?", 1)[0]
        page = PAGES.get(path)
        if page is not None:
            self._send(200, "text/html; charset=utf-8", page)
        elif path == "/stats":
            self._send(200, "application/json; charset=utf-8", self.server.stats.snapshot())
        elif path == "/api/macros":
            try:
                self._send_json(200, load_macros())
            except RuntimeError as exc:
                self._send_json(500, {"error": str(exc)})
        elif path == "/api/clipboard":
            try:
                value, backend = read_system_clipboard()
                self._send_json(200, {"text": value, "backend": backend})
            except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
                self._send_json(503, {"error": str(exc)})
        elif path == "/favicon.ico":
            self._send(204)
        else:
            self._send(404, body=b"Not found")

    def do_POST(self) -> None:
        if not self._require_auth():
            return
        path = self.path.split("?", 1)[0]
        if not self._origin_is_local():
            self._send_json(403, {"error": "Cross-origin requests are not allowed"},)
            return
        try:
            if path == "/ev":
                payload = self._read_json_body(MAX_BODY_BYTES)
                events = payload if isinstance(payload, list) else [payload]
                if not events or len(events) > MAX_BATCH or not all(isinstance(ev, dict) for ev in events):
                    raise ValueError("Invalid event batch")
                self.server.injector.apply(events)
                self._send(204)
                return

            if path == "/api/macros":
                payload = self._read_json_body(MAX_BODY_BYTES)
                macros = save_macros(payload)
                self._send_json(200, macros)
                return

            if path == "/api/clipboard":
                payload = self._read_json_body(MAX_CLIPBOARD_BYTES + 1024)
                if not isinstance(payload, dict) or not isinstance(payload.get("text"), str):
                    raise ValueError("Expected a JSON object with a text field")
                backend = write_system_clipboard(payload["text"])
                self._send_json(200, {"ok": True, "backend": backend})
                return

            if path == "/upload":
                content_type = self.headers.get("Content-Type", "")
                if not content_type.lower().startswith("multipart/form-data;"):
                    raise ValueError("Upload must use multipart/form-data")
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError as exc:
                    raise ValueError("Invalid Content-Length") from exc
                if not 0 < length <= MAX_UPLOAD_BODY_BYTES:
                    raise ValueError("Upload request is too large (maximum 64 MB of files)")
                body = self.rfile.read(length)
                if len(body) != length:
                    raise ValueError("Incomplete upload")
                saved = save_uploaded_files(content_type, body)
                self._send_json(200, {"saved": saved, "directory": str(UPLOAD_DIR)})
                return

            self._send(404, body=b"Not found", close=True)
        except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
            self._send_json(400, {"error": str(exc)})
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            self._send_json(500, {"error": str(exc)})


def get_lan_ip() -> str:
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("8.8.8.8", 80))
        return probe.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        probe.close()


def _password_digest(password: str, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)


_AUTH_CACHE_LOCK = threading.Lock()
_AUTH_CACHE_DIGEST: bytes | None = None


def verify_login_password(password: str) -> bool:
    """Verify once with PBKDF2, then use a fast in-memory SHA-256 cache.

    HTTP Basic auth is sent with every touchpad input request. Re-running
    600k-round PBKDF2 for every tiny pointer movement made input lag badly.
    The cached value is a one-way digest, never the plaintext password.
    """
    global _AUTH_CACHE_DIGEST
    if AUTH_PASSWORD:
        return hmac.compare_digest(password, AUTH_PASSWORD)
    if AUTH_PASSWORD_HASH is None:
        return False

    candidate = hashlib.sha256(password.encode("utf-8")).digest()
    with _AUTH_CACHE_LOCK:
        if _AUTH_CACHE_DIGEST is not None and hmac.compare_digest(candidate, _AUTH_CACHE_DIGEST):
            return True

        salt, expected, iterations = AUTH_PASSWORD_HASH
        actual = _password_digest(password, salt, iterations)
        if not hmac.compare_digest(actual, expected):
            return False
        _AUTH_CACHE_DIGEST = candidate
        return True


def _save_password(password: str) -> None:
    """Persist only a salted password hash in a user-private config file."""
    global AUTH_PASSWORD_HASH, _AUTH_CACHE_DIGEST
    salt = secrets.token_bytes(16)
    digest = _password_digest(password, salt, PASSWORD_HASH_ITERATIONS)
    payload = {
        "version": 1,
        "algorithm": "pbkdf2_sha256",
        "iterations": PASSWORD_HASH_ITERATIONS,
        "salt": base64.b64encode(salt).decode("ascii"),
        "password_hash": base64.b64encode(digest).decode("ascii"),
    }
    AUTH_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(AUTH_CONFIG_PATH.parent, 0o700)
    except OSError:
        pass
    temp_path = AUTH_CONFIG_PATH.with_name(AUTH_CONFIG_PATH.name + ".tmp")
    fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
            handle.write("\n")
        os.replace(temp_path, AUTH_CONFIG_PATH)
        os.chmod(AUTH_CONFIG_PATH, 0o600)
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
    AUTH_PASSWORD_HASH = (salt, digest, PASSWORD_HASH_ITERATIONS)
    _AUTH_CACHE_DIGEST = None


def _load_saved_password() -> bool:
    global AUTH_PASSWORD_HASH
    try:
        data = json.loads(AUTH_CONFIG_PATH.read_text(encoding="utf-8"))
        if data.get("version") != 1 or data.get("algorithm") != "pbkdf2_sha256":
            raise ValueError("unsupported password file format")
        iterations = int(data["iterations"])
        if not 100_000 <= iterations <= 2_000_000:
            raise ValueError("invalid password hash work factor")
        salt = base64.b64decode(data["salt"], validate=True)
        digest = base64.b64decode(data["password_hash"], validate=True)
        if len(salt) != 16 or len(digest) != 32:
            raise ValueError("invalid password hash data")
        AUTH_PASSWORD_HASH = (salt, digest, iterations)
        return True
    except FileNotFoundError:
        return False
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise SystemExit(f"Cannot read saved login password at {AUTH_CONFIG_PATH}: {exc}")


def configure_auth_password() -> str:
    """Use env override, load saved credentials, or prompt once and persist."""
    global AUTH_PASSWORD

    if AUTH_PASSWORD:
        if len(AUTH_PASSWORD) < MIN_PASSWORD_LENGTH:
            raise SystemExit(
                f"TOUCHPAD_PASSWORD must be at least {MIN_PASSWORD_LENGTH} characters long."
            )
        return "environment variable TOUCHPAD_PASSWORD"

    if _load_saved_password():
        return f"saved securely in {AUTH_CONFIG_PATH}"

    if not sys.stdin.isatty():
        raise SystemExit(
            f"No saved password found at {AUTH_CONFIG_PATH}. Run this program in a terminal "
            "once to choose a password, or set TOUCHPAD_PASSWORD."
        )

    print("\nCreate your remote touchpad login password (saved for future runs).")
    print(f"Use at least {MIN_PASSWORD_LENGTH} characters. The password itself is never stored in plain text.")
    for attempt in range(3):
        password = getpass.getpass("Choose password: ")
        if len(password) < MIN_PASSWORD_LENGTH:
            print(f"Password is too short; use at least {MIN_PASSWORD_LENGTH} characters.")
            continue
        confirmation = getpass.getpass("Confirm password: ")
        if not hmac.compare_digest(password, confirmation):
            print("Passwords do not match. Please try again.")
            continue
        try:
            _save_password(password)
        except OSError as exc:
            raise SystemExit(f"Could not save password to {AUTH_CONFIG_PATH}: {exc}")
        return f"saved securely in {AUTH_CONFIG_PATH}"

    raise SystemExit("Could not set a password after 3 attempts. Nothing was started.")


def main() -> None:
    password_source = configure_auth_password()
    sampler = StatsSampler()
    sampler.start()

    with UInput(CAPABILITIES, name="Browser-Touchpad") as ui:
        server = TouchpadServer((HOST, PORT), TouchpadHandler)
        server.injector = Injector(ui)
        server.stats = sampler

        shown_host = get_lan_ip() if HOST in ("0.0.0.0", "") else HOST
        print(f"Open in mobile browser: http://{shown_host}:{PORT}")
        print(f"Login username: {AUTH_USER}")
        print(f"Login password: {password_source}")
        print("Shortcut Deck & Numpad: /deck")
        print("Full QWERTY Keyboard: /keyboard")
        print("Clipboard & File Transfer: /transfer")
        print(f"Macro configuration: {MACROS_PATH}")
        if not AUTH_PASSWORD:
            print(f"Saved password hash: {AUTH_CONFIG_PATH}")
        print(f"Upload directory: {UPLOAD_DIR}")
        try:
            load_macros()
        except RuntimeError as exc:
            print(f"Macro config warning: {exc}")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nStopping touchpad…")
        finally:
            server.server_close()


if __name__ == "__main__":
    main()
