#!/usr/bin/env bash
# Needs Xcode 16 or newer.
#   build.sh test   the unit tests, and the whole app in a simulator against the demo server; screenshots in build/shots
#   build.sh ipa    build/fan-control.ipa, unsigned: AltStore, SideStore or Sideloadly sign it with your own Apple ID
set -euo pipefail
cd "$(dirname "$0")"
VERSION_NAME=${VERSION_NAME:-0.0.0}
VERSION_NAME=${VERSION_NAME%%-*}
mkdir -p build

case "${1:-}" in
test)
  id=$(xcrun simctl list devices available | grep -E '^ +iPhone' | tail -1 | grep -oE '[0-9A-F]{8}(-[0-9A-F]{4}){3}-[0-9A-F]{12}')
  python3 ../fixtures.py serve > build/server.log 2>&1 &
  trap 'kill %1' EXIT
  rm -rf build/test.xcresult build/shots
  ok=0
  xcodebuild test -project FanControl.xcodeproj -scheme FanControl -destination "id=$id" -derivedDataPath build/derived \
    -resultBundlePath build/test.xcresult -parallel-testing-enabled NO -quiet || ok=$?
  xcrun xcresulttool get test-results tests --path build/test.xcresult --compact | grep -oE '"name":"[^"]*(failed|Fail|rror)[^"]*"' || true
  xcrun xcresulttool export attachments --path build/test.xcresult --output-path build/shots > /dev/null || true
  [[ $ok == 0 ]] || curl -sk https://127.0.0.1:18443/ca.crt | openssl x509 -noout -text
  exit $ok
  ;;
ipa)
  xcodebuild build -project FanControl.xcodeproj -scheme FanControl -configuration Release -destination "generic/platform=iOS" -derivedDataPath build/derived \
    MARKETING_VERSION="$VERSION_NAME" CURRENT_PROJECT_VERSION="${BUILD_NUMBER:-1}" CODE_SIGNING_ALLOWED=NO -quiet
  rm -rf build/Payload build/fan-control.ipa
  mkdir build/Payload
  cp -R build/derived/Build/Products/Release-iphoneos/FanControl.app build/Payload/
  (cd build && zip -qr fan-control.ipa Payload)
  ;;
*) sed -n '2,5p' "$0"; exit 2 ;;
esac
