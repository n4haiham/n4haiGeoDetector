"""Browser view and backup/clear management of the last 24 hours of county entries."""

import argparse
import csv
import datetime
import html
import json
import os
import secrets
import shutil
import tempfile
from pathlib import Path
from io import StringIO
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
from urllib.parse import urlsplit, parse_qs

CSV_FIELDS = ("datetime_gmt", "grid_square", "county", "county_abbr", "state_abbr")


def render_csv(entries):
    output = StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=CSV_FIELDS, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(sorted(entries, key=lambda row: row.get("datetime_gmt") or ""))
    return output.getvalue()


def recent_entries(log_path, now=None):
    now = now or datetime.datetime.now(datetime.timezone.utc)
    cutoff = now - datetime.timedelta(hours=24)
    entries = []
    try:
        with open(log_path, newline="", encoding="utf-8") as source:
            for row in csv.DictReader(source):
                if row.get("event") != "county_entered":
                    continue
                try:
                    timestamp = datetime.datetime.strptime(
                        row["datetime_gmt"], "%Y-%m-%d %H:%M:%S GMT"
                    ).replace(tzinfo=datetime.timezone.utc)
                except (KeyError, ValueError, TypeError):
                    continue
                if cutoff <= timestamp <= now:
                    entries.append((timestamp, row))
    except FileNotFoundError:
        pass
    entries.sort(key=lambda entry: entry[0], reverse=True)
    return [row for _timestamp, row in entries]


