# Floors: raising the minimum fan speed

Most fan tools *set* a speed: the machine's own thermal control is off, and the tool is all there is between the
CPU and the heat. A **floor** works the other way round. The machine keeps its own thermal control, and Fan Control
only raises the lowest speed it may choose. The fans can always go faster than asked. If Fan Control stops, hangs
or gets it wrong, the machine still cools itself.

The price is that a floor cannot make a machine quieter than its own firmware wants. It makes it cooler, and
steadier: no more fans that idle until the CPU is hot and then race.

![A server driven by minimums, simulated](floors.jpg)

## HPE iLO 4

Type *HPE iLO 4: minimum speeds* (`ilo4-floor`). It needs a ProLiant Gen8 or Gen9 with the community-patched iLO 4
2.77, whose SSH shell has a `fan` command. On any other firmware it only monitors.

It sends one kind of command, `fan p <channel> min <value>`, and has no code to send another: no maximum, no lock, no
stop, no change to a sensor or threshold.

### What has to be true before it sends anything

They are listed on the server's *Checks* tab, with the reason when one fails:

- the iLO's **SSH key and certificate** are the ones you accepted. Nothing signs in to an iLO that has not been
  accepted, or that changed;
- the firmware is iLO 4 2.77 and its **security override** switch is off;
- the machine has the number of **fans** you said, all working;
- **no other limit** is in place: no maximum under 100 %, no lock;
- the **lowest speeds from before** are known, for this start of the iLO;
- the **test** has passed: each fan runs a little faster in turn, and every fan is seen to follow and come back.

### The registers can be read once

This firmware prints the fan registers only to the first SSH session after the iLO starts. If another program, or
you, signed in first, they cannot be read until the iLO starts again. You then have two choices, both yours to make:

- **Restart the iLO** (*Checks*, or `rack-fan-control reset-ilo`). The server and everything on it keep running. For
  a minute or two there is no iLO page, remote console or virtual media. Fan Control then signs in first.
- **Accept the lowest speeds seen**. Fan Control watches the fans for ten minutes, and takes the slowest each ran as
  the minimum never to go below. Commands are then confirmed by the fans' speed alone. An existing maximum cannot be
  ruled out this way; the test shows each fan does go up.

An iLO restart forgets the raised minimums. Fan Control notices, checks everything again, and carries on.

### When something goes wrong

| | What happens |
| --- | --- |
| A CPU sensor is lost or old | Full cooling after a short wait: unknown is never taken as cool |
| A CPU or a part near its limit | Every fan to 100 % at once, whatever was asked for |
| A fan fails | The others to 100 %, and an alert |
| The iLO does not answer | The minimums stay as they are and the iLO keeps cooling. It says so, and tries again |
| A command is refused, or the fans do not follow | *Degraded*, an alert, and no claim that it worked |
| Fan Control stops while the machine is cool | The minimums from before are put back |
| It stops while the machine is hot, or cannot tell | The raised minimums stay, which is the safe side, and the log says so |

### Local sensors

Installed on the server itself, it reads the CPU packages from Linux every few seconds and the BMC over `/dev/ipmi0`,
so temperatures do not depend on the network. Only the minimums travel over SSH.

## Motherboards

Type *This computer's motherboard* (`board`), for a PC or NAS with a Nuvoton NCT67xx chip in its *Smart Fan IV* mode
(most ASRock, ASUS and MSI boards; Linux driver `nct6775`). The chip follows a curve of up to five points on its own.
Fan Control raises the lower points of that curve and leaves the top ones alone. If it stops, the chip goes on with
the curve it has. On a normal stop the original points are put back.

Channels the board drives in another mode are left alone. Disk temperatures come from the `drivetemp` and `nvme`
drivers, so a curve can follow the hottest disk.

## Profiles

A profile has one or more **curves**, each from one sensor (the hottest CPU package, a disk, the inlet) to a minimum
speed. Drag its points as in a PC's fan tool. The highest demand wins, always. Next to the curves:

- **Never ask less than**: the profile's own minimum;
- **Never ask more than**: a limit for a quiet room. It holds for the profile only, not for what you ask for by hand, a
  part near its limit, a missing reading or an emergency, and it gives way over the last 10 °C before the emergency
  temperature. It is a limit on what Fan Control asks for: the server can always run its fans faster, and its own
  maximums are never touched;
- **Keep CPU under**: a temperature to hold, with more cooling than the curves when they are not enough.

A **schedule** picks the profile by day and hour. On top of it, by hand, for a
while or until cancelled:

- **Keep the CPU under** a temperature: raises the minimum in steps until it holds, and says so when it cannot;
- **More cooling**: points on top of the profile;
- **Full cooling**.

They can be typed too: "keep CPU under 65 C for 30 minutes", "10 points more until 22:00".

*Dry run* decides everything and sends nothing.
