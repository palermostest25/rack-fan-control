#!/bin/bash
# The native installation, on a disposable machine with systemd (CI). Run as root; never on a machine you keep.
set -euxo pipefail
[ -n "${CI:-}" ] || { echo "only in CI: it installs, breaks and removes Fan Control on this machine"; exit 1; }
cd "$(dirname "$0")/.."
unit=rack-fan-control.service cur=/opt/rack-fan-control/current
up() { for _ in $(seq 60); do rack-fan-control status --json >/dev/null 2>&1 && return 0; sleep 1; done; journalctl -u $unit -n 60 --no-pager; return 1; }

./install.sh --check || true
test ! -e /opt/rack-fan-control                       # looking changes nothing
printf 'a-long-ci-password\n' > /tmp/pw
echo 3.0.0-ci1 > VERSION
./install.sh --yes --bind 127.0.0.1 --port 18443 --web-password-file /tmp/pw --install-packages --hardware none
up
systemctl is-enabled $unit
curl -fsk https://127.0.0.1:18443/livez
curl -fsS --cacert <(curl -fsk https://127.0.0.1:18443/ca.crt) https://127.0.0.1:18443/livez
curl -fsk -c /tmp/jar -H 'Content-Type: application/json' -d '{"password":"a-long-ci-password"}' https://127.0.0.1:18443/api/login
test "$(stat -c %a /etc/rack-fan-control/secrets)" = 700
test "$(stat -c %a /var/lib/rack-fan-control)" = 700
! tr '\0' '\n' < "/proc/$(systemctl show -p MainPID --value $unit)/environ" | grep a-long-ci-password
test "$(ps -o user:32= -p "$(systemctl show -p MainPID --value $unit)" | tr -d ' ')" = rack-fan-control
systemd-analyze security --no-pager $unit | tail -1

# a crash: it comes back by itself
kill -9 "$(systemctl show -p MainPID --value $unit)"; sleep 7; up

# an upgrade keeps the data; a version that cannot start is undone
rack-fan-control token create thermal kept > /dev/null
echo 3.0.0-ci2 > VERSION; ./install.sh --upgrade; up
test "$(cat $cur/VERSION)" = 3.0.0-ci2
rack-fan-control token list | grep kept
cp app.py /tmp/app.py; echo 'raise SystemExit("broken on purpose")' > app.py; echo 3.0.0-ci3 > VERSION
! ./install.sh --upgrade
up; test "$(cat $cur/VERSION)" = 3.0.0-ci2
cp /tmp/app.py app.py

./install.sh --rollback; up; test "$(cat $cur/VERSION)" = 3.0.0-ci1
rack-fan-control token list | grep kept
$cur/install.sh --uninstall
! systemctl cat $unit
test ! -e /opt/rack-fan-control; test -d /var/lib/rack-fan-control
rm VERSION; ./install.sh --yes --bind 127.0.0.1 --port 18443 --hardware none   # again, over the kept data
up; rack-fan-control token list | grep kept
$cur/install.sh --uninstall --purge
test ! -e /var/lib/rack-fan-control
echo "installation: all good"
