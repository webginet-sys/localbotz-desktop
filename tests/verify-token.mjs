import { jwtVerify, importJWK } from "jose";
const token = process.argv[2];
const der = Buffer.from("MCowBQYDK2VwAyEA9WyGcUnWUgxTN+aXuCJw5bpruT0e7VSdRB4Fyw118NA=", "base64");
const raw = der.subarray(-32);
const x = Buffer.from(raw).toString("base64url");
const key = await importJWK({ kty: "OKP", crv: "Ed25519", x, alg: "EdDSA" });
const { payload, protectedHeader } = await jwtVerify(token, key, { algorithms: ["EdDSA"] });
console.log("SIGNATURE VALID, kid:", protectedHeader.kid);
console.log("claims:", JSON.stringify({ plan: payload.plan, license_id: payload.license_id, features: payload.features, limits: payload.limits, offline_until: new Date(payload.offline_until * 1000).toISOString() }));
// Tamper test: flip a char in the payload segment
const parts = token.split(".");
const tampered = parts[0] + "." + parts[1].replace(/^./, parts[1][0] === "A" ? "B" : "A") + "." + parts[2];
try {
  await jwtVerify(tampered, key, { algorithms: ["EdDSA"] });
  console.log("TAMPER TEST FAILED: tampered token verified!");
  process.exit(1);
} catch { console.log("TAMPER TEST OK: tampered token rejected"); }
// Wrong-key test
const other = await importJWK({ kty: "OKP", crv: "Ed25519", x: Buffer.from(new Uint8Array(32).fill(7)).toString("base64url"), alg: "EdDSA" });
try {
  await jwtVerify(token, other, { algorithms: ["EdDSA"] });
  console.log("WRONG-KEY TEST FAILED");
  process.exit(1);
} catch { console.log("WRONG-KEY TEST OK: token from another key rejected"); }
