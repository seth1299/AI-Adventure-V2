"""Build and process identifiers shared by application and benchmark logs."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from functools import cache
from pathlib import Path
from uuid import uuid4


SESSION_ID = uuid4().hex
BUILD_METADATA_FILENAME = "build_metadata.json"


def git_source_id(project_root: Path) -> str:
    """Describe the checkout without treating local edits as a clean revision."""
    def git(*args: str) -> bytes:
        return subprocess.check_output(
            ["git", "--no-optional-locks", "-C", str(project_root), *args],
            stderr=subprocess.DEVNULL,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).strip()

    if not (project_root / ".git").exists():
        return "unknown"
    try:
        revision = git("rev-parse", "--short=12", "HEAD").decode("ascii")
        if re.fullmatch(r"[0-9a-f]{12,64}", revision):
            status = git("status", "--porcelain")
            return f"g{revision}.dirty" if status else f"g{revision}"
    except (OSError, subprocess.SubprocessError, UnicodeError):
        pass
    return "unknown"


@cache
def app_build_id() -> str:
    """Resolve once per launch. Packaged runs read their embedded stamp."""
    package_dir = Path(__file__).resolve().parents[1]
    if not getattr(sys, "frozen", False):
        return f"source.{git_source_id(package_dir.parent)}"
    try:
        metadata = json.loads((package_dir / BUILD_METADATA_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "packaged.unknown"
    if isinstance(metadata, dict):
        build_id = metadata.get("build_id")
        if isinstance(build_id, str) and build_id.strip():
            return build_id
    return "packaged.unknown"
