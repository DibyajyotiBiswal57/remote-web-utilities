# remote-web-utilities

Turn any phone, tablet, or mobile browser (Android, iPhone, iPad, etc.) into a local wireless touchpad, customizable shortcut deck, numpad, full QWERTY keyboard, two-way clipboard & file transfer hub, and live system monitor for Linux—with **zero mobile app installation** and **no internet required**.

## Features

* **Full-Screen Precision Touchpad (`/`):**
  * **1-finger move & tap:** Smooth cursor tracking with sub-pixel remainder accumulation and left-click.
  * **Tap, then tap-and-hold + drag:** Character-by-character text selection and dragging.
  * **2-finger scroll:** High-resolution vertical and horizontal scrolling (`REL_WHEEL_HI_RES` / `REL_HWHEEL_HI_RES`).
  * **2-finger tap:** Right-click.
  * **2-finger pinch:** Smooth zoom in/out (`Ctrl` + high-res scroll).
  * **2-finger horizontal swipe:** Browser/app Back and Forward (`BTN_SIDE` / `BTN_EXTRA`).
  * **Low-latency input pipeline:** Pointer movement and scrolling are queued, coalesced, and sent in small batches (2 ms target) to reduce request overhead while preserving event order.
  * **Live Host Telemetry & Wake Lock:** Displays live CPU %, RAM %, CPU temperature, clock, and keeps the mobile screen awake.
* **Shortcut Deck, Numpad & Quick Touchpad (`/deck`):**
  * **JSON-Configurable Macros (`~/.config/remote-web-utilities/macros.json`):** Add, edit, or remove macro buttons without touching Python code. The configuration is stored outside the repository so it survives project updates and script replacement.
  * **Built-in Numpad:** Dedicated numeric keypad with auto-repeat on held keys.
  * **Secondary Quick Touchpad:** Embedded touchpad right below the macro grid for quick pointer adjustments without switching pages.
* **Dedicated Full Keyboard (`/keyboard`):**
  * Full QWERTY layout including `Esc`, `F1`–`F12`, `Del`, `Tab`, `Caps`, `Shift`, `Ctrl`, `Win` (`LEFTMETA`), `Alt`, `Fn`, `AltGr`, and arrow keys.
  * Latching modifiers: tap `Ctrl`, `Alt`, `Win`, `Shift`, or `Fn` to hold it for the next key press, or tap again to release.
* **Two-Way Clipboard Sync & File Transfer (`/transfer`):**
  * **Clipboard Sync:** Send text from your phone to your laptop's clipboard or fetch your laptop's clipboard onto your phone (supports Wayland `wl-clipboard` and X11 `xclip`/`xsel`).
  * **Wireless File Transfer:** Upload one or multiple files directly to `~/Downloads/remote-web-utilities/` over local Wi-Fi.

---

## Platform Support

| Host OS | Status | Input / System Backend |
| :--- | :--- | :--- |
| **Linux (Arch, Debian/Ubuntu, Fedora)** | Supported | Kernel `evdev` (`UInput`) + `/proc` & `/sys` + `wl-clipboard`/`xclip` |
| **Windows** | Planned | Contributions welcome — see [`CONTRIBUTING.md`](CONTRIBUTING.md) |
| **macOS** | Planned | Contributions welcome — see [`CONTRIBUTING.md`](CONTRIBUTING.md) |

**Client Compatibility:** Works on any device with a modern web browser (Chrome, Safari, Firefox, Brave) on Android, iOS, iPadOS, or another computer on the same local network.

---

## Requirements (Linux Host)

1. **Python 3.10+** and **`python-evdev`**:
   * **Arch Linux:** `sudo pacman -S python-evdev`
   * **Debian / Ubuntu:** `sudo apt install python3-evdev`
   * **Fedora:** `sudo dnf install python3-evdev`
   * **pip (inside a virtualenv):** `pip install evdev`
2. **Optional — Clipboard Sync Tools (`/transfer`):**
   * **Wayland (Hyprland, Sway, GNOME, KDE):** `sudo pacman -S wl-clipboard` (or `apt install wl-clipboard`)
   * **X11:** `sudo pacman -S xclip` (or `apt install xclip`)

---

## Setup & Permissions (`/dev/uinput`)

To create a virtual input device without running the server as `root`, grant your user group access to `/dev/uinput`:

