import type { LicenseState } from "../lib/types";

export default function ReadOnlyBanner({
  license,
  onReconnect,
  onSignIn,
}: {
  license: LicenseState;
  onReconnect: () => void;
  onSignIn: () => void;
}) {
  if (license.status === "active") return null;
  const isUnactivated = license.status === "unactivated";
  return (
    <div
      className={`flex items-center justify-between gap-3 px-4 py-2 text-sm ${
        isUnactivated
          ? "bg-teal-50 text-teal-900 dark:bg-teal-950 dark:text-teal-100"
          : "bg-amber-50 text-amber-900 dark:bg-amber-950 dark:text-amber-100"
      }`}
      role="alert"
    >
      <span>
        <strong>
          {isUnactivated
            ? "Not activated yet"
            : license.status === "revoked"
              ? "License revoked"
              : "License expired — read-only mode"}
        </strong>
        {" — "}
        {license.reason}
      </span>
      <span className="flex shrink-0 gap-2">
        {isUnactivated ? (
          <button className="btn-primary !py-1 !px-3 text-sm" onClick={onSignIn}>
            Sign in
          </button>
        ) : (
          <button className="btn-primary !py-1 !px-3 text-sm" onClick={onReconnect}>
            Reconnect
          </button>
        )}
      </span>
    </div>
  );
}
