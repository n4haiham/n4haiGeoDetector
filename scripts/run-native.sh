#!/usr/bin/env bash
set -euo pipefail
source /etc/n4hai-geodetector.env
args=(--gps-host 127.0.0.1 --gps-port 2947 --history-port "${HISTORY_PORT:-8081}")
if [[ "${FB_DEVICE:-auto}" == auto ]]; then
  fb=""
  for p in /sys/class/graphics/fb*; do
    [[ -e "$p/name" ]] || continue
    candidate="/dev/$(basename "$p")"
    if command -v fbset >/dev/null 2>&1 && fbset -fb "$candidate" -i 2>/dev/null | grep -Eq 'geometry[[:space:]]+480[[:space:]]+320[[:space:]]+480[[:space:]]+320[[:space:]]+16'; then
      fb="$candidate"; break
    fi
  done
  [[ -n "$fb" ]] || { echo "No RGB565 480x320 framebuffer found. See README and set FB_DEVICE." >&2; exit 1; }
else
  fb="$FB_DEVICE"
fi
args+=(--framebuffer "$fb")
[[ "${FLIP_SCREEN:-false}" == true ]] && args+=(--flip-screen)
[[ "${HDMI_MIRROR:-false}" == true ]] && args+=(--hdmi-device "${HDMI_DEVICE:-/dev/fb1}")
[[ -n "${BOUNDARY_FILE:-}" ]] && args+=(--boundary "$BOUNDARY_FILE")
cd /opt/n4haiGeoDetector
exec /opt/n4haiGeoDetector/.venv/bin/python displaygeo.py "${args[@]}"
