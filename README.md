# n4haiGeoDetector — native Raspberry Pi Python

A GPS-powered county and Maidenhead locator for mobile amateur-radio operation. This edition runs as **native Python, without Docker**, alongside **gpsd** and **chrony** on Raspberry Pi OS. It reuses the project's existing KML county lookup and RGB565 LCD rendering.

> **Development version:** This branch has not been hardware-tested on a Pi. Confirm your LCD controller, framebuffer pixel format, GPS fix, and chrony source before relying on it during a QSO party.

## Features

- GPS-derived county/city, contest abbreviation, state, and 6-character Maidenhead grid.
- 480 × 320 LCD display; county highlight for 60 seconds, grid highlight for 1 second.
- GPS UTC county entry time and elapsed time in the county.
- Rotating status: IP, temperature, GPS fix and satellites, age of fix, undervoltage, uptime, disk, Wi-Fi, **GPS UTC** and number of loaded county boundaries.
- Local browser history at `http://PI_IP:8081/`, last 24 hours, downloadable CSV; logs persist across reboots.
- Optional second HDMI framebuffer mirror.
- LAN NTP time service using chrony, with GPS time obtained from gpsd.

## Installation — one command

Prepare a recent Raspberry Pi OS Lite Bookworm/Trixie installation with SSH/network, a compatible 3.5-inch SPI LCD and USB GPS receiver. The installer makes privileged changes. Read `scripts/install.sh` before running a script piped into bash:

```bash
curl -fsSL https://raw.githubusercontent.com/n4haiham/n4haiGeoDetector/native-python-gps-ntp/scripts/install.sh | bash
```

The script installs apt/Python dependencies, clones this repository into `/opt/n4haiGeoDetector`, creates a Python virtual environment and an unprivileged `geodetector` service user, configures gpsd/chrony and a systemd service, and configures the **piscreen ILI9486** kernel overlay by default. It preserves the settings file on reinstall. **Reboot after initial installation** to activate an overlay.

Add the county KML files separately — **they are not in the GitHub repository**:

```bash
sudo cp Overlay*.kml /opt/n4haiGeoDetector/boundaries/
sudo systemctl restart n4hai-geodetector
```

Use overlay filenames like `OverlayOhio....kml` to derive the state abbreviation. The original parser expects placemark names like `Fauquier=FAU 1`. Without boundaries, Maidenhead grid calculation still works but county/city shows Unknown.

## Configuration and service

Edit `/etc/n4hai-geodetector.env`. Restart the app for display changes, and **rerun the installer** after changes to GPS_DEVICE, LCD_PROFILE or NTP_ALLOW.

| Variable | Default | Meaning |
| --- | --- | --- |
| `GPS_DEVICE` | `auto` | First USB GPS serial interface; prefer `/dev/serial/by-id/...` if there are several |
| `LCD_PROFILE` | `piscreen` | Enable Raspberry Pi `piscreen,drm` overlay; use `none` for manually installed drivers |
| `FB_DEVICE` | `auto` | Find a 480×320 RGB565 framebuffer; otherwise set `/dev/fb0` or `/dev/fb1` |
| `FLIP_SCREEN` | `false` | Rotate entire LCD image 180° |
| `HDMI_MIRROR` | `false` | Mirror image to a second framebuffer |
| `HDMI_DEVICE` | `/dev/fb1` | HDMI framebuffer if mirroring is enabled |
| `HISTORY_PORT` | `8081` | Browser history; 0 disables |
| `BOUNDARY_FILE` | `/opt/n4haiGeoDetector/boundaries` | Single KML or directory of KML files |
| `NTP_ALLOW` | `192.168.0.0/16` | Subnet allowed to query the Pi's NTP service; **tighten to your actual LAN** |

### Configure county boundary files

The default directory is `/opt/n4haiGeoDetector/boundaries`. KML files are not included in Git. Copy your state overlays there or choose another location.

Edit the service configuration:

```bash
sudo nano /etc/n4hai-geodetector.env
```

Set an absolute path to a directory containing KML files:

