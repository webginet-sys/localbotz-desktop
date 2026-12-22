import { useEffect, useState } from "react";
import { Page, Section } from "./common";
import { sidecar } from "../../lib/sidecar";
import type { UsageSummary } from "../../lib/types";
import UsageAnalytics from "../../components/UsageAnalytics";

export default function Usage() {
  const [usage, setUsage] = useState<UsageSummary | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    sidecar
      .getUsage()
      .then((u) => {
        if (!cancelled) setUsage(u);
      })
      .catch((e: Error) => {
        if (!cancelled) setError(e.message);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const maxDaily = Math.max(1, ...(usage?.daily.map((d) => d.tokens) ?? [0]));

  return (
    <Page
      title="Usage"
      sub="Runs and tokens this month. Local models cost nothing, so this page shows runs and tokens instead of credits."
    >
      <UsageAnalytics />
      {error && (
        <div className="rounded-md bg-red-50 px-3 py-2 text-sm text-red-800">
          Could not load usage: {error}
        </div>
      )}
      <Section title="This month">
        <div className="grid grid-cols-2 gap-3">
          <div className="rounded-md bg-gray-50 px-3 py-2 dark:bg-slate-800">
            <div className="text-2xl font-bold">{usage?.runs_this_month ?? 0}</div>
            <div className="text-xs text-gray-500">Runs</div>
          </div>
          <div className="rounded-md bg-gray-50 px-3 py-2 dark:bg-slate-800">
            <div className="text-2xl font-bold">
              {(usage?.tokens_this_month ?? 0).toLocaleString()}
            </div>
            <div className="text-xs text-gray-500">Tokens</div>
          </div>
        </div>
        {usage && usage.runs_this_month === 0 && (
          <p className="text-sm text-gray-500">
            Not tracked yet — nothing has run this month.
          </p>
        )}
      </Section>
      <Section title="Daily activity">
        {usage && usage.daily.length === 0 ? (
          <p className="text-sm text-gray-500">No activity in the last 14 days.</p>
        ) : (
          <div className="flex h-24 items-end gap-1">
            {(usage?.daily ?? []).map((d) => (
              <div
                key={d.date}
                className="flex-1 rounded-t"
                style={{
                  height: `${Math.max(4, (d.tokens / maxDaily) * 100)}%`,
                  background: "var(--accent)",
                }}
                title={`${d.date}: ${d.runs} runs, ${d.tokens} tokens`}
              />
            ))}
          </div>
        )}
      </Section>
      <Section title="By model, by day">
        {usage && (usage.daily_by_model ?? []).length === 0 ? (
          <p className="text-sm text-gray-500">
            No chat replies yet — run a session and the tokens land here,
            per model, per day.
          </p>
        ) : (
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-gray-500">
                <th className="py-1">Day</th>
                <th className="py-1">Model</th>
                <th className="py-1">Replies</th>
                <th className="py-1">Tokens</th>
              </tr>
            </thead>
            <tbody>
              {(usage?.daily_by_model ?? []).map((row) => (
                <tr
                  key={`${row.date}-${row.model}`}
                  className="border-t border-gray-100 dark:border-slate-800"
                >
                  <td className="py-1">{row.date}</td>
                  <td className="py-1">{row.model}</td>
                  <td className="py-1">{row.runs}</td>
                  <td className="py-1">{row.tokens.toLocaleString()}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Section>
      <Section title="By model">
        {usage && usage.by_model.length === 0 ? (
          <p className="text-sm text-gray-500">No model usage yet.</p>
        ) : (
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-gray-500">
                <th className="py-1">Model</th>
                <th className="py-1">Runs</th>
                <th className="py-1">Tokens</th>
              </tr>
            </thead>
            <tbody>
              {(usage?.by_model ?? []).map((m) => (
                <tr key={m.model} className="border-t border-gray-100 dark:border-slate-800">
                  <td className="py-1">{m.model}</td>
                  <td className="py-1">{m.runs}</td>
                  <td className="py-1">{m.tokens.toLocaleString()}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Section>
    </Page>
  );
}
