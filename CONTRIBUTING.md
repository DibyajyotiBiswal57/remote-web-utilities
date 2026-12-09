# Contributing to `remote-web-utilities`

Thank you for helping expand `remote-web-utilities`! The browser frontend (touchpad, shortcut deck, numpad, full keyboard, clipboard sync, and file transfer) is completely OS-agnostic. Adding **Windows** or **macOS** support only requires replacing the Linux-specific host backends (`evdev`, `/proc`/`/sys` stats, and `wl-clipboard`/`xclip`) while keeping the HTTP routes and JSON payloads identical.

---

## Architecture Overview

The host application (`phone_touchpad.py`) has four decoupled layers:

1. **HTTP Server & Embedded Web UI (`TouchpadHandler`):**
   * `GET /` — Full-screen touchpad, clock, live stats, and wake lock.
   * `GET /deck` — JSON-driven macro buttons (`macros.json`), numpad, and secondary mini-touchpad.
   * `GET /keyboard` — Full QWERTY keyboard with latching modifiers (`kd` / `ku`) and `F1`–`F12`.
   * `GET /transfer` — Two-way clipboard sync and multi-file upload UI.
   * `GET /stats` — Returns cached JSON system metrics (`cpu_pct`, `ram_pct`, `temp_c`).
   * `GET /clipboard` & `POST /clipboard` — Reads/writes the host OS clipboard.
   * `POST /upload` — Streams binary file uploads (`X-Filename` header) into `UPLOAD_DIR`.
   * `POST /ev` — Receives ordered JSON batches of input events and dispatches them to `Injector`.
2. **Input Injector (`Injector`):** Currently backed by Linux `evdev.UInput`.
3. **Stats Sampler (`StatsSampler`):** Background thread polling CPU, RAM, and temperature every 2 seconds.
4. **Clipboard Helper (`get_clipboard_text` / `set_clipboard_text`):** Wraps host clipboard utilities.

---

## 1. Input Event Contract (`POST /ev`)

Every `POST /ev` request contains a JSON array of event objects (up to 128 events per batch). Any cross-platform `Injector` implementation must support these event types:

| Event `t` | Payload Fields | Expected Host Action |
| :--- | :--- | :--- |
| `"m"` | `dx: int, dy: int` | Move mouse cursor relatively by `(dx, dy)` pixels. |
| `"s"` | `dx: int, dy: int` | Scroll horizontally (`dx`) and vertically (`dy`) in hi-res units (`120` units = 1 legacy wheel notch). |
| `"zoom"` | `dy: int` | Zoom gesture: hold `Ctrl` (or `Cmd` on macOS if desired), emit vertical wheel `dy`, then release modifier. |
| `"c"` | `b: "l" \| "r"` | Click and release left (`"l"`) or right (`"r"`) mouse button. |
| `"d"` | `b: "l" \| "r"` | Press and hold mouse button (used for tap-and-hold character selection/dragging). |
| `"u"` | `b: "l" \| "r"` | Release held mouse button. |
| `"nav"` | `dir: "back" \| "fwd"` | Trigger browser/app Back or Forward (mouse side buttons `BTN_SIDE`/`BTN_EXTRA`, or `Alt+Left`/`Alt+Right` on Windows, `Cmd+[`/`Cmd+]` on macOS). |
| `"key"` | `key: str` | Tap and release a single key from `KEY_MAP` (e.g., `"ENTER"`, `"F5"`, `"PLAYPAUSE"`, `"A"`). |
| `"kd"` | `key: str` | Press and hold a key (used by latching modifiers on `/keyboard`). |
| `"ku"` | `key: str` | Release a held key. |
| `"combo"` | `keys: list[str]` | Press keys in order (up to 4), hold briefly (~20 ms), and release in reverse order. |

---

## 2. Other Endpoint Contracts

### System Stats (`GET /stats`)
Must return HTTP `200` with JSON (use `null` for unavailable sensors):
```json
{
  "cpu_pct": 24,
  "ram_pct": 58,
  "temp_c": 49.5
}
```

### Two-Way Clipboard (`GET /clipboard` & `POST /clipboard`)
* **`GET /clipboard`:** Returns `{"ok": true, "text": "<clipboard contents>", "message": ""}` (or `{"ok": false, "text": "", "message": "<reason>"}`).
* **`POST /clipboard`:** Receives `{"text": "<new text>"}` and sets the host OS clipboard, returning `{"ok": true, "message": "Copied to host clipboard."}`.

### File Upload (`POST /upload`)
* Receives raw binary request body with `X-Filename` (URL-encoded filename) and saves it into `TOUCHPAD_UPLOAD_DIR` without overwriting existing files, returning `{"ok": true, "path": "<saved path>"}`.

---

## 3. Porting Guidelines by Platform

### Windows Porting Notes
* **Input Injection:** Use `ctypes` with the Win32 `SendInput` API (`INPUT_MOUSE` with `MOUSEEVENTF_MOVE`, `MOUSEEVENTF_WHEEL`, `MOUSEEVENTF_HWHEEL`, `MOUSEEVENTF_XDOWN`/`XUP` for Back/Forward; `INPUT_KEYBOARD` with virtual-key codes / scan codes), or `pynput` as a quick prototype.
* **Clipboard:** Use Win32 clipboard APIs (`ctypes.windll.user32` `OpenClipboard` / `GetClipboardData` / `SetClipboardData`) or PowerShell (`Get-Clipboard` / `Set-Clipboard`).
* **System Stats:** Use `psutil` (`psutil.cpu_percent()`, `psutil.virtual_memory().percent`) or Win32 `GetSystemTimes` and `GlobalMemoryStatusEx`.
* **Networking:** Ensure Windows Defender Firewall allows inbound TCP on port `8123` for Private networks.

### macOS Porting Notes
* **Input Injection:** Use `Quartz.CoreGraphics` (`CGEventCreateMouseEvent`, `CGEventCreateScrollWheelEvent`, `CGEventCreateKeyboardEvent`, `CGEventPost`) via `pyobjc-framework-Quartz`, or `pynput`.
* **Permissions:** Document that macOS users must grant **Accessibility** permissions (*System Settings → Privacy & Security → Accessibility*) to the terminal or Python binary running the server.
* **Clipboard:** Wrap `pbpaste` and `pbcopy` via `subprocess`.
* **System Stats:** Use `psutil` or `sysctl` / `vm_stat` / `iostat`.

---

## Submitting a Pull Request

1. Keep the browser UI routes (`/`, `/deck`, `/keyboard`, `/transfer`) and JSON schemas backward-compatible so all mobile clients work identically across host OSes.
2. Abstract platform-specific backends cleanly (for example, `backends/linux_evdev.py`, `backends/windows_win32.py`, `backends/macos_quartz.py`) with automatic OS detection in `phone_touchpad.py`.
3. Test cursor movement, two-finger scroll, pinch-to-zoom, latching modifiers on `/keyboard`, clipboard sync, and file upload from a mobile browser before opening a PR.
