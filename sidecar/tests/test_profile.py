import base64
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from user_profile import (INTERESTS, ProfileError, ProfileStore,
                     clean_interests, hash_password, profile_routes,
                     validate_email, validate_username,
                     verify_password)


class UsernameTests(unittest.TestCase):
    def test_valid_usernames(self):
        for name in ("david", "David_92", "free.code", "a-b-c",
                     "abc"):
            self.assertEqual(validate_username(name), [], name)

    def test_invalid_usernames(self):
        for name in ("", "ab", "9lives", "has space", "bad!",
                     "trailing.", "double..dot", "admin",
                     "x" * 31):
            self.assertTrue(validate_username(name), name)

    def test_email_validation(self):
        self.assertEqual(validate_email("a@b.co"), [])
        self.assertTrue(validate_email("not-an-email"))
        self.assertTrue(validate_email(""))


class PasswordTests(unittest.TestCase):
    def test_hash_is_scrypt_and_verifies(self):
        record = hash_password("correct horse battery")
        self.assertEqual(record["algo"], "scrypt")
        self.assertNotIn("correct horse", json.dumps(record))
        self.assertTrue(verify_password("correct horse battery",
                                        record))
        self.assertFalse(verify_password("wrong", record))
        self.assertFalse(verify_password("correct horse battery",
                                         None))

    def test_salts_differ(self):
        self.assertNotEqual(hash_password("same-password")["salt"],
                            hash_password("same-password")["salt"])


class ProfileStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ProfileStore(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_interests_persist_in_catalog_order(self):
        profile = self.store.update_profile({
            "fullname": "David Example", "username": "david",
            "email": "david@example.com",
            "interests": ["health-habits", "content-creation",
                          "content-creation"]})
        self.assertEqual(profile["interests"],
                         ["content-creation", "health-habits"])
        self.assertEqual(len(profile["interest_catalog"]),
                         len(INTERESTS))
        self.assertEqual(len(INTERESTS), 18)
        # Reload from disk.
        again = ProfileStore(self.tmp.name).public_profile()
        self.assertEqual(again["interests"], profile["interests"])
        self.assertEqual(again["avatar"]["initial"], "D")
        topics = again["personalisation"]["feed_topics"]
        self.assertIn("content creation", topics)
        self.assertIn("health", topics)
        self.assertTrue(
            again["personalisation"]["home_suggestions"])

    def test_unknown_interest_rejected(self):
        with self.assertRaises(ProfileError):
            clean_interests(["underwater-basket-weaving"])
        with self.assertRaises(ProfileError):
            self.store.update_profile({"interests": ["nope"]})

    def test_bad_username_and_email_rejected(self):
        with self.assertRaises(ProfileError):
            self.store.update_profile({"username": "9bad"})
        with self.assertRaises(ProfileError):
            self.store.update_profile({"email": "nope"})

    def test_password_lifecycle_and_last_method_guard(self):
        with self.assertRaises(ProfileError):
            self.store.set_password("short")
        profile = self.store.set_password("long-enough-1")
        self.assertTrue(profile["password_set"])
        self.assertEqual(profile["signin_methods"], ["password"])
        self.assertNotIn("hash", json.dumps(profile))
        self.assertTrue(self.store.check_password("long-enough-1"))
        # Change needs the current password.
        with self.assertRaises(ProfileError):
            self.store.set_password("long-enough-2", "wrong")
        self.store.set_password("long-enough-2", "long-enough-1")
        self.assertTrue(self.store.check_password("long-enough-2"))
        # Cannot remove the only sign-in method.
        with self.assertRaises(ProfileError):
            self.store.remove_password("long-enough-2")

    def test_avatar_upload_and_remove(self):
        png = base64.b64encode(
            b"\x89PNG\r\n\x1a\n" + b"\x00" * 32).decode()
        profile = self.store.set_avatar(
            f"data:image/png;base64,{png}")
        self.assertTrue(
            profile["avatar"]["data_uri"].startswith(
                "data:image/png;base64,"))
        with self.assertRaises(ProfileError):
            self.store.set_avatar(
                "data:image/png;base64,"
                + base64.b64encode(b"not an image").decode())
        profile = self.store.remove_avatar()
        self.assertEqual(profile["avatar"]["data_uri"], "")
        profile = self.store.update_profile(
            {"avatar_color": "#2563EB"})
        self.assertEqual(profile["avatar"]["color"], "#2563eb")
        with self.assertRaises(ProfileError):
            self.store.update_profile({"avatar_color": "red"})

    def test_oauth_needs_client_id(self):
        with self.assertRaises(ProfileError) as ctx:
            self.store.oauth_start("google")
        self.assertIn("client id", str(ctx.exception))

    def test_oauth_pkce_flow_and_disconnect_guard(self):
        calls = []

        def opener(request, timeout=20):
            url = request.full_url
            calls.append(url)
            if "token" in url:
                payload = {"access_token": "secret-token"}
            else:
                payload = {"email": "david@example.com",
                           "name": "David Example"}
            return io.BytesIO(json.dumps(payload).encode())

        store = ProfileStore(self.tmp.name, opener=opener)
        started = store.oauth_start("google",
                                    client_id="client-123")
        self.assertIn("code_challenge=", started["auth_url"])
        self.assertIn("accounts.google.com", started["auth_url"])
        profile = store.oauth_complete(
            "google",
            "http://127.0.0.1:18721/profile/oauth/callback"
            f"?code=abc&state={started['state']}")
        self.assertTrue(profile["connected"]["google"]["connected"])
        self.assertEqual(profile["email"], "david@example.com")
        self.assertEqual(profile["fullname"], "David Example")
        # Token is never persisted.
        saved = (Path(self.tmp.name) / "profile"
                 / "profile.json").read_text()
        self.assertNotIn("secret-token", saved)
        # Last sign-in method cannot be disconnected...
        with self.assertRaises(ProfileError):
            store.disconnect("google")
        # ...until a password exists.
        store.set_password("long-enough-1")
        profile = store.disconnect("google")
        self.assertFalse(
            profile["connected"]["google"]["connected"])
        self.assertEqual(profile["signin_methods"], ["password"])

    def test_routes(self):
        status, payload = profile_routes(
            self.store, "POST", "/profile", {},
            {"fullname": "David", "interests": ["creator-economy"]})
        self.assertEqual(status, 200)
        self.assertEqual(payload["profile"]["fullname"], "David")
        status, payload = profile_routes(
            self.store, "GET", "/profile/personalisation", {}, {})
        self.assertIn("creator economy",
                      payload["personalisation"]["feed_topics"])
        self.assertIsNone(profile_routes(
            self.store, "GET", "/profile/nope", {}, {}))


if __name__ == "__main__":
    unittest.main()
