# Installing

| | On the machine | In a container |
| --- | --- | --- |
| Best for | A Proxmox VE or Debian server controlling its own fans | BMCs over the network, NAS boxes, the page for every machine |
| Needs | systemd 247 or later, Python 3.10 or later, OpenSSH, openssl; ipmitool for local BMC sensors | Docker |
| Sensors | Linux and the BMC, locally | Over the network; Linux's through a read-only `/sys` |
| Runs as | Its own user, sandboxed by systemd | uid 1000, read-only, no capabilities |

A new installation **only monitors**. You switch control on later, once every check passes.

## On the machine

```bash
curl -fsSLO https://github.com/palermostest25/rack-fan-control/releases/latest/download/rack-fan-control.tar.gz
curl -fsSL https://github.com/palermostest25/rack-fan-control/releases/latest/download/rack-fan-control.tar.gz.sha256 | sha256sum -c
tar xzf rack-fan-control.tar.gz && cd rack-fan-control
./install.sh --check      # only looks at the machine
sudo ./install.sh
```

It asks where to listen, for a password, and which server to look after; shows what it will do; and only then does
it. Escape goes back, Ctrl-C leaves everything as it was. `--plain` asks line by line.

What it adds: `/opt/rack-fan-control` (the program), `/etc/rack-fan-control` (settings, and passwords only root can
read), `/var/lib/rack-fan-control` (data), three systemd units, the command `rack-fan-control` and a system user. It
changes nothing else: no repository, network, firewall, kernel or guest setting. A missing package is named, and
installed only with `--install-packages`.

The helper that reads the BMC is separate from the web page: a socket-activated unit with access to `/dev/ipmi0` and
nothing else, which runs one fixed, read-only command.

### Without questions

```bash
sudo ./install.sh --yes --bind 192.168.1.20 --port 8443 --timezone Europe/Lisbon \
  --web-password-file /root/web.txt --hardware ilo --name "Rack A" \
  --bmc-host 192.168.1.21 --bmc-user fancontrol --bmc-password-file /root/ilo.txt --expected-fans 7 \
  --ilo-ssh SHA256:... --ilo-tls ...
```

`--ilo-ssh` and `--ilo-tls` accept the iLO's identity. Without them it monitors what it can until you accept them on
the page or with `rack-fan-control pins --accept`. Give Fan Control an iLO account of its
own, so the iLO's log shows which sign-ins are its.

### Afterwards

```bash
rack-fan-control status        # or: tui, checks, test, mode control, target 65, boost 10, say "..."
sudo /opt/rack-fan-control/current/install.sh --upgrade --latest
sudo /opt/rack-fan-control/current/install.sh --rollback
sudo /opt/rack-fan-control/current/install.sh --uninstall          # keeps settings and data; --purge does not
```

Before an upgrade or rollback, settings and data are copied to `/var/backups/rack-fan-control`. An upgrade that does
not start is undone by itself. Upgrades are never automatic: a program that cools a running machine changes when you
say so. The page tells you when there is one.

## In a container

`./install.sh --mode docker` writes a compose project and starts it. By hand, use
[docker-compose.yml](../docker-compose.yml), or an example:

- [central.compose.yml](../packaging/examples/central.compose.yml): the page for every machine;
- [truenas.compose.yml](../packaging/examples/truenas.compose.yml): a TrueNAS box, its motherboard fans and disks.

They work as Arcane and Portainer projects as they are. Never run a container and a native installation, or two of
either, for the same fans.

## One page for every machine

![Two servers on one page, simulated](systems.jpg)

Each machine runs its own Fan Control, with its own page, and needs nobody else. One of them, or a container
anywhere, can show and control them all:

1. On the machine, make a token of kind *dashboard*: **Systems** on its page, or
   `rack-fan-control token create hub central --out token.txt`.
2. On the central page, **Systems**, *Add a system*: its address, then compare the certificate with the one the
   machine shows (`rack-fan-control fingerprint`), then paste the token.

The certificate is remembered, and nothing is sent to anything that shows another. The token can read and control the
fans; it cannot read a password, change an account or make another token. If the central page is away, nothing changes
on the machines.

## HTTPS

`TLS=auto` makes a certificate authority for this installation and a certificate for the addresses in `TLS_NAMES`,
renewed in time. Browsers warn until you trust it: download `/ca.crt` once and add it to your computer. To use your
own certificate, set `TLS_CERT` and `TLS_KEY` to its files.

## Moving from a container to the machine

1. *Backup*, *Export* on the old page (with passwords, if you want the servers to come along).
2. `docker compose down`. Its fans go back to the BMC.
3. Install on the machine, sign in, *Backup*, *Import*.

Back again: `--uninstall`, then `docker compose up -d`. The container's `data` folder was not touched.

## Lost the password

`sudo rack-fan-control set-password`, or in a container
`docker exec -it fan-control rack-fan-control set-password`. It signs every browser out.
