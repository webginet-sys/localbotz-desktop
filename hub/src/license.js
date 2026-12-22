'use strict';
/*
 * Creator Hub offline licensing (v0.4).
 *
 * License key format (human-pasteable, one line):
 *   CH1.<base64url(JSON payload)>.<base64url(Ed25519 signature)>
 * The signature covers the literal string "CH1.<base64url payload>".
 * Payload: { product, tier, seats, issuedTo?, issuedAt, expiresAt|null,
 *            licenseId, device? }
 *
 * The app embeds ONLY the seller's Ed25519 PUBLIC key below. The matching
 * private key lives with the seller (see tools/keygen.js in the seller
 * tools package) and must NEVER ship in the buyer app/zip.
 *
 * Honest limit: offline licensing deters casual sharing. Anyone with full
 * control of their own machine can patch a local app; this is not DRM and
 * does not stop determined cracking. There is no license server / phone-home.
 */
const crypto = require('node:crypto');
const os = require('node:os');

// ===== EMBEDDED SELLER PUBLIC KEY (public half only — safe to ship) =====
// Generated for David (the seller) on 2026-12-22. The private half is in
// his seller-private folder, outside this project. If the private key is
// ever lost or leaked, generate a new pair with tools/keygen.js, replace
// the PEM below, and re-issue licenses (old keys will stop verifying).
const EMBEDDED_PUBLIC_KEY_PEM = `-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEAFifmDFPH1ZtR2Wsz/ryw3Lik6HTFvCdeIzyTrupmGeY=
-----END PUBLIC KEY-----`;
// =======================================================================

const PRODUCT = 'creator-hub';
const TRIAL_DAYS = 14;
const GRACE_DAYS = 7; // offline grace after a license expires (LocalBotz-style), then read-only

// Tier defaults. `seats` in a license payload overrides the tier default.
// A "seat" = one enabled employee/agent hub key.
const TIERS = {
  solo: { label: 'Solo', defaultSeats: 2, videoKit: false },
  office: { label: 'Office', defaultSeats: 10, videoKit: false },
  'creator-pro': { label: 'Creator Pro', defaultSeats: 10, videoKit: true },
};

function b64url(buf) {
  return Buffer.from(buf).toString('base64url');
}

// Public key resolution: embedded by default. The env override exists so
// automated tests (and the seller, when rotating keys in a dev build) can
// verify against a different keypair. Note honestly: anyone who can set
// environment variables on their own machine can point this at their own
// keypair — the same local-control limit as patching the app. It is a
// documented tradeoff, not a secret backdoor.
function resolvePublicKeyPem() {
  const env = process.env.CREATOR_HUB_LICENSE_PUBLIC_KEY;
  if (env) return env.replace(/\\n/g, '\n');
  return EMBEDDED_PUBLIC_KEY_PEM;
}

function generateKeypair() {
  const { publicKey, privateKey } = crypto.generateKeyPairSync('ed25519');
  return {
    publicKeyPem: publicKey.export({ type: 'spki', format: 'pem' }),
    privateKeyPem: privateKey.export({ type: 'pkcs8', format: 'pem' }),
  };
}

function buildPayload({ tier, seats, issuedTo, expiresAt, device, now = new Date() } = {}) {
  if (!TIERS[tier]) throw new Error(`Unknown tier "${tier}". Use: ${Object.keys(TIERS).join(', ')}`);
  const seatCount = seats === undefined || seats === null ? TIERS[tier].defaultSeats : Number(seats);
  if (!Number.isInteger(seatCount) || seatCount < 1 || seatCount > 10000) {
    throw new Error('seats must be an integer between 1 and 10000');
  }
  const payload = {
    product: PRODUCT,
    tier,
    seats: seatCount,
    issuedAt: now.toISOString(),
    expiresAt: expiresAt ? new Date(expiresAt).toISOString() : null,
    licenseId: `lic_${crypto.randomBytes(8).toString('hex')}`,
  };
  if (issuedTo) payload.issuedTo = String(issuedTo);
  if (device) payload.device = String(device);
  return payload;
}

function signLicense(payload, privateKeyPem) {
  const body = `CH1.${b64url(JSON.stringify(payload))}`;
  const sig = crypto.sign(null, Buffer.from(body, 'utf8'), crypto.createPrivateKey(privateKeyPem));
  return `${body}.${b64url(sig)}`;
}

function issueLicense(opts, privateKeyPem) {
  const payload = buildPayload(opts);
  return { key: signLicense(payload, privateKeyPem), payload };
}

// Verify signature + payload shape. Does NOT check expiry/device here;
// callers decide (activation rejects expired; status reports it).
function verifyLicenseKey(key, publicKeyPem = resolvePublicKeyPem()) {
  const text = String(key || '').trim();
  const parts = text.split('.');
  if (parts.length !== 3 || parts[0] !== 'CH1') {
    return { ok: false, error: 'License key format not recognized (expected CH1.…). Check you pasted the whole key.' };
  }
  let payload;
  try {
    payload = JSON.parse(Buffer.from(parts[1], 'base64url').toString('utf8'));
  } catch {
    return { ok: false, error: 'License key payload is unreadable. Check you pasted the whole key.' };
  }
  let sigOk = false;
  try {
    sigOk = crypto.verify(
      null,
      Buffer.from(`CH1.${parts[1]}`, 'utf8'),
      crypto.createPublicKey(publicKeyPem),
      Buffer.from(parts[2], 'base64url'),
    );
  } catch {
    sigOk = false;
  }
  if (!sigOk) return { ok: false, error: 'License key signature is invalid. It may be mistyped, altered, or issued for a different product.' };
  if (payload.product !== PRODUCT) return { ok: false, error: 'This license key is for a different product.' };
  if (!TIERS[payload.tier]) return { ok: false, error: `License tier "${payload.tier}" is not recognized by this version.` };
  if (!Number.isInteger(payload.seats) || payload.seats < 1) return { ok: false, error: 'License seat count is invalid.' };
  return { ok: true, payload };
}

