"""Git Accounts — switch git identities from LocalBotz.

Detects the installed git / GitHub CLI, the current global and
repo-local identity, credential helper, gh accounts and SSH keys
(names and fingerprints only). Named profiles (git name/email,
optional gh username, optional SSH key) can be applied globally or
to one repository folder, always after a preview of the exact
commands, with the previous values backed up for restore.

Safety rules, by design:
- Tokens stay in the gh CLI / OS credential manager. This module
  never reads, stores or prints a token; `gh auth status` output is
  parsed for account names only.
- Private SSH keys are never read. Only file names and the public
  fingerprint from `ssh-keygen -lf` are reported.
- Every external command runs as an argv array (no shell), and all
  profile fields are validated before use.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
GH_USER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


class GitAccountsError(ValueError):
    pass


def _default_runner(argv, cwd=None):
    """Run argv without a shell. Returns (returncode, stdout, stderr)."""
    try:
        proc = subprocess.run(
            argv, cwd=cwd, capture_output=True, text=True, timeout=20)
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, "", str(e)


def parse_gh_auth_status(text: str) -> list[dict]:
    """Parse `gh auth status` output into account records.

    Handles both the current format:
        github.com
          ✓ Logged in to github.com account alice (keyring)
          - Active account: true
    and the older one-line format. Account names only — token lines
    in the output are ignored and never returned.
    """
    accounts: list[dict] = []
    current = None
    for raw in (text or "").splitlines():
        line = raw.strip()
        m = re.search(r"Logged in to (\S+) account (\S+)", line)
        if m:
            current = {"host": m.group(1), "username": m.group(2),
                       "active": False}
            accounts.append(current)
            continue
        m = re.search(r"Logged in to (\S+) as (\S+)", line)
        if m:
            current = {"host": m.group(1), "username": m.group(2),
                       "active": True}
            accounts.append(current)
            continue
        if current is not None and "Active account:" in line:
            current["active"] = line.rsplit(":", 1)[-1].strip().lower() == "true"
    return accounts


def _clean_field(value, label, max_len=100):
    text = str(value or "").strip()
    if not text:
        raise GitAccountsError(f"{label} is required.")
    if len(text) > max_len or CONTROL_RE.search(text):
        raise GitAccountsError(f"{label} is not valid.")
    return text


def validate_profile(data: dict, home: Path) -> dict:
    label = _clean_field(data.get("label"), "Profile label", 60)
    name = _clean_field(data.get("name"), "Git name")
    email = _clean_field(data.get("email"), "Git email")
    if not EMAIL_RE.match(email):
        raise GitAccountsError("Git email does not look like an email address.")
    gh_username = str(data.get("gh_username") or "").strip()
    if gh_username and not GH_USER_RE.match(gh_username):
        raise GitAccountsError("GitHub username is not valid.")
    ssh_key = str(data.get("ssh_key_path") or "").strip()
    if ssh_key:
        if CONTROL_RE.search(ssh_key) or '"' in ssh_key:
            raise GitAccountsError("SSH key path is not valid.")
        path = Path(os.path.expanduser(ssh_key))
        if not path.is_absolute():
            path = home / path
        if not path.is_file():
            raise GitAccountsError(f"SSH key file not found: {ssh_key}")
        ssh_key = str(path)
    return {"label": label, "name": name, "email": email,
            "gh_username": gh_username, "ssh_key_path": ssh_key}


class GitAccounts:
    def __init__(self, data_dir: Path, home: Path | None = None,
                 runner=None, which=None):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.home = Path(home) if home else Path(
            os.environ.get("LOCALBOTZ_GIT_HOME") or Path.home())
        self.run = runner or _default_runner
        self.which = which or shutil.which
        self.store_path = self.data_dir / "git-profiles.json"

    # -- storage -------------------------------------------------------
    def _load(self) -> dict:
        try:
            data = json.loads(self.store_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("profiles", [])
                data.setdefault("backups", [])
                return data
        except (OSError, ValueError):
            pass
        return {"profiles": [], "backups": []}

    def _save(self, data: dict) -> None:
        tmp = self.store_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(self.store_path)

    # -- detection -----------------------------------------------------
    def _git_config_get(self, key, scope="global", cwd=None):
        argv = ["git", "config", f"--{scope}", "--get", key]
        rc, out, _ = self.run(argv, cwd=cwd)
        value = out.strip()
        return value if rc == 0 and value else None

    def _repo_root(self, repo_path):
        if not repo_path:
            return None
        path = Path(os.path.expanduser(str(repo_path)))
        if not path.is_dir():
            raise GitAccountsError(f"Folder not found: {repo_path}")
        rc, out, _ = self.run(
            ["git", "rev-parse", "--show-toplevel"], cwd=str(path))
        if rc != 0 or not out.strip():
            raise GitAccountsError(f"Not a git repository: {repo_path}")
        return out.strip()

    def _ssh_keys(self) -> list[dict]:
        ssh_dir = self.home / ".ssh"
        keys = []
        if not ssh_dir.is_dir():
            return keys
        skip = {"config", "known_hosts", "known_hosts.old", "authorized_keys"}
        for entry in sorted(ssh_dir.iterdir()):
            if not entry.is_file() or entry.name in skip:
                continue
            if entry.suffix == ".pub":
                continue
            fingerprint = None
            key_type = None
            bits = None
            # Fingerprint from the public half; private contents are
            # never opened by this module.
            rc, out, _ = self.run(["ssh-keygen", "-lf", str(entry)])
            if rc == 0 and out.strip():
                parts = out.strip().split()
                if len(parts) >= 2:
                    bits = int(parts[0]) if parts[0].isdigit() else None
                    fingerprint = parts[1]
                m = re.search(r"\(([^)]+)\)\s*$", out.strip())
                if m:
                    key_type = m.group(1)
            keys.append({
                "name": entry.name,
                "path": str(entry),
                "has_public": (ssh_dir / f"{entry.name}.pub").is_file(),
                "fingerprint": fingerprint,
                "type": key_type,
                "bits": bits,
            })
        return keys

    def status(self, repo_path=None) -> dict:
        git_path = self.which("git")
        version = None
        if git_path:
            rc, out, _ = self.run(["git", "--version"])
            if rc == 0:
                version = out.strip().replace("git version ", "") or None
        global_id = {
            "name": self._git_config_get("user.name") if git_path else None,
            "email": self._git_config_get("user.email") if git_path else None,
            "credential_helper": (
                self._git_config_get("credential.helper") if git_path else None),
            "ssh_command": (
                self._git_config_get("core.sshCommand") if git_path else None),
        }
        repo = None
        if repo_path:
            root = self._repo_root(repo_path)
            repo = {
                "path": root,
                "name": self._git_config_get("user.name", "local", root),
                "email": self._git_config_get("user.email", "local", root),
                "ssh_command": self._git_config_get(
                    "core.sshCommand", "local", root),
            }
        gh_path = self.which("gh")
        gh_accounts = []
        if gh_path:
            rc, out, err = self.run(["gh", "auth", "status"])
            gh_accounts = parse_gh_auth_status(f"{out}\n{err}")
        known_hosts = self.home / ".ssh" / "known_hosts"
        github_known = False
        try:
            github_known = "github.com" in known_hosts.read_text(
                encoding="utf-8", errors="ignore")
        except OSError:
            pass
        data = self._load()
        profiles = [self._with_active(p, global_id, gh_accounts)
                    for p in data["profiles"]]
        return {
            "git": {"installed": bool(git_path), "version": version,
                    "path": git_path},
            "global": global_id,
            "repo": repo,
            "gh": {"installed": bool(gh_path), "path": gh_path,
                   "accounts": gh_accounts},
            "ssh_keys": self._ssh_keys(),
            "github_known_host": github_known,
            "profiles": profiles,
            "backups": [
                {k: b.get(k) for k in
                 ("id", "ts", "scope", "repo_path", "profile_label")}
                for b in data["backups"][-10:]
            ],
        }

    @staticmethod
    def _with_active(profile, global_id, gh_accounts):
        active = (profile.get("name") == global_id.get("name")
                  and profile.get("email") == global_id.get("email"))
        if active and profile.get("gh_username"):
            active = any(a["username"] == profile["gh_username"]
                         and a["active"] for a in gh_accounts)
        return {**profile, "active": bool(active)}

    # -- profiles CRUD ---------------------------------------------------
    def add_profile(self, data: dict) -> dict:
        profile = validate_profile(data, self.home)
        store = self._load()
        if any(p["label"].lower() == profile["label"].lower()
               for p in store["profiles"]):
            raise GitAccountsError(
                f"A profile named “{profile['label']}” already exists.")
        profile["id"] = uuid.uuid4().hex[:12]
        store["profiles"].append(profile)
        self._save(store)
        return profile

    def update_profile(self, profile_id: str, data: dict) -> dict:
        store = self._load()
        for i, existing in enumerate(store["profiles"]):
            if existing["id"] == profile_id:
                profile = validate_profile(data, self.home)
                if any(p["label"].lower() == profile["label"].lower()
                       and p["id"] != profile_id
                       for p in store["profiles"]):
                    raise GitAccountsError(
                        f"A profile named “{profile['label']}” already exists.")
                profile["id"] = profile_id
                store["profiles"][i] = profile
                self._save(store)
                return profile
        raise GitAccountsError("Profile not found.")

    def delete_profile(self, profile_id: str) -> dict:
        store = self._load()
        before = len(store["profiles"])
        store["profiles"] = [p for p in store["profiles"]
                             if p["id"] != profile_id]
        if len(store["profiles"]) == before:
            raise GitAccountsError("Profile not found.")
        self._save(store)
        return {"deleted": profile_id}

    def _profile(self, profile_id: str) -> dict:
        for p in self._load()["profiles"]:
            if p["id"] == profile_id:
                return p
        raise GitAccountsError("Profile not found.")

    # -- preview / apply / restore ---------------------------------------
    def _plan(self, profile, scope, repo_path):
        if scope not in ("global", "repo"):
            raise GitAccountsError("Scope must be “global” or “repo”.")
        root = self._repo_root(repo_path) if scope == "repo" else None
        flag = "--global" if scope == "global" else "--local"
        cwd = root
        commands = [
            ["git", "config", flag, "user.name", profile["name"]],
            ["git", "config", flag, "user.email", profile["email"]],
        ]
        changes = [
            f"Set {'global' if scope == 'global' else 'repository'} "
            f"git name to “{profile['name']}”",
            f"Set {'global' if scope == 'global' else 'repository'} "
            f"git email to {profile['email']}",
        ]
        if profile.get("ssh_key_path"):
            ssh_cmd = (f'ssh -i "{profile["ssh_key_path"]}" '
                       "-o IdentitiesOnly=yes")
            commands.append(
                ["git", "config", flag, "core.sshCommand", ssh_cmd])
            changes.append(
                f"Use SSH key {Path(profile['ssh_key_path']).name} "
                "for git SSH connections")
        gh_switch = bool(profile.get("gh_username") and self.which("gh"))
        if profile.get("gh_username"):
            if gh_switch:
                commands.append(["gh", "auth", "switch", "--hostname",
                                 "github.com", "-u",
                                 profile["gh_username"]])
                changes.append(
                    f"Switch GitHub CLI account to "
                    f"{profile['gh_username']}")
            else:
                changes.append(
                    "GitHub CLI (gh) is not installed, so the gh "
                    "account switch will be skipped")
        current_scope = "global" if scope == "global" else "local"
        previous = {
            "name": self._git_config_get("user.name", current_scope, cwd),
            "email": self._git_config_get("user.email", current_scope, cwd),
            "ssh_command": self._git_config_get(
                "core.sshCommand", current_scope, cwd),
            "gh_active": None,
        }
        if self.which("gh"):
            rc, out, err = self.run(["gh", "auth", "status"])
            for account in parse_gh_auth_status(f"{out}\n{err}"):
                if account["active"] and account["host"] == "github.com":
                    previous["gh_active"] = account["username"]
        return {"scope": scope, "repo_path": root, "commands": commands,
                "changes": changes, "previous": previous,
                "gh_switch": gh_switch}

    @staticmethod
    def _display(argv) -> str:
        parts = []
        for arg in argv:
            parts.append(f'"{arg}"' if (" " in arg or not arg) else arg)
        return " ".join(parts)

    def preview(self, profile_id, scope="global", repo_path=None) -> dict:
        profile = self._profile(profile_id)
        plan = self._plan(profile, scope, repo_path)
        return {
            "profile": profile,
            "scope": plan["scope"],
            "repo_path": plan["repo_path"],
            "changes": plan["changes"],
            "commands": [self._display(c) for c in plan["commands"]],
            "previous": plan["previous"],
        }

    def apply(self, profile_id, scope="global", repo_path=None) -> dict:
        if not self.which("git"):
            raise GitAccountsError("Git is not installed on this machine.")
        profile = self._profile(profile_id)
        plan = self._plan(profile, scope, repo_path)
        store = self._load()
        backup = {
            "id": uuid.uuid4().hex[:12],
            "ts": int(time.time()),
            "scope": plan["scope"],
            "repo_path": plan["repo_path"],
            "profile_label": profile["label"],
            "previous": plan["previous"],
        }
        store["backups"].append(backup)
        self._save(store)
        results = []
        for argv in plan["commands"]:
            rc, out, err = self.run(argv, cwd=plan["repo_path"])
            results.append({"command": self._display(argv), "ok": rc == 0,
                            "error": (err or out).strip() if rc else ""})
            if rc != 0:
                raise GitAccountsError(
                    f"Command failed: {self._display(argv)} — "
                    f"{(err or out).strip() or 'unknown error'}. "
                    "Previous values were backed up; use Restore to undo.")
        return {"applied": profile["label"], "scope": plan["scope"],
                "repo_path": plan["repo_path"], "backup_id": backup["id"],
                "results": results}

    def restore(self, backup_id: str) -> dict:
        store = self._load()
        backup = next((b for b in store["backups"]
                       if b["id"] == backup_id), None)
        if backup is None:
            raise GitAccountsError("Backup not found.")
        scope = backup["scope"]
        flag = "--global" if scope == "global" else "--local"
        cwd = backup.get("repo_path")
        previous = backup["previous"]
        for key, value in (("user.name", previous.get("name")),
                           ("user.email", previous.get("email")),
                           ("core.sshCommand",
                            previous.get("ssh_command"))):
            if value:
                argv = ["git", "config", flag, key, value]
            else:
                argv = ["git", "config", flag, "--unset", key]
            rc, out, err = self.run(argv, cwd=cwd)
            # Unsetting a key that was never set exits 5; that is the
            # desired end state, not a failure.
            if rc != 0 and not (value is None and rc == 5):
                raise GitAccountsError(
                    f"Restore failed: {self._display(argv)} — "
                    f"{(err or out).strip() or 'unknown error'}")
        if previous.get("gh_active") and self.which("gh"):
            self.run(["gh", "auth", "switch", "--hostname", "github.com",
                      "-u", previous["gh_active"]])
        store["backups"] = [b for b in store["backups"]
                            if b["id"] != backup_id]
        self._save(store)
        return {"restored": backup_id, "scope": scope,
                "repo_path": cwd}
