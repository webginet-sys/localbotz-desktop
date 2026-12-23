"""Git Accounts tests: temp git repos, fake gh/ssh output.

Real git runs against a temp HOME so global config writes land in
the sandbox home, never the developer's. gh and ssh-keygen are
faked through the runner seam; token-shaped strings in fake gh
output must never appear in any result.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from git_accounts import (GitAccounts, GitAccountsError,
                          parse_gh_auth_status, validate_profile)

FAKE_TOKEN = "gho_FAKEtokenSHOULDneverAPPEAR1234567890"

GH_STATUS = f"""github.com
  ✓ Logged in to github.com account webginet-sys (keyring)
  - Active account: true
  - Git operations protocol: https
  - Token: {FAKE_TOKEN}
  ✓ Logged in to github.com account david-personal (keyring)
  - Active account: false
"""


class FakeRunner:
    """Wraps real git (temp HOME) and fakes gh / ssh-keygen."""

    def __init__(self, home: Path):
        self.home = home
        self.calls = []
        self.gh_active = "webginet-sys"

    def __call__(self, argv, cwd=None):
        self.calls.append(list(argv))
        if argv[0] == "gh":
            if argv[1:3] == ["auth", "status"]:
                text = GH_STATUS.replace(
                    "account webginet-sys (keyring)\n  - Active account: true",
                    f"account webginet-sys (keyring)\n  - Active account: "
                    f"{str(self.gh_active == 'webginet-sys').lower()}")
                text = text.replace(
                    "account david-personal (keyring)\n  - Active account: false",
                    f"account david-personal (keyring)\n  - Active account: "
                    f"{str(self.gh_active == 'david-personal').lower()}")
                return 0, "", text
            if argv[1:3] == ["auth", "switch"]:
                self.gh_active = argv[argv.index("-u") + 1]
                return 0, f"Switched active account to {self.gh_active}", ""
            return 1, "", "unknown gh command"
        if argv[0] == "ssh-keygen":
            return 0, "256 SHA256:abcDEF123+/fakefingerprint comment (ED25519)", ""
        env = {**os.environ, "HOME": str(self.home),
               "GIT_CONFIG_NOSYSTEM": "1"}
        proc = subprocess.run(argv, cwd=cwd, capture_output=True,
                              text=True, env=env, timeout=20)
        return proc.returncode, proc.stdout, proc.stderr


class GitAccountsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.home = root / "home"
        (self.home / ".ssh").mkdir(parents=True)
        (self.home / ".ssh" / "id_ed25519_work").write_text("PRIVATE")
        (self.home / ".ssh" / "id_ed25519_work.pub").write_text("ssh-ed25519 AAAA")
        (self.home / ".ssh" / "known_hosts").write_text(
            "github.com ssh-ed25519 AAAA\n")
        self.repo = root / "repo"
        self.repo.mkdir()
        self.runner = FakeRunner(self.home)
        self.run_git(["git", "init", "-q"], cwd=str(self.repo))
        self.run_git(["git", "config", "--global", "user.name", "Old Name"])
        self.run_git(["git", "config", "--global", "user.email",
                      "old@example.com"])
        self.ga = GitAccounts(root / "data", home=self.home,
                              runner=self.runner,
                              which=lambda name: f"/usr/bin/{name}")

    def tearDown(self):
        self.tmp.cleanup()

    def run_git(self, argv, cwd=None):
        rc, out, err = self.runner(argv, cwd=cwd)
        self.assertEqual(rc, 0, err)
        return out.strip()

    def add_work_profile(self):
        return self.ga.add_profile({
            "label": "Work", "name": "David Webginet",
            "email": "david@webginet.com", "gh_username": "webginet-sys",
            "ssh_key_path": str(self.home / ".ssh" / "id_ed25519_work"),
        })

    def test_parse_gh_auth_status_never_leaks_token(self):
        accounts = parse_gh_auth_status(GH_STATUS)
        self.assertEqual([a["username"] for a in accounts],
                         ["webginet-sys", "david-personal"])
        self.assertTrue(accounts[0]["active"])
        self.assertFalse(accounts[1]["active"])
        self.assertNotIn(FAKE_TOKEN, json.dumps(accounts))

    def test_status_detection(self):
        status = self.ga.status(str(self.repo))
        self.assertTrue(status["git"]["installed"])
        self.assertTrue(status["git"]["version"])
        self.assertEqual(status["global"]["name"], "Old Name")
        self.assertEqual(status["global"]["email"], "old@example.com")
        self.assertEqual(status["repo"]["path"], str(self.repo.resolve())
                         if str(self.repo) != status["repo"]["path"]
                         else str(self.repo))
        self.assertTrue(status["gh"]["installed"])
        self.assertEqual(len(status["gh"]["accounts"]), 2)
        self.assertTrue(status["github_known_host"])
        self.assertEqual(len(status["ssh_keys"]), 1)
        key = status["ssh_keys"][0]
        self.assertEqual(key["name"], "id_ed25519_work")
        self.assertEqual(key["fingerprint"],
                         "SHA256:abcDEF123+/fakefingerprint")
        self.assertEqual(key["type"], "ED25519")
        self.assertNotIn(FAKE_TOKEN, json.dumps(status))
        self.assertNotIn("PRIVATE", json.dumps(status))

    def test_status_rejects_non_repo(self):
        with self.assertRaises(GitAccountsError):
            self.ga.status(str(self.home))

    def test_profile_validation(self):
        with self.assertRaises(GitAccountsError):
            validate_profile({"label": "X", "name": "A",
                              "email": "not-an-email"}, self.home)
        with self.assertRaises(GitAccountsError):
            validate_profile({"label": "X", "name": "A; rm -rf /",
                              "email": "a@b.com",
                              "gh_username": "bad user!"}, self.home)
        with self.assertRaises(GitAccountsError):
            validate_profile({"label": "X", "name": "A",
                              "email": "a@b.com",
                              "ssh_key_path": "/no/such/key"}, self.home)
        with self.assertRaises(GitAccountsError):
            validate_profile({"label": "X", "name": "A\nB",
                              "email": "a@b.com"}, self.home)

    def test_crud_and_duplicate_label(self):
        profile = self.add_work_profile()
        with self.assertRaises(GitAccountsError):
            self.add_work_profile()
        updated = self.ga.update_profile(profile["id"], {
            "label": "Work", "name": "David W",
            "email": "david@webginet.com"})
        self.assertEqual(updated["name"], "David W")
        self.ga.delete_profile(profile["id"])
        self.assertEqual(self.ga.status()["profiles"], [])
        with self.assertRaises(GitAccountsError):
            self.ga.delete_profile(profile["id"])

    def test_preview_shows_exact_commands(self):
        profile = self.add_work_profile()
        preview = self.ga.preview(profile["id"], "global")
        joined = "\n".join(preview["commands"])
        self.assertIn("git config --global user.name", joined)
        self.assertIn("git config --global user.email david@webginet.com",
                      joined)
        self.assertIn("core.sshCommand", joined)
        self.assertIn("IdentitiesOnly=yes", joined)
        self.assertIn("gh auth switch --hostname github.com -u webginet-sys",
                      joined)
        self.assertEqual(preview["previous"]["name"], "Old Name")
        # Preview must not change anything.
        self.assertEqual(self.ga.status()["global"]["name"], "Old Name")

    def test_apply_global_then_restore(self):
        profile = self.add_work_profile()
        result = self.ga.apply(profile["id"], "global")
        status = self.ga.status()
        self.assertEqual(status["global"]["name"], "David Webginet")
        self.assertEqual(status["global"]["email"], "david@webginet.com")
        self.assertIn("id_ed25519_work", status["global"]["ssh_command"])
        self.assertTrue(status["profiles"][0]["active"])

        self.ga.restore(result["backup_id"])
        status = self.ga.status()
        self.assertEqual(status["global"]["name"], "Old Name")
        self.assertEqual(status["global"]["email"], "old@example.com")
        self.assertIsNone(status["global"]["ssh_command"])

    def test_apply_repo_scope_only(self):
        profile = self.ga.add_profile({
            "label": "Personal", "name": "David Personal",
            "email": "david@example.com",
            "gh_username": "david-personal"})
        self.ga.apply(profile["id"], "repo", str(self.repo))
        status = self.ga.status(str(self.repo))
        self.assertEqual(status["repo"]["name"], "David Personal")
        self.assertEqual(status["global"]["name"], "Old Name")
        self.assertEqual(self.runner.gh_active, "david-personal")

    def test_apply_rejects_bad_scope_and_repo(self):
        profile = self.add_work_profile()
        with self.assertRaises(GitAccountsError):
            self.ga.apply(profile["id"], "everywhere")
        with self.assertRaises(GitAccountsError):
            self.ga.apply(profile["id"], "repo", str(self.home))


if __name__ == "__main__":
    unittest.main()
