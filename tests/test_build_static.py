import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_static


class DeployNeededTests(unittest.TestCase):
    def test_publishes_when_the_listings_or_the_code_change(self):
        state = {}

        def needed(sha, title):
            with patch.dict(os.environ, {"GITHUB_SHA": sha}), \
                 patch.object(build_static.server, "read_json", lambda name, default: dict(state)), \
                 patch.object(build_static.server, "write_json", lambda name, value: state.update(value)):
                return build_static.deploy_needed({"data": [{"title": title}]})

        self.assertTrue(needed("a", "Brazil"))
        self.assertFalse(needed("a", "Brazil"))
        self.assertTrue(needed("b", "Brazil"))
        self.assertTrue(needed("b", "Elf"))


if __name__ == "__main__":
    unittest.main()
