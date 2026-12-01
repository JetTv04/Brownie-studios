import json
import tempfile
import unittest
from pathlib import Path

from premiere_tools.paths import resolve_projects_dir


class OutputPathTests(unittest.TestCase):
    def test_environment_overrides_user_paths_file(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            config_file = root / "user_paths.json"
            config_file.write_text(json.dumps({"projects_dir": str(root / "saved")}), encoding="utf-8")
            result = resolve_projects_dir(root / "default", config_file,
                                          {"BROWNIE_OUTPUT_DIR": str(root / "environment")})
            self.assertEqual(result, (root / "environment").resolve())

    def test_user_paths_file_is_used_without_environment_override(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            config_file = root / "user_paths.json"
            config_file.write_text(json.dumps({"projects_dir": str(root / "chosen")}), encoding="utf-8")
            result = resolve_projects_dir(root / "default", config_file, {})
            self.assertEqual(result, (root / "chosen").resolve())

    def test_default_is_used_when_no_custom_path_exists(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            result = resolve_projects_dir(root / "default", root / "missing.json", {})
            self.assertEqual(result, (root / "default").resolve())


if __name__ == "__main__":
    unittest.main()
