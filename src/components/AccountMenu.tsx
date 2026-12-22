import { useCallback, useEffect, useRef, useState } from "react";
import type { LicenseState } from "../lib/types";
import { profileApi, type UserProfile } from "../lib/profile";
import {
  checkAppLockPassword,
  workspacesApi,
  type Workspace,
} from "../lib/workspaces";

/**
 * Account menu (bottom of the rail), screenshot pattern:
 * profile tile + name + plan badge, real Agents / Topics /
 * Messages counts for the active workspace, trial credits bar,
 * workspace switcher (Personal checked, New workspace), then
 * Settings, Upgrade plan, Get app and Sign out.
 *
 * Sign out locks the app: with a profile password set, a lock
 * screen asks for it before anything is usable again. Without a
 * password it points to Profile to set one — it never pretends
 * to lock.
 * Original Webginet Team implementation.
 */

const PLAN_LABEL: Record<string, string> = {
  free: "Free",
  pro: "Pro",
  team: "Team",
};

export default function AccountMenu({
  license,
  iconsOnly,
  onNavigateWorkspaces,
  onOpenSettings,
  onUpgrade,
}: {
  license: LicenseState;
  iconsOnly: boolean;
  onNavigateWorkspaces: () => void;
  onOpenSettings: (page: string) => void;
  onUpgrade: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [profile, setProfile] = useState<UserProfile | null>(null);
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [activeId, setActiveId] = useState("personal");
  const [error, setError] = useState("");
  const [locked, setLocked] = useState(false);
  const [password, setPassword] = useState("");
  const [lockError, setLockError] = useState("");
  const rootRef = useRef<HTMLDivElement>(null);

  const plan = license.claims?.plan ?? "free";
  const displayName =
    profile?.fullname?.trim() ||
    license.claims?.sub ||
    "Your account";
  const initial =
    profile?.avatar.initial ||
    displayName.slice(0, 1).toUpperCase() ||
    "?";
  const tileColor = profile?.avatar.color ?? "#65a30d";
  const active =
    workspaces.find((w) => w.id === activeId) ?? workspaces[0];
  const stats = active?.stats;

  const refresh = useCallback(async () => {
    try {
      const [profileData, overview] = await Promise.all([
        profileApi.get().catch(() => null),
        workspacesApi.overview(),
      ]);
      if (profileData) setProfile(profileData.profile);
      setWorkspaces(overview.workspaces);
      setActiveId(overview.active_id);
      setError("");
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    const handler = () => void refresh();
    window.addEventListener("localbotz-workspace-changed", handler);
    return () =>
      window.removeEventListener(
        "localbotz-workspace-changed", handler);
  }, [refresh]);

  useEffect(() => {
    if (!open) return;
    void refresh();
    const onClick = (e: MouseEvent) => {
      if (!rootRef.current?.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onClick);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onClick);
      document.removeEventListener("keydown", onKey);
    };
  }, [open, refresh]);

  async function switchWorkspace(id: string) {
    try {
      const data = await workspacesApi.switchTo(id);
      setActiveId(data.workspace.id);
      setWorkspaces((prev) =>
        prev.map((w) => ({
          ...w,
          active: w.id === data.workspace.id,
          ...(w.id === data.workspace.id ? data.workspace : {}),
        })),
      );
    } catch (e) {
      setError((e as Error).message);
    }
  }

  function signOut() {
    setOpen(false);
    if (profile?.password_set) {
      setPassword("");
      setLockError("");
      setLocked(true);
    } else {
      // No app-lock password yet: send them to set one instead of
      // faking a sign-out.
      onOpenSettings("profile");
    }
  }

  async function unlock() {
    try {
      const data = await checkAppLockPassword(password);
      if (data.ok) {
        setLocked(false);
        setPassword("");
        setLockError("");
      } else {
        setLockError("That password is not correct.");
      }
    } catch (e) {
      setLockError((e as Error).message);
    }
  }

  const tile = (size: number) =>
    profile?.avatar.data_uri ? (
      <img
        src={profile.avatar.data_uri}
        alt=""
        className="shrink-0 rounded-lg object-cover"
        style={{ width: size, height: size }}
      />
    ) : (
      <span
        className="flex shrink-0 items-center justify-center rounded-lg font-bold text-white"
        style={{
          width: size,
          height: size,
          background: tileColor,
          fontSize: size * 0.5,
        }}
        aria-hidden
      >
        {initial}
      </span>
    );

  return (
    <div ref={rootRef} className="relative">
      <button
        className={`rail-btn ${iconsOnly ? "justify-center" : ""}`}
        onClick={() => setOpen((v) => !v)}
        title={`${displayName} — account & workspaces`}
        aria-haspopup="menu"
        aria-expanded={open}
      >
        {tile(28)}
        {!iconsOnly && (
          <span className="min-w-0 flex-1 text-left">
            <span className="block truncate text-sm font-medium">
              {displayName}
            </span>
            <span className="block truncate text-xs text-gray-500">
              {active ? `${active.icon} ${active.name}` : "Personal"}
              {" · "}
              {PLAN_LABEL[plan] ?? plan}
            </span>
          </span>
        )}
      </button>

      {open && (
        <div
          role="menu"
          aria-label="Account"
          className="absolute bottom-full left-0 z-50 mb-2 w-72 rounded-2xl border border-gray-200 bg-white p-4 shadow-xl dark:border-slate-700 dark:bg-slate-900"
        >
          <div className="flex items-center gap-2">
            {tile(36)}
            <span className="min-w-0 flex-1 truncate font-bold">
              {displayName}
            </span>
            <span className="rounded-full bg-gray-100 px-2 py-0.5 text-xs font-medium text-gray-600 dark:bg-slate-800 dark:text-slate-300">
              {PLAN_LABEL[plan] ?? plan}
            </span>
            <span aria-hidden title="This device">🖥️</span>
          </div>

          <div className="mt-3 grid grid-cols-3 gap-2 text-center">
            {[
              ["Agents", stats?.agents ?? 0],
              ["Topics", stats?.topics ?? 0],
              ["Messages", stats?.messages ?? 0],
            ].map(([label, value]) => (
              <div
                key={label as string}
                className="rounded-xl bg-gray-50 px-2 py-2 dark:bg-slate-800"
              >
                <div className="text-base font-bold">{value}</div>
                <div className="text-xs text-gray-500">{label}</div>
              </div>
            ))}
          </div>

          <div className="mt-3">
            <div className="flex items-center justify-between text-sm">
              <span className="text-gray-500">Trial credits</span>
              <span className="font-medium">
                {stats?.trial_credits_percent ?? 0}% used
              </span>
            </div>
            <div
              className="mt-1 h-1.5 overflow-hidden rounded-full bg-gray-100 dark:bg-slate-800"
              role="progressbar"
              aria-valuenow={stats?.trial_credits_percent ?? 0}
              aria-valuemin={0}
              aria-valuemax={100}
              aria-label="Trial credits used"
            >
              <div
                className="h-full rounded-full"
                style={{
                  width: `${stats?.trial_credits_percent ?? 0}%`,
                  background: "var(--accent)",
                }}
              />
            </div>
            <div className="mt-1 text-xs text-gray-400">
              {stats
                ? `${stats.trial_credits_used} of ${stats.trial_credits_total} credits in ${active?.name ?? "Personal"}`
                : "Usage loads from this workspace."}
            </div>
          </div>

          {error && (
            <p className="mt-2 text-xs text-red-600">{error}</p>
          )}

          <div className="mt-3 border-t border-gray-100 pt-2 dark:border-slate-800">
            {workspaces.map((w) => (
              <button
                key={w.id}
                className="rail-btn w-full"
                onClick={() => void switchWorkspace(w.id)}
                title={`Switch to ${w.name}`}
              >
                <span
                  className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg text-sm text-white"
                  style={{ background: w.color }}
                  aria-hidden
                >
                  {w.icon}
                </span>
                <span className="min-w-0 flex-1 truncate text-left">
                  {w.name}
                </span>
                <span className="rounded-full bg-gray-100 px-2 py-0.5 text-xs text-gray-500 dark:bg-slate-800">
                  {w.kind === "personal" ? "Personal" : "Team"}
                </span>
                {w.id === activeId && <span aria-label="Active">✓</span>}
              </button>
            ))}
            <button
              className="rail-btn w-full"
              onClick={() => {
                setOpen(false);
                onNavigateWorkspaces();
              }}
            >
              <span className="flex h-7 w-7 items-center justify-center text-lg">
                +
              </span>
              New workspace
            </button>
          </div>

          <div className="mt-2 border-t border-gray-100 pt-2 dark:border-slate-800">
            <button
              className="rail-btn w-full"
              onClick={() => {
                setOpen(false);
                onOpenSettings("general");
              }}
            >
              <span aria-hidden>⚙️</span> Settings
            </button>
            <button
              className="rail-btn w-full"
              onClick={() => {
                setOpen(false);
                onUpgrade();
              }}
            >
              <span aria-hidden>⬆️</span> Upgrade plan
            </button>
            <button
              className="rail-btn w-full"
              onClick={() => {
                setOpen(false);
                window.open("https://localbotz.io", "_blank");
              }}
            >
              <span aria-hidden>⬇️</span> Get app
            </button>
            <button className="rail-btn w-full" onClick={signOut}>
              <span aria-hidden>↪️</span> Sign out
              {!profile?.password_set && (
                <span className="text-xs text-gray-400">
                  (set a password first)
                </span>
              )}
            </button>
          </div>
        </div>
      )}

      {locked && (
        <div
          className="fixed inset-0 z-[100] flex items-center justify-center bg-slate-950/70 p-4"
          role="dialog"
          aria-modal="true"
          aria-label="LocalBotz is locked"
        >
          <div className="card w-full max-w-sm text-center">
            <div className="flex justify-center">{tile(56)}</div>
            <h2 className="mt-3 text-lg font-bold">
              Welcome back, {displayName}
            </h2>
            <p className="mt-1 text-sm text-gray-500">
              LocalBotz is locked. Enter your app password to
              continue.
            </p>
            <input
              type="password"
              className="input mt-4 w-full"
              placeholder="Password"
              value={password}
              autoFocus
              onChange={(e) => setPassword(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") void unlock();
              }}
            />
            {lockError && (
              <p className="mt-2 text-sm text-red-600">{lockError}</p>
            )}
            <button
              className="btn-primary mt-4 w-full"
              disabled={!password}
              onClick={() => void unlock()}
            >
              Unlock
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
