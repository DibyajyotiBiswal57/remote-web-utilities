#!/usr/bin/env python3
"""Local browser touchpad, keyboard, shortcut deck, numpad, and live stats via evdev."""

from __future__ import annotations

import json
import os
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from evdev import UInput, ecodes as e

HOST = os.environ.get("TOUCHPAD_HOST", "0.0.0.0")
PORT = int(os.environ.get("TOUCHPAD_PORT", "8123"))
MAX_BODY_BYTES = 16384
MAX_BATCH = 128
MAX_DELTA = 2000
MAX_TEXT_LEN = 256

TAP_HOLD_S = 0.008      # gap between press and release of a click / key tap
COMBO_HOLD_S = 0.02     # gap between pressing and releasing a key combo
TYPE_KEY_DELAY_S = 0.006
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
    "PLAYPAUSE": e.KEY_PLAYPAUSE, "VOLUMEDOWN": e.KEY_VOLUMEDOWN, "VOLUMEUP": e.KEY_VOLUMEUP,
}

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

    def _type_text(self, ev: dict) -> None:
        text = ev.get("text")
        if not isinstance(text, str) or not text or len(text) > MAX_TEXT_LEN:
            raise ValueError("invalid text")
        for ch in text:
            mapped = CHAR_MAP.get(ch)
            if mapped is None:
                continue
            code, shifted = mapped
            if shifted:
                self._press(e.KEY_LEFTSHIFT)
            self._tap(code)
            if shifted:
                self._release(e.KEY_LEFTSHIFT)
            if TYPE_KEY_DELAY_S:
                time.sleep(TYPE_KEY_DELAY_S)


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
# One request in flight at a time => events can never arrive out of order,
# and bursts of moves/scrolls collapse into one.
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
      </div>
    </div>
    <div class="bar-group">
      <span id="status">Awake: ?</span>
      <button id="wake" class="ui-btn" type="button">Keep awake</button>
      <a class="nav-btn" href="/deck">Deck &amp; Numpad</a>
    </div>
  </header>

  <main id="pad" aria-label="Touchpad">
    <div id="hint">
      <strong>1 finger</strong>: move pointer / tap to click<br>
      <strong>2 fingers</strong>: scroll &nbsp;|&nbsp; <strong>2-finger tap</strong>: right-click<br>
      <strong>2-finger swipe L/R</strong>: back / forward<br>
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

  function safeStart(p) {
    return p.y >= CFG.guardTop &&
           p.x >= CFG.guardSide &&
           p.x <= window.innerWidth - CFG.guardSide;
  }

  // Finger count changed: the centroid jumps, so re-anchor the gesture to it.
  function rebase(p, count) {
    g.count = count;
    g.startX = g.lastX = p.x;
    g.startY = g.lastY = p.y;
    g.axis = null;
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
        axis: null, navDone: false, moved: false, startedAt: now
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
      rebase(p, n);
      if (n >= 2) releaseHold();
    }
  }, {passive: true});

  pad.addEventListener('touchmove', ev => {
    if (!g) return;
    if (ev.cancelable) ev.preventDefault();

    const n = ev.touches.length;
    const p = centroid(ev.touches);
    if (n !== g.count) { rebase(p, n); return; }

    const totX = p.x - g.startX;
    const totY = p.y - g.startY;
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
    else rebase(centroid(ev.touches), ev.touches.length);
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
    flex: 0 0 auto;
    padding: max(8px, env(safe-area-inset-top)) 10px 8px;
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    background: #181818; border-bottom: 1px solid #2d2d2d;
  }
  #workspace {
    flex: 1; min-height: 0;
    display: grid;
    grid-template-columns: 1fr;
    grid-template-rows: auto auto 1fr;
    gap: 10px;
    padding: 10px;
    overflow-y: auto;
    -webkit-overflow-scrolling: touch;
  }
  @media (orientation: landscape) {
    #workspace {
      grid-template-columns: 1.15fr 1fr;
      grid-template-rows: auto 1fr;
    }
    .kb-panel { grid-column: 1 / -1; }
  }
  .panel {
    background: #171717; border: 1px solid #2a2a2a; border-radius: 14px;
    padding: 10px; display: flex; flex-direction: column; gap: 8px;
  }
  .panel-title { font-size: 11px; text-transform: uppercase; letter-spacing: 0.06em; color: #8c8c8c; }
  .kb-row { display: flex; gap: 8px; align-items: stretch; }
  #kb-input {
    flex: 1; min-width: 0;
    border: 1px solid #3c3c3c; border-radius: 11px;
    background: #111; color: #f5f5f5;
    font-family: inherit; font-size: 15px;
    padding: 10px 12px; outline: none;
    -webkit-user-select: text; user-select: text;
  }
  #kb-input:focus { border-color: #5b9b73; }
  .macro-grid {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 8px;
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
    font-family: inherit; font-size: 14px; font-weight: 600; line-height: 1.2;
    min-height: 44px; padding: 8px 6px;
    touch-action: none;
  }
  button.key-btn.accent { background: #1e2d24; border-color: #365742; color: #a7e3bc; }
  button.key-btn:active { background: #3a3a3a; transform: scale(0.98); }
"""

DECK_BODY = r"""
  <header id="top-bar">
    <strong style="font-size:13px;">Keyboard, Deck &amp; Numpad</strong>
    <a class="nav-btn" href="/">Back to Touchpad</a>
  </header>

  <main id="workspace">
    <section class="panel kb-panel" aria-label="Keyboard Input">
      <div class="panel-title">Keyboard Input</div>
      <div class="kb-row">
        <input id="kb-input" type="text" autocomplete="off" autocorrect="off"
               autocapitalize="off" spellcheck="false" placeholder="Type text and tap Send or Enter…">
        <button id="kb-send" class="key-btn accent" type="button">Send</button>
        <button class="key-btn" type="button" data-key="BACKSPACE">⌫</button>
        <button class="key-btn" type="button" data-key="ENTER">↵</button>
      </div>
    </section>

    <section class="panel" aria-label="Shortcuts">
      <div class="panel-title">Shortcuts</div>
      <div class="macro-grid">
        <button class="key-btn" type="button" data-nav="back">← Back</button>
        <button class="key-btn" type="button" data-nav="fwd">Forward →</button>
        <button class="key-btn" type="button" data-combo="LEFTALT+TAB">Alt+Tab</button>
        <button class="key-btn" type="button" data-combo="LEFTCTRL+C">Copy</button>
        <button class="key-btn" type="button" data-combo="LEFTCTRL+V">Paste</button>
        <button class="key-btn" type="button" data-combo="LEFTCTRL+Z">Undo</button>
        <button class="key-btn" type="button" data-key="PLAYPAUSE">Play/Pause</button>
        <button class="key-btn" type="button" data-key="VOLUMEDOWN">Vol -</button>
        <button class="key-btn" type="button" data-key="VOLUMEUP">Vol +</button>
      </div>
    </section>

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
  const kbInput = document.getElementById('kb-input');
  const kbSend = document.getElementById('kb-send');
  const active = new Map(); // pointerId -> {delay, repeat}

  function submitTypedText() {
    const text = kbInput.value;
    if (!text) return;
    send({t: 'type', text});
    kbInput.value = '';
  }

  kbSend.addEventListener('click', submitTypedText);
  kbInput.addEventListener('keydown', ev => {
    if (ev.key === 'Enter') {
      ev.preventDefault();
      submitTypedText();
    }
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
    if (!btn || btn.id === 'kb-send' || active.has(ev.pointerId)) return;
    ev.preventDefault();
    try { btn.setPointerCapture(ev.pointerId); } catch (_) {}

    trigger(btn);

    const a = {delay: 0, repeat: 0};
    active.set(ev.pointerId, a);
    // Only plain keys auto-repeat (backspace, volume, digits); holding
    // Alt+Tab or Back would just spam the system.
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
DECK_PAGE = build_page("Keyboard, Deck & Numpad", DECK_CSS, DECK_BODY, DECK_JS)

PAGES = {
    "/": PAD_PAGE,
    "/index.html": PAD_PAGE,
    "/deck": DECK_PAGE,
    "/shortcuts": DECK_PAGE,
}

# --------------------------------------------------------------------------- #
# HTTP server
# --------------------------------------------------------------------------- #


class TouchpadServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    injector: Injector
    stats: StatsSampler


class TouchpadHandler(BaseHTTPRequestHandler):
    server_version = "BrowserTouchpad/4.1"
    protocol_version = "HTTP/1.1"       # keep-alive: no TCP handshake per event
    disable_nagle_algorithm = True      # send tiny responses immediately
    timeout = 60                        # reap idle keep-alive connections
    server: TouchpadServer

    def log_message(self, _format: str, *args: object) -> None:
        pass

    def _send(self, status: int, content_type: str = "text/plain; charset=utf-8",
              body: bytes = b"", close: bool = False) -> None:
        self.send_response(status)
        if status != 204:  # 204 must not carry a body or Content-Length
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if close:
            self.send_header("Connection", "close")
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        page = PAGES.get(path)
        if page is not None:
            self._send(200, "text/html; charset=utf-8", page)
        elif path == "/stats":
            self._send(200, "application/json; charset=utf-8", self.server.stats.snapshot())
        elif path == "/favicon.ico":
            self._send(204)
        else:
            self._send(404, body=b"Not found")

    def do_POST(self) -> None:
        if self.path.split("?", 1)[0] != "/ev":
            self._send(404, body=b"Not found", close=True)
            return

        try:
            # Requiring JSON forces a CORS preflight for cross-site requests,
            # so a random web page can't inject input into this machine.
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

        except (ValueError, TypeError, KeyError):  # includes JSONDecodeError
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
    sampler = StatsSampler()
    sampler.start()

    with UInput(CAPABILITIES, name="Browser-Touchpad") as ui:
        server = TouchpadServer((HOST, PORT), TouchpadHandler)
        server.injector = Injector(ui)
        server.stats = sampler

        shown_host = get_lan_ip() if HOST in ("0.0.0.0", "") else HOST
        print(f"Open in mobile browser: http://{shown_host}:{PORT}")
        print("Keyboard, Deck & Numpad route: /deck")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nStopping touchpad…")
        finally:
            server.server_close()


if __name__ == "__main__":
    main()
