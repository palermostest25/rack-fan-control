#!/bin/sh
# ssh asks this for the BMC's password (SSH_ASKPASS), so it never appears in a command line or a file.
printf '%s\n' "$FANCTL_ASKPASS"
