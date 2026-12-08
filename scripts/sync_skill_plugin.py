#!/usr/bin/env python3
"""Copy the shared files from the full plugin into the skill-only plugin (GM-107)

Anthropic's plugin directory refuses plugins with a local MCP server or files other than
Markdown, text, JSON, YAML and images from organisations that are not Verified. The
directory therefore lists skill-plugin/ (gns3-lab-guide): the same gns3-lab-automation
skill and icon as plugin/, no server. Its plugin.json and README are its own. The directory
wants the icon at .claude-plugin/icon.png, so the icon is copied there.

Usage: python scripts/sync_skill_plugin.py          # copy
       python scripts/sync_skill_plugin.py --check  # exit 1 if anything differs
"""

import argparse
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "plugin"
TARGET = ROOT / "skill-plugin"
# plugin/ path -> skill-plugin/ path, relative to each plugin root; the SVG stays out (not an
# allowed file type)
SHARED = {"skills": "skills", "assets/icon.png": ".claude-plugin/icon.png"}


def shared_files(base: Path, entries) -> dict[str, Path]:
    """Files under the given entries of base, keyed by their skill-plugin/ path"""
    files: dict[str, Path] = {}
    for entry, name in entries:
        path = base / entry
        candidates = sorted(p for p in path.rglob("*") if p.is_file()) if path.is_dir() else [path]
        for file in candidates:
            if file.exists():
                files[name + file.as_posix()[len(path.as_posix()) :]] = file
    return files


def source_files() -> dict[str, Path]:
    return shared_files(SOURCE, SHARED.items())


def target_files() -> dict[str, Path]:
    return shared_files(TARGET, ((name, name) for name in SHARED.values()))


def differences() -> list[str]:
    source, target = source_files(), target_files()
    problems = [f"missing in skill-plugin: {name}" for name in source if name not in target]
    problems += [f"not in plugin/: {name}" for name in target if name not in source]
    problems += [
        f"differs: {name}"
        for name in source
        if name in target and source[name].read_bytes() != target[name].read_bytes()
    ]
    return problems


def sync() -> None:
    source = source_files()
    for name in target_files():
        if name not in source:
            (TARGET / name).unlink()
    for name, file in source.items():
        destination = TARGET / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file, destination)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="report differences, copy nothing")
    args = parser.parse_args()
    if args.check:
        problems = differences()
        for problem in problems:
            print(problem)
        return 1 if problems else 0
    sync()
    print(
        f"[OK] skill-plugin/ has the same {', '.join(SHARED)} as plugin/ (icon in .claude-plugin/)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
