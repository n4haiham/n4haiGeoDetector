#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""
Created on 5/22/2026
@author: Thomas Foy N4HAI
         n4hai@arrl.net
"""


from PIL import Image, ImageDraw, ImageFont, ImageChops
import csv
from functools import lru_cache
import datetime
import os
import signal
import subprocess
import sys
import threading
import time
from optparse import OptionParser

from arGeoDetector import geoBase, geoMsg
from county_history_web import make_server
from pi_status import StatusCycle, status_is_bad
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


@lru_cache(maxsize=128)
def load_font(font_path, size):
    if font_path:
        return ImageFont.truetype(font_path, size)
    return ImageFont.load_default()


font_med = load_font(FONT_REGULAR, 32)

font_small = load_font(FONT_REGULAR, 24)
status_cycle = StatusCycle()


class GeoDisplay(geoBase):
    def __init__(self, opts):
        self.lock = threading.Lock()
        self.county = "Unknown"
        self.county_abbr = "UNK"
        self.grid = "------"
        self.status = ""
        self.detector_thread = None
        self.state_abbr = ""
        self.entered_at = None
        self.entered_monotonic = None
        self.last_county = None
        self.county_highlight_until = 0.0
        self.grid_highlight_until = 0.0
        self.last_grid = None
        self.gps_fix = None
        self.gps_satellites = None
        self.gps_update_at = None
        super().__init__(opts, self.geoCB)
        self.county_log = os.path.join(self.appDirs.user_config_dir, "county_entries.csv")
        self.log_county_event("startup")

        bnd = self.config.get('BOUNDARY','file', fallback=None)
        if bnd:
            self.geoDet.loadBoundaries(bnd)

    def geoCB(self, msg):
        msg_type, value = msg
        with self.lock:
            if msg_type == geoMsg.GRID:
                if value not in ("", "-", "------") and value != self.last_grid:
                    self.grid_highlight_until = time.monotonic() + 1
                    self.last_grid = value
                self.grid = value
            elif msg_type == geoMsg.CNTY:
                self.county, self.county_abbr = value[:2]
                self.state_abbr = value[2] if len(value) > 2 else ""
                identity = (self.state_abbr, self.county_abbr, self.county)
                if self.county_abbr not in ("", "UNK", "-") and identity != self.last_county:
                    self.entered_at = datetime.datetime.now(datetime.timezone.utc)
                    self.entered_monotonic = time.monotonic()
                    self.county_highlight_until = self.entered_monotonic + 60
                    self.last_county = identity
                    self.log_county_event("county_entered", self.entered_at)
            elif msg_type == geoMsg.STAT:
                self.status = value
            elif msg_type == geoMsg.GPS_STATUS:
                self.gps_fix, self.gps_satellites = value
                self.gps_update_at = time.monotonic()

    def get_county_grid(self):
        with self.lock:
            return self.county, self.county_abbr, self.grid

    def get_known_counties(self):
        return len(self.geoDet.boundaries)

    def get_gps_status(self, show_age=False):
        with self.lock:
            if self.gps_update_at is None:
                return 'GPS update: waiting' if show_age else 'GPS fix/sats: waiting'
            age = max(0, int(time.monotonic() - self.gps_update_at))
            if show_age:
                return f'GPS update: {age}s ago'
            fixes = {0: 'No fix', 1: 'GPS', 2: 'DGPS', 4: 'RTK', 5: 'Float RTK', 6: 'Estimated'}
            label = fixes.get(self.gps_fix, f'Quality {self.gps_fix}')
            return f"GPS: {label} / {self.gps_satellites} sats" + (' (stale)' if age > 15 else '')

    def get_entered_at(self):
        with self.lock:
            return self.entered_at.strftime("%H:%M") if self.entered_at else "--:--"

    def get_here_for(self):
        with self.lock:
            if self.entered_monotonic is None:
                return "--:--"
            minutes = max(0, int((time.monotonic() - self.entered_monotonic) // 60))
            hours, minutes = divmod(minutes, 60)
            return f"{hours:02d}:{minutes:02d}"

    def highlight_county(self):
        with self.lock:
            return (self.county_abbr not in ("", "UNK", "-")
                    and time.monotonic() < self.county_highlight_until)

    def highlight_grid(self):
        with self.lock:
            return (self.grid not in ("", "-", "------")
                    and time.monotonic() < self.grid_highlight_until)

    def log_county_event(self, event, timestamp=None):
        timestamp = timestamp or datetime.datetime.now(datetime.timezone.utc)
        with open(self.county_log, "a", newline="", encoding="utf-8") as output:
            writer = csv.writer(output)
            if output.tell() == 0:
                writer.writerow(["datetime_gmt", "event", "grid_square", "county", "county_abbr", "state_abbr"])
            writer.writerow([timestamp.strftime("%Y-%m-%d %H:%M:%S GMT"), event,
                             self.grid, self.county, self.county_abbr, self.state_abbr])

    def start_detector(self):
        if self.mode == 1:
            self.detector_thread = threading.Thread(
                target=self.geoDet.replayFile,
                args=(self.replayFile, 0.001),
                daemon=True
            )
            self.detector_thread.start()
            return

        try:
            self.serial.port = self.config.get('SERIAL','port')
            self.serial.baudrate = int(self.config.get('SERIAL','rate', fallback=4800))
        except Exception:
            print("Error: Serial port parameters not provided! Pass --port parameter.", file=sys.stderr)
            sys.exit(1)

        self.geoDet.mode = 1
        self.geoDet.state = 1
        self.geoDet.start()
        self.detector_thread = self.geoDet

    def stop_detector(self):
        self.geoDet.stop()
        if self.detector_thread and self.detector_thread.is_alive():
            self.detector_thread.join(timeout=5)
        self.writeSettings()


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


def rgb565_bytes(img):
    r, g, b = img.convert("RGB").split()
    low = bytes(a | c for a, c in zip(g.point([(v & 0x1c) << 3 for v in range(256)]).tobytes(), b.point([v >> 3 for v in range(256)]).tobytes()))
    high = bytes(a | c for a, c in zip(r.point([v & 0xf8 for v in range(256)]).tobytes(), g.point([v >> 5 for v in range(256)]).tobytes()))
    buf = bytearray(img.width * img.height * 2)
    buf[0::2], buf[1::2] = (low, high) if sys.byteorder == "little" else (high, low)
    return buf


def write_fb(img, device="/dev/fb0", flip_screen=False):
    if flip_screen:
        img = img.transpose(Image.Transpose.ROTATE_180)
    with open(device, "wb") as fb:
        fb.write(rgb565_bytes(img))


class LCDRenderer:
    """Compare physical frames and write only changed scanline bands."""
    def __init__(self, device, flip=False):
        self.device = device
        self.flip = flip
        self.previous = None
        self.partial = os.environ.get("LCD_PARTIAL_UPDATES", "true").lower() != "false"
        try:
            with open("/sys/class/graphics/" + os.path.basename(device) + "/stride") as f:
                self.partial = self.partial and int(f.read()) == WIDTH * 2
        except (OSError, ValueError):
            self.partial = False
        print(f"LCD: partial updates {'enabled' if self.partial else 'disabled'}", flush=True)

    def render(self, img):
        physical = img.transpose(Image.Transpose.ROTATE_180) if self.flip else img
        if self.previous is None:
            write_fb(physical, self.device)
        else:
            diff = ImageChops.difference(physical, self.previous)
            if diff.getbbox() is None:
                return False
            if self.partial:
                # Merge adjacent dirty rows into contiguous writes, avoiding
                # hundreds of small seeks and preserving framebuffer stride.
                bands = []
                for y in range(HEIGHT):
                    if diff.crop((0, y, WIDTH, y+1)).getbbox():
                        if bands and bands[-1][1] == y:
                            bands[-1] = (bands[-1][0], y+1)
                        else:
                            bands.append((y, y+1))
                try:
                    with open(self.device, "r+b", buffering=0) as fb:
                        for top, bottom in bands:
                            data = rgb565_bytes(physical.crop((0, top, WIDTH, bottom)))
                            fb.seek(top * WIDTH * 2)
                            if fb.write(data) != len(data):
                                raise OSError("short framebuffer write")
                except OSError as err:
                    print(f"LCD: partial write failed ({err}); using full frames", flush=True)
                    self.partial = False
                    write_fb(physical, self.device)
            else:
                write_fb(physical, self.device)
        self.previous = physical.copy()
        return True



def fit_text(draw, text, font_path, start_size, max_width):
    size = start_size
    while size > 12:
        font = load_font(font_path, size)
        bbox = draw.textbbox((0, 0), text, font=font)
        if bbox[2] - bbox[0] <= max_width:
            return font
        size -= 2
    return load_font(font_path, size)


class TouchUI:
    def __init__(self, flip=False):
        self.flip = flip
        self.active = False
        self.instructions_until = 0
        self.instructions_shown = False
        self.county_full = False
        self.metric = False
        self.local = False
        self.distance = 0
        self.page = 0
        self.dim = 0
        self.pending = None
        self.redraw = threading.Event()
        threading.Thread(target=self.listen, daemon=True).start()

    def tap(self, x, y):
        if self.page == 2:
            if y < 64: self.page = 0
            elif y < 128: self.county_full = not self.county_full
            elif y < 192: self.metric = not self.metric
            elif y < 256: self.local = not self.local
            else: self.distance = (self.distance + 1) % 3
        elif self.page == 1:
            self.page = 0
        elif y < 28 and x > 365: self.metric = not self.metric
        elif y < 120: self.county_full = not self.county_full
        elif y < 180: self.page = 1
        elif y < 230: self.local = not self.local
        elif y < 275: self.distance = (self.distance + 1) % 3
        else: status_cycle.advance()
        print(f'Touchscreen: tap x={x:.0f} y={y:.0f} county_full={self.county_full}', flush=True)
        self.redraw.set()

    def listen(self):
        try:
            import evdev
            from evdev import ecodes as e
        except ImportError:
            print("Touchscreen: evdev not installed", flush=True)
            return
        import select
        while True:
            device = None
            try:
                for path in evdev.list_devices():
                    candidate = evdev.InputDevice(path)
                    caps = candidate.capabilities(absinfo=False)
                    if e.BTN_TOUCH in caps.get(e.EV_KEY, []) and e.ABS_X in caps.get(e.EV_ABS, []) and e.ABS_Y in caps.get(e.EV_ABS, []):
                        device = candidate
                        break
                    candidate.close()
                if device is None:
                    time.sleep(5)
                    continue
                ax, ay = device.absinfo(e.ABS_X), device.absinfo(e.ABS_Y)
                x, y = ax.value, ay.value
                start = None
                down = False
                last_point = None
                if not self.instructions_shown:
                    self.instructions_shown = True
                    self.instructions_until = time.monotonic() + 5
                self.active = True
                self.redraw.set()
                print(f"Touchscreen: connected {device.name} ({device.path})", flush=True)
                def point():
                    px = (x-ax.min)*480/max(1,ax.max-ax.min)
                    py = (y-ay.min)*320/max(1,ay.max-ay.min)
                    if os.environ.get("TOUCH_SWAP_XY","false").lower()=="true":
                        px,py = py*480/320,px*320/480
                    if self.flip ^ (os.environ.get("TOUCH_INVERT_X","false").lower()=="true"): px=480-px
                    if self.flip ^ (os.environ.get("TOUCH_INVERT_Y","false").lower()=="true"): py=320-py
                    return px,py
                while True:
                    now = time.monotonic()
                    if not select.select([device.fd],[],[],.025)[0]: continue
                    for event in device.read():
                        if event.type == e.EV_ABS:
                            if event.code == e.ABS_X: x=event.value
                            elif event.code == e.ABS_Y: y=event.value
                        elif event.type == e.EV_KEY and event.code == e.BTN_TOUCH:
                            down = bool(event.value)
                        elif event.type == e.EV_SYN and event.code == e.SYN_REPORT:
                            now = time.monotonic()
                            px,py = point()
                            if down:
                                last_point = (px,py)
                                if start is None: start=(now,px,py)
                            elif start is not None:
                                if last_point is not None: px,py=last_point
                                t,sx,sy=start
                                start=None
                                if now < self.instructions_until:
                                    self.pending = None
                                    if now-t >= .8:
                                        self.instructions_until = 0
                                        self.page = 0
                                        self.redraw.set()
                                    continue
                                if abs(px-sx)>90 and abs(py-sy)<100:
                                    self.pending=None
                                    self.page=(self.page+(1 if px<sx else -1))%3
                                    self.redraw.set()
                                elif now-t>=.8:
                                    self.pending=None
                                    self.page=0
                                    self.instructions_until=now+30
                                    self.redraw.set()
                                elif self.pending and now-self.pending[0]<=.35 and abs(px-self.pending[1])<50 and abs(py-self.pending[2])<50:
                                    _,_,_,previous = self.pending
                                    (self.county_full,self.metric,self.local,self.distance,self.page,status_cycle.manual_index) = previous
                                    self.pending=None
                                    self.dim=(self.dim+1)%6
                                    self.redraw.set()
                                else:
                                    previous = (self.county_full,self.metric,self.local,self.distance,self.page,status_cycle.manual_index)
                                    self.pending=(now,px,py,previous)
                                    self.tap(px,py)
            except (OSError, ValueError) as err:
                print(f"Touchscreen: {err}", flush=True)
            finally:
                self.active=False
                self.pending=None
                if device: device.close()
            time.sleep(3)


def apply_night_mode(img, ui):
    mode = ui.dim if ui else 0
    if not mode:
        return img
    level = (1.0, 0.5, 0.2)[mode % 3]
    lut = [round(v * level) for v in range(256)]
    if mode >= 3:
        red = img.convert("L").point(lut)
        black = Image.new("L", img.size, 0)
        return Image.merge("RGB", (red, black, black))
    return img.point(lut * 3)


def generateLCDImage(geo_display):
    # Create black background
    img = Image.new("RGB", (WIDTH, HEIGHT), "black")
    draw = ImageDraw.Draw(img)

    # Get County and grid
    county, county_abbr, grid = geo_display.get_county_grid()
    county_abbr = county_abbr or "UNK"
    with geo_display.lock:
        state_abbr = getattr(geo_display, "state", getattr(geo_display, "state_abbr", ""))
    if state_abbr:
        county = f"{county}, {state_abbr}"



    ui = getattr(geo_display, "touch_ui", None)
    if ui and ui.active and time.monotonic() < ui.instructions_until:
        lines = [("Touchscreen controls", 32), ("Tap county: name / abbreviation", 23), ("Tap speed: mph / km/h", 23), ("Tap clock: UTC / local", 23), ("Tap entry: time / miles / km", 23), ("Tap grid: details; status: next", 23), ("Double tap: brightness / red", 23), ("Swipe: pages; hold: help / exit", 23)]
        for i, (line, size) in enumerate(lines):
            font = fit_text(draw, line, FONT_BOLD if i == 0 else FONT_REGULAR, size, WIDTH-12)
            draw.text((WIDTH//2, 20+i*39), line, font=font, fill="white", anchor="mm")
        return apply_night_mode(img, ui)
    if ui and ui.active and ui.page:
        if ui.page == 2:
            lines = ["Settings — tap to return", "County: " + ("Name/state" if ui.county_full else "Abbreviation"),
                     "Units: " + ("km/h" if ui.metric else "mph"), "Clock: " + ("Local" if ui.local else "UTC"),
                     "Entry: " + ("Time","Miles","Kilometers")[ui.distance]]
        else:
            lines = ["County details — tap to return", county, county_abbr + " / " + grid,
                     geo_display.get_gps_status(), "Entered: " + geo_display.get_entered_at() + " Z"]
        for n,line in enumerate(lines):
            font = fit_text(draw,line,FONT_REGULAR,27,WIDTH-20)
            draw.text((10,n*64+15),line,font=font,fill="white")
        return apply_night_mode(img, ui)
    speed = geo_display.get_speed() if hasattr(geo_display, "get_speed") else None
    speed_text = ""
    if speed is not None and speed >= 0.8:
        metric = ui.metric if ui else False
        speed_text = f"{round(speed * 3.6)} km/h" if metric else f"{round(speed * 2.236936)} mph"
    speed_font = load_font(FONT_BOLD, 18)
    speed_width = draw.textlength(speed_text, font=speed_font) if speed_text else 0
    county_label = county if ui and ui.county_full else county_abbr
    county_top = 30 if speed_text else 0
    abbreviation_font = fit_text(draw, county_label, FONT_BOLD, 112 if not speed_text else 100, WIDTH - 4)
    grid_font = fit_text(draw, grid, FONT_BOLD, 64, WIDTH - 4)
    highlight = geo_display.highlight_county() if hasattr(geo_display, "highlight_county") else False
    grid_highlight = geo_display.highlight_grid() if hasattr(geo_display, "highlight_grid") else False
    for label, font, top, flash in (
        (county_label, abbreviation_font, county_top, highlight),
        (grid, grid_font, 120, grid_highlight),
    ):
        left, upper, right, bottom = draw.textbbox((0, 0), label, font=font)
        x = (WIDTH - (right - left)) // 2 - left
        if flash:
            draw.rectangle((0, top, WIDTH - 1, top + bottom - upper), fill="white")
        draw.text((x, top - upper), label, fill="black" if flash else "white", font=font)
    if speed_text:
        left, upper, right, bottom = draw.textbbox((0, 0), speed_text, font=speed_font)
        draw.text((WIDTH - 4 - right, 2 - upper), speed_text, fill="white", font=speed_font)
    entered_at = geo_display.get_entered_at() if hasattr(geo_display, "get_entered_at") else "--:--"
    here_for = geo_display.get_here_for() if hasattr(geo_display, "get_here_for") else "--:--"
    entered_text = f"Entered: {entered_at} Z ({here_for} total)"
    miles = geo_display.get_travel_miles() if hasattr(geo_display, "get_travel_miles") else None
    if miles is not None:
        phase = (0,1,3)[ui.distance] if ui else 0
        if phase == 1:
            entered_text = f"Miles traveled in county: {miles:.1f}"
        elif phase == 3:
            entered_text = f"Km traveled in county: {miles * 1.609344:.1f}"
    if hasattr(geo_display, "gps_now"):
        with geo_display.lock:
            current = geo_display.gps_now()
    else:
        current = datetime.datetime.now(datetime.timezone.utc)
    if current is None:
        clock_text = "--:--:-- (GPS stale)"
    else:
        utc = current.astimezone(datetime.timezone.utc)
        local = utc.astimezone()
        clock_text = f"{local:%H:%M:%S %Z}" if ui and ui.local else f"{utc:%H:%M:%S} Z"
    for text, top, size in ((clock_text, 185, 40), (entered_text, 238, 26)):
        font = fit_text(draw, text, FONT_REGULAR, size, WIDTH - 4)
        left, upper, right, bottom = draw.textbbox((0, 0), text, font=font)
        draw.text(((WIDTH - (right - left)) // 2 - left, top - upper),
                  text, fill="white", font=font)
    status_text = status_cycle.text(geo_display)
    status_font = fit_text(draw, status_text, FONT_REGULAR, 24, WIDTH - 40)
    left, upper, right, _ = draw.textbbox((0, 0), status_text, font=status_font)
    draw.text(((WIDTH - (right - left)) // 2 - left, 280 - upper),
              status_text, fill="red" if status_is_bad(status_text) else "white", font=status_font)
    return apply_night_mode(img, ui)

def main():
    parser = OptionParser()
    parser.add_option("-p", "--port", dest="port",
                    help="GPS serial port")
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
        geo_display.stop_detector()
        sys.exit(0)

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
            if (geo_display.mode == 0 and geo_display.detector_thread
                    and not geo_display.detector_thread.is_alive()):
                raise RuntimeError("GPS detector stopped; restarting the container is required")
            img = generateLCDImage(geo_display)
            write_fb(img, flip_screen=opts.flip_screen)
            if hdmi:
                hdmi.write(img)
            time.sleep(0.2)
    finally:
        if hdmi:
            hdmi.close()
        if history_server:
            history_server.shutdown()
            history_server.server_close()
        geo_display.stop_detector()


if __name__ == "__main__":
    main()
