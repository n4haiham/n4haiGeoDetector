#!/usr/bin/env python3
"""Native GeoDetector: gpsd JSON, original county/KML and LCD engine."""
import math
import argparse, csv, datetime as dt, json, os, socket, threading, time
from arGeoDetector import arGeoDetector
from displaygeo import generateLCDImage, LCDRenderer, HDMIMirror, TouchUI
from county_history_web import make_server

UTC = dt.timezone.utc

class GeoState:
    def __init__(self, boundaries, data):
        self.lock = threading.RLock()
        self.engine = arGeoDetector(None, lambda msg: None)
        self.engine.loadBoundaries(boundaries)
        self.county = "Unknown"
        self.abbr = "UNK"
        self.state = ""
        self.grid = "------"
        self.identity = None
        self.last_grid = None
        self.entered = None
        self.entered_tick = None
        self.county_flash = 0
        self.grid_flash = 0
        self.fix = 0
        self.sats = None
        self.sats_visible = None
        self.last_tpv = None
        self.last_position = None
        self.speed_mps = None
        self.speed_tick = None
        self.utc = None
        self.utc_tick = None
        os.makedirs(data, exist_ok=True)
        self.county_log = os.path.join(data, "county_entries.csv")
        self.location_log = os.path.join(data, "location_log.csv")
        self.miles = 0.0
        self.moving_since = None
        self.travel_point = None
        self.last_log_tick = None
        self.resume_row = None
        try:
            with open(self.location_log, newline="", encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    try:
                        float(row["miles_in_county"])
                        dt.datetime.fromisoformat(row["entered_at_utc"])
                        self.resume_row = row
                    except (ValueError, TypeError, KeyError):
                        continue
        except FileNotFoundError:
            pass

    def get_travel_miles(self):
        with self.lock:
            speed = self.get_speed()
            if speed is None or speed < 4.4704 or self.moving_since is None or time.monotonic()-self.moving_since < 10:
                return None
            return self.miles if self.identity else None

    def write_travel(self, stamp, xy, event):
        fields = ("datetime_utc","event","state","county","county_abbr","entered_at_utc",
                  "latitude","longitude","speed_mph","miles_in_county")
        with open(self.location_log, "a", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            if not f.tell(): writer.writerow(fields)
            writer.writerow((stamp.isoformat(),event,self.state,self.county,self.abbr,
                             self.entered.isoformat(),xy[1],xy[0],
                             round((self.get_speed() or 0)*2.236936,2),round(self.miles,6)))
            f.flush()
            os.fsync(f.fileno())

    def track_travel(self, stamp, xy):
        now = time.monotonic()
        speed = self.get_speed()
        if speed is None or speed < 4.4704:
            self.moving_since = self.travel_point = self.last_log_tick = None
            return
        if self.moving_since is None:
            self.moving_since = now
        if now-self.moving_since < 10:
            return
        if self.last_log_tick is not None and now-self.last_log_tick < 5:
            return
        if self.travel_point is not None and self.last_log_tick is not None and now-self.last_log_tick <= 15:
            lon1,lat1 = map(math.radians,self.travel_point)
            lon2,lat2 = map(math.radians,xy)
            h = math.sin((lat2-lat1)/2)**2 + math.cos(lat1)*math.cos(lat2)*math.sin((lon2-lon1)/2)**2
            meters = 6371000*2*math.asin(math.sqrt(min(1,max(0,h))))
            if meters < 15:
                return
            if meters <= 75*(now-self.last_log_tick):
                self.miles += meters/1609.344
        self.travel_point = xy
        self.last_log_tick = now
        self.write_travel(stamp,xy,"position")

    def location_snapshot(self):
        with self.lock:
            now = time.monotonic()
            age = None if self.last_position is None else max(0, int(now-self.last_position))
            valid = self.fix >= 2 and age is not None and now-self.last_position <= 15
            return {
                "state": self.state or None,
                "county_name": self.county if self.abbr not in ("UNK", "-", "") else None,
                "county_abbreviation": self.abbr if self.abbr not in ("UNK", "-", "") else None,
                "grid_square": self.grid if self.grid != "------" else None,
                "entered_at_utc": self.entered.isoformat().replace("+00:00", "Z") if self.entered else None,
                "seconds_in_county": max(0, int(now-self.entered_tick)) if self.entered_tick is not None else None,
                "gps_valid": valid,
                "gps_fix": self.fix,
                "satellites_used": self.sats,
                "satellites_visible": self.sats_visible,
                "position_age_seconds": age,
            }

    def get_speed(self):
        with self.lock:
            if self.fix < 2 or self.speed_tick is None or time.monotonic()-self.speed_tick > 5:
                return None
            return self.speed_mps

    def gps_now(self):
        if self.utc is None or self.utc_tick is None or time.monotonic()-self.utc_tick > 15:
            return None
        return self.utc + dt.timedelta(seconds=max(0,time.monotonic()-self.utc_tick))

    def gps_time_string(self):
        with self.lock:
            current=self.gps_now()
            return current.strftime("%d %b %Y %H:%M:%S GMT") if current else "GPS time: waiting/stale"

    def get_county_grid(self):
        with self.lock: return self.county,self.abbr,self.grid
    def get_known_counties(self): return len(self.engine.boundaries)
    def get_entered_at(self):
        with self.lock: return self.entered.strftime("%H:%M") if self.entered else "--:--"
    def get_here_for(self):
        with self.lock:
            if self.entered_tick is None: return "--:--"
            h,m=divmod(int((time.monotonic()-self.entered_tick)//60),60)
            return f"{h:02d}:{m:02d}"
    def highlight_county(self):
        with self.lock: return time.monotonic()<self.county_flash
    def highlight_grid(self):
        with self.lock: return time.monotonic()<self.grid_flash
    def get_gps_status(self,show_age=False):
        with self.lock:
            if self.last_tpv is None: return "GPS update: waiting" if show_age else "GPS: waiting"
            age=int(time.monotonic()-self.last_tpv)
            if show_age: return f"GPS update: {age}s ago"
            return f"GPS: {self.fix}D / {self.sats if self.sats is not None else 'n/a'} sats" + (" stale" if age>15 else "")

    def log(self,stamp):
        with open(self.county_log,"a",newline="",encoding="utf-8") as f:
            w=csv.writer(f)
            if not f.tell(): w.writerow(["datetime_gmt","event","grid_square","county","county_abbr","state_abbr"])
            w.writerow([stamp.strftime("%Y-%m-%d %H:%M:%S GMT"),"county_entered",self.grid,self.county,self.abbr,self.state])

    def report(self,msg):
        with self.lock:
            kind=msg.get("class")
            if kind=="SKY":
                satellites = msg.get("satellites")
                used = msg.get("uSat")
                visible = msg.get("nSat")
                if isinstance(used, int) and used >= 0:
                    self.sats = used
                elif isinstance(satellites, list):
                    self.sats = sum(x.get("used") is True for x in satellites)
                if isinstance(visible, int) and visible >= 0:
                    self.sats_visible = visible
                elif isinstance(satellites, list):
                    self.sats_visible = len(satellites)
                return
            if kind!="TPV": return
            self.fix=int(msg.get("mode",0) or 0)
            self.last_tpv=time.monotonic()
            if self.fix<2:
                self.speed_mps = self.speed_tick = None
                self.moving_since = self.travel_point = self.last_log_tick = None
                return
            if "speed" in msg:
                speed = msg["speed"]
                self.speed_mps = float(speed) if isinstance(speed, (int, float)) and math.isfinite(speed) and speed >= 0 else None
                self.speed_tick = time.monotonic()
            if msg.get("time"):
                try:
                    self.utc=dt.datetime.fromisoformat(msg["time"].replace("Z","+00:00")).astimezone(UTC)
                    self.utc_tick=time.monotonic()
                except (ValueError,TypeError): pass
            if "lat" not in msg or "lon" not in msg: return
            xy=(float(msg["lon"]),float(msg["lat"]))
            if not (-180<=xy[0]<=180 and -90<=xy[1]<=90): return
            grid=self.engine.calcGridSquare(xy)
            county=self.engine.findCAIC(xy)
            self.last_position = time.monotonic()
            if grid!=self.last_grid:
                self.grid_flash=time.monotonic()+1
                self.last_grid=grid
            self.grid=grid
            if county is None:
                self.county, self.abbr, self.state = "Unknown", "UNK", ""
                self.identity = self.entered = self.entered_tick = None
                self.moving_since = self.travel_point = self.last_log_tick = None
                self.miles = 0.0
                return
            ident=(county.state_abbr,county.abbr,county.name)
            if ident != self.identity:
                self.entered = self.entered_tick = None
            self.county,self.abbr,self.state=county.name,county.abbr,county.state_abbr
            stamp=self.gps_now()
            if ident!=self.identity and county.abbr not in ("UNK","-","") and stamp:
                row = self.resume_row
                self.resume_row = None
                self.miles = 0.0
                self.travel_point = self.last_log_tick = self.moving_since = None
                self.entered=stamp
                self.entered_tick=time.monotonic()
                self.identity=ident
                if row and (row["state"],row["county_abbr"],row["county"]) == ident:
                    previous = dt.datetime.fromisoformat(row["entered_at_utc"])
                    if previous <= stamp:
                        self.entered = previous
                        self.entered_tick -= (stamp-previous).total_seconds()
                        self.miles = float(row["miles_in_county"])
                else:
                    self.county_flash=time.monotonic()+60
                    self.log(stamp)
                self.write_travel(stamp,xy,"visit")
            if stamp and self.identity == ident:
                self.track_travel(stamp,xy)

def gpsd_loop(state):
    while True:
        try:
            with socket.create_connection(("127.0.0.1",2947),timeout=10) as s:
                s.settimeout(20)
                s.sendall(b'?WATCH={"enable":true,"json":true};\n')
                with s.makefile("r",encoding="utf-8",errors="replace") as f:
                    for line in f:
                        try: state.report(json.loads(line))
                        except (ValueError,TypeError): pass
        except OSError as err:
            print("gpsd:",err,flush=True)
        time.sleep(3)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--boundary",default="/opt/n4haiGeoDetector/boundaries")
    p.add_argument("--framebuffer",default="/dev/fb0")
    p.add_argument("--flip-screen",action="store_true")
    p.add_argument("--hdmi-device")
    p.add_argument("--history-port",type=int,default=8081)
    args=p.parse_args()
    state=GeoState(args.boundary,os.environ.get("GEODETECTOR_DATA","/var/lib/n4hai-geodetector"))
    state.history_port = args.history_port
    if os.environ.get("TOUCH_ENABLED", "true").lower() != "false":
        state.touch_ui = TouchUI(args.flip_screen)
    threading.Thread(target=gpsd_loop,args=(state,),daemon=True).start()
    server=None
    mirror=None
    try:
        if args.history_port:
            server=make_server(state.county_log,"0.0.0.0",args.history_port,state.lock,location_provider=state.location_snapshot)
            threading.Thread(target=server.serve_forever,daemon=True).start()
        if args.hdmi_device:mirror=HDMIMirror(args.hdmi_device)
        renderer = LCDRenderer(args.framebuffer, args.flip_screen)
        ui = getattr(state, 'touch_ui', None)
        while True:
            if ui: ui.redraw.clear()
            img=generateLCDImage(state)
            changed = renderer.render(img)
            if mirror and changed:mirror.write(img)
            if ui: ui.redraw.wait(.5)
            else: time.sleep(.5)
    finally:
        if server:server.shutdown();server.server_close()
        if mirror:mirror.close()
if __name__=="__main__":
    main()
