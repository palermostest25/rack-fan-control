# Apps for Android and iPhone

Native apps, one per platform. They talk to your own Fan Control and to nothing else, except for asking GitHub once a
day whether there is a newer version. Point them at the page that shows every machine (*Systems*), or at one machine's.

- Every server: temperatures, fan speeds, what is being asked for and why, and whether it is confirmed.
- For servers driven by [minimums](floors.md): the **fan curves** with points to drag, the least and the most a profile
  asks for, a temperature to hold; and for a while or until cancelled a minimum, a temperature, more cooling, another
  profile or full speed. Turning control on and off.
- Other servers are shown with their readings; their fan settings are on the web page.

The apps need Fan Control 3.0 or newer; the limit of a profile needs 3.1 on the machine itself.

## Installing

**Android** 8 or newer: open [`fan-control.apk`](https://github.com/palermostest25/rack-fan-control/releases/latest/download/fan-control.apk)
on the phone and allow the browser to install it. The app says when there is a newer one, which installs over it.

**iPhone and iPad**, iOS 17 or newer: [`fan-control.ipa`](https://github.com/palermostest25/rack-fan-control/releases/latest/download/fan-control.ipa)
is not signed, since Apple only lets paid developer accounts give apps to others. Sign it with your own Apple ID through
[AltStore](https://altstore.io), SideStore or Sideloadly; with a free account it has to be renewed every 7 days, which
AltStore and SideStore do by themselves. Or open `mobile/ios/FanControl.xcodeproj` in Xcode, choose your team and run it.

## The first connection

Write the address as in the browser, such as `192.168.1.20:8444`, and the password. Fan Control makes its own
certificate, so the app shows its fingerprint and asks. Compare it with the one on the web page, under *Systems*. From
then on it accepts only certificates of that installation, including renewed ones, and sends nothing to any other.

The password is not kept: the app holds a session of 30 days, encrypted by the phone, and asks again after it.
Signing out ends it on the server too.

Away from home, use a VPN such as Tailscale or WireGuard rather than opening Fan Control to the internet.

## Building and testing

`mobile/fixtures.py` runs a demo server; both apps are tested against it, whole, in an emulator.

```sh
cd mobile/android && ./gradlew testDebugUnitTest assembleDebug assembleDebugAndroidTest && ./e2e.sh   # with an emulator running
cd mobile/ios && ./build.sh test                                                                    # on a Mac with Xcode 16
```