function deviceFingerprint() {
  // Weak, privacy-light machine hint (not a hardware ID): enough to record
  // where a license was activated and to support optional device binding.
  // Hostname changes / VM clones change or duplicate it — documented limit.
  return crypto.createHash('sha256')
    .update(`${os.hostname()}|${process.platform}|${process.arch}`, 'utf8')
    .digest('hex')
    .slice(0, 32);
}

/*
 * Effective license state from persisted store state.
 * state.license: { key, payload, activatedAt, deviceFingerprint } | null
 * state.trialStartedAt: ISO string set on first run.
 *
 * Behavior:
 * - Valid, unexpired license  -> status "licensed" (its tier/seats apply).
 * - License expired within the last 7 days -> "grace" (offline grace,
 *   same pattern as David's LocalBotz Desktop): full use, banner counts down.
 * - No license but inside the 14-day trial -> "trial"
 *   (full Solo features: 2 seats).
 * - Otherwise -> "expired" = READ-ONLY mode: dashboard, data and license
 *   endpoints still work; the hub API (/v1/*) returns 402 and queued jobs
 *   pause. Data is never deleted or bricked.
 * - Downgrade/over-seat: existing enabled hub keys keep working
 *   (grandfathered); creating or re-enabling keys is blocked until the
 *   enabled count is below the seat limit.
 */
function licenseState(state, now = new Date(), publicKeyPem = resolvePublicKeyPem()) {
  const seatsUsed = (state.hubKeys || []).filter((k) => k.enabled).length;
  const trialStartedAt = state.trialStartedAt ? new Date(state.trialStartedAt) : now;
  const trialEndsAt = new Date(trialStartedAt.getTime() + TRIAL_DAYS * 86400000);
  const trialDaysLeft = Math.max(0, Math.ceil((trialEndsAt.getTime() - now.getTime()) / 86400000));
  const inTrial = now.getTime() < trialEndsAt.getTime();

  let license = null;
  let licenseProblem = null;
  const base = {
    seatsUsed,
    trialStartedAt: trialStartedAt.toISOString(),
    trialEndsAt: trialEndsAt.toISOString(),
    trialDaysLeft,
    activatedAt: state.license ? state.license.activatedAt || null : null,
    deviceFingerprint: deviceFingerprint(),
    licenseProblem: null,
    graceEndsAt: null,
    graceDaysLeft: null,
  };
  if (state.license && state.license.key) {
    const v = verifyLicenseKey(state.license.key, publicKeyPem);
    if (!v.ok) {
      licenseProblem = v.error;
    } else if (v.payload.device && v.payload.device !== deviceFingerprint()) {
      licenseProblem = 'This license is bound to a different device.';
    } else if (v.payload.expiresAt && new Date(v.payload.expiresAt).getTime() <= now.getTime()) {
      license = v.payload;
      const graceEnds = new Date(v.payload.expiresAt).getTime() + GRACE_DAYS * 86400000;
      if (now.getTime() < graceEnds) {
        licenseProblem = null;
        base.graceEndsAt = new Date(graceEnds).toISOString();
        base.graceDaysLeft = Math.max(0, Math.ceil((graceEnds - now.getTime()) / 86400000));
        return {
          ...base, status: 'grace', tier: license.tier,
          tierLabel: TIERS[license.tier].label, seats: license.seats,
          videoKit: TIERS[license.tier].videoKit,
          issuedTo: license.issuedTo || null, issuedAt: license.issuedAt,
          expiresAt: license.expiresAt, licenseId: license.licenseId,
          apiAllowed: true,
        };
      }
      licenseProblem = `License expired on ${v.payload.expiresAt} (7-day grace period over).`;
    } else {
      license = v.payload;
    }
  }

  base.licenseProblem = licenseProblem;
  if (license && !licenseProblem) {
    return {
      ...base,
      status: 'licensed',
      tier: license.tier,
      tierLabel: TIERS[license.tier].label,
      seats: license.seats,
      videoKit: TIERS[license.tier].videoKit,
      issuedTo: license.issuedTo || null,
      issuedAt: license.issuedAt,
      expiresAt: license.expiresAt,
      licenseId: license.licenseId,
      apiAllowed: true,
    };
  }
  if (inTrial) {
    return {
      ...base,
      status: 'trial',
      tier: 'solo',
      tierLabel: 'Solo (trial)',
      seats: TIERS.solo.defaultSeats,
      videoKit: false,
      issuedTo: license ? license.issuedTo || null : null,
      issuedAt: license ? license.issuedAt : null,
      expiresAt: license ? license.expiresAt : null,
      licenseId: license ? license.licenseId : null,
      apiAllowed: true,
    };
  }
  return {
    ...base,
    status: 'expired',
    tier: license ? license.tier : 'solo',
    tierLabel: license ? TIERS[license.tier].label : 'Solo',
    seats: license ? license.seats : TIERS.solo.defaultSeats,
    videoKit: false,
    issuedTo: license ? license.issuedTo || null : null,
    issuedAt: license ? license.issuedAt : null,
    expiresAt: license ? license.expiresAt : trialEndsAt.toISOString(),
    licenseId: license ? license.licenseId : null,
    apiAllowed: false,
  };
}

module.exports = {
  PRODUCT, TRIAL_DAYS, GRACE_DAYS, TIERS, EMBEDDED_PUBLIC_KEY_PEM,
  generateKeypair, buildPayload, signLicense, issueLicense,
  verifyLicenseKey, deviceFingerprint, licenseState, resolvePublicKeyPem,
};
