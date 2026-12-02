#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""
Created on 5/22/2026
@author: Thomas Foy N4HAI
         n4hai@arrl.net
"""


from PIL import Image, ImageDraw, ImageFont
import csv
import datetime
import os
import signal
import subprocess
import sys
import threading
import time
from optparse import OptionParser

from arGeoDetector import arGeoDetector
import json
import socket
from county_history_web import make_server
from pi_status import StatusCycle
from hdmi_mirror import HDMIMirror

WIDTH = 480
HEIGHT = 320


def find_font(paths):
    for path in paths:
        try:
            ImageFont.truetype(path, 12)
            return path
        except OSError:
            pass
    return None


FONT_BOLD = find_font([
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "DejaVuSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
])
FONT_REGULAR = find_font([
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "DejaVuSans.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/Library/Fonts/Arial.ttf",
])


def load_font(font_path, size):
    if font_path:
        return ImageFont.truetype(font_path, size)
    return ImageFont.load_default()


font_med = load_font(FONT_REGULAR, 32)

font_small = load_font(FONT_REGULAR, 24)
status_cycle = StatusCycle()


class GeoDisplay:
    """GPSD-fed location state, retaining the legacy KML geometry engine."""
    def __init__(self, opts):
        self.lock = threading.RLock()
        self.county, self.county_abbr, self.grid, self.state_abbr = "Unknown", "UNK", "------", ""
        self.last_county = self.last_grid = None
        self.entered_at = self.entered_monotonic = None
        self.county_highlight_until = self.grid_highlight_until = 0.0
        self.gps_fix = self.gps_satellites = 0
        self.gps_update_at = self.gps_datetime = self.gps_timestamp_monotonic = None
        self.stop_event = threading.Event()
        self.detector_thread = None
        self.opts = opts
        data = os.environ.get("GEODETECTOR_DATA", os.path.expanduser("~/.config/arGeoDetector"))
        os.makedirs(data, exist_ok=True)
        self.county_log = os.path.join(data, "county_entries.csv")
        self.geoDet = arGeoDetector(None, self.geoCB)
        self.geoDet.loadBoundaries(opts.bndfile or os.environ.get("BOUNDARY_FILE") or
                                   os.path.join(os.path.dirname(__file__), "boundaries"))

    def gps_now(self):
        with self.lock:
            if self.gps_datetime is None or self.gps_timestamp_monotonic is None:
                return None
            age = time.monotonic() - self.gps_timestamp_monotonic
            if age > 15:
                return None
            return self.gps_datetime + datetime.timedelta(seconds=max(0, age))

    def gps_time_string(self):
        t = self.gps_now()
        return t.strftime("%d %b %Y %H:%M:%S GMT") if t else "GPS time: waiting/stale"

    def geoCB(self, msg):
        pass

    def update_report(self, report):
        with self.lock:
            kind = report.get("class")
            if kind == "SKY":
                self.gps_satellites = sum(1 for s in report.get("satellites", []) if s.get("used"))
                return
            if kind != "TPV":
                return
            self.gps_fix = int(report.get("mode", 0) or 0)
            self.gps_update_at = time.monotonic()
            if self.gps_fix >= 2 and report.get("time"):
                try:
                    self.gps_datetime = datetime.datetime.fromisoformat(
                        report["time"].replace("Z", "+00:00")).astimezone(datetime.timezone.utc)
                    self.gps_timestamp_monotonic = time.monotonic()
                except (ValueError, TypeError):
                    pass
            if self.gps_fix < 2 or "lon" not in report or "lat" not in report:
                return
            xy = (float(report["lon"]), float(report["lat"]))
            if not (-180 <= xy[0] <= 180 and -90 <= xy[1] <= 90):
                return
            grid = self.geoDet.calcGridSquare(xy)
            county = self.geoDet.findCAIC(xy)
            if county is None:
                return
            if grid != self.last_grid:
                self.grid_highlight_until = time.monotonic() + 1
                self.last_grid = grid
            self.grid = grid
            ident = county.state_abbr, county.abbr, county.name
            self.county, self.county_abbr, self.state_abbr = county.name, county.abbr, county.state_abbr
            if county.abbr not in ("UNK", "-", "") and ident != self.last_county:
                stamp = self.gps_now()
                if stamp:
                    self.entered_at = stamp
                    self.entered_monotonic = time.monotonic()
                    self.county_highlight_until = self.entered_monotonic + 60
                    self.last_county = ident
                    self.log_county_event("county_entered", stamp)

    def get_county_grid(self):
        with self.lock:
            return self.county, self.county_abbr, self.grid

    def get_known_counties(self):
        return len(self.geoDet.boundaries)

    def get_gps_status(self, show_age=False):
        with self.lock:
            if self.gps_update_at is None:
                return "GPS update: waiting" if show_age else "GPS fix/sats: waiting"
            age = int(max(0, time.monotonic() - self.gps_update_at))
            if show_age:
                return f"GPS update: {age}s ago"
            fix = "3D" if self.gps_fix >= 3 else "2D" if self.gps_fix == 2 else "No fix"
            return f"GPS: {fix} / {self.gps_satellites} sats" + (" (stale)" if age > 15 else "")

    def get_entered_at(self):
        with self.lock:
            return self.entered_at.strftime("%H:%M") if self.entered_at else "--:--"

    def get_here_for(self):
        with self.lock:
            if self.entered_monotonic is None:
                return "--:--"
            hours, minutes = divmod(max(0, int((time.monotonic() - self.entered_monotonic) // 60)), 60)
            return f"{hours:02d}:{minutes:02d}"

    def highlight_county(self):
        with self.lock:
            return time.monotonic() < self.county_highlight_until

    def highlight_grid(self):
        with self.lock:
            return time.monotonic() < self.grid_highlight_until

    def log_county_event(self, event, stamp):
        with open(self.county_log, "a", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            if f.tell() == 0:
                writer.writerow(["datetime_gmt", "event", "grid_square", "county", "county_abbr", "state_abbr"])
            writer.writerow([stamp.strftime("%Y-%m-%d %H:%M:%S GMT"), event,
                             self.grid, self.county, self.county_abbr, self.state_abbr])

    def _gpsd_worker(self):
        while not self.stop_event.is_set():
            try:
                with socket.create_connection((self.opts.gps_host, self.opts.gps_port), timeout=10) as conn:
                    conn.settimeout(20)
                    conn.sendall(b'?WATCH={"enable":true,"json":true};\n')
                    with conn.makefile("r", encoding="utf-8", errors="replace") as stream:
                        while not self.stop_event.is_set():
                            line = stream.readline()
                            if not line:
                                break
                            try:
                                self.update_report(json.loads(line))
                            except (ValueError, TypeError):
                                continue
            except OSError as exc:
                print(f"gpsd: {exc}", file=sys.stderr, flush=True)
            self.stop_event.wait(3)

    def start_detector(self):
        self.detector_thread = threading.Thread(target=self._gpsd_worker, daemon=True)
        self.detector_thread.start()

    def stop_detector(self):
        self.stop_event.set()
        if self.detector_thread:
            self.detector_thread.join(timeout=2)


def cmd(c):
    try:
        return subprocess.check_output(
            c,
            shell=True,
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=2
        ).strip()
    except Exception:
        return "n/a"


def write_fb(img, device="/dev/fb0", flip_screen=False):
    if flip_screen:
        img = img.transpose(Image.Transpose.ROTATE_180)
    img = img.convert("RGB")
    pixels = img.load()

    buf = bytearray()
    for y in range(HEIGHT):
        for x in range(WIDTH):
            r, g, b = pixels[x, y]
            rgb565 = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)

            # Framebuffer pixels are native-endian words (little-endian on Pi).
            buf.extend(rgb565.to_bytes(2, byteorder=sys.byteorder))

    with open(device, "wb") as fb:
        fb.write(buf)


def fit_text(draw, text, font_path, start_size, max_width):
    size = start_size
    while size > 12:
        font = load_font(font_path, size)
        bbox = draw.textbbox((0, 0), text, font=font)
        if bbox[2] - bbox[0] <= max_width:
            return font
        size -= 2
    return load_font(font_path, size)


def generateLCDImage(geo_display):
    # Create black background
    img = Image.new("RGB", (WIDTH, HEIGHT), "black")
    draw = ImageDraw.Draw(img)

    # Get County and grid
    county, county_abbr, grid = geo_display.get_county_grid()
    county_abbr = county_abbr or "UNK"



    abbreviation_font = fit_text(draw, county_abbr, FONT_BOLD, 72, WIDTH - 40)
    county_font = fit_text(draw, county, FONT_REGULAR, 48, WIDTH - 40)
    highlight = (geo_display.highlight_county()
                 if hasattr(geo_display, "highlight_county") else False)
    if highlight:
        draw.rectangle((10, 8, WIDTH - 11, 88), fill="white")
    grid_highlight = (geo_display.highlight_grid()
                      if hasattr(geo_display, "highlight_grid") else False)

    # Center each line using its visible bounds, including font bearings.
    for text, font, top in (
        (county_abbr, abbreviation_font, 20),
        (county, county_font, 100),
        (grid, font_med, 165),
    ):
        left, upper, right, _bottom = draw.textbbox((0, 0), text, font=font)
        x = (WIDTH - (right - left)) // 2 - left
        if grid_highlight and top == 165:
            draw.rectangle((x + left - 12, top - 5,
                            x + right + 12, top + _bottom - upper + 5), fill="white")
        fill = "black" if ((highlight and top == 20)
                           or (grid_highlight and top == 165)) else "white"
        draw.text((x, top - upper), text, fill=fill, font=font)
    entered_at = geo_display.get_entered_at() if hasattr(geo_display, "get_entered_at") else "--:--"
    entered_text = f"Entered at {entered_at}"
    bbox = draw.textbbox((0, 0), entered_text, font=font_small)
    draw.text(((WIDTH - (bbox[2] - bbox[0])) // 2, 200), entered_text,
              fill="white", font=font_small)
    here_for = geo_display.get_here_for() if hasattr(geo_display, "get_here_for") else "--:--"
    duration_text = f"Here for {here_for}"
    bbox = draw.textbbox((0, 0), duration_text, font=font_small)
    draw.text(((WIDTH - (bbox[2] - bbox[0])) // 2, 235), duration_text,
              fill="white", font=font_small)
    status_text = status_cycle.text(geo_display)
    status_font = fit_text(draw, status_text, FONT_REGULAR, 24, WIDTH - 40)
    left, upper, right, _ = draw.textbbox((0, 0), status_text, font=status_font)
    draw.text(((WIDTH - (right - left)) // 2 - left, 280 - upper),
              status_text, fill="white", font=status_font)
    return img

def main():
    parser = OptionParser()
    parser.add_option("--gps-host", default="127.0.0.1", help="gpsd hostname")
    parser.add_option("--gps-port", type="int", default=2947, help="gpsd TCP port")
    parser.add_option("--framebuffer", default=os.environ.get("FB_DEVICE", "/dev/fb0"), help="LCD framebuffer")
    parser.add_option("-r", "--rate", dest="rate",type="int",
                    help="GPS serial rate")
    parser.add_option("-n", "--nmea", dest="nmeaFile",
                    help="NMEA data file for replay processing")
    parser.add_option("-b", "--boundary", dest="bndfile",
                    help="Boundary KML file or directory (default: ./boundaries)")
    parser.add_option("--flip-screen", action="store_true", default=False,
                    help="Rotate the LCD image 180 degrees")
    parser.add_option("--history-host", default="0.0.0.0",
                    help="County history web interface (default: 0.0.0.0)")
    parser.add_option("--hdmi-device", default=None,
                    help="Mirror to this HDMI framebuffer (disabled by default)")
    parser.add_option("--history-port", type="int", default=8081,
                    help="County history HTTP port (default: 8081; 0 disables)")
    opts, _args = parser.parse_args()
    print(f"LCD orientation: {'rotated 180 degrees' if opts.flip_screen else 'normal'}", flush=True)

    geo_display = GeoDisplay(opts)
    history_server = None
    hdmi = None

    def sigint(_sig, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGINT, sigint)
    signal.signal(signal.SIGTERM, sigint)

    try:
        if opts.hdmi_device:
            hdmi = HDMIMirror(opts.hdmi_device)
            print(f"HDMI mirroring enabled: {opts.hdmi_device}", flush=True)
        if opts.history_port:
            history_server = make_server(geo_display.county_log, opts.history_host,
                                         opts.history_port, geo_display.lock)
            threading.Thread(target=history_server.serve_forever, daemon=True).start()
            print(f"County history available on port {opts.history_port}", flush=True)
        geo_display.start_detector()
        while True:
            if (geo_display.detector_thread
                    and not geo_display.detector_thread.is_alive()):
                raise RuntimeError("GPS thread stopped")
            img = generateLCDImage(geo_display)
            write_fb(img, device=opts.framebuffer, flip_screen=opts.flip_screen)
            if hdmi:
                hdmi.write(img)
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    finally:
        if hdmi:
            hdmi.close()
        if history_server:
            history_server.shutdown()
            history_server.server_close()
        geo_display.stop_detector()


if __name__ == "__main__":
    main()
