"""Launch at login for LocalBotz — the OS autostart entry.

The sidecar calls these when the user flips the "Launch at login"
toggle in Settings. They only apply or report the OS entry itself;
the preference is stored separately (in settings), so a missing
installed app path is reported honestly instead of writing a broken
entry.

Windows: HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run,
  value "LocalBotz".
Linux:   ~/.config/autostart/localbotz.desktop
macOS:   ~/Library/LaunchAgents/com.localbotz.app.plist

Never raises: an unsupported platform or a failed write comes back
as ok False with a plain detail sentence.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "LocalBotz"
RUN_VALUE = "LocalBotz"
DESKTOP_FILE = "localbotz.desktop"
PLIST_FILE = "com.localbotz.app.plist"

NO_APP_PATH_DETAIL = (
    "No installed app path known — the preference is stored and will "
    "apply once LocalBotz is installed."
)


def _app_path(app_path: str | None) -> str | None:
    """The installed app executable, from the argument or the env."""
    if app_path:
        return app_path
    return os.environ.get("LOCALBOTZ_APP_EXECUTABLE") or None


def _linux_desktop_path() -> Path:
    return Path.home() / ".config" / "autostart" / DESKTOP_FILE


def _macos_plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / PLIST_FILE


def _linux_enabled() -> bool:
    return _linux_desktop_path().is_file()


def _macos_enabled() -> bool:
    return _macos_plist_path().is_file()


def _windows_enabled() -> bool:
    return _windows_path() is not None


def _windows_path() -> str | None:
    try:
        import winreg
    except ImportError:  # pragma: no cover - not Windows
        return None
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
        ) as key:
            value, _ = winreg.QueryValueEx(key, RUN_VALUE)
        return str(value)
    except OSError:
        return None


def _linux_set(enabled: bool, app_path: str) -> dict:
    path = _linux_desktop_path()
    if not enabled:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            return {
                "ok": False,
                "enabled": True,
                "detail": f"Could not remove the autostart entry: {exc}",
                "path": str(path),
            }
        return {
            "ok": True,
            "enabled": False,
            "detail": "Launch at login is off — removed the autostart entry.",
            "path": None,
        }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            f"Name={APP_NAME}\n"
            f"Exec={app_path}\n"
            "X-GNOME-Autostart-enabled=true\n",
            encoding="utf-8",
        )
    except OSError as exc:
        return {
            "ok": False,
            "enabled": False,
            "detail": f"Could not write the autostart entry: {exc}",
            "path": str(path),
        }
    return {
        "ok": True,
        "enabled": True,
        "detail": f"LocalBotz starts at login (wrote {path}).",
        "path": str(path),
    }


def _macos_set(enabled: bool, app_path: str) -> dict:
    path = _macos_plist_path()
    if not enabled:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            return {
                "ok": False,
                "enabled": True,
                "detail": f"Could not remove the autostart entry: {exc}",
                "path": str(path),
            }
        return {
            "ok": True,
            "enabled": False,
            "detail": "Launch at login is off — removed the autostart entry.",
            "path": None,
        }
    plist = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        "<plist version=\"1.0\">\n<dict>\n"
        "\t<key>Label</key>\n"
        f"\t<string>{PLIST_FILE[:-6]}</string>\n"
        "\t<key>ProgramArguments</key>\n\t<array>\n"
        f"\t\t<string>{app_path}</string>\n\t</array>\n"
        "\t<key>RunAtLoad</key>\n\t<true/>\n"
        "</dict>\n</plist>\n"
    )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(plist, encoding="utf-8")
    except OSError as exc:
        return {
            "ok": False,
            "enabled": False,
            "detail": f"Could not write the autostart entry: {exc}",
            "path": str(path),
        }
    return {
        "ok": True,
        "enabled": True,
        "detail": f"LocalBotz starts at login (wrote {path}).",
        "path": str(path),
    }


def _windows_set(enabled: bool, app_path: str) -> dict:  # pragma: no cover - not Windows
    import winreg

    run_key = r"Software\Microsoft\Windows\CurrentVersion\Run"
    try:
        if not enabled:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, run_key, 0, winreg.KEY_SET_VALUE
            ) as key:
                try:
                    winreg.DeleteValue(key, RUN_VALUE)
                except FileNotFoundError:
                    pass
            return {
                "ok": True,
                "enabled": False,
                "detail": "Launch at login is off — removed the autostart entry.",
                "path": None,
            }
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, run_key, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, app_path)
        return {
            "ok": True,
            "enabled": True,
            "detail": "LocalBotz starts at login (added to the Windows Run key).",
            "path": app_path,
        }
    except OSError as exc:
        return {
            "ok": False,
            "enabled": _windows_enabled(),
            "detail": f"Could not change the autostart entry: {exc}",
            "path": None,
        }


def set_launch_at_login(enabled: bool, app_path: str | None = None) -> dict:
    """Apply (or remove) the OS autostart entry for LocalBotz."""
    try:
        if enabled:
            resolved = _app_path(app_path)
            if not resolved:
                return {
                    "ok": False,
                    "enabled": False,
                    "detail": NO_APP_PATH_DETAIL,
                    "path": None,
                }
        else:
            resolved = ""
        if sys.platform == "win32":
            return _windows_set(enabled, resolved)
        if sys.platform == "darwin":
            return _macos_set(enabled, resolved)
        if sys.platform.startswith("linux"):
            return _linux_set(enabled, resolved)
        return {
            "ok": False,
            "enabled": False,
            "detail": f"Launch at login is not supported on this platform ({sys.platform}).",
            "path": None,
        }
    except Exception as exc:  # never raise out of the sidecar handler
        return {
            "ok": False,
            "enabled": False,
            "detail": f"Could not change the autostart entry: {exc}",
            "path": None,
        }


def get_launch_at_login() -> dict:
    """Report whether the OS autostart entry exists right now."""
    try:
        if sys.platform == "win32":
            win_path = _windows_path()
            if win_path is not None:
                return {
                    "enabled": True,
                    "detail": "LocalBotz starts at login (Windows Run key).",
                    "path": win_path,
                }
            return {
                "enabled": False,
                "detail": "Launch at login is off.",
                "path": None,
            }
        if sys.platform == "darwin":
            path = _macos_plist_path()
            if path.is_file():
                return {
                    "enabled": True,
                    "detail": f"LocalBotz starts at login (wrote {path}).",
                    "path": str(path),
                }
            return {
                "enabled": False,
                "detail": "Launch at login is off.",
                "path": None,
            }
        if sys.platform.startswith("linux"):
            path = _linux_desktop_path()
            if path.is_file():
                return {
                    "enabled": True,
                    "detail": f"LocalBotz starts at login (wrote {path}).",
                    "path": str(path),
                }
            return {
                "enabled": False,
                "detail": "Launch at login is off.",
                "path": None,
            }
        return {
            "enabled": False,
            "detail": f"Launch at login is not supported on this platform ({sys.platform}).",
            "path": None,
        }
    except Exception as exc:  # never raise out of the sidecar handler
        return {
            "enabled": False,
            "detail": f"Could not read the autostart entry: {exc}",
            "path": None,
        }
