import { useCallback, useEffect, useState } from "react";
import {
  sidecar,
  type GitAccountsStatus,
  type GitProfile,
  type GitProfileInput,
  type GitProfilePreview,
} from "../lib/sidecar";

/** Git Accounts — switch git identities (work / personal / client)
 * from one page. Profiles set git name/email globally or per
 * repository, optionally pin an SSH key and switch the GitHub CLI
 * account. Every switch previews the exact commands first and backs
 * up the previous values for restore.
 *
 * Tokens stay in the gh CLI / OS credential manager and private SSH
 * keys are never read — only key names and fingerprints are shown. */

const EMPTY: GitProfileInput = {
  label: "", name: "", email: "", gh_username: "", ssh_key_path: "",
};

const inputCls =
  "w-full rounded-md border border-gray-300 bg-transparent px-2 py-1.5 text-sm dark:border-slate-600";

export default function GitAccounts({ readOnly }: { readOnly: boolean }) {
  const [status, setStatus] = useState<GitAccountsStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [repoPath, setRepoPath] = useState("");
  const [scope, setScope] = useState<"global" | "repo">("global");
  const [form, setForm] = useState<GitProfileInput>(EMPTY);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [preview, setPreview] = useState<GitProfilePreview | null>(null);

  const refresh = useCallback(async (repo?: string) => {
    setLoading(true);
    try {
      const s = await sidecar.gitAccountsStatus(repo || undefined);
      setStatus(s);
      setError("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const checkRepo = async () => {
    setNotice("");
    await refresh(repoPath.trim() || undefined);
  };

  const saveProfile = async () => {
    setBusy("save");
    setNotice("");
    try {
      if (editingId) {
        await sidecar.gitProfileUpdate(editingId, form);
        setNotice(`Profile “${form.label}” updated.`);
      } else {
        await sidecar.gitProfileAdd(form);
        setNotice(`Profile “${form.label}” saved.`);
      }
      setForm(EMPTY);
      setEditingId(null);
      await refresh(repoPath.trim() || undefined);
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const editProfile = (p: GitProfile) => {
    setEditingId(p.id);
    setForm({
      label: p.label, name: p.name, email: p.email,
      gh_username: p.gh_username, ssh_key_path: p.ssh_key_path,
    });
  };

  const deleteProfile = async (p: GitProfile) => {
    setBusy(p.id);
    try {
      await sidecar.gitProfileDelete(p.id);
      setNotice(`Profile “${p.label}” deleted.`);
      await refresh(repoPath.trim() || undefined);
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const startSwitch = async (p: GitProfile) => {
    setBusy(p.id);
    setNotice("");
    try {
      const prev = await sidecar.gitProfilePreview(
        p.id, scope, scope === "repo" ? repoPath.trim() : undefined);
      setPreview(prev);
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const confirmSwitch = async () => {
    if (!preview) return;
    setBusy(preview.profile.id);
    try {
      const r = await sidecar.gitProfileApply(
        preview.profile.id, preview.scope,
        preview.repo_path ?? undefined);
      setNotice(
        `Switched to “${r.applied}” (${preview.scope === "global" ? "global" : preview.repo_path}). Previous values backed up — Restore is below.`);
      setPreview(null);
      await refresh(repoPath.trim() || undefined);
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const restore = async (backupId: string) => {
    setBusy(backupId);
    try {
      await sidecar.gitProfileRestore(backupId);
      setNotice("Previous git identity restored.");
      await refresh(repoPath.trim() || undefined);
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const field = (
    label: string, key: keyof GitProfileInput, placeholder: string,
  ) => (
    <label className="text-sm">
      <span className="mb-1 block text-xs text-gray-500">{label}</span>
      <input className={inputCls} value={form[key]} placeholder={placeholder}
        onChange={(e) => setForm({ ...form, [key]: e.target.value })} />
    </label>
  );

  return (
    <div className="mx-auto max-w-5xl px-6 py-8">
      <h1 className="page-title">Git Accounts</h1>
      <p className="page-sub">
        Switch between work, personal and client git identities in one
        click — git name/email, SSH key and GitHub CLI account together.
        Every switch shows the exact commands first and backs up the
        previous values.
      </p>

      {error && (
        <div className="mt-4 rounded-md bg-red-50 px-4 py-3 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
          {error}{" "}
          <button className="underline" onClick={() => void refresh()}>
            Retry
          </button>
        </div>
      )}
      {notice && (
        <p className="mt-4 rounded-md bg-teal-50 px-4 py-2 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
          {notice}
        </p>
      )}

      {loading && !status ? (
        <p className="mt-6 text-sm text-gray-500">Detecting git setup…</p>
      ) : status && (
        <>
          <div className="card mt-4">
            <h2 className="section-title">Current identity</h2>
            <div className="grid gap-3 text-sm sm:grid-cols-2">
              <div>
                <div className="text-xs text-gray-500">Git</div>
                <div>
                  {status.git.installed
                    ? `git ${status.git.version ?? ""}`
                    : "Not installed"}
                </div>
                <div className="mt-2 text-xs text-gray-500">Global identity</div>
                <div>
                  {status.global.name ?? "—"}
                  {status.global.email ? ` <${status.global.email}>` : ""}
                </div>
                <div className="mt-2 text-xs text-gray-500">
                  Credential helper
                </div>
                <div>{status.global.credential_helper ?? "None set"}</div>
                {status.repo && (
                  <>
                    <div className="mt-2 text-xs text-gray-500">
                      Repository identity
                    </div>
                    <div>
                      <code className="text-xs">{status.repo.path}</code>
                      <br />
                      {status.repo.name ?? "(inherits global)"}
                      {status.repo.email ? ` <${status.repo.email}>` : ""}
                    </div>
                  </>
                )}
              </div>
              <div>
                <div className="text-xs text-gray-500">GitHub CLI (gh)</div>
                <div>
                  {status.gh.installed
                    ? status.gh.accounts.length
                      ? status.gh.accounts.map((a) => (
                          <div key={`${a.host}-${a.username}`}>
                            <span className={a.active ? "text-teal-600" : "text-gray-400"}>
                              ●
                            </span>{" "}
                            {a.username} <span className="text-gray-500">
                              ({a.host}{a.active ? ", active" : ""})
                            </span>
                          </div>
                        ))
                      : "Installed — no accounts signed in"
                    : "Not installed"}
                </div>
                <div className="mt-2 text-xs text-gray-500">SSH keys</div>
                <div>
                  {status.ssh_keys.length
                    ? status.ssh_keys.map((k) => (
                        <div key={k.path}>
                          <code className="text-xs">{k.name}</code>
                          {k.type ? ` · ${k.type}` : ""}
                          {k.fingerprint && (
                            <span className="block truncate text-xs text-gray-400">
                              {k.fingerprint}
                            </span>
                          )}
                        </div>
                      ))
                    : "No keys in ~/.ssh"}
                </div>
                <div className="mt-2 text-xs text-gray-500">
                  github.com known host:{" "}
                  {status.github_known_host ? "yes" : "not yet"}
                </div>
              </div>
            </div>
            <div className="mt-4 flex flex-wrap items-end gap-3">
              <label className="min-w-64 flex-1 text-sm">
                <span className="mb-1 block text-xs text-gray-500">
                  Repository folder (optional, for per-repo identity)
                </span>
                <input className={inputCls} value={repoPath}
                  placeholder="C:\\Projects\\my-repo"
                  onChange={(e) => setRepoPath(e.target.value)} />
              </label>
              <button className="btn-ghost" onClick={() => void checkRepo()}
                disabled={loading}>
                {loading ? "Checking…" : "Check repository"}
              </button>
              <label className="text-sm">
                <span className="mb-1 block text-xs text-gray-500">
                  Switch applies to
                </span>
                <select className={inputCls} value={scope}
                  onChange={(e) => setScope(e.target.value as "global" | "repo")}>
                  <option value="global">Global (all repositories)</option>
                  <option value="repo">This repository only</option>
                </select>
              </label>
            </div>
          </div>

          {preview && (
            <div className="card mt-4 border-teal-300 dark:border-teal-700">
              <h2 className="section-title">
                Switch to “{preview.profile.label}”?
              </h2>
              <ul className="list-disc space-y-1 pl-5 text-sm">
                {preview.changes.map((c) => (
                  <li key={c}>{c}</li>
                ))}
              </ul>
              <div className="mt-3 rounded-md bg-gray-50 p-3 dark:bg-slate-800">
                {preview.commands.map((c) => (
                  <code key={c} className="block break-all text-xs">{c}</code>
                ))}
              </div>
              <p className="mt-2 text-xs text-gray-500">
                Current values are backed up first; Restore puts them back.
              </p>
              <div className="mt-3 flex gap-2">
                <button className="btn-primary"
                  disabled={busy === preview.profile.id || readOnly}
                  onClick={() => void confirmSwitch()}>
                  {busy === preview.profile.id ? "Switching…" : "Yes, switch"}
                </button>
                <button className="btn-ghost" onClick={() => setPreview(null)}>
                  Cancel
                </button>
              </div>
            </div>
          )}

          <h2 className="mt-6 mb-2 text-xs font-bold uppercase tracking-wide text-gray-400">
            Profiles
          </h2>
          <div className="card !p-0 overflow-hidden">
            {status.profiles.length ? status.profiles.map((p) => (
              <div key={p.id}
                className="flex flex-wrap items-center gap-3 border-b border-gray-100 px-4 py-3 last:border-0 dark:border-slate-700">
                <div className="min-w-48 flex-1">
                  <div className="font-medium">
                    {p.label}
                    {p.active && (
                      <span className="ml-2 rounded-full bg-teal-100 px-2 py-0.5 text-xs font-semibold text-teal-800 dark:bg-teal-900 dark:text-teal-100">
                        Active
                      </span>
                    )}
                  </div>
                  <div className="text-xs text-gray-500">
                    {p.name} &lt;{p.email}&gt;
                    {p.gh_username ? ` · gh: ${p.gh_username}` : ""}
                    {p.ssh_key_path
                      ? ` · key: ${p.ssh_key_path.split(/[\\/]/).pop()}`
                      : ""}
                  </div>
                </div>
                <div className="flex gap-2">
                  <button className="btn-primary !py-1 text-sm"
                    disabled={busy === p.id || readOnly}
                    onClick={() => void startSwitch(p)}>
                    {busy === p.id ? "Checking…" : "Switch"}
                  </button>
                  <button className="btn-ghost !py-1 text-sm"
                    disabled={readOnly} onClick={() => editProfile(p)}>
                    Edit
                  </button>
                  <button className="btn-ghost !py-1 text-sm"
                    disabled={busy === p.id || readOnly}
                    onClick={() => void deleteProfile(p)}>
                    Delete
                  </button>
                </div>
              </div>
            )) : (
              <p className="px-4 py-3 text-sm text-gray-500">
                No profiles yet — add your first one below.
              </p>
            )}
          </div>

          <div className="card mt-4">
            <h2 className="section-title">
              {editingId ? "Edit profile" : "Add profile"}
            </h2>
            <div className="grid gap-3 sm:grid-cols-2">
              {field("Label", "label", "Work")}
              {field("Git name", "name", "Your Name")}
              {field("Git email", "email", "you@company.com")}
              {field("GitHub username (optional)", "gh_username", "octocat")}
              <label className="text-sm sm:col-span-2">
                <span className="mb-1 block text-xs text-gray-500">
                  SSH key (optional)
                </span>
                <select className={inputCls} value={form.ssh_key_path}
                  onChange={(e) =>
                    setForm({ ...form, ssh_key_path: e.target.value })}>
                  <option value="">No pinned key</option>
                  {status.ssh_keys.map((k) => (
                    <option key={k.path} value={k.path}>
                      {k.name}{k.type ? ` (${k.type})` : ""}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <div className="mt-3 flex gap-2">
              <button className="btn-primary"
                disabled={busy === "save" || readOnly}
                onClick={() => void saveProfile()}>
                {busy === "save" ? "Saving…" : editingId ? "Save changes" : "Add profile"}
              </button>
              {editingId && (
                <button className="btn-ghost"
                  onClick={() => { setEditingId(null); setForm(EMPTY); }}>
                  Cancel edit
                </button>
              )}
            </div>
          </div>

          {status.backups.length > 0 && (
            <>
              <h2 className="mt-6 mb-2 text-xs font-bold uppercase tracking-wide text-gray-400">
                Backups
              </h2>
              <div className="card !p-0 overflow-hidden">
                {[...status.backups].reverse().map((b) => (
                  <div key={b.id}
                    className="flex flex-wrap items-center gap-3 border-b border-gray-100 px-4 py-3 last:border-0 dark:border-slate-700">
                    <div className="min-w-48 flex-1 text-sm">
                      Before switching to “{b.profile_label}” ·{" "}
                      {b.scope === "global" ? "global" : b.repo_path}
                      <span className="block text-xs text-gray-500">
                        {new Date(b.ts * 1000).toLocaleString()}
                      </span>
                    </div>
                    <button className="btn-ghost !py-1 text-sm"
                      disabled={busy === b.id || readOnly}
                      onClick={() => void restore(b.id)}>
                      Restore
                    </button>
                  </div>
                ))}
              </div>
            </>
          )}

          <p className="mt-4 text-xs text-gray-500">
            Safety: tokens stay in the GitHub CLI and your OS credential
            manager — LocalBotz never reads or stores them. Private SSH
            keys are never opened; only key names and fingerprints are
            shown. Switching runs only when you click Switch and confirm
            the preview.
          </p>
        </>
      )}
    </div>
  );
}
