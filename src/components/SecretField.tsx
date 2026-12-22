import { useCallback, useEffect, useState } from "react";
import { sidecar } from "../lib/sidecar";

/** Save one API key into the sidecar secret store. The value is
 * typed into a password field, sent once, cleared from the form,
 * and never displayed back — only "saved / not saved" is shown. */
export default function SecretField({
  label,
  secretName,
  hint,
  readOnly,
}: {
  label: string;
  secretName: string;
  hint?: string;
  readOnly: boolean;
}) {
  const [present, setPresent] = useState<boolean | null>(null);
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");

  const check = useCallback(async () => {
    try {
      const r = await sidecar.secretPresent(secretName);
      setPresent(r.present);
    } catch {
      setPresent(null);
    }
  }, [secretName]);

  useEffect(() => {
    void check();
  }, [check]);

  const save = async () => {
    const v = value.trim();
    if (!v) return;
    setBusy(true);
    setNotice("");
    try {
      await sidecar.setSecret(secretName, v);
      setValue("");
      setPresent(true);
      setNotice("Saved. It stays in the secret store on this PC and is never shown back.");
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div>
      <label className="label" htmlFor={`secret-${secretName}`}>
        {label}{" "}
        <span className={`pill ${present ? "" : "warn"}`}>
          {present === null ? "status unknown" : present ? "key saved" : "no key saved"}
        </span>
      </label>
      <div className="flex gap-2">
        <input
          id={`secret-${secretName}`}
          className="input"
          type="password"
          autoComplete="off"
          placeholder={present ? "Paste a new key to replace the saved one" : "Paste your API key"}
          value={value}
          onChange={(e) => setValue(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") void save();
          }}
          disabled={readOnly || busy}
        />
        <button
          className="btn-ghost shrink-0"
          onClick={() => void save()}
          disabled={readOnly || busy || !value.trim()}
        >
          {busy ? "Saving…" : "Save key"}
        </button>
      </div>
      {hint && <p className="mt-1 text-xs text-gray-500">{hint}</p>}
      {notice && <p className="mt-1 text-xs text-gray-500">{notice}</p>}
    </div>
  );
}
