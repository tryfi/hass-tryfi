#!/usr/bin/env python3
"""Verify custom_components/tryfi/manifest.json version matches a release tag.

Usage:
    python3 scripts/check_manifest_version.py <tag> [--manifest PATH]

Exit codes:
    0 - Manifest version matches the normalized release tag
    1 - Manifest version does not match the release tag
    2 - Invalid tag format or unreadable/invalid manifest file
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys

DEFAULT_MANIFEST_PATH = (
    Path(__file__).resolve().parent.parent
    / "custom_components"
    / "tryfi"
    / "manifest.json"
)
VERSION_PATTERN = re.compile(r"v?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


def normalize_version(raw: str) -> str:
    """Validate a release tag and return MAJOR.MINOR.PATCH without leading 'v'."""
    match = VERSION_PATTERN.fullmatch(raw)
    if match is None:
        raise ValueError(
            f"Invalid release tag {raw!r}; expected MAJOR.MINOR.PATCH "
            "(optionally prefixed with 'v', e.g. '0.4.2' or 'v0.4.2')."
        )
    return f"{match.group(1)}.{match.group(2)}.{match.group(3)}"


def read_manifest_version(manifest_path: Path = DEFAULT_MANIFEST_PATH) -> str:
    """Read and validate the string 'version' field from manifest.json."""
    try:
        raw_text = manifest_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"Unable to read manifest at {manifest_path}: {exc}") from exc

    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in manifest at {manifest_path}: {exc}") from exc

    if not isinstance(data, dict):
        raise ValueError(f"Manifest at {manifest_path} must be a JSON object.")

    version = data.get("version")
    if not isinstance(version, str):
        raise ValueError(
            f"Manifest at {manifest_path} must contain a string 'version' field."
        )
    return version


def check_manifest_version(
    tag: str, manifest_path: Path = DEFAULT_MANIFEST_PATH
) -> tuple[bool, str, str]:
    """Compare manifest.json version against a normalized release tag."""
    expected = normalize_version(tag)
    current = read_manifest_version(manifest_path)
    return current == expected, current, expected


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        description=(
            "Verify custom_components/tryfi/manifest.json version matches a release tag."
        )
    )
    parser.add_argument("tag", help="Release tag (e.g. 0.4.2 or v0.4.2).")
    parser.add_argument(
        "--manifest",
        type=Path,
        default=DEFAULT_MANIFEST_PATH,
        help="Path to manifest.json (default: custom_components/tryfi/manifest.json).",
    )
    args = parser.parse_args(argv)

    try:
        matches, current, expected = check_manifest_version(args.tag, args.manifest)
    except ValueError as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        return 2

    if matches:
        sys.stdout.write(
            f"OK: manifest.json version {current} matches tag {args.tag}.\n"
        )
        return 0

    sys.stderr.write(
        f"ERROR: manifest.json version is {current!r}, expected {expected!r} "
        f"for tag {args.tag!r}. Update custom_components/tryfi/manifest.json "
        f"before tagging a release.\n"
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
