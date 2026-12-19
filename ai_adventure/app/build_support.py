"""Small build-time helpers that keep release artifacts usable."""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
from uuid import uuid4

from ai_adventure.app.run_identity import BUILD_METADATA_FILENAME, git_source_id


BUILD_FLAVORS = ("standard", "lightweight", "playtesting")


def prepare_dist_directory(project_root: Path) -> Path:
    """Ensures the build output directory exists without copying secrets."""

    destination = project_root / "dist"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.mkdir(parents=True, exist_ok=True)
    return destination


def stamp_build(project_root: Path, flavor: str, version: str | None = None) -> Path:
    """Write the build ID that PyInstaller embeds in the executable."""
    if flavor not in BUILD_FLAVORS:
        raise ValueError(f"Unknown build flavor {flavor!r}.")
    if version and not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z.-]*", version):
        raise ValueError("AI_ADVENTURE_VERSION must use letters, numbers, periods, and hyphens.")
    version_prefix = f"{version}+" if version else ""
    build_id = f"{version_prefix}{git_source_id(project_root)}.{flavor}.b{uuid4().hex[:12]}"
    path = project_root / "build" / "build-metadata" / flavor / BUILD_METADATA_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"build_id": build_id}) + "\n", encoding="utf-8")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stamp-build", choices=BUILD_FLAVORS,
                        help="Write build metadata for PyInstaller. Set AI_ADVENTURE_VERSION to label a release.")
    args = parser.parse_args()
    project_root = Path(__file__).resolve().parents[2]

    try:
        if args.stamp_build:
            stamp_build(project_root, args.stamp_build, os.getenv("AI_ADVENTURE_VERSION"))
        else:
            prepare_dist_directory(project_root)
    except (OSError, ValueError) as error:
        print(f"ERROR: {error}")
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
