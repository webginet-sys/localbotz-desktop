"""GitHub Releases update check: version compare + state logic with
mocked release payloads (no network)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from updates import (  # noqa: E402
    check_github_updates,
    compare_versions,
    github_update_state,
    pick_release,
)

RELEASES = [
    {"tag_name": "v2.1.0-beta.1", "prerelease": True, "draft": False,
     "html_url": "https://github.com/x/releases/v2.1.0-beta.1",
     "published_at": "2026-12-20T00:00:00Z",
     "assets": [{"name": "LocalBotz-Setup.exe",
                 "browser_download_url": "https://example.invalid/setup.exe"}]},
    {"tag_name": "v2.0.1", "prerelease": False, "draft": False,
     "html_url": "https://github.com/x/releases/v2.0.1",
     "published_at": "2026-12-18T00:00:00Z", "assets": []},
    {"tag_name": "v9.9.9", "prerelease": False, "draft": True,
     "html_url": "https://github.com/x/releases/v9.9.9",
     "published_at": "2026-12-21T00:00:00Z", "assets": []},
]


def test_compare_versions():
    assert compare_versions("2.0.1", "2.0.0") == 1
    assert compare_versions("v2.0.0", "2.0.0") == 0
    assert compare_versions("1.9.9", "2.0.0") == -1
    assert compare_versions("2.1.0", "2.1.0-beta.1") == 1
    assert compare_versions("2.1.0-beta.2", "2.1.0-beta.1") == 1
    assert compare_versions("junk", "2.0.0") == 0


def test_pick_release_channels():
    assert pick_release(RELEASES, "latest")["tag_name"] == "v2.0.1"
    assert pick_release(RELEASES, "beta")["tag_name"] == "v2.1.0-beta.1"
    assert pick_release([], "latest") is None
    assert pick_release([{"tag_name": "v1", "draft": True}], "beta") is None


def test_state_update_available_latest():
    state = github_update_state("2.0.0", RELEASES, "latest")
    assert state["state"] == "update_available"
    assert state["latest_version"] == "2.0.1"
    assert state["download_url"].endswith("/v2.0.1")  # no asset -> release page


def test_state_beta_asset_download():
    state = github_update_state("2.0.0", RELEASES, "beta")
    assert state["state"] == "update_available"
    assert state["prerelease"] is True
    assert state["download_url"].endswith("setup.exe")


def test_state_up_to_date_and_no_releases():
    assert github_update_state("2.0.1", RELEASES, "latest")["state"] == "up_to_date"
    assert github_update_state("2.0.0", [], "latest")["state"] == "no_releases"


def test_check_mocked_fetcher_ok():
    status, state = check_github_updates(
        "2.0.0", "latest", fetcher=lambda url: (200, RELEASES))
    assert status == 200
    assert state["state"] == "update_available"


def test_check_offline_is_error_never_up_to_date():
    def boom(url):
        raise OSError("offline")
    status, state = check_github_updates("2.0.0", "latest", fetcher=boom)
    assert status == 502
    assert state["state"] == "error"
    assert state["update_available"] is False


def test_check_http_error_is_error():
    status, state = check_github_updates(
        "2.0.0", "beta", fetcher=lambda url: (403, {"message": "rate limit"}))
    assert status == 502
    assert state["state"] == "error"
