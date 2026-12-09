# Contributing & Cross-Platform Porting Guide

Thank you for your interest in contributing! Currently, this project runs on **Linux** hosts via kernel `uinput` (`evdev`) and `/proc`/`/sys` telemetry, while the browser-based client works on **any phone, tablet, or mobile browser**.

Contributions to bring host support to **Windows** and **macOS**—as well as UI/UX improvements, custom shortcut layouts, and bug fixes—are very welcome.

## Architecture Overview

The application is intentionally structured as a single self-contained Python file (`phone_touchpad.py`) divided into four decoupled components:

1. **Input Injector (`Injector`)** — Translates incoming JSON input events into OS-level pointer, wheel, and keyboard actions.
2. **Telemetry Sampler (`StatsSampler`)** — Periodically samples host CPU %, RAM %, and CPU temperature (°C) in a background daemon thread.
3. **Web UI (`PAD_PAGE`, `DECK_PAGE`)** — Pure HTML/CSS/JS served to mobile browsers; completely OS-agnostic.
4. **HTTP Server (`TouchpadServer`, `TouchpadHandler`)** — Standard-library `ThreadingHTTPServer` serving `/` (`/index.html`), `/deck` (`/shortcuts`), `GET /stats`, and `POST /ev`.

Because the HTTP server and web UI have zero Linux-specific dependencies, porting the host to **Windows** or **macOS** only requires providing platform-specific implementations for **`Injector`** and **`StatsSampler`**.

## Porting Roadmap: Windows & macOS

### 1. Platform Detection & Optional Imports

Guard Linux-only imports (`evdev`) behind `sys.platform` so the script starts cleanly on non-Linux systems without failing at import time:

```python
import sys

if sys.platform.startswith("linux"):
    # Linux uinput / evdev backend
elif sys.platform == "darwin":
    # macOS backend (e.g., Quartz CoreGraphics / pynput)
elif sys.platform == "win32":
    # Windows backend (e.g., ctypes SendInput / pynput)
```

### 2. Event Protocol Contract (`POST /ev`)

Any Windows or macOS `Injector` implementation must accept a batch (`list[dict]`) of events and handle these exact event shapes:

| Event `t` | Fields | Expected Behavior |
| :--- | :--- | :--- |
| `"m"` | `dx: int`, `dy: int` | Relative pointer movement in pixels |
| `"s"` | `dx: int`, `dy: int` | Scroll wheel movement (`120` units = 1 standard wheel notch; support fractional/high-res accumulation if possible) |
| `"d"` | `b: "l" \| "r"` | Press and hold left or right mouse button |
| `"u"` | `b: "l" \| "r"` | Release left or right mouse button |
| `"c"` | `b: "l" \| "r"` | Single click (press + release) of left or right mouse button |
| `"nav"` | `dir: "back" \| "fwd"` | Browser/system Back and Forward navigation (`BTN_SIDE`/`BTN_EXTRA`, X1/X2 mouse buttons, or OS navigation shortcuts) |
| `"key"` | `key: str` | Tap a single key from `KEY_MAP` (`0`-`9`, `.`, `/`, `-`, `=`, `ENTER`, `BACKSPACE`, `ESC`, `SPACE`, `TAB`, arrows, media keys) |
| `"combo"` | `keys: list[str]` | Press modifiers/keys in order (`1..4` keys), hold briefly, and release in reverse order |

#### Platform Implementation Notes
* **Windows (`win32`):**
  * Native `ctypes` calls to `user32.SendInput` (`MOUSEINPUT`, `KEYBDINPUT`) require zero third-party dependencies and handle relative movement, `WHEEL_DELTA` (`120`), `XBUTTON1`/`XBUTTON2`, and key scan codes cleanly.
  * Alternatively, `pynput` can serve as a quick cross-platform fallback.
* **macOS (`darwin`):**
  * Native `Quartz` (`CGEventCreateMouseEvent`, `CGEventCreateScrollWheelEvent`, `CGEventCreateKeyboardEvent`) or `pynput` can inject input.
  * Document that macOS users must grant **Accessibility** permission (`System Settings → Privacy & Security → Accessibility`) to their terminal or Python binary.

### 3. Telemetry Contract (`GET /stats`)

`StatsSampler.snapshot()` returns a UTF-8 JSON object with the following keys:

```json
{
  "cpu_pct": 14,
  "ram_pct": 48,
  "temp_c": 52.5
}
```

* All values are optional and should gracefully return `null` (`None` in Python) if unavailable on the target OS—the web UI automatically displays `--%` or `Temp N/A`.
* **Windows / macOS options:**
  * Use `psutil` (`psutil.cpu_percent()`, `psutil.virtual_memory().percent`) when installed, or native OS APIs (`GetSystemTimes` / `GlobalMemoryStatusEx` on Windows; `sysctl` / `vm_stat` on macOS) so the script can still run with minimal dependencies.

### 4. Auto-Start & Setup Documentation

If you add support for Windows or macOS, please also include brief setup instructions in `README.md` for:
* Installing any required dependencies
* OS permissions (such as macOS Accessibility or Windows Firewall prompts)
* Optional background startup (e.g., Windows Task Scheduler / Startup folder or macOS `launchd` plist)

## Pull Request Guidelines

1. **Keep the single-file ergonomics intact** (or keep external dependencies optional) so users can still run the server with minimal setup.
2. **Preserve the `/ev` and `/stats` JSON contracts** so existing mobile bookmarks and UI features work identically across all host operating systems.
3. **Test core gestures** before submitting:
   * 1-finger move and single-tap click
   * Tap, then tap-and-hold drag (character selection / window dragging)
   * 2-finger scroll, 2-finger right-click tap, and 2-finger swipe Back/Forward
   * `/deck` shortcuts, key combos, and press-and-hold numpad auto-repeat
4. Clearly note which OS, Python version, and desktop environment/compositor you tested on in your pull request description.