def render_page(entries, token=""):
    fields = CSV_FIELDS
    rows = "".join("<tr>" + "".join(
        f"<td>{html.escape(row.get(field) or '')}</td>" for field in fields
    ) + "</tr>" for row in entries)
    if not rows:
        rows = '<tr><td colspan="5">No county changes in the last 24 hours.</td></tr>'
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="15">
<title>County changes</title>
<style>
body {{font-family:system-ui,sans-serif;margin:24px;background:#151719;color:#eee}}
.table {{overflow-x:auto}} table {{border-collapse:collapse;width:100%}}
th,td {{text-align:left;padding:12px;border-bottom:1px solid #444}}
th {{background:#292d31}} tbody tr:nth-child(even) {{background:#202427}}
p {{color:#bfc6ce}}
.download {{display:inline-block;padding:10px 16px;margin-bottom:18px;
background:#eee;color:#151719;border-radius:6px;text-decoration:none;font-weight:600}}
.clear-form {{display:inline-block;margin-left:12px}}
.clear {{background:#b91c1c;color:white;border:0;border-radius:6px;padding:10px 16px;font:inherit;font-weight:600;cursor:pointer}}
</style></head><body><h1>County changes</h1>
<p>Last 24 hours · newest first · times in GMT · refreshes every 15 seconds</p>
<a class="download" href="/location">Current Location</a> <a class="download" href="/location_log.csv" download>Download Location Log</a> <a class="download" href="/counties.csv" download>Download CSV</a>
<form class="clear-form" method="post" action="/clear" onsubmit="return confirm('Are you sure you want to clear all county entries? A backup will be saved first.');">
<input type="hidden" name="token" value="{html.escape(token, quote=True)}">
<button class="clear" type="submit">Clear History</button></form>
<div class="table"><table><thead><tr><th scope="col">Date/time (GMT)</th>
<th scope="col">Grid square</th><th scope="col">County</th>
<th scope="col">County abbreviation</th><th scope="col">State</th></tr></thead>
<tbody>{rows}</tbody></table></div></body></html>"""


def backup_and_clear(log_path):
    path = Path(log_path)
    if not path.exists():
        return None
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    backup = path.with_name(f"{path.stem}.{stamp}.bak.csv")
    # Complete and flush the backup before replacing the active log.
    with path.open("rb") as source, backup.open("xb") as dest:
        shutil.copyfileobj(source, dest)
        dest.flush()
        os.fsync(dest.fileno())
    fd, temp = tempfile.mkstemp(prefix=".county-history-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", newline="", encoding="utf-8") as output:
            csv.writer(output).writerow(("datetime_gmt", "event", "grid_square",
                                         "county", "county_abbr", "state_abbr"))
            output.flush()
            os.fsync(output.fileno())
        os.chmod(temp, path.stat().st_mode & 0o777)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    return backup


def render_location(data):
    def esc(value):
        return html.escape(str(value)) if value is not None else "Unknown"
    valid = data["gps_valid"]
    status = "GPS valid" if valid else "GPS unavailable or stale — last known location"
    elapsed = data["seconds_in_county"]
    duration = "Unknown" if elapsed is None else f"{elapsed//3600:02d}:{elapsed//60%60:02d}:{elapsed%60:02d}"
    entered = data["entered_at_utc"]
    if entered:
        try:
            entered = datetime.datetime.fromisoformat(entered.replace("Z", "+00:00")).astimezone(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S Z")
        except (ValueError, TypeError):
            pass
    fields = (("State", data["state"]), ("County abbreviation", data["county_abbreviation"]),
              ("Maidenhead grid", data["grid_square"]), ("County entered (UTC)", entered),
              ("Elapsed since entry", duration), ("GPS fix", data["gps_fix"]),
              ("Satellites", data["satellites_used"]), ("Position age (seconds)", data["position_age_seconds"]))
    rows = "".join(f"<div><small>{esc(k)}</small><strong>{esc(v)}</strong></div>" for k,v in fields)
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="5"><title>Current location</title>
<style>
body {{background:#151719;color:#eee;font:16px system-ui,sans-serif;margin:24px}}
main {{max-width:760px;margin:auto}} section {{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px}}
section div {{background:#25292d;padding:16px;border-radius:8px;overflow-wrap:anywhere}}
small,strong {{display:block}} small {{color:#bbc4cd;margin-bottom:8px}} strong {{font-size:1.3rem}}
a {{color:#9ed0ff;margin-right:16px}} .status {{color:{'#9ee6a8' if valid else '#ff9b9b'}}}
</style></head><body><main><h1>N4HAI GeoDetector</h1>
<p class="status">{status}</p><h2>{esc(data["county_name"])} · {esc(data["state"])}</h2>
<section>{rows}</section><p>Refreshes every 5 seconds</p>
<nav><a href="/">County history</a><a href="/api/v1/location">JSON API</a></nav>
</main></body></html>"""


def make_server(log_path, host, port, lock=None, location_provider=None):
    lock = lock or threading.Lock()

    token = secrets.token_urlsafe(32)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            if urlsplit(self.path).path != "/clear":
                self.send_error(404)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 4096:
                    raise ValueError()
                fields = parse_qs(self.rfile.read(length).decode("utf-8"))
                if not secrets.compare_digest(fields.get("token", [""])[0], token):
                    self.send_error(403)
                    return
            except (ValueError, UnicodeError):
                self.send_error(400)
                return
            try:
                with lock:
                    backup_and_clear(log_path)
            except OSError:
                self.send_error(500, "Unable to back up or clear county history")
                return
            self.send_response(303)
            self.send_header("Location", "/")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/location_log.csv":
                try:
                    with lock:
                        file = Path(log_path).with_name("location_log.csv").open("rb")
                        size = os.fstat(file.fileno()).st_size
                except FileNotFoundError:
                    self.send_error(404, "No location log yet")
                    return
                with file:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/csv; charset=utf-8")
                    self.send_header("Content-Disposition", 'attachment; filename="location_log.csv"')
                    self.send_header("Content-Length", str(size))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    while size:
                        chunk = file.read(min(size,65536))
                        if not chunk: break
                        self.wfile.write(chunk)
                        size -= len(chunk)
                return
            if path in ("/location", "/api/v1/location"):
                if location_provider is None:
                    self.send_error(503, "Live location unavailable")
                    return
                data = location_provider()
                api = path == "/api/v1/location"
                body = (json.dumps(data, indent=2) if api else render_location(data)).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8" if api else "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path not in ("/", "/counties", "/counties.csv"):
                self.send_error(404)
                return
            try:
                with lock:
                    entries = recent_entries(log_path)
            except OSError:
                self.send_error(500, "Unable to read county history")
                return
            download = path == "/counties.csv"
            body = (render_csv(entries) if download else render_page(entries, token)).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8" if download
                             else "text/html; charset=utf-8")
            if download:
                self.send_header("Content-Disposition", 'attachment; filename="county_changes_24h.csv"')
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return ThreadingHTTPServer((host, port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", required=True, help="Path to county_entries.csv")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8081)
    args = parser.parse_args()
    server = make_server(args.log, args.host, args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
