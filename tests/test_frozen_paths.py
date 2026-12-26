from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gamesub import config  # noqa: E402
from gamesub.global_cache import global_cache_path  # noqa: E402
from gamesub.profiles import ensure_profile_store, profile_path  # noqa: E402


class FrozenPathTests(unittest.TestCase):
    def test_data_paths_are_next_to_exe_when_frozen(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "GameSub.exe"
            with mock.patch.object(config.sys, "frozen", True, create=True), mock.patch.object(
                config.sys, "executable", str(exe)
            ):
                expected = Path(tmp).resolve()
                self.assertEqual(config.project_root(), expected)
                self.assertEqual(config.config_path(), expected / "config.json")
                self.assertEqual(config.log_dir(), expected / "logs")
                self.assertEqual(global_cache_path(), expected / "global_cache.json")
                ensure_profile_store()
                self.assertEqual(profile_path("default"), expected / "profiles" / "default.json")
                self.assertTrue((expected / "profiles").is_dir())

    def test_source_run_uses_project_root(self):
        self.assertFalse(getattr(sys, "frozen", False))
        self.assertEqual(config.project_root(), ROOT.resolve())


if __name__ == "__main__":
    unittest.main()
