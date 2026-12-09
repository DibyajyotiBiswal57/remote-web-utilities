# Browser Touchpad, Keyboard, Shortcut Deck & Numpad

Turn any phone, tablet, or mobile browser (Android, iPhone, iPad, etc.) into a low-latency wireless touchpad, text keyboard, macro shortcut deck, numpad, and live system monitor for your computer—with **no mobile app required**.

Built as a self-contained Python server using the standard library `ThreadingHTTPServer` and Linux kernel `uinput` via `python-evdev`, so it works seamlessly across **X11 and Wayland** compositors (Hyprland, Sway, GNOME, KDE, etc.) on Arch, Debian, Ubuntu, Fedora, and other Linux distributions.

## Platform Support

| Role | Platform | Status | Notes |
| :--- | :--- | :--- | :--- |
| **Client** | Android, iPhone, iPad, any mobile/desktop browser | **Supported** | Works over local Wi-Fi in Chrome, Safari, Firefox, Brave, etc. |
| **Host** | Linux (X11 & Wayland) | **Supported** | Uses `/dev/uinput` (`python-evdev`) and `/proc` + `/sys` stats |
| **Host** | Windows | **Planned / Help Wanted** | See [`CONTRIBUTING.md`](CONTRIBUTING.md) to help port `Injector` & `StatsSampler` |
| **Host** | macOS | **Planned / Help Wanted** | See [`CONTRIBUTING.md`](CONTRIBUTING.md) to help port `Injector` & `StatsSampler` |

## Features

* **Full Multi-Touch Trackpad (`/`)**
  * **1-finger move & tap**: Smooth sub-pixel pointer movement and left-click
  * **Tap, then tap-and-hold + move**: Character-by-character text selection and dragging without triggering an accidental double-click
  * **2-finger scroll**: High-resolution (`REL_WHEEL_HI_RES` / `REL_HWHEEL_HI_RES`) natural vertical and horizontal scrolling
  * **2-finger tap**: Right-click
  * **2-finger horizontal swipe**: Browser/system Back and Forward (`BTN_SIDE` / `BTN_EXTRA`)
  * **Edge guard zones & Wake Lock**: Prevents accidental gestures near screen edges and keeps your phone or tablet screen awake
* **Keyboard, Shortcut Deck & Numpad (`/deck`)**
  * **Keyboard Text Input**: Type text on your mobile keyboard (up to 256 characters per send) and submit with **Send** or **Enter**, plus quick **⌫** (`BACKSPACE`) and **↵** (`ENTER`) keys
  * **Responsive Layout**: Adapts to both portrait and landscape orientations
  * **Quick Macros**: Back, Forward, `Alt+Tab`, Copy (`Ctrl+C`), Paste (`Ctrl+V`), Undo (`Ctrl+Z`), Play/Pause, Volume Down/Up
  * **Full Numpad**: Press-and-hold auto-repeat for digits, operators, and Backspace
* **Live System Telemetry**
  * Real-time clock/date and lightweight background polling (`/stats`) for **CPU %**, **RAM %**, and **CPU Temperature (°C)**
* **Zero Mobile Dependencies**
  * Works in any modern mobile browser over local Wi-Fi using batched, coalesced JSON events over HTTP/1.1 keep-alive (`POST /ev`) with basic cross-origin protection

## Requirements

* **Host OS**: Linux with `/dev/uinput` support (Arch, Debian, Ubuntu, Fedora, etc.)
* **Python**: Python 3.9+
* **Dependency**: `evdev` (`python-evdev` / `python3-evdev`)
* **Client**: Any phone, tablet, or device with a modern web browser on the same local network (Chrome, Safari, Firefox, Brave, etc.)

## 1. Installation & `/dev/uinput` Permissions

### Install `python-evdev`

* **Arch Linux:**
  ```bash
  sudo pacman -S python-evdev
  ```
* **Debian / Ubuntu:**
  ```bash
  sudo apt install python3-evdev
  ```
* **Fedora:**
  ```bash
  sudo dnf install python3-evdev
  ```
* **Or via pip:**
  ```bash
  pip install evdev
  ```

### Allow Non-Root Access to `/dev/uinput`

To run the touchpad server as your normal user (and via a `systemd --user` service) without `sudo`, grant the `uinput` group write access to `/dev/uinput`:

```bash
# 1. Ensure the uinput kernel module loads on boot
echo "uinput" | sudo tee /etc/modules-load.d/uinput.conf
sudo modprobe uinput

# 2. Create a udev rule for /dev/uinput
echo 'KERNEL=="uinput", GROUP="uinput", MODE="0660", OPTIONS+="static_node=uinput"' | \
  sudo tee /etc/udev/rules.d/99-uinput.rules

# 3. Create the uinput group (if it doesn't exist) and add your user
sudo groupadd -f uinput
sudo usermod -aG uinput "$USER"

# 4. Reload udev rules
sudo udevadm control --reload-rules && sudo udevadm trigger
```

