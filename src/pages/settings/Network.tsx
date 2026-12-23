import { useCallback, useEffect, useState } from "react";
import { CardRow, Page, Toggle } from "./common";
import { getHubInfo, hub } from "../../lib/hub";
import { sidecar } from "../../lib/sidecar";

type Net = Awaited<ReturnType<typeof hub.networkStatus>>["network"];

/** Settings > Network: let other devices on your network use the
 * LocalBotz Hub API. Off by default (loopback only). Bind changes
 * apply on next app launch; the API key is required from the LAN
 * even when "Require" is off for this computer. */
export default function Network() {
  const [net, setNet] = useState<Net | null>(null);
  const [hubUrl, setHubUrl] = useState("http://127.0.0.1:18722");
  const [key, setKey] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");

  const refresh = useCallback(async () => {
    try {
      const [status, info, saved] = await Promise.all([
        hub.networkStatus(),
        getHubInfo().catch(() => null),
        sidecar.getNetworkKey().catch(() => ({ value: null })),
      ]);
      setNet(status.network);
      if (info?.url) setHubUrl(info.url);
      setKey(saved.value);
      setError("");
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const patch = async (p: Parameters<typeof hub.setSettings>[0]) => {
    setBusy("patch");
    setNotice("");
    try {
      const r = await hub.setSettings(p);
      if (r.restartRequired) {
        setNotice("Saved. Restart LocalBotz for the new network address to take effect.");
      }
      await refresh();
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const regenerate = async () => {
    if (
      key &&
      !window.confirm(
        "Regenerate the network API key? Devices using the old key will stop working until you give them the new one.",
      )
    ) {
      return;
    }
    setBusy("key");
    try {
      const r = await hub.regenerateNetworkKey();
      await sidecar.setSecret("network-api-key", r.key);
      setKey(r.key);
      setNotice("New network API key created. Copy it into your other devices — never share it publicly.");
      await refresh();
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const copy = async (text: string, what: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setNotice(`${what} copied.`);
    } catch {
      setNotice("Copy failed — select the text and copy it manually.");
    }
  };

  const port = net?.port ?? 18722;
  const lanIp = net?.lanAddresses[0]?.address;
  const reachableHost =
    net && net.networkAccess && net.bindAddress !== "127.0.0.1"
      ? net.bindAddress === "0.0.0.0"
        ? (lanIp ?? "127.0.0.1")
        : net.bindAddress
      : "127.0.0.1";
  const baseUrl = `http://${reachableHost}:${port}/v1`;
  const webUrl = `http://${reachableHost}:${port}`;

  const urlRow = (url: string) => (
    <div className="mt-2 flex items-center gap-2">
      <code className="min-w-0 flex-1 truncate rounded-md border border-gray-200 bg-gray-50 px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-800">
        {url}
      </code>
      <button className="btn-ghost !py-1 text-sm" onClick={() => void copy(url, "Address")}>
        Copy
      </button>
    </div>
  );

  return (
    <Page title="Network">
      {error && (
        <p className="text-sm text-red-700">
          Hub is not reachable: {error}{" "}
          <button className="underline" onClick={() => void refresh()}>Retry</button>
        </p>
      )}
      {!net && !error && <p className="text-sm text-gray-500">Reading network settings…</p>}
      {net && (
        <div className="card space-y-1">
          <CardRow
            label="Network access"
            hint="Let other devices on your network use LocalBotz Hub for inference. Off = this computer only."
            control={
              <Toggle
                checked={net.networkAccess}
                disabled={busy !== ""}
                label="Network access"
                onChange={(v) => void patch({ networkAccess: v })}
              />
            }
          />
          {net.networkAccess && (
            <p className="rounded-md bg-amber-50 px-3 py-2 text-xs text-amber-900 dark:bg-amber-950 dark:text-amber-100">
              Anyone on your network with the API key can use your models
              and hub providers. Keep “Require API key” on, never
              port-forward this to the internet, and prefer a private
              network (for example Tailscale) over all interfaces.
            </p>
          )}

          <div className="border-t border-gray-100 dark:border-slate-800">
            <CardRow
              label="Address"
              hint="Which of this computer's addresses accepts connections. Applies on next launch."
              control={
                <select
                  className="input !w-auto min-w-52"
                  value={net.bindAddress}
                  disabled={busy !== "" || !net.networkAccess}
                  aria-label="Bind address"
                  onChange={(e) => void patch({ bindAddress: e.target.value })}
                >
                  <option value="0.0.0.0">All interfaces</option>
                  <option value="127.0.0.1">This computer only (127.0.0.1)</option>
                  {net.lanAddresses.map((a) => (
                    <option key={a.address} value={a.address}>
                      {a.address} ({a.name})
                    </option>
                  ))}
                </select>
              }
            />
            <p className="pb-2 text-xs text-gray-500">
              Listening now on {net.listeningHost}:{port}
              {net.networkAccess && net.listeningHost === "127.0.0.1"
                ? " — restart LocalBotz to open the network address."
                : "."}
            </p>
          </div>

          <div className="border-t border-gray-100 py-2 dark:border-slate-800">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <div className="text-sm font-medium">API key</div>
                <div className="text-xs text-gray-500">
                  Other devices must send this key as a Bearer token.
                </div>
              </div>
              <div className="flex items-center gap-3">
                <button
                  className="text-sm font-medium text-teal-700 underline dark:text-teal-300"
                  disabled={busy !== ""}
                  onClick={() => void regenerate()}
                >
                  {busy === "key" ? "Creating…" : "Regenerate"}
                </button>
                <span className="text-sm">Require</span>
                <Toggle
                  checked={net.requireApiKey}
                  disabled={busy !== ""}
                  label="Require API key"
                  onChange={(v) => void patch({ requireApiKey: v })}
                />
              </div>
            </div>
            <div className="mt-2 flex items-center gap-2">
              <code className="min-w-0 flex-1 truncate rounded-md border border-gray-200 bg-gray-50 px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-800">
                {key ?? (net.networkKey.exists
                  ? `${net.networkKey.prefix}… (regenerate to view a new key)`
                  : "No network key yet — click Regenerate to create one")}
              </code>
              <button
                className="btn-ghost !py-1 text-sm"
                disabled={!key}
                onClick={() => key && void copy(key, "API key")}
              >
                Copy
              </button>
            </div>
            {!net.requireApiKey && (
              <p className="mt-2 text-xs text-gray-500">
                Keyless access works from this computer only. Devices on
                your network still need the key.
              </p>
            )}
          </div>

          <div className="border-t border-gray-100 py-2 dark:border-slate-800">
            <CardRow
              label="Remote web interface"
              hint="Let other devices open the Hub dashboard using the API key above. Anyone with the key can manage providers and keys; bind to a private IP rather than all interfaces."
              control={
                <Toggle
                  checked={net.remoteWebInterface}
                  disabled={busy !== ""}
                  label="Remote web interface"
                  onChange={(v) => void patch({ remoteWebInterface: v })}
                />
              }
            />
            {urlRow(webUrl)}
          </div>

          <div className="border-t border-gray-100 py-2 dark:border-slate-800">
            <div className="text-sm font-medium">Reachable at</div>
            <p className="text-xs text-gray-500">
              Use this as the OpenAI-compatible base URL on other devices,
              with the API key above. On this computer: {hubUrl}/v1
            </p>
            {urlRow(baseUrl)}
          </div>

          {notice && <p className="pt-2 text-sm text-teal-700 dark:text-teal-300">{notice}</p>}
        </div>
      )}
    </Page>
  );
}
