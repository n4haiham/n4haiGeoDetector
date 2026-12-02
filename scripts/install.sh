#!/usr/bin/env bash
set -euo pipefail
if [[ $EUID -eq 0 ]]; then echo "Run as normal user with sudo permissions" >&2; exit 1; fi
sudo apt-get update
sudo apt-get install -y git python3 python3-venv python3-pip gpsd gpsd-clients chrony fbset iw fonts-dejavu-core python3-evdev
if [[ ! -d /opt/n4haiGeoDetector/.git ]]; then
  sudo git clone --branch native-python-gps-ntp https://github.com/n4haiham/n4haiGeoDetector.git /opt/n4haiGeoDetector
else
  sudo git -C /opt/n4haiGeoDetector fetch origin native-python-gps-ntp
  sudo git -C /opt/n4haiGeoDetector checkout native-python-gps-ntp
  sudo git -C /opt/n4haiGeoDetector pull --ff-only origin native-python-gps-ntp
fi
sudo python3 -m venv --system-site-packages /opt/n4haiGeoDetector/.venv
sudo /opt/n4haiGeoDetector/.venv/bin/pip install -r /opt/n4haiGeoDetector/requirements.txt
sudo groupadd -f geodetector
id geodetector >/dev/null 2>&1 || sudo useradd --system --gid geodetector --groups video --home /var/lib/n4hai-geodetector --shell /usr/sbin/nologin geodetector
sudo usermod -aG input geodetector
sudo install -d -o geodetector -g geodetector /var/lib/n4hai-geodetector
sudo install -d /opt/n4haiGeoDetector/boundaries
[[ -e /etc/n4hai-geodetector.env ]] || sudo install -m 644 /opt/n4haiGeoDetector/deploy/native.env /etc/n4hai-geodetector.env
sudo install -m 755 /opt/n4haiGeoDetector/scripts/run-native.sh /usr/local/bin/n4hai-geodetector-run
sudo install -m 644 /opt/n4haiGeoDetector/deploy/native.service /etc/systemd/system/n4hai-geodetector.service
source /etc/n4hai-geodetector.env
gps="${GPS_DEVICE:-auto}"
if [[ "$gps" == auto ]]; then
 for p in /dev/serial/by-id/* /dev/ttyACM* /dev/ttyUSB*; do
  if [[ -e "$p" ]]; then gps="$p";break;fi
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
 echo "GPS not found. Set GPS_DEVICE in /etc/n4hai-geodetector.env and rerun." >&2
fi
sudo mkdir -p /etc/chrony/conf.d
sudo tee /etc/chrony/conf.d/n4hai-geodetector.conf >/dev/null <<EOF
refclock SHM 0 refid GPS precision 1e-1 offset 0.5 delay 0.2
allow ${NTP_ALLOW:-192.168.0.0/16}
EOF
grep -Eq '^[[:space:]]*confdir[[:space:]]+/etc/chrony/conf.d' /etc/chrony/chrony.conf || echo 'confdir /etc/chrony/conf.d' | sudo tee -a /etc/chrony/chrony.conf >/dev/null
sudo systemctl enable --now chrony
sudo systemctl restart chrony
if [[ "${LCD_PROFILE:-piscreen}" == piscreen ]]; then
 boot=/boot/firmware/config.txt
 [[ -f $boot ]] || boot=/boot/config.txt
 if [[ -f $boot ]]; then
  grep -q '^dtparam=spi=on' "$boot" || echo 'dtparam=spi=on' | sudo tee -a "$boot" >/dev/null
  grep -Eq '^dtoverlay=piscreen(,|$)' "$boot" || echo 'dtoverlay=piscreen,drm,rotate=0' | sudo tee -a "$boot" >/dev/null
  echo "LCD overlay added; reboot required"
 else
  echo "Could not locate Raspberry Pi boot config" >&2
 fi
fi
sudo systemctl daemon-reload
sudo systemctl enable n4hai-geodetector
sudo systemctl restart n4hai-geodetector || true
echo "Install complete. Reboot, add Overlay*.kml files to /opt/n4haiGeoDetector/boundaries, then restart the service."
echo "Check: gpspipe -w -n 10; chronyc sources -v; sudo journalctl -u n4hai-geodetector -n 40"
