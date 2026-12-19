from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ai_adventure.app import run_identity
from ai_adventure.app.build_support import prepare_dist_directory, stamp_build


class BuildSupportTests(unittest.TestCase):
    def test_prepare_dist_directory_does_not_copy_env_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            project_root = Path(temp_dir)
            source = project_root / ".env"
            source.write_text("GEMINI_API_KEY=test-key\n", encoding="utf-8")

            destination = prepare_dist_directory(project_root)

            self.assertEqual(destination, project_root / "dist")
            self.assertFalse((destination / ".env").exists())

    def test_prepare_dist_directory_creates_output_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            destination = prepare_dist_directory(Path(temp_dir))
            self.assertTrue(destination.is_dir())

    def test_packaged_stamp_identifies_each_build_and_needs_no_runtime_git(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            project_root = Path(temp_dir)
            with patch("ai_adventure.app.build_support.git_source_id", return_value="g123456789abc.dirty"):
                path = stamp_build(project_root, "lightweight", version="2.4.0")
                first_id = json.loads(path.read_text(encoding="utf-8"))["build_id"]
                stamp_build(project_root, "lightweight", version="2.4.0")
                second_id = json.loads(path.read_text(encoding="utf-8"))["build_id"]
            self.assertRegex(first_id, r"^2\.4\.0\+g123456789abc\.dirty\.lightweight\.b[0-9a-f]{12}$")
            self.assertNotEqual(first_id, second_id)

            app_dir = path.parent
            self.addCleanup(run_identity.app_build_id.cache_clear)
            run_identity.app_build_id.cache_clear()
            with patch.object(run_identity.sys, "frozen", True, create=True), patch.object(
                run_identity, "__file__", str(app_dir / "app" / "run_identity.py"),
            ), patch.object(run_identity, "git_source_id") as git:
                self.assertEqual(run_identity.app_build_id(), second_id)
                self.assertEqual(run_identity.app_build_id(), second_id)
                git.assert_not_called()