```bash
# 1. Load the uinput kernel module now and on every boot
sudo modprobe uinput
echo "uinput" | sudo tee /etc/modules-load.d/uinput.conf

# 2. Add a udev rule allowing the 'input' group to access /dev/uinput
echo 'KERNEL=="uinput", MODE="0660", GROUP="input", OPTIONS+="static_node=uinput"' | sudo tee /etc/udev/rules.d/99-uinput.rules

# 3. Add your user to the 'input' group and reload udev rules
sudo usermod -aG input "$USER"
sudo udevadm control --reload-rules && sudo udevadm trigger
```

> **Note:** Log out and log back in (or reboot) once so your new `input` group membership takes effect.

---

## Usage

1. Clone the repository and start the server:
   ```bash
   git clone https://github.com/DibyajyotiBiswal57/remote-web-utilities.git
   cd remote-web-utilities
   python3 phone_touchpad.py
   ```
2. Note the local URL printed in the terminal (for example, `http://192.168.0.105:8123`).
3. Ensure your phone/tablet is connected to the **same Wi-Fi network** (or local hotspot/USB tether) and open that URL in your mobile browser.

### Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `TOUCHPAD_HOST` | `0.0.0.0` | Interface address to bind to (`0.0.0.0` listens on all LAN interfaces) |
| `TOUCHPAD_PORT` | `8123` | TCP port for the web server |
| `TOUCHPAD_USER` | `touchpad` | HTTP Basic Authentication username |
| `TOUCHPAD_PASSWORD` | *(unset)* | Optional password override. Must be at least 8 characters. If unset, the server prompts you to create a password on first interactive run and reuses the saved password on later runs. |
| `TOUCHPAD_AUTH_FILE` | `~/.config/remote-web-utilities/auth.json` | Path to the saved password-hash configuration |

The macro file and saved authentication data are stored in `~/.config/remote-web-utilities/` by default. The macro file is `macros.json`; the password file is `auth.json`. The application stores a salted PBKDF2-HMAC-SHA256 password hash, not the plaintext password. The config directory is restricted to mode `700`, and its files to mode `600` where supported by the host filesystem.

---

## Login Password

On the first interactive start, the server asks you to choose and confirm a password (minimum 8 characters). It saves a salted PBKDF2-HMAC-SHA256 hash in `~/.config/remote-web-utilities/auth.json`, so you do not need to create a new password every time the server starts. The plaintext password is not written to disk.

For performance, the server performs the expensive password-hash verification when a valid login is first presented, then caches a one-way digest in memory for subsequent authenticated input requests. This avoids repeating the expensive password derivation for every pointer movement or key event. Restarting the server clears this in-memory cache; the saved password remains available.

To use an environment-provided password instead, set `TOUCHPAD_PASSWORD` (at least 8 characters). To change the saved password, remove `~/.config/remote-web-utilities/auth.json` and start the server interactively to choose a new one. You can place the file elsewhere with `TOUCHPAD_AUTH_FILE`.

> **Security note:** The web interface uses HTTP Basic Authentication over your local network. Use it only on a trusted network and do not expose the server port directly to the public internet.

---

## Customizing Macros (`macros.json`)

On first run, `phone_touchpad.py` reads `~/.config/remote-web-utilities/macros.json` (or creates it automatically with the default macros if it is missing). Create the directory and edit that file to customize the macro buttons. Tap **Reload JSON** on `/deck` to apply changes immediately without restarting the server.

**Migration:** If an older version left `macros.json` beside `phone_touchpad.py`, the application automatically imports that file into the new config location the first time it starts and the new config file does not already exist. The original file is left untouched. Once migrated, edit the file in `~/.config/remote-web-utilities/` rather than the repository copy.

