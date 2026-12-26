"""What of the Home Assistant integration can be checked without Home Assistant; the rest is in tests_ha."""

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HERE = ROOT / "custom_components" / "rack_fan_control"


def keys(tree, path=()):
    return {k for name, v in tree.items() for k in (keys(v, (*path, name)) if isinstance(v, dict) else {(*path, name)})}


class HomeAssistant(unittest.TestCase):
    def test_it_is_released_as_the_version_it_says(self):
        """HACS compares the release's tag with what the manifest says is installed."""
        newest = re.search(r"^## \[(.+?)\]", (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), re.M).group(1)
        self.assertEqual(json.loads((HERE / "manifest.json").read_text())["version"], newest)

    def test_every_language_says_everything(self):
        en, pt = (json.loads((HERE / "translations" / f"{x}.json").read_text(encoding="utf-8")) for x in ("en", "pt"))
        self.assertEqual(keys(en), keys(pt))


if __name__ == "__main__":
    unittest.main()
