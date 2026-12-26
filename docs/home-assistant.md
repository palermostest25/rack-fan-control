# Home Assistant

An integration for Home Assistant 2026.10 or newer: every server of your Fan Control becomes a device, with its
temperatures, fan speeds, the reason for them, and controls that cannot weaken a protection. It reads the page of your own
Fan Control every 15 seconds and talks to nothing else.

## Setting it up

1. **Fan Control**: update it to 3.2 or newer, the central page and every machine behind it. On the *Automation* page,
   create a control token.
2. **HACS**: three dots, *Custom repositories*, add `https://github.com/palermostest25/rack-fan-control` as an
   *Integration*, download **Rack Fan Control** and restart Home Assistant. Without HACS, copy
   `custom_components/rack_fan_control` of a release into the `custom_components` folder of your configuration.
3. *Settings*, *Devices & services*, *Add integration*, **Rack Fan Control**: the address (the central page shows every
   machine, one entry is enough) and the token.
4. Fan Control makes its own certificate, so Home Assistant shows its fingerprint before it sends the token. The same one is
   on Fan Control's *Systems* page. Accepting it trusts that installation's authority at this one address: a renewed
   certificate goes on working, another installation's does not, and you are asked again.

## What there is

| For every server | |
|---|---|
| Hottest CPU, Inlet air, Hottest drive, Power, Fan speed (%), Fan RPM | what the server reports; one it does not have is not made |
| Reason | why the fans turn as they do, in Fan Control's words |
| Problem | on when it does not answer, a protection acts, a fan does not follow or a security check failed; the attribute `detail` says which. A short *Reconnecting* is not one: the fans keep their last minimums |
| Failsafe | on while a protection has the fans |
| Duration of requests | how long full cooling, extra cooling and a hand-over last, 30 minutes until you change it; kept in Home Assistant |

| Driven by [minimums](floors.md) | |
|---|---|
| Requested minimum, Confirmed minimum, Phase | what is asked for, what is known to be in force, and what is going on |
| Profile | one of the profiles made in Fan Control, until it is changed; *Follow the schedule* gives the choice back |
| Full cooling | every fan to 100 %, for the duration; off ends it |
| Extra cooling | points on top of what the profile asks for, for the duration; 0 ends it |

| Whose speed is set | |
|---|---|
| Set speed | what Fan Control set, empty while the BMC has the fans |
| Mode, Fixed speed | setting the speed does not change the mode |
| Fans to the BMC | for the duration; off takes them back |

What is not there on purpose: monitoring or controlling, curves and limits, failsafe temperatures, baselines, certificates
and iLO resets. Those stay with an admin on the web page, and the token cannot change them. A quieter profile can lower the
minimums, but only to what an admin put into it, and the emergency, failure and component protections apply to all of them.

Fan Control does its work without Home Assistant. Automations add to it; do not build a protection out of them.

```yaml
# more cooling while the room is hot
triggers:
  - trigger: numeric_state
    entity_id: sensor.rack_1u_inlet_air
    above: 32
    for: "00:10:00"
actions:
  - action: number.set_value
    target: {entity_id: number.rack_1u_extra_cooling}
    data: {value: 15}
```

## When something is off

- *This token is not accepted*: it has to be a **control** token of the page whose address you gave, not of a machine behind it.
- No *Profile* or cooling controls on a machine: it runs a Fan Control older than 3.2.
- The integration's page has *Download diagnostics*; the token and addresses are left out.
