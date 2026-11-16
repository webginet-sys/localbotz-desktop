import { useEffect, useState } from "react";
import { Page, Row, Section } from "./common";
import { activate, buildSignInUrl, heartbeat, loadLicenseState } from "../../lib/license";
import { getLibraryPricing } from "../../lib/libraryTools";
import type { LibraryPricing } from "../../lib/libraryTools";
import { sidecar } from "../../lib/sidecar";
import { useSettings } from "../../lib/settings";
import type { LicenseState } from "../../lib/types";

interface DeviceRow {
  id?: string;
  device?: string;
  device_hash?: string;
  os: string;
  app_version: string;
  last_seen: string;
  revoked?: boolean;
  status?: string;
}

function fmtTs(epochSeconds: number | null | undefined): string {
  if (!epochSeconds) return "—";
  return new Date(epochSeconds * 1000).toLocaleString();
}

function fmtIso(iso: string | null | undefined): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleString();
}

export default function Account({
  license,
  onLicenseChange,
}: {
  license: LicenseState;
  onLicenseChange: (s: LicenseState) => void;
}) {
  const { settings } = useSettings();
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [devices, setDevices] = useState<DeviceRow[]>([]);
  const [statusRefresh, setStatusRefresh] = useState<string>("");
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [pricing, setPricing] = useState<LibraryPricing | null>(null);

  useEffect(() => {
    getLibraryPricing()
      .then(setPricing)
      .catch(() => setPricing({ models: [] }));
  }, []);

  const refreshDevices = () => {
    sidecar
      .devices()
      .then((d) => setDevices(d as DeviceRow[]))
      .catch(() => setDevices([]));
  };

  useEffect(() => {
    if (license.status === "active") refreshDevices();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [license.status]);

  const openBrowserSignIn = async () => {
    setError("");
    setBusy("signin");
    try {
      const { url } = await buildSignInUrl(settings.vpsBaseUrl);
      window.open(url, "_blank", "noopener");
      setNotice(
        "The sign-in page opened in your browser. Sign in there — it will hand a code back to this app. If the app does not open by itself, paste the code below.",
      );
    } catch (e) {
      setError(`Could not open the sign-in page: ${(e as Error).message}`);
    } finally {
      setBusy("");
    }
  };

  const activateWithCode = async () => {
    setError("");
    setNotice("");
    if (!code.trim()) {
      setError("Paste the activation code from the sign-in page first.");
      return;
    }
    setBusy("activate");
    try {
      const state = await activate({ code: code.trim() });
      setCode("");
      setNotice(`Activated — ${state.claims?.plan ?? ""} plan.`);
      onLicenseChange(state);
    } catch (e) {
      setError(`Activation failed: ${(e as Error).message}`);
    } finally {
      setBusy("");
    }
  };

  const reconnect = async () => {
    setError("");
    setBusy("heartbeat");
    try {
      const { state, serverTime } = await heartbeat();
      setNotice(`Refreshed — server time ${new Date(serverTime * 1000).toLocaleString()}.`);
      onLicenseChange(state);
    } catch (e) {
      setError(`Could not reach the license server: ${(e as Error).message}`);
    } finally {
      setBusy("");
    }
  };

  const refreshPlan = async () => {
    // After a purchase the payment webhook updates the license on the
    // server; this validate call picks the new token up, and the state
    // reload re-renders the plan and limits.
    setError("");
    setNotice("");
    setBusy("plan");
    try {
      await sidecar.validate();
      const state = await loadLicenseState();
      setNotice(`Plan refreshed — ${state.claims?.plan ?? "free"} plan.`);
      onLicenseChange(state);
    } catch (e) {
      setError(`Could not refresh the plan: ${(e as Error).message}`);
    } finally {
      setBusy("");
    }
  };

  const refreshStatus = async () => {
    setStatusRefresh("");
    try {
      const s = await sidecar.licenseStatus();
      setStatusRefresh(
        `Plan ${s.plan} · ${s.devices_used}/${s.max_devices} devices · ` +
          (s.revoked ? "revoked" : s.expired ? "expired" : s.valid ? "valid" : "not valid"),
      );
      const state = await loadLicenseState();
      onLicenseChange(state);
    } catch (e) {
      setStatusRefresh(`Could not refresh: ${(e as Error).message}`);
    }
  };

  const deactivate = async () => {
    if (!window.confirm("Deactivate this device? It frees a license slot. You can activate again later.")) return;
    setBusy("deactivate");
    try {
      await sidecar.deactivate();
      const state = await loadLicenseState();
      setNotice("This device is deactivated. Sign in again to reactivate it.");
      onLicenseChange(state);
    } catch (e) {
      setError(`Could not deactivate: ${(e as Error).message}`);
    } finally {
      setBusy("");
    }
  };

  const deleteAll = async () => {
    if (!confirmDelete) {
      setConfirmDelete(true);
      return;
    }
    setBusy("delete");
    try {
      await sidecar.deleteAllData();
      const state = await loadLicenseState();
      setNotice("All local data is deleted: settings, usage, sessions and the license token.");
      setConfirmDelete(false);
      onLicenseChange(state);
    } catch (e) {
      setError(`Could not delete data: ${(e as Error).message}`);
    } finally {
      setBusy("");
    }
  };

  const claims = license.claims;
  const plan = claims?.plan ?? "free";

  return (
    <Page title="Account" sub="Sign-in, license, devices and your data.">
      {error && (
        <div className="rounded-md bg-red-50 px-3 py-2 text-sm text-red-800">{error}</div>
      )}
      {notice && (
        <div className="rounded-md bg-teal-50 px-3 py-2 text-sm text-teal-800">{notice}</div>
      )}

      <Section title="Sign in and license">
        {license.status === "unactivated" ? (
          <>
            <p className="text-sm text-gray-600 dark:text-gray-300">
              This device is not activated yet. Sign in in your browser — the
              page hands a code back to this app, and the app exchanges it for
              a signed license token. Nothing you type or make ever leaves
              this computer except the activation itself.
            </p>
            <div className="flex flex-wrap gap-2">
              <button className="btn-primary" onClick={openBrowserSignIn} disabled={busy === "signin"}>
                Sign in in the browser
              </button>
            </div>
            <div>
              <label className="label" htmlFor="activation-code">
                Or paste the activation code from the sign-in page
              </label>
              <div className="flex gap-2">
                <input
                  id="activation-code"
                  className="input"
                  value={code}
                  onChange={(e) => setCode(e.target.value)}
                  placeholder="e.g. 8f3a…"
                  autoComplete="off"
                />
                <button
                  className="btn-primary shrink-0"
                  onClick={activateWithCode}
                  disabled={busy === "activate"}
                >
                  Activate
                </button>
              </div>
            </div>
            <p className="text-sm text-gray-500">
              No account yet? Register on the sign-in page, or enter a license
              key there if you bought one (LBZ-XXXX-XXXX-XXXX-XXXX).
            </p>
          </>
        ) : (
          <>
            <Row label="Email" control={<span className="text-sm font-medium">{claims?.sub ?? "—"}</span>} />
            <Row
              label="Plan"
              control={<span className="pill">{plan}</span>}
            />
            <Row
              label="Features"
              control={
                <span className="text-sm">{(claims?.features ?? []).join(", ") || "—"}</span>
              }
            />
            <Row
              label="Limits"
              control={
                <span className="text-sm">
                  {claims?.limits.devices ?? "—"} devices ·{" "}
                  {claims?.limits.bots === null ? "∞" : claims?.limits.bots} bots ·{" "}
                  {claims?.limits.routines === null ? "∞" : claims?.limits.routines} routines
                </span>
              }
            />
            <Row label="License" control={<span className="text-sm">{claims?.license_id ?? "—"}</span>} />
            <Row label="Token expires" control={<span className="text-sm">{fmtTs(claims?.exp)}</span>} />
            <Row
              label="Works offline until"
              control={<span className="text-sm">{fmtTs(claims?.offline_until)}</span>}
            />
            <Row
              label="Token stored"
              control={
                <span className="text-sm">
                  {license.keychain === "os" ? "OS keychain" : "Protected local file (keychain unavailable)"}
                </span>
              }
            />
            <div className="flex flex-wrap gap-2 pt-1">
              <button className="btn-ghost" onClick={reconnect} disabled={busy === "heartbeat"}>
                Refresh license now
              </button>
              <button className="btn-ghost" onClick={refreshStatus}>
                Check license status
              </button>
              <button className="btn-ghost" onClick={refreshPlan} disabled={busy === "plan"}>
                Refresh plan
              </button>
              <button
                className="btn-primary"
                onClick={() => window.open("https://api.localbotz.io/account", "_blank", "noopener")}
              >
                Upgrade
              </button>
            </div>
            <p className="text-sm text-gray-500">
              Upgrade opens your account page in the browser — checkout
              happens there, never in this app, and no card details are
              collected or stored here. After you pay, the payment updates
              your license on the server and this app picks it up when you
              refresh your plan (or at the next heartbeat).{" "}
              <button
                className="text-teal-700 underline dark:text-teal-300"
                onClick={() => window.open("https://localbotz.io/pricing.html", "_blank", "noopener")}
              >
                See prices
              </button>
            </p>
            {statusRefresh && <p className="text-sm text-gray-500">{statusRefresh}</p>}
          </>
        )}
      </Section>

      <Section title="Pricing">
        {pricing === null ? (
          <p className="text-sm text-gray-500">Loading prices…</p>
        ) : (pricing.models ?? []).length === 0 ? (
          <p className="text-sm text-gray-600 dark:text-gray-300">
            No prices published yet — the owner sets them.
          </p>
        ) : (
          <>
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left text-gray-500">
                  <th className="py-1">Model</th>
                  <th className="py-1">Input / 1M tokens</th>
                  <th className="py-1">Output / 1M tokens</th>
                </tr>
              </thead>
              <tbody>
                {(pricing.models ?? []).map((m) => (
                  <tr key={m.id} className="border-t border-gray-100 dark:border-slate-800">
                    <td className="py-1 font-mono text-xs">{m.id}</td>
                    <td className="py-1">
                      {m.per_1m_input_usd === undefined ? "—" : `$${m.per_1m_input_usd.toFixed(2)}`}
                    </td>
                    <td className="py-1">
                      {m.per_1m_output_usd === undefined ? "—" : `$${m.per_1m_output_usd.toFixed(2)}`}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {pricing.note && <p className="text-xs text-gray-500">{pricing.note}</p>}
          </>
        )}
      </Section>

      {license.status === "active" && (
        <Section title="Devices">
          {devices.length === 0 ? (
            <p className="text-sm text-gray-500">
              Could not list devices — the list loads from the license server.
            </p>
          ) : (
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left text-gray-500">
                  <th className="py-1">Device</th>
                  <th className="py-1">OS</th>
                  <th className="py-1">App</th>
                  <th className="py-1">Last seen</th>
                  <th className="py-1">Status</th>
                </tr>
              </thead>
              <tbody>
                {devices.map((d) => {
                  const hash = (d.device_hash ?? d.device ?? "").replace(/…$/, "");
                  return (
                    <tr key={d.id ?? hash} className="border-t border-gray-100 dark:border-slate-800">
                      <td className="py-1 font-mono text-xs">{hash.slice(0, 12)}…</td>
                      <td className="py-1">{d.os}</td>
                      <td className="py-1">{d.app_version}</td>
                      <td className="py-1">{fmtIso(d.last_seen)}</td>
                      <td className="py-1">
                        {d.status ?? (d.revoked ? "Revoked" : "Active")}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
          <div className="flex flex-wrap gap-2 pt-1">
            <button className="btn-ghost" onClick={deactivate} disabled={busy === "deactivate"}>
              Deactivate this device
            </button>
          </div>
          <p className="text-xs text-gray-500">
            Deactivating frees a license slot. This device can be activated
            again later.
          </p>
        </Section>
      )}

      <Section title="Your data">
        <p className="text-sm text-gray-600 dark:text-gray-300">
          Everything LocalBotz knows about you lives on this computer — in the
          local database and the OS keychain. Delete all data removes your
          settings, usage, sessions, bots and the license token from this PC.
          It does not delete your account on the VPS.
        </p>
        <button
          className={`btn-ghost ${confirmDelete ? "!border-red-500 !text-red-600" : ""}`}
          onClick={deleteAll}
          disabled={busy === "delete"}
        >
          {confirmDelete ? "Click again to confirm — delete all data" : "Delete all data"}
        </button>
      </Section>
    </Page>
  );
}
