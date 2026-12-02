#!/usr/bin/env bash
set -euo pipefail
BRANCH="${GEODETECTOR_BRANCH:-native-python-gps-ntp}"
if [[ "$EUID" -eq 0 ]]; then echo "Run as a normal sudo-capable user, not root" >&2; exit 1; fi
command -v sudo >/dev/null || { echo "sudo required" >&2; exit 1; }
command -v apt-get >/dev/null || { echo "Raspberry Pi OS/Debian required" >&2; exit 1; }
sudo apt-get update
sudo apt-get install -y git curl python3 python3-venv python3-pip fonts-dejavu-core gpsd gpsd-clients chrony fbset iw
if [[ ! -d /opt/n4haiGeoDetector/.git ]]; then
  sudo git clone --branch "$BRANCH" --single-branch https://github.com/n4haiham/n4haiGeoDetector.git /opt/n4haiGeoDetector
else
  sudo git -C /opt/n4haiGeoDetector fetch origin "$BRANCH"
  sudo git -C /opt/n4haiGeoDetector checkout "$BRANCH"
  sudo git -C /opt/n4haiGeoDetector pull --ff-only origin "$BRANCH"
fi
sudo python3 -m venv /opt/n4haiGeoDetector/.venv
sudo /opt/n4haiGeoDetector/.venv/bin/pip install -r /opt/n4haiGeoDetector/requirements.txt
sudo groupadd -f geodetector
if ! id -u geodetector >/dev/null 2>&1; then
  sudo useradd --system --gid geodetector --groups video --home /var/lib/n4hai-geodetector --shell /usr/sbin/nologin geodetector
fi
sudo install -d -o geodetector -g geodetector /var/lib/n4hai-geodetector
sudo install -d -m 755 /opt/n4haiGeoDetector/boundaries
[[ -f /etc/n4hai-geodetector.env ]] || sudo install -m 644 /opt/n4haiGeoDetector/deploy/geodetector.env.example /etc/n4hai-geodetector.env
sudo install -m 755 /opt/n4haiGeoDetector/scripts/run-native.sh /usr/local/bin/n4hai-geodetector-run
sudo install -m 644 /opt/n4haiGeoDetector/deploy/n4hai-geodetector.service /etc/systemd/system/
source /etc/n4hai-geodetector.env
gps="${GPS_DEVICE:-auto}"
if [[ "$gps" == auto ]]; then
  for p in /dev/serial/by-id/* /dev/ttyACM* /dev/ttyUSB*; do
    [[ -e "$p" ]] && { gps="$p"; break; }
  done
fi
if [[ "$gps" != auto ]]; then
  sudo tee /etc/default/gpsd >/dev/null <<EOF
START_DAEMON="true"
USBAUTO="false"
DEVICES="$gps"
GPSD_OPTIONS="-n"
EOF
  sudo systemctl enable --now gpsd.socket
  sudo systemctl restart gpsd.service || true
else
  echo "WARNING: No USB GPS detected. Set GPS_DEVICE then rerun installer." >&2
fi
sudo install -d /etc/chrony/conf.d
sudo tee /etc/chrony/conf.d/n4hai-geodetector.conf >/dev/null <<EOF
# GPS NMEA from gpsd (receiver need not have PPS)
refclock SHM 0 refid GPS precision 1e-1 offset 0.5 delay 0.2
allow ${NTP_ALLOW:-192.168.0.0/16}
EOF
if ! grep -Eq '^[[:space:]]*confdir[[:space:]]+/etc/chrony/conf.d' /etc/chrony/chrony.conf; then
  echo 'confdir /etc/chrony/conf.d' | sudo tee -a /etc/chrony/chrony.conf >/dev/null
fi
sudo systemctl enable --now chrony.service
sudo systemctl restart chrony.service
if [[ "${LCD_PROFILE:-piscreen}" == piscreen ]]; then
  bootconf=/boot/firmware/config.txt
  [[ -f "$bootconf" ]] || bootconf=/boot/config.txt
  if [[ -f "$bootconf" ]]; then
    grep -q '^dtparam=spi=on' "$bootconf" || echo 'dtparam=spi=on' | sudo tee -a "$bootconf" >/dev/null
    grep -q '^dtoverlay=piscreen,' "$bootconf" || echo 'dtoverlay=piscreen,drm,rotate=0' | sudo tee -a "$bootconf" >/dev/null
    echo "Configured ILI9486 piscreen overlay; REBOOT required"
  else
    echo "WARNING: no Raspberry Pi boot config found, LCD requires manual installation" >&2
  fi
elif [[ "${LCD_PROFILE:-piscreen}" != none ]]; then
  echo "WARNING: unknown LCD_PROFILE; no LCD overlay installed" >&2
fi
sudo systemctl daemon-reload
sudo systemctl enable n4hai-geodetector.service
sudo systemctl restart n4hai-geodetector.service || true
echo "Installed native GeoDetector. Reboot for LCD; then inspect systemctl status n4hai-geodetector."
echo "Add your county Overlay*.kml files to /opt/n4haiGeoDetector/boundaries."
echo "Time test: chronyc sources -v; GPS test: gpspipe -w -n 10"
