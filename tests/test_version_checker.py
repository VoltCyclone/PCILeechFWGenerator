"""Tests for release lookup and installed version resolution."""

import io
import json
from unittest.mock import Mock

from pcileechfwgenerator.cli import version_checker as checker

import pytest


@pytest.fixture(autouse=True)
def mock_release_lookup(monkeypatch):
    """Start each test with the default source and a simulated network error."""
    monkeypatch.delenv(checker.VERSION_SOURCE_ENV, raising=False)
    monkeypatch.setattr(
        checker, "urlopen", Mock(side_effect=OSError("network offline"))
    )


def test_version_metadata(monkeypatch):
    """Read the installed version from the active distribution."""
    version = Mock(return_value="1.2.3")
    monkeypatch.setattr(checker.metadata, "version", version)
    assert checker.get_installed_version() == "1.2.3"
    version.assert_called_once_with("pcileechfwgenerator")


def test_missing_version_metadata(monkeypatch):
    """Fall back to the source version when distribution metadata is missing."""
    monkeypatch.setattr(
        checker.metadata,
        "version",
        Mock(side_effect=checker.metadata.PackageNotFoundError),
    )
    monkeypatch.setattr(checker, "__version__", "1.2.3.dev4")
    assert checker.get_installed_version() == "1.2.3.dev4"


def test_network_error(monkeypatch):
    """Treat unavailable release services as a missing result."""
    assert checker.fetch_latest_version() is None
    assert checker.urlopen.call_count == 1  # PyPI only by default
    monkeypatch.setenv(checker.VERSION_SOURCE_ENV, "auto")
    assert checker.fetch_latest_version() is None
    assert checker.urlopen.call_count == 3


@pytest.mark.parametrize(
    ("fetch", "payload"),
    [
        (checker.fetch_latest_version_pypi, {"info": {"version": "1.0.1rc1"}}),
        (checker.fetch_latest_version_github, {"tag_name": "v1.0.1.dev1"}),
        (
            checker.fetch_latest_version_github,
            {"tag_name": "v1.0.1", "prerelease": True},
        ),
    ],
)
def test_fetch_ignores_prereleases(fetch, payload):
    """Ignore prereleases reported by either service."""
    checker.urlopen.side_effect = None
    checker.urlopen.return_value = io.BytesIO(json.dumps(payload).encode())
    assert fetch() is None
