"""TEST-ONLY Ed25519 signing key for the test suites.

The keypair is generated ephemerally, once per test process — no
private key is committed to the repo and this key must never be used
to sign anything real (licenses, update manifests, template packs).
Tests mint tokens / sign manifests with the private half and hand the
matching public half to the sidecar (LOCALBOTZ_LICENSE_PUBLIC_KEY),
the frontend build (VITE_LICENSE_PUBLIC_KEY_B64) or a stub gateway,
so everything verifies against the same throwaway keypair.

Exception: a few tests talk to a separately running test gateway
that signs with its own key. For those, point
LOCALBOTZ_TEST_SIGNING_KEY_FILE at that gateway's PEM and the tests
will use it instead of generating one (see using_external_key()).
"""

import base64
import os
import tempfile
from functools import lru_cache
from pathlib import Path

ENV_KEY_FILE = "LOCALBOTZ_TEST_SIGNING_KEY_FILE"


def using_external_key() -> bool:
    """True when LOCALBOTZ_TEST_SIGNING_KEY_FILE names a PEM to use
    instead of the ephemeral keypair (live test-gateway runs)."""
    return bool(os.environ.get(ENV_KEY_FILE))


@lru_cache(maxsize=1)
def private_key():
    """The test-only Ed25519 private key object (cached per process,
    so every test in the run shares one keypair)."""
    key_file = os.environ.get(ENV_KEY_FILE)
    if key_file:
        from cryptography.hazmat.primitives.serialization import (
            load_pem_private_key)
        return load_pem_private_key(Path(key_file).read_bytes(), None)
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey)
    return Ed25519PrivateKey.generate()


@lru_cache(maxsize=1)
def private_key_pem() -> bytes:
    """PEM bytes of the test-only private key (for jwt.encode)."""
    from cryptography.hazmat.primitives.serialization import (
        Encoding, NoEncryption, PrivateFormat)
    return private_key().private_bytes(
        Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())


@lru_cache(maxsize=1)
def public_key_b64() -> str:
    """Base64 DER SPKI public key — the format
    LOCALBOTZ_LICENSE_PUBLIC_KEY / VITE_LICENSE_PUBLIC_KEY_B64 take."""
    from cryptography.hazmat.primitives.serialization import (
        Encoding, PublicFormat)
    der = private_key().public_key().public_bytes(
        Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(der).decode()


@lru_cache(maxsize=1)
def private_key_path() -> Path:
    """A file holding the test-only PEM, for subprocesses that take a
    key *file* (e.g. a stub gateway's LICENSE_SIGNING_KEY_FILE).
    With an external key this is that file; otherwise the ephemeral
    PEM is written to a private temp file for this process."""
    key_file = os.environ.get(ENV_KEY_FILE)
    if key_file:
        return Path(key_file)
    fd, name = tempfile.mkstemp(prefix="lb-test-signing-key-",
                                suffix=".pem")
    try:
        os.chmod(name, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(private_key_pem())
    except BaseException:
        os.unlink(name)
        raise
    return Path(name)
