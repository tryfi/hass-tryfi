"""Regression tests for manifest version alignment and read-only CI tag guard."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from types import ModuleType

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = REPO_ROOT / "custom_components" / "tryfi" / "manifest.json"
SCRIPT_PATH = REPO_ROOT / "scripts" / "check_manifest_version.py"
COMBINED_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "combined.yaml"


def _load_check_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_manifest_version", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT_PATH), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_cli_accepts_repo_manifest_version_and_v_prefixed_tag() -> None:
    """CLI passes against the repo manifest version and its v-prefixed form."""
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    version = manifest["version"]
    assert isinstance(version, str)

    assert _run_cli(version).returncode == 0
    assert _run_cli(f"v{version}").returncode == 0


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0.4.2", "0.4.2"),
        ("v0.4.2", "0.4.2"),
        ("v1.10.25", "1.10.25"),
        ("10.0.0", "10.0.0"),
    ],
)
def test_normalize_version_valid(raw: str, expected: str) -> None:
    """Valid MAJOR.MINOR.PATCH tags with optional leading 'v' normalize cleanly."""
    module = _load_check_module()
    assert module.normalize_version(raw) == expected


@pytest.mark.parametrize(
    "invalid",
    [
        "",
        "v",
        "vv0.4.2",
        "V0.4.2",
        "0.4",
        "0.4.2.1",
        "01.4.2",
        "0.04.2",
        "0.4.2-beta.1",
        " 0.4.2",
        "0.4.2\n",
        "0.4.2;echo pwned",
    ],
)
def test_normalize_version_rejects_invalid(invalid: str) -> None:
    """Malformed tags, whitespace, and non-numeric suffixes are rejected."""
    module = _load_check_module()
    with pytest.raises(ValueError):
        module.normalize_version(invalid)


def test_check_catches_stale_manifest_version(tmp_path: Path) -> None:
    """Checking a release tag against a stale manifest fails with exit code 1."""
    stale_manifest = tmp_path / "manifest.json"
    stale_manifest.write_text('{"domain": "tryfi", "version": "0.1.2"}\n', "utf-8")

    result = _run_cli("0.4.2", "--manifest", str(stale_manifest))
    assert result.returncode == 1
    assert "0.1.2" in result.stderr
    assert "0.4.2" in result.stderr


def test_check_errors_on_invalid_tag_or_manifest(tmp_path: Path) -> None:
    """Invalid tags, missing files, invalid JSON, or missing version exit with 2."""
    assert _run_cli("0.4.2-rc1").returncode == 2

    missing = _run_cli("0.4.2", "--manifest", str(tmp_path / "missing.json"))
    assert missing.returncode == 2

    broken = tmp_path / "broken.json"
    broken.write_text("{not-json", encoding="utf-8")
    assert _run_cli("0.4.2", "--manifest", str(broken)).returncode == 2

    no_version = tmp_path / "no_version.json"
    no_version.write_text('{"domain": "tryfi"}\n', encoding="utf-8")
    assert _run_cli("0.4.2", "--manifest", str(no_version)).returncode == 2


def test_combined_workflow_has_read_only_tag_version_guard() -> None:
    """Existing CI workflow stays read-only and guards release tags safely."""
    workflow = yaml.safe_load(COMBINED_WORKFLOW_PATH.read_text(encoding="utf-8"))
    assert workflow["permissions"] == {"contents": "read"}

    lint_steps = workflow["jobs"]["lint"]["steps"]
    tag_steps = [
        step
        for step in lint_steps
        if "check_manifest_version.py" in str(step.get("run", ""))
    ]
    assert len(tag_steps) == 1
    step = tag_steps[0]
    assert step.get("if") == "github.ref_type == 'tag'"
    assert step.get("env", {}).get("RELEASE_TAG") == "${{ github.ref_name }}"
    assert "${{" not in step["run"]
    assert '"$RELEASE_TAG"' in step["run"]