```ini
BOUNDARY_FILE=/opt/n4haiGeoDetector/boundaries
```

Alternatively, specify one file, for example:

```ini
BOUNDARY_FILE=/opt/n4haiGeoDetector/boundaries/OverlayOhio.kml
```

Use your actual filename. Keep the state overlay naming convention and ensure the `geodetector` service user can read the files and traverse their parent directories. Check readable KML files in the default directory:

```bash
sudo -u geodetector find /opt/n4haiGeoDetector/boundaries -maxdepth 1 -iname '*.kml' -readable
```

Save and restart the application after changing the path or adding, replacing, or removing KML files. No Docker rebuild is required. Check the service log and the LCD's Known Counties count to verify loading.

### Manage the application

| Action | Command |
| --- | --- |
| Check status | `sudo systemctl status n4hai-geodetector` |
| Restart (reload configuration and KML files) | `sudo systemctl restart n4hai-geodetector` |
| Stop | `sudo systemctl stop n4hai-geodetector` |
| Start | `sudo systemctl start n4hai-geodetector` |
| Enable automatic startup | `sudo systemctl enable n4hai-geodetector` |
| Disable automatic startup | `sudo systemctl disable n4hai-geodetector` |
| View recent logs | `sudo journalctl -u n4hai-geodetector -n 50 --no-pager` |
| Follow live logs | `sudo journalctl -u n4hai-geodetector -f` |
| Inspect service configuration | `sudo systemctl cat n4hai-geodetector` |

Press Ctrl+C to exit live log viewing without stopping the application. Disabling automatic startup does not stop a running service unless you also use `--now`. The installer enables startup at boot. Restarting the application does not require restarting gpsd or chrony.

The display and web history share the same Python process; the browser page refreshes every 15 seconds. Logs are stored in `/var/lib/n4hai-geodetector/county_entries.csv`.

## Differences between 3.5-inch screens

**3.5-inch is not a driver specification.** Common Pi 3.5-inch SPI LCDs include ILI9486 variants, other SPI controllers, and DSI/HDMI panels. The installer **attempts** the `dtoverlay=piscreen,drm,rotate=0` overlay after enabling SPI (`dtparam=spi=on`). This does **not** guarantee a working screen on every Pi OS kernel or Waveshare/clone revision.

The existing LCD writer supports **480×320, 16-bit RGB565 with tightly packed rows**, not a 32-bit XRGB8888 DRM framebuffer. If the kernel exposes a 32-bit fb, do not point the app at it. Choose a supported 16-bit framebuffer driver or extend the framebuffer writer. `FB_DEVICE=auto` only chooses a framebuffer matching the expected resolution and bit depth; if there is also HDMI at that format, set FB_DEVICE explicitly.

```bash
ls /dev/fb*
cat /sys/class/graphics/fb*/name
fbset -fb /dev/fb0 -i
dmesg | grep -Ei 'spi|ili9486|piscreen'
```

Some Waveshare B/C or other revisions use different overlays, pinouts and display formats. Set `LCD_PROFILE=none` before installing their manufacturer-recommended driver, inspect the framebuffer resolution/depth, and select the correct `FB_DEVICE`. Driver overlays may also require a reboot. If the image is upside-down, change `FLIP_SCREEN=true`; if it is blank white, suspect a missing/incompatible overlay or wrong framebuffer. Do not install an arbitrary old LCD-show kernel script without checking its OS compatibility. Touch input is not used.

## GPS clock and NTP time server

The application **does not open the serial device**. `gpsd` reads the USB GPS and exposes JSON TPV/SKY reports on TCP 2947, accessed from localhost. Only a TPV report with valid date/time and 2D/3D fix is used for the LCD's GPS UTC clock. Between updates, monotonic elapsed time is added to the most recent UTC sample; after 15 seconds without a valid update the time display reports waiting/stale. County entry timestamps also use GPS UTC, not the uncorrected system clock.

