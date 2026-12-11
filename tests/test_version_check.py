"""Tests for the legacy version-checking interface."""

import argparse
import json
from datetime import datetime
from unittest.mock import Mock

from pcileechfwgenerator.cli import version_checker as checker

import pytest


@pytest.fixture(autouse=True)
def isolate_version_check(tmp_path, monkeypatch):
    """Allow only mocked version checks and use a temporary cache."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    for name in ("CI", "DO_NOT_TRACK", checker.DISABLE_UPDATE_CHECK_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(checker, "CONTAINER_MARKERS", ())
    monkeypatch.setattr(checker, "refresh_in_background", Mock())
    monkeypatch.setattr(checker, "urlopen", Mock(side_effect=AssertionError))
    monkeypatch.setattr(checker.metadata, "version", lambda name: "0.5.8")
    monkeypatch.setattr(checker, "_git_checkout_root", lambda: None)


def test_add_version_args():
    """Accept both legacy flags."""
    parser = argparse.ArgumentParser()
    checker.add_version_args(parser)
    args = parser.parse_args(["--skip-version-check", "--check-version"])
    assert args.skip_version_check
    assert args.check_version


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("0.5.8", (0, 5, 8)),
        ("v10.20.30", (10, 20, 30)),
        ("v1.2.3rc4", (1, 2, 3)),
        ("1", (1, 0, 0)),
        ("invalid", (0, 0, 0)),
        ("", (0, 0, 0)),
    ],
)
def test_parse_version(version, expected):
    """Keep the release tuple interface for legacy callers."""
    assert checker.parse_version(version) == expected


@pytest.mark.parametrize(
    ("latest", "expected"), [("0.5.8", ("0.5.8", False)), ("v0.6.0", ("0.6.0", True))]
)
def test_check_for_updates_reads_cache(tmp_path, latest, expected):
    """Return cached comparison data and request a refresh."""
    path = tmp_path / checker.PACKAGE_NAME / "version_check.json"
    path.parent.mkdir()
    path.write_text(
        json.dumps(
            {"last_check": datetime.now().isoformat(), "latest_version": latest}
        ),
        encoding="utf-8",
    )

    assert checker.check_for_updates(force=True) == expected
    checker.refresh_in_background.assert_called_once_with()
    checker.urlopen.assert_not_called()


def test_check_for_updates_no_cache():
    """Request a refresh even when no cached result is available."""
    assert checker.check_for_updates(force=True) is None
    checker.refresh_in_background.assert_called_once_with()
    checker.urlopen.assert_not_called()


def test_check_and_notify_handles_errors(monkeypatch):
    """Never propagate an error from the legacy startup check."""
    monkeypatch.setattr(checker, "interactive_output", lambda: True)
    monkeypatch.setattr(checker, "get_cached_update", Mock(side_effect=OSError))
    assert checker.check_and_notify() is None
