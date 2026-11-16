"""Launch-at-login tests — Linux .desktop entry, temp HOME only.

Run:  python3 -m pytest sidecar/tests/test_launch_at_login.py -q
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from launch_at_login import get_launch_at_login, set_launch_at_login  # noqa: E402


def test_enable_writes_desktop_file(tmp_path, monkeypatch):
    fake_app = tmp_path / "localbotz"
    fake_app.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("LOCALBOTZ_APP_EXECUTABLE", str(fake_app))

    result = set_launch_at_login(True)

    assert result["ok"] is True
    assert result["enabled"] is True
    desktop = tmp_path / ".config" / "autostart" / "localbotz.desktop"
    assert desktop.is_file()
    assert f"Exec={fake_app}" in desktop.read_text(encoding="utf-8")
    assert result["path"] == str(desktop)


def test_get_reflects_written_entry(tmp_path, monkeypatch):
    fake_app = tmp_path / "localbotz"
    fake_app.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("LOCALBOTZ_APP_EXECUTABLE", str(fake_app))

    set_launch_at_login(True)
    status = get_launch_at_login()

    assert status["enabled"] is True
    assert status["path"] == str(
        tmp_path / ".config" / "autostart" / "localbotz.desktop"
    )


def test_disable_removes_entry(tmp_path, monkeypatch):
    fake_app = tmp_path / "localbotz"
    fake_app.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("LOCALBOTZ_APP_EXECUTABLE", str(fake_app))
    set_launch_at_login(True)
    desktop = tmp_path / ".config" / "autostart" / "localbotz.desktop"
    assert desktop.is_file()

    result = set_launch_at_login(False)

    assert result["ok"] is True
    assert result["enabled"] is False
    assert not desktop.exists()
    assert get_launch_at_login()["enabled"] is False


def test_disable_when_nothing_written_is_ok(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("LOCALBOTZ_APP_EXECUTABLE", raising=False)

    result = set_launch_at_login(False)

    assert result["ok"] is True
    assert result["enabled"] is False


def test_no_app_path_returns_ok_false(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("LOCALBOTZ_APP_EXECUTABLE", raising=False)

    result = set_launch_at_login(True)

    assert result["ok"] is False
    assert result["enabled"] is False
    assert "No installed app path known" in result["detail"]
    assert not (
        tmp_path / ".config" / "autostart" / "localbotz.desktop"
    ).exists()


def test_get_when_nothing_written_is_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))

    status = get_launch_at_login()

    assert status["enabled"] is False
    assert status["path"] is None
    assert "off" in status["detail"]
