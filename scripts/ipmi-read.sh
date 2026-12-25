#!/bin/sh
# Prints this machine's identity and its BMC's sensors, for Fan Control. Runs as root from
# rack-fan-control-ipmi@.service, once per connection to its socket. It takes no input and has no
# options: reading the sensors is all it can do.
set -u
cache=${CACHE_DIRECTORY:-/run}/sdr
printf 'uuid %s\n' "$(cat /sys/class/dmi/id/product_uuid 2>/dev/null)"
# the sensor list takes a BMC seconds to give and does not change while it runs: keep it, for a day
if [ ! -s "$cache" ] || [ -n "$(find "$cache" -mmin +1440 2>/dev/null)" ]; then
  timeout 60 ipmitool -I open sdr dump "$cache.new" >/dev/null 2>&1 && mv -f "$cache.new" "$cache"
fi
if [ -s "$cache" ]; then
  timeout 15 ipmitool -I open -S "$cache" sdr elist full 2>&1 && exit 0
  rm -f "$cache"  # the BMC's firmware changed: read it anew
fi
timeout 60 ipmitool -I open sdr elist full 2>&1
