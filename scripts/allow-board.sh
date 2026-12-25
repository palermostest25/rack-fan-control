#!/bin/sh
# Loads the driver of the motherboard's fan chip and lets one user write its fan curves' points, and nothing
# else of it. Run as root at every start: allow-board.sh USER_OR_UID
set -eu
who=${1:?usage: allow-board.sh USER_OR_UID}
modprobe nct6775 2>/dev/null || true
found=0
for chip in /sys/class/hwmon/hwmon*; do
  case $(cat "$chip/name" 2>/dev/null) in nct6*) ;; *) continue ;; esac
  for f in "$chip"/pwm*_auto_point*_pwm; do
    [ -e "$f" ] || continue
    chown "$who" "$f"
    found=1
  done
done
[ "$found" = 1 ] || echo "no supported motherboard fan chip was found" >&2