```json
[
  {
    "label": "← Back",
    "action": "nav",
    "dir": "back"
  },
  {
    "label": "Forward →",
    "action": "nav",
    "dir": "fwd"
  },
  {
    "label": "Alt + Tab",
    "action": "combo",
    "keys": [
      "LEFTALT",
      "TAB"
    ]
  },
  {
    "label": "Copy",
    "action": "combo",
    "keys": [
      "LEFTCTRL",
      "C"
    ]
  },
  {
    "label": "Paste",
    "action": "combo",
    "keys": [
      "LEFTCTRL",
      "V"
    ]
  },
  {
    "label": "Undo",
    "action": "combo",
    "keys": [
      "LEFTCTRL",
      "Z"
    ]
  },
  {
    "label": "Redo",
    "action": "combo",
    "keys": [
      "LEFTCTRL",
      "Y"
    ]
  },
  {
    "label": "Select all",
    "action": "combo",
    "keys": [
      "LEFTCTRL",
      "A"
    ]
  },
  {
    "label": "Play / Pause",
    "action": "key",
    "key": "PLAYPAUSE"
  },
  {
    "label": "Volume −",
    "action": "key",
    "key": "VOLUMEDOWN"
  },
  {
    "label": "Volume +",
    "action": "key",
    "key": "VOLUMEUP"
  },
  {
    "label": "Mute",
    "action": "key",
    "key": "MUTE"
  }
]
```

Supported entry types:
* `"type": "key"` — Single key tap (`"key": "PLAYPAUSE"`, `"F5"`, `"ENTER"`, `"ESC"`, etc.).
* `"type": "combo"` — Simultaneous key combination of up to 4 keys (`"keys": ["LEFTCTRL", "LEFTSHIFT", "T"]`).
* `"type": "nav"` — Browser/app navigation (`"dir": "back"` or `"fwd"`).

---

## Network Setup: Assigning a Static Local IP

Because your router's DHCP server may assign a new local IP after a reboot, reserving a fixed LAN IP guarantees your mobile bookmark always works.

1. Find your host machine's active network interface and MAC address:
   ```bash
   ip -br link show
   ```
   *(Look for your Wi-Fi interface such as `wlan0` or Ethernet interface such as `eth0`/`enp...` and note its `aa:bb:cc:dd:ee:ff` MAC address.)*
2. Open your router's admin panel in a browser (typically `http://192.168.0.1` or `http://192.168.1.1`).
3. Navigate to **DHCP Reservation** / **Static IP Assignment** (under *Network* or *LAN Settings*).
4. Add an entry binding your laptop's **MAC address** to a fixed local IP (e.g., `192.168.0.105`) and save/apply.
5. Bookmark `http://192.168.0.105:8123` on your phone or add it to your Home Screen.

> **No Wi-Fi Router Available?** No internet connection is required—only a local IP link. You can enable your phone's hotspot (without mobile data) and connect your laptop to it, or connect an Android device via USB tethering and open `http://<laptop-usb-ip>:8123`.

---

## Auto-Start on Boot (`systemd --user`)

Run the server automatically in the background whenever you log into your Linux desktop:

1. Create the user service file `~/.config/systemd/user/remote-web-utilities.service`:
   ```ini
   [Unit]
   Description=Remote Web Utilities (Browser Touchpad, Deck, Keyboard & Transfer)
   After=network-online.target graphical-session.target
   Wants=network-online.target

   [Service]
   Type=simple
   WorkingDirectory=%h/remote-web-utilities
   ExecStart=/usr/bin/python3 %h/remote-web-utilities/phone_touchpad.py
   Restart=on-failure
   RestartSec=3

   [Install]
   WantedBy=default.target
   ```
   *(Update `%h/remote-web-utilities` if you cloned the repository to a different directory.)*

2. Enable and start the service:
   ```bash
   systemctl --user daemon-reload
   systemctl --user enable --now remote-web-utilities.service
   ```

3. Check service status or logs anytime:
   ```bash
   systemctl --user status remote-web-utilities.service
   journalctl --user -u remote-web-utilities.service -f
   ```

---

## Firewall Note

If you run a host firewall (`ufw`, `firewalld`, etc.), allow inbound TCP traffic on port `8123` from your local subnet:
* **UFW:** `sudo ufw allow from 192.168.0.0/16 to any port 8123 proto tcp`
* **firewalld:** `sudo firewall-cmd --add-port=8123/tcp --permanent && sudo firewall-cmd --reload`

---

## Contributing

Want to add native **Windows** or **macOS** support, or improve the web UI? Check out [`CONTRIBUTING.md`](CONTRIBUTING.md) for the `/ev`, `/stats`, `/clipboard`, and `/upload` protocol contracts and platform implementation guidelines.

---

## Support the Project

If you find `remote-web-utilities` useful, please consider giving the repository a ⭐ [**star on GitHub**](https://github.com/DibyajyotiBiswal57/remote-web-utilities) to help others discover it!
