"""Names shared by the integration."""

from datetime import timedelta

DOMAIN = "rack_fan_control"
CONF_CA = "ca"      # the authority of this Fan Control, as PEM, accepted when it was set up
CONF_PIN = "pin"    # or, for a certificate no authority of its own signed, that certificate's SHA-256
POLL = timedelta(seconds=15)
MINUTES = 30        # how long extra cooling lasts until told otherwise
