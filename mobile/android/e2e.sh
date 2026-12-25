#!/usr/bin/env bash
# The whole app on a running emulator, against the demo server. Its screenshots land in build/shots.
set -euo pipefail
cd "$(dirname "$0")"
APP=io.github.palermostest25.fancontrol
export PATH=$PATH:${ANDROID_HOME:-$HOME/Android/Sdk}/platform-tools
mkdir -p build
python3 ../fixtures.py serve 10.0.2.2 > build/server.log 2>&1 &
trap 'kill %1' EXIT
# shellcheck disable=SC2016 # the loop runs on the device
adb wait-for-device shell 'until [ "$(getprop sys.boot_completed)" = 1 ]; do sleep 1; done'
adb shell settings put global window_animation_scale 0
adb uninstall $APP > /dev/null 2>&1 || true
adb install -r app/build/outputs/apk/debug/app-debug.apk
adb install -r app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk
adb shell am instrument -w $APP.test/androidx.test.runner.AndroidJUnitRunner | tee build/e2e.log
rm -rf build/shots
adb pull -q /sdcard/Android/data/$APP/files build/shots || true
grep -q "^OK (" build/e2e.log