> **Note:** Log out and back in (or reboot) once so your user session picks up the new `uinput` group membership.

## 2. Quick Start (Manual Run)

Make the script executable and run it:

```bash
chmod +x phone_touchpad.py
./phone_touchpad.py
```

The terminal will print your local URL (for example):

```text
Open in mobile browser: http://192.168.0.9:8123
Keyboard, Deck & Numpad route: /deck
```

*(Open that printed URL in any mobile browser on Android, iOS, or iPadOS.)*

### Configuration via Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `TOUCHPAD_HOST` | `0.0.0.0` | Interface address to bind (`0.0.0.0` listens on all LAN interfaces) |
| `TOUCHPAD_PORT` | `8123` | TCP port for the web UI and `/ev` input API |

Example using a custom port:

```bash
TOUCHPAD_PORT=9000 ./phone_touchpad.py
```

## 3. Reserve a Static LAN IP on Your Router

Because routers assign local IP addresses dynamically via DHCP, your laptop's IP (`192.168.0.x`) can change after a reboot. Setting a **DHCP Address Reservation** ensures your mobile bookmark always connects to the exact same address.

1. **Find your laptop's active MAC address and current IP:**
   ```bash
   ip -4 addr show scope global
   ip link show
   ```
   Note the `link/ether` MAC address of your active Wi-Fi (`wlan0` / `wlp*`) or Ethernet (`enp*`) interface (for example, `b4:6d:83:f8:38:83`).

2. **Log into your router's admin panel** (commonly `http://192.168.0.1` or `http://192.168.1.1`).

3. **Add a DHCP Reservation:**
   * Open **Setup → Network / LAN** (or **Home → Connected Clients** on newer router UIs).
   * Locate **DHCP Reservation** / **Static DHCP** (do *not* confuse this with *MAC Filtering*).
   * Bind your laptop's **MAC Address** to a fixed local IP (e.g., `192.168.0.9`) and save/apply settings.

4. **Add to Home Screen on Your Phone or Tablet:**
   * Open `http://<your-reserved-ip>:8123` in your mobile browser.
   * Use your browser's **Add to Home Screen** option (Safari Share menu on iOS/iPadOS, or Chrome/Firefox menu on Android) for a full-screen, app-like launcher.

## 4. Run Automatically on Boot (`systemd` User Service)

To start the server automatically whenever you log in (and restart it if it ever stops), create a `systemd` user unit:

```bash
mkdir -p ~/.config/systemd/user

cat << 'EOF' > ~/.config/systemd/user/phone-touchpad.service
[Unit]
Description=Browser Touchpad, Keyboard, Deck & Numpad Server
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 %h/phone_touchpad.py
Restart=on-failure
RestartSec=2
Environment=TOUCHPAD_HOST=0.0.0.0
Environment=TOUCHPAD_PORT=8123

[Install]
WantedBy=default.target
EOF
```

Enable and start the service:

```bash
systemctl --user daemon-reload
systemctl --user enable --now phone-touchpad.service
```

### Useful Service Commands

```bash
# Check service status
systemctl --user status phone-touchpad.service --no-pager

# Restart after editing the script
systemctl --user restart phone-touchpad.service

# View live logs
journalctl --user -u phone-touchpad.service -f
```

> **Optional (Start at boot before login):** If you want user services to start immediately at system boot even before logging into a graphical session, run `sudo loginctl enable-linger "$USER"`.

## Firewall & Troubleshooting

* **Page won't load on your phone or tablet:**
  * Verify the service is active (`systemctl --user is-active phone-touchpad.service`) and listening on `0.0.0.0:8123` (`ss -tulpn | grep 8123`).
  * Ensure both devices are on the same Wi-Fi subnet and disable any VPN, private relay, or proxy on the mobile device.
  * Allow TCP port `8123` in your firewall if enabled:
    * **UFW:** `sudo ufw allow 8123/tcp`
    * **firewalld:** `sudo firewall-cmd --add-port=8123/tcp --permanent && sudo firewall-cmd --reload`
* **Permission denied on `/dev/uinput`:**
  * Confirm your user is in the `uinput` group (`groups`) and `/dev/uinput` has group `uinput` (`ls -l /dev/uinput`).

## Contributing (Windows & macOS Ports)

Want to add host support for **Windows** or **macOS** or improve the UI? Check out [`CONTRIBUTING.md`](CONTRIBUTING.md) for the architecture breakdown, `/ev` event protocol spec (including `type` text events), `/stats` telemetry format, and PR checklist.

## Security Note

This server accepts raw mouse and keyboard input over HTTP on your local network without authentication. Keep `TOUCHPAD_HOST` bound to your trusted home/private LAN and avoid exposing port `8123` to public Wi-Fi networks or the internet.
