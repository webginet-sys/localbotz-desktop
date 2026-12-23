import { useEffect, useRef, useState } from "react";
import { Page } from "./common";
import {
  emailProblems,
  profileApi,
  usernameProblems,
  type UserProfile,
} from "../../lib/profile";
import { useSettings } from "../../lib/settings";

/** Interest chip icons (screenshot pattern). */
const INTEREST_ICONS: Record<string, string> = {
  "content-creation": "✏️",
  "programming-development": "</>",
  "design-creativity": "🎨",
  "learning-research": "🎓",
  "business-strategy": "💼",
  "marketing-promotion": "📣",
  "product-management": "🎯",
  "sales-customer-relations": "🤝",
  "operations-admin": "⚙️",
  "people-hr": "👥",
  "finance-legal": "⚖️",
  "creator-economy": "📷",
  "investing-finance": "📈",
  "family-parenting": "🧸",
  "health-habits": "❤️",
  "hobbies-culture": "🧭",
  "personal-life": "🏠",
  "other-fields": "🧳",
};

const PROVIDER_MARKS: Record<string, string> = {
  google: "G",
  github: "GH",
  microsoft: "M",
};

function Row({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-start gap-4 border-b border-gray-100 py-4 last:border-b-0 dark:border-slate-800">
      <div className="w-40 shrink-0 pt-1 text-sm font-semibold">
        {label}
      </div>
      <div className="min-w-64 flex-1">{children}</div>
    </div>
  );
}

