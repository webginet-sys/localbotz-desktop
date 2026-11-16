/**
 * License state: verify the Ed25519 token, work out whether the app
 * is activated / in its offline grace / read-only, and run the
 * activation + heartbeat flows (design doc §9).
 *
 * Verification uses `jose` and the public key embedded in the app
 * (src/lib/publicKey.ts). A token signed by any other key is refused.
 * The raw token lives in the OS keychain (via the sidecar) — never in
 * localStorage, never in logs.
 */
import { jwtVerify, importJWK } from "jose";
import { LICENSE_KEY_ID, LICENSE_PUBLIC_KEY_B64 } from "./publicKey";
import { sidecar } from "./sidecar";
import type { LicenseClaims, LicenseState } from "./types";

let publicKeyPromise: ReturnType<typeof importJWK> | null = null;

async function getPublicKey() {
  if (!publicKeyPromise) {
    // jose wants a JWK; the embedded key is DER SPKI base64.
    const der = Uint8Array.from(atob(LICENSE_PUBLIC_KEY_B64), (c) =>
      c.charCodeAt(0),
    );
    // Ed25519 SPKI DER is 44 bytes: 12-byte prefix + 32-byte raw key.
    const raw = der.slice(-32);
    const b64url = btoa(String.fromCharCode(...raw))
      .replace(/\+/g, "-")
      .replace(/\//g, "_")
      .replace(/=+$/, "");
    publicKeyPromise = importJWK({ kty: "OKP", crv: "Ed25519", x: b64url, alg: "EdDSA" });
  }
  return publicKeyPromise;
}

/** Verify a license token and return its claims, or throw. */
export async function verifyLicenseToken(token: string): Promise<LicenseClaims> {
  const key = await getPublicKey();
  const { payload } = await jwtVerify(token, key, {
    algorithms: ["EdDSA"],
  });
  const header = JSON.parse(
    atob(token.split(".")[0].replace(/-/g, "+").replace(/_/g, "/")),
  ) as { kid?: string };
  if (header.kid !== LICENSE_KEY_ID) {
    throw new Error(
      `Unknown signing key (${header.kid ?? "none"}). Update the app to the latest version.`,
    );
  }
  const claims = payload as unknown as LicenseClaims;
  for (const field of ["sub", "license_id", "plan", "device", "iat", "exp", "offline_until"]) {
    if (claims[field as keyof LicenseClaims] === undefined) {
      throw new Error(`License token is missing the ${field} claim.`);
    }
  }
  return claims;
}

function readOnlyState(claims: LicenseClaims | null, reason: string): LicenseState {
  return {
    status: "read-only",
    claims,
    token: null,
    reason,
    keychain: null,
    lastHeartbeat: null,
  };
}

/** Work out the license state from the stored token (no network). */
export async function loadLicenseState(): Promise<LicenseState> {
  let stored: { token: string | null; keychain: "os" | "file" };
  try {
    stored = await sidecar.licenseToken();
  } catch (e) {
    return {
      status: "unactivated",
      claims: null,
      token: null,
      reason: `Could not reach the local sidecar: ${(e as Error).message}`,
      keychain: null,
      lastHeartbeat: null,
    };
  }
  if (!stored.token) {
    return {
      status: "unactivated",
      claims: null,
      token: null,
      reason: "This device is not activated yet. Sign in to activate it.",
      keychain: stored.keychain,
      lastHeartbeat: null,
    };
  }
  let claims: LicenseClaims;
  try {
    claims = await verifyLicenseToken(stored.token);
  } catch (e) {
    return readOnlyState(null, `Stored license token is not valid: ${(e as Error).message}`);
  }
  const now = Math.floor(Date.now() / 1000);
  if (now >= claims.offline_until) {
    return {
      ...readOnlyState(
        claims,
        "License expired — the app has been offline for more than 7 days. Reconnect to keep working.",
      ),
      token: stored.token,
      keychain: stored.keychain,
    };
  }
  if (now >= claims.exp) {
    return {
      ...readOnlyState(
        claims,
        "License token expired. Connect to the internet once to refresh it.",
      ),
      token: stored.token,
      keychain: stored.keychain,
    };
  }
  return {
    status: "active",
    claims,
    token: stored.token,
    reason: "",
    keychain: stored.keychain,
    lastHeartbeat: null,
  };
}

/** Exchange a one-time activation code (or a license key) for a token. */
export async function activate(
  body: { code?: string; license_key?: string },
): Promise<LicenseState> {
  const resp = await sidecar.activate(body);
  const claims = await verifyLicenseToken(resp.license_token);
  return {
    status: "active",
    claims,
    token: resp.license_token,
    reason: "",
    keychain: (resp.keychain as "os" | "file") ?? "file",
    lastHeartbeat: Math.floor(Date.now() / 1000),
  };
}

/** Daily heartbeat: refresh the token, pick up revocations. */
export async function heartbeat(): Promise<{
  state: LicenseState;
  serverTime: number;
}> {
  const resp = await sidecar.validate();
  if (resp.revoked) {
    const state = await loadLicenseState();
    return {
      state: { ...state, status: "revoked", reason: "This license was revoked. Contact the VPS owner." },
      serverTime: resp.server_time,
    };
  }
  const claims = await verifyLicenseToken(resp.license_token);
  const state: LicenseState = {
    status: "active",
    claims,
    token: resp.license_token,
    reason: "",
    keychain: "file",
    lastHeartbeat: Math.floor(Date.now() / 1000),
  };
  return { state, serverTime: resp.server_time };
}

/** Build the browser sign-in URL the app opens for activation. */
export async function buildSignInUrl(vpsBaseUrl: string): Promise<{
  url: string;
  nonce: string;
}> {
  const device = await sidecar.device();
  const nonce = Array.from(crypto.getRandomValues(new Uint8Array(16)))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
  const url =
    `${vpsBaseUrl.replace(/\/$/, "")}/link/signin` +
    `?device=${encodeURIComponent(device.device_hash)}` +
    `&nonce=${encodeURIComponent(nonce)}`;
  return { url, nonce };
}
