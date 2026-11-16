/**
 * License token verification key.
 *
 * PRODUCTION key — generated on the VPS (srv2122493) 2026-11-15 with the
 * gateway's scripts/gen_license_keys.py. The private half lives ONLY on
 * the VPS (/opt/localbotz-gateway/server/license_signing_key.pem, mode
 * 600) and must never be committed or copied anywhere.
 *
 * The app verifies every license token signature against this key and
 * refuses tokens signed by any other key.
 *
 * Tests override it at build time with VITE_LICENSE_PUBLIC_KEY_B64
 * (the TEST keypair) so the test suites can mint their own tokens.
 *
 * Format: base64 of the DER-encoded Ed25519 SubjectPublicKeyInfo.
 */
export const LICENSE_PUBLIC_KEY_B64 =
  import.meta.env.VITE_LICENSE_PUBLIC_KEY_B64 ??
  "MCowBQYDK2VwAyEA2HwIWmsT1k7oXP9vJYtc55izF3GN8z8T9dFs4K38Ifs=";

/** Key id the tokens must carry (LICENSE_KEY_ID on the server). */
export const LICENSE_KEY_ID = "las-1";

/** App version sent with activation. Keep in sync with package.json. */
export const APP_VERSION = "2.0.0";

/** Offline grace: the app keeps working this long after the last
 * successful heartbeat before it goes read-only (design doc §9). */
export const OFFLINE_GRACE_DAYS = 7;