export default function Profile({
  readOnly = false,
}: {
  readOnly?: boolean;
}) {
  const { settings, update } = useSettings();
  const [profile, setProfile] = useState<UserProfile | null>(null);
  const [fullname, setFullname] = useState("");
  const [username, setUsername] = useState("");
  const [email, setEmail] = useState("");
  const [interests, setInterests] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [passwordForm, setPasswordForm] = useState(false);
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [connecting, setConnecting] = useState("");
  const [clientId, setClientId] = useState("");
  const [oauthCode, setOauthCode] = useState("");
  const [oauthState, setOauthState] = useState("");
  const fileRef = useRef<HTMLInputElement>(null);

  const apply = (p: UserProfile) => {
    setProfile(p);
    setFullname(p.fullname);
    setUsername(p.username);
    setEmail(p.email);
    setInterests(p.interests);
    // Home greeting reads profileName from settings.
    if (p.fullname && p.fullname !== settings.profileName) {
      update({ profileName: p.fullname });
    }
  };

  useEffect(() => {
    profileApi
      .get()
      .then((r) => apply(r.profile))
      .catch((e) =>
        setError(`Could not load your profile: ${(e as Error).message}`),
      );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const run = async (key: string, fn: () => Promise<void>) => {
    setError("");
    setNotice("");
    setBusy(key);
    try {
      await fn();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const save = () =>
    run("save", async () => {
      const problems = [
        ...usernameProblems(username),
        ...emailProblems(email),
      ];
      if (problems.length) throw new Error(problems.join(" "));
      const r = await profileApi.update({
        fullname: fullname.trim(),
        username: username.trim(),
        email: email.trim(),
        interests,
      });
      apply(r.profile);
      setNotice(
        "Profile saved. Your interests now shape Home suggestions, " +
          "Ideas, Feed topics and suggested agents.",
      );
    });

  const onAvatarFile = (file: File | undefined) => {
    if (!file) return;
    if (file.size > 2 * 1024 * 1024) {
      setError("Avatar image must be under 2 MB.");
      return;
    }
    const reader = new FileReader();
    reader.onload = () =>
      run("avatar", async () => {
        const r = await profileApi.setAvatar(String(reader.result));
        apply(r.profile);
        setNotice("Avatar updated.");
      });
    reader.readAsDataURL(file);
  };

  const savePassword = () =>
    run("password", async () => {
      if (newPassword.length < 8) {
        throw new Error("Use a password of at least 8 characters.");
      }
      if (newPassword !== confirmPassword) {
        throw new Error("The two passwords do not match.");
      }
      const r = await profileApi.setPassword(
        newPassword,
        currentPassword,
      );
      apply(r.profile);
      setPasswordForm(false);
      setCurrentPassword("");
      setNewPassword("");
      setConfirmPassword("");
      setNotice(
        "Password set. It locks this app on this computer and is " +
          "stored only as a scrypt hash.",
      );
    });

  const removePassword = () =>
    run("password", async () => {
      const r = await profileApi.removePassword(currentPassword);
      apply(r.profile);
      setPasswordForm(false);
      setCurrentPassword("");
      setNotice("Password removed.");
    });

  const startConnect = (provider: string) =>
    run(`connect-${provider}`, async () => {
      const r = await profileApi.oauthStart(provider, clientId.trim());
      setConnecting(provider);
      setOauthState(r.state);
      setOauthCode("");
      window.open(r.auth_url, "_blank", "noopener");
      setNotice(r.note);
    });

  const finishConnect = (provider: string) =>
    run(`connect-${provider}`, async () => {
      const r = await profileApi.oauthComplete(
        provider,
        oauthCode.trim(),
        oauthState,
      );
      apply(r.profile);
      setConnecting("");
      setOauthCode("");
      setNotice(
        `${r.profile.connected[provider]?.label ?? provider} connected.`,
      );
    });

  if (!profile) {
    return (
      <Page title="Profile" sub="Your name, interests and sign-in.">
        {error ? (
          <div className="rounded-md bg-red-50 px-3 py-2 text-sm text-red-800">
            {error}
          </div>
        ) : (
          <p className="text-sm text-gray-500">Loading your profile…</p>
        )}
      </Page>
    );
  }

  const userProblems = usernameProblems(username);
  const mailProblems = emailProblems(email);
  const onlyMethod =
    profile.signin_methods.length === 1
      ? profile.signin_methods[0]
      : "";

  return (
    <Page
      title="Profile"
      sub="Your name, interests and sign-in — stored on this computer."
    >
      {error && (
        <div className="rounded-md bg-red-50 px-3 py-2 text-sm text-red-800">
          {error}
        </div>
      )}
      {notice && (
        <div className="rounded-md bg-teal-50 px-3 py-2 text-sm text-teal-800">
          {notice}
        </div>
      )}
      {readOnly && (
        <div className="rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-800">
          Read-only mode: profile changes are disabled until the
          license is active again.
        </div>
      )}

      <div className="card">
        <Row label="Avatar">
          <div className="flex flex-wrap items-center gap-3">
            {profile.avatar.data_uri ? (
              <img
                src={profile.avatar.data_uri}
                alt="Your avatar"
                className="h-14 w-14 rounded-xl object-cover"
              />
            ) : (
              <div
                aria-label="Avatar initial"
                className="flex h-14 w-14 items-center justify-center rounded-xl text-2xl font-bold text-white"
                style={{ backgroundColor: profile.avatar.color }}
              >
                {profile.avatar.initial}
              </div>
            )}
            <input
              ref={fileRef}
              type="file"
              accept="image/png,image/jpeg,image/gif,image/webp"
              className="hidden"
              onChange={(e) => onAvatarFile(e.target.files?.[0])}
            />
            <button
              className="btn-ghost"
              disabled={readOnly || busy === "avatar"}
              onClick={() => fileRef.current?.click()}
            >
              Upload photo
            </button>
            {profile.avatar.data_uri && (
              <button
                className="btn-ghost"
                disabled={readOnly}
                onClick={() =>
                  run("avatar", async () => {
                    apply((await profileApi.removeAvatar()).profile);
                  })
                }
              >
                Remove
              </button>
            )}
            <div className="flex items-center gap-1.5">
              {profile.avatar.colors.map((color) => (
                <button
                  key={color}
                  aria-label={`Avatar colour ${color}`}
                  disabled={readOnly}
                  className={`h-6 w-6 rounded-md ${
                    profile.avatar.color === color
                      ? "ring-2 ring-gray-700 ring-offset-2 dark:ring-white"
                      : ""
                  }`}
                  style={{ backgroundColor: color }}
                  onClick={() =>
                    run("avatar", async () => {
                      apply(
                        (
                          await profileApi.update({
                            avatar_color: color,
                          })
                        ).profile,
                      );
                    })
                  }
                />
              ))}
            </div>
          </div>
          <p className="pt-1 text-xs text-gray-500">
            PNG, JPG, GIF or WebP, under 2 MB — or keep the initial
            tile in your colour.
          </p>
        </Row>

        <Row label="Fullname">
          <input
            className="input max-w-sm"
            value={fullname}
            disabled={readOnly}
            placeholder="Your full name"
            onChange={(e) => setFullname(e.target.value)}
          />
          <p className="pt-1 text-xs text-gray-500">
            Used in the Home greeting and your Marketplace creator
            profile.
          </p>
        </Row>

        <Row label="Username">
          <input
            className="input max-w-sm"
            value={username}
            disabled={readOnly}
            placeholder="Enter a username with letters, numbers, dots…"
            autoComplete="username"
            onChange={(e) => setUsername(e.target.value)}
          />
          {userProblems.length > 0 ? (
            <p className="pt-1 text-xs text-red-600">
              {userProblems.join(" ")}
            </p>
          ) : (
            <p className="pt-1 text-xs text-gray-500">
              3–30 characters, starting with a letter. Also your
              Marketplace creator handle.
            </p>
          )}
        </Row>

        <Row label="Interests">
          <div className="flex flex-wrap gap-2">
            {profile.interest_catalog.map((interest) => {
              const active = interests.includes(interest.id);
              return (
                <button
                  key={interest.id}
                  disabled={readOnly}
                  aria-pressed={active}
                  className={`rounded-lg border px-3 py-1.5 text-sm transition ${
                    active
                      ? "border-teal-600 bg-teal-50 font-medium text-teal-900 dark:bg-teal-950 dark:text-teal-100"
                      : "border-gray-200 bg-white text-gray-700 hover:border-gray-300 dark:border-slate-700 dark:bg-slate-900 dark:text-gray-200"
                  }`}
                  onClick={() =>
                    setInterests((prev) =>
                      active
                        ? prev.filter((i) => i !== interest.id)
                        : [...prev, interest.id],
                    )
                  }
                >
                  <span aria-hidden className="mr-1.5">
                    {INTEREST_ICONS[interest.id] ?? "•"}
                  </span>
                  {interest.label}
                </button>
              );
            })}
          </div>
          <p className="pt-2 text-xs text-gray-500">
            Pick what you work on. LocalBotz uses it for Home
            suggestions, Ideas, Feed topics and suggested agents —
            nothing leaves this computer.
          </p>
        </Row>

        <div className="flex justify-end pt-4">
          <button
            className="btn-primary"
            disabled={readOnly || busy === "save"}
            onClick={save}
          >
            {busy === "save" ? "Saving…" : "Save profile"}
          </button>
        </div>
      </div>

      <div className="card">
        <Row label="Password">
          {!passwordForm ? (
            <div className="flex flex-wrap items-center justify-between gap-3">
              <span className="text-sm text-gray-600 dark:text-gray-300">
                {profile.password_set
                  ? "Set — locks this app on this computer."
                  : "Not set."}
              </span>
              <button
                className="btn-ghost"
                disabled={readOnly}
                onClick={() => setPasswordForm(true)}
              >
                {profile.password_set
                  ? "Change password"
                  : "Set password"}
              </button>
            </div>
          ) : (
            <div className="max-w-sm space-y-2">
              {profile.password_set && (
                <input
                  className="input"
                  type="password"
                  placeholder="Current password"
                  autoComplete="current-password"
                  value={currentPassword}
                  onChange={(e) => setCurrentPassword(e.target.value)}
                />
              )}
              <input
                className="input"
                type="password"
                placeholder="New password (at least 8 characters)"
                autoComplete="new-password"
                value={newPassword}
                onChange={(e) => setNewPassword(e.target.value)}
              />
              <input
                className="input"
                type="password"
                placeholder="Repeat new password"
                autoComplete="new-password"
                value={confirmPassword}
                onChange={(e) => setConfirmPassword(e.target.value)}
              />
              <div className="flex flex-wrap gap-2 pt-1">
                <button
                  className="btn-primary"
                  disabled={readOnly || busy === "password"}
                  onClick={savePassword}
                >
                  Save password
                </button>
                <button
                  className="btn-ghost"
                  onClick={() => setPasswordForm(false)}
                >
                  Cancel
                </button>
                {profile.password_set && (
                  <button
                    className="btn-ghost"
                    disabled={
                      readOnly ||
                      busy === "password" ||
                      onlyMethod === "password"
                    }
                    title={
                      onlyMethod === "password"
                        ? "You must retain at least one sign-in method."
                        : undefined
                    }
                    onClick={removePassword}
                  >
                    Remove password
                  </button>
                )}
              </div>
              <p className="text-xs text-gray-500">
                Stored only as a scrypt hash on this computer.
              </p>
            </div>
          )}
        </Row>

        <Row label="Email address">
          <div className="flex flex-wrap items-center gap-2">
            <input
              className="input max-w-sm"
              type="email"
              value={email}
              disabled={readOnly}
              placeholder="you@example.com"
              autoComplete="email"
              onChange={(e) => setEmail(e.target.value)}
            />
            <button
              className="btn-ghost"
              disabled={readOnly || busy === "save"}
              onClick={save}
            >
              Update email
            </button>
          </div>
          {mailProblems.length > 0 && (
            <p className="pt-1 text-xs text-red-600">
              {mailProblems.join(" ")}
            </p>
          )}
          <p className="pt-1 text-xs text-gray-500">
            Also used as the contact email on quotations when the
            company profile has none.
          </p>
        </Row>

        <Row label="Connected accounts">
          <div className="space-y-3">
            {Object.entries(profile.connected).map(
              ([provider, account]) => (
                <div key={provider}>
                  <div className="flex flex-wrap items-center gap-3">
                    <span
                      aria-hidden
                      className="flex h-7 w-7 items-center justify-center rounded-md bg-gray-100 text-xs font-bold text-gray-700 dark:bg-slate-800 dark:text-gray-200"
                    >
                      {PROVIDER_MARKS[provider] ?? "?"}
                    </span>
                    <span className="text-sm font-medium">
                      {account.label}
                    </span>
                    {account.connected ? (
                      <>
                        <span className="text-sm text-gray-500">
                          {account.email || account.name}
                        </span>
                        <button
                          className="btn-ghost ml-auto"
                          disabled={
                            readOnly || onlyMethod === provider
                          }
                          title={
                            onlyMethod === provider
                              ? "You must retain at least one sign-in method."
                              : undefined
                          }
                          onClick={() =>
                            run(`connect-${provider}`, async () => {
                              apply(
                                (
                                  await profileApi.disconnect(
                                    provider,
                                  )
                                ).profile,
                              );
                              setNotice(
                                `${account.label} disconnected.`,
                              );
                            })
                          }
                        >
                          Disconnect
                        </button>
                      </>
                    ) : (
                      <button
                        className="btn-ghost ml-auto"
                        disabled={readOnly || busy === `connect-${provider}`}
                        onClick={() => startConnect(provider)}
                      >
                        Connect account →
                      </button>
                    )}
                  </div>
                  {!account.connected &&
                    connecting !== provider &&
                    !account.client_id_set && (
                      <p className="pt-1 pl-10 text-xs text-gray-500">
                        {account.setup} Redirect URI:{" "}
                        <code>{profile.redirect_uri}</code>
                      </p>
                    )}
                  {connecting === provider && (
                    <div className="mt-2 ml-10 max-w-md space-y-2">
                      <p className="text-xs text-gray-500">
                        Sign in on the {account.label} page that
                        opened, then paste the code — or the full
                        redirect URL — here.
                      </p>
                      <input
                        className="input"
                        placeholder="Paste code or redirect URL"
                        value={oauthCode}
                        onChange={(e) => setOauthCode(e.target.value)}
                      />
                      <div className="flex gap-2">
                        <button
                          className="btn-primary"
                          disabled={
                            busy === `connect-${provider}` ||
                            !oauthCode.trim()
                          }
                          onClick={() => finishConnect(provider)}
                        >
                          Finish connecting
                        </button>
                        <button
                          className="btn-ghost"
                          onClick={() => setConnecting("")}
                        >
                          Cancel
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              ),
            )}
            <div className="max-w-md">
              <label className="label" htmlFor="oauth-client-id">
                OAuth client id (your own app, optional if set by
                your admin)
              </label>
              <input
                id="oauth-client-id"
                className="input"
                placeholder="Paste the client id for the account you connect"
                value={clientId}
                disabled={readOnly}
                onChange={(e) => setClientId(e.target.value)}
              />
            </div>
            <p className="text-xs text-gray-500">
              You must retain at least one sign-in method. Connecting
              uses the provider's official sign-in; LocalBotz keeps
              only your verified name and email, never the access
              token.
            </p>
          </div>
        </Row>
      </div>
    </Page>
  );
}
