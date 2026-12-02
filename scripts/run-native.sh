#!/usr/bin/env bash
set -euo pipefail
set -a
source /etc/n4hai-geodetector.env
set +a
fb="${FB_DEVICE:-auto}"
if [[ "$fb" == auto ]]; then
 fb=""
 for dev in /dev/fb*; do
  [[ -e "$dev" ]] || continue
  if fbset -fb "$dev" -i 2>/dev/null | grep -Eq 'geometry[[:space:]]+480[[:space:]]+320[[:space:]]+480[[:space:]]+320[[:space:]]+16';then fb="$dev";break;fi
 done
 [[ -n "$fb" ]] || { echo "No 480x320 RGB565 framebuffer; set FB_DEVICE" >&2;exit 1; }
fi
args=(--framebuffer "$fb" --history-port "${HISTORY_PORT:-8081}")
[[ "${FLIP_SCREEN:-false}" == true ]] && args+=(--flip-screen)
[[ "${HDMI_MIRROR:-false}" == true ]] && args+=(--hdmi-device "${HDMI_DEVICE:-/dev/fb1}")
[[ -n "${BOUNDARY_FILE:-}" ]] && args+=(--boundary "$BOUNDARY_FILE")
cd /opt/n4haiGeoDetector
exec /opt/n4haiGeoDetector/.venv/bin/python native_app.py "${args[@]}"