The installer configures chrony to read `refclock SHM 0` from gpsd and serve NTP on **UDP 123** to `NTP_ALLOW`. Other devices on the **same reachable LAN** can set their NTP server to the Pi's IP. Network access, UDP 123 firewall rules and source synchronization must all work; GPS lock alone does not establish that chrony is serving correct time. Existing Internet NTP pools in chrony may still act as fallback. The hardware described here is a USB NMEA GPS: **it does not guarantee PPS precision**. If you later wire a PPS-capable receiver, configure a separate PPS refclock in chrony.

```bash
gpspipe -w -n 10
cgps -s
sudo systemctl status gpsd chrony
chronyc sources -v
chronyc tracking
chronyc clients
ss -lun | grep ':123'
```

A `#?` SHM source indicates chrony has not selected valid GPS time. Verify gpsd device, satellite lock, chrony confdir inclusion, gpsd SHM support and `/etc/default/gpsd`. Configure a client with `server PI_IP iburst` in chrony, or use another NTP client. Keep port 123 inaccessible from the public Internet.

## Browser and county CSV

Open `http://PI_IP:8081/`. County changes in the past 24 hours appear newest first. Download CSV to export that same period chronologically. Startup events are not shown on the table; data persists across service restarts. The web server is intended for trusted LANs only and has no authentication.

## Live location dashboard and REST API

The existing HTTP server also exposes the current GPS-derived location. Use the configured HISTORY_PORT (default 8081). No additional dependencies or Internet connection are required.

| Endpoint | Purpose |
| --- | --- |
| `/location` | HTML dashboard, refreshes every 5 seconds |
| `/api/v1/location` | Read-only JSON snapshot |
| `/` | County history |
| `/counties.csv` | History CSV download |

On the Pi:

```bash
curl -s http://localhost:8081/api/v1/location
```

From another device, replace localhost with the Pi IP or resolvable hostname (e.g. raspberrypi.local). The API returns state abbreviation, county_name, county_abbreviation, grid_square, entered_at_utc (ISO 8601 UTC), seconds_in_county, gps_valid, gps_fix, satellites and position_age_seconds. Unknown values are JSON null. HTTP 200 does not imply a valid GPS fix: check gps_valid, which becomes false when the fix is lost or the last position is more than 15 seconds old. Last-known values may remain available. County entry time is tracked in memory from the first observed county entry after application startup, not necessarily the actual historical crossing time. Clearing history does not reset live location.

Applications may poll once per second. The endpoints are disabled when HISTORY_PORT=0. The server is unauthenticated HTTP for trusted local networks only; do not expose it to the Internet.

## Troubleshooting

- No time or fix: `gpspipe -w -n 10`, `ls -l /dev/serial/by-id/`, sky view, and `systemctl status gpsd`.
- No NTP synchronization: `chronyc sources -v`; ensure `SHM 0` is being populated and GPS time is valid.
- No county: install original state KML overlays, check their placemark naming, and restart.
- Blank / wrong-color LCD: check model, overlay, `fbset` bpp and `FB_DEVICE`.
- Old container version still running: stop the previous Docker launcher before starting the new systemd service if it targets the same framebuffer.
- No time shown immediately after boot: GPS must acquire a valid fix and date/time.

License and original attribution are retained in `LICENSE` and source files.

## Touchscreen controls

The installer enables the piscreen DRM overlay (including its resistive touchscreen driver), installs python3-evdev and grants the service input access. Other LCD models may require their vendor overlay. Existing overlays are preserved. Re-run the installer to install the input dependency, then reboot. Touch is optional; without a recognized device the display uses county abbreviation, mph, UTC, entry time and automatic status rotation. With touch, tap county to toggle name/state, speed to toggle units, grid for details, entry line for time/miles/km, clock for UTC/local, status to advance. Swipe between main/details/settings; long press opens settings; double tap toggles software dimming. Settings reset on restart. Set TOUCH_ENABLED=false to disable touch. TOUCH_SWAP_XY, TOUCH_INVERT_X and TOUCH_INVERT_Y can be set to true for calibration/orientation in the service environment. Physical backlight is not controlled.
