import { useCallback, useEffect, useMemo, useState } from "react";
import { hub, type HubUsageAnalytics } from "../lib/hub";

/** Usage analytics — token activity heatmap (past year), streak,
 * input/cached/output tokens, requests, generation speed and time
 * to first token, from real Creator Hub usage logs. Original design
 * following the app's card patterns. */
export default function UsageAnalytics() {
  const [range, setRange] = useState<"today" | "all">("today");
  const [model, setModel] = useState<string>("");
  const [data, setData] = useState<HubUsageAnalytics | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      setData(await hub.usageAnalytics(range, model || null));
      setError("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [range, model]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const weeks = useMemo(() => {
    const daily = data?.daily ?? [];
    if (!daily.length) return [];
    // Pad the first week back to Sunday so rows are weekdays.
    const first = new Date(`${daily[0].date}T00:00:00Z`);
    const pad = first.getUTCDay();
    const cells: ({ date: string; tokens: number; requests: number } | null)[] = [
      ...Array.from({ length: pad }, () => null),
      ...daily,
    ];
    const out: (typeof cells)[] = [];
    for (let i = 0; i < cells.length; i += 7) out.push(cells.slice(i, i + 7));
    return out;
  }, [data]);

  const maxTokens = Math.max(1, ...(data?.daily.map((d) => d.tokens) ?? [0]));
  const level = (tokens: number) => {
    if (!tokens) return 0;
    const ratio = tokens / maxTokens;
    return ratio > 0.66 ? 4 : ratio > 0.33 ? 3 : ratio > 0.1 ? 2 : 1;
  };
  const cellColor = (tokens: number) =>
    [
      "bg-gray-100 dark:bg-slate-800",
      "bg-teal-200 dark:bg-teal-900",
      "bg-teal-300 dark:bg-teal-700",
      "bg-teal-500 dark:bg-teal-500",
      "bg-teal-700 dark:bg-teal-300",
    ][level(tokens)];

  const monthLabel = (week: (typeof weeks)[number], idx: number) => {
    const firstDay = week.find(Boolean);
    if (!firstDay) return "";
    const month = new Date(`${firstDay.date}T00:00:00Z`).toLocaleString("en", {
      month: "short",
      timeZone: "UTC",
    });
    const prev = weeks[idx - 1]?.find(Boolean);
    const prevMonth = prev
      ? new Date(`${prev.date}T00:00:00Z`).toLocaleString("en", {
          month: "short",
          timeZone: "UTC",
        })
      : "";
    return month !== prevMonth ? month : "";
  };

  const t = data?.totals;
  const fmt = (n: number | undefined) => (n ?? 0).toLocaleString();
  const stat = (label: string, value: string, hint?: string) => (
    <div>
      <div className="text-xs text-gray-500">{label}</div>
      <div className="mt-0.5 text-2xl font-semibold">{value}</div>
      {hint && <div className="text-xs text-gray-500">{hint}</div>}
    </div>
  );

  return (
    <div className="card mt-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-xs text-gray-500">Totals</span>
        <div className="flex flex-wrap items-center gap-2">
          <select
            className="rounded-md border border-gray-300 bg-transparent px-2 py-1 text-sm dark:border-slate-600"
            value={model}
            onChange={(e) => setModel(e.target.value)}
            aria-label="Model filter"
          >
            <option value="">All models</option>
            {(data?.models ?? []).map((m) => (
              <option key={m} value={m}>
                {m}
              </option>
            ))}
          </select>
          <div className="inline-flex overflow-hidden rounded-lg border border-gray-300 bg-gray-50 p-0.5 text-sm dark:border-slate-600 dark:bg-slate-800">
            {(["today", "all"] as const).map((r) => (
              <button
                key={r}
                className={`rounded-md px-3 py-1 ${range === r ? "bg-white font-medium shadow-sm dark:bg-slate-900" : "text-gray-500"}`}
                onClick={() => setRange(r)}
              >
                {r === "today" ? "Today" : "All time"}
              </button>
            ))}
          </div>
          <button className="btn-ghost !py-1 text-sm" onClick={() => void refresh()} disabled={loading}>
            {loading ? "Loading…" : "Refresh"}
          </button>
        </div>
      </div>

      {error && (
        <div className="mt-3 rounded-md bg-red-50 px-3 py-2 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
          Could not load usage: {error}{" "}
          <button className="underline" onClick={() => void refresh()}>
            Retry
          </button>
        </div>
      )}

      {!error && loading && !data && (
        <p className="mt-3 text-sm text-gray-500">Loading usage…</p>
      )}

      {!error && data && (
        <>
          <div className="mt-3 flex flex-wrap items-baseline justify-between gap-2">
            <span className="text-sm font-medium">Token activity</span>
            <span className="text-sm text-gray-500">
              🔥 {data.streakDays} day{data.streakDays === 1 ? "" : "s"} streak ·{" "}
              {fmt(data.tokensPastYear)} tokens · Past year
            </span>
          </div>

          <div className="mt-2 overflow-x-auto pb-1">
            <div className="inline-block">
              <div className="flex gap-[3px] pl-8 text-[10px] text-gray-500">
                {weeks.map((week, i) => (
                  <div key={i} className="w-[11px] shrink-0 overflow-visible whitespace-nowrap">
                    {monthLabel(week, i)}
                  </div>
                ))}
              </div>
              <div className="flex gap-[3px]">
                <div className="flex w-8 shrink-0 flex-col gap-[3px] text-[10px] leading-[11px] text-gray-500">
                  {["", "Mon", "", "Wed", "", "Fri", ""].map((d, i) => (
                    <div key={i} className="h-[11px]">
                      {d}
                    </div>
                  ))}
                </div>
                {weeks.map((week, wi) => (
                  <div key={wi} className="flex shrink-0 flex-col gap-[3px]">
                    {Array.from({ length: 7 }, (_, di) => {
                      const cell = week[di];
                      return cell ? (
                        <div
                          key={di}
                          className={`h-[11px] w-[11px] rounded-[2px] ${cellColor(cell.tokens)}`}
                          title={`${cell.date}: ${fmt(cell.tokens)} tokens, ${cell.requests} request${cell.requests === 1 ? "" : "s"}`}
                        />
                      ) : (
                        <div key={di} className="h-[11px] w-[11px]" />
                      );
                    })}
                  </div>
                ))}
              </div>
              <div className="mt-1 flex items-center justify-end gap-1 text-[10px] text-gray-500">
                Less
                {[0, 1, 2, 3, 4].map((l) => (
                  <span
                    key={l}
                    className={`inline-block h-[11px] w-[11px] rounded-[2px] ${cellColor(l === 0 ? 0 : (maxTokens * l) / 4)}`}
                  />
                ))}
                More
              </div>
            </div>
          </div>

          {t && t.requests === 0 ? (
            <p className="mt-3 text-sm text-gray-500">
              No requests {range === "today" ? "today" : "yet"}
              {model ? ` for ${model}` : ""} — chat with a hub alias in
              Sessions and the tokens land here.
            </p>
          ) : (
            t && (
              <>
                <div className="mt-4 grid grid-cols-3 gap-4 border-t border-gray-100 pt-4 dark:border-slate-800">
                  {stat("↓ Input tokens", fmt(t.inputTokens))}
                  {stat(
                    "Cached input",
                    fmt(t.cachedTokens),
                    t.inputTokens
                      ? `${Math.round((t.cachedTokens / t.inputTokens) * 100)}% of input`
                      : undefined,
                  )}
                  {stat("↑ Output tokens", fmt(t.outputTokens))}
                </div>
                <div className="mt-4 grid grid-cols-3 gap-4 border-t border-gray-100 pt-4 dark:border-slate-800">
                  {stat(
                    "Requests",
                    fmt(t.requests),
                    `${t.errors} errors · ${t.failovers} failovers`,
                  )}
                  {stat(
                    "Generation speed",
                    t.avgGenerationSpeedTokPerSec
                      ? `${t.avgGenerationSpeedTokPerSec} tok/s`
                      : "—",
                  )}
                  {stat(
                    "Time to first token",
                    t.avgTtftMs
                      ? t.avgTtftMs >= 1000
                        ? `${(t.avgTtftMs / 1000).toFixed(1)}s`
                        : `${t.avgTtftMs}ms`
                      : "—",
                    "streaming requests",
                  )}
                </div>
                <p className="mt-3 text-xs text-gray-500">
                  Est. cost {range === "today" ? "today" : "all time"}: $
                  {t.estimatedCostUsd.toFixed(2)} (local models $0)
                  {t.estimatedRows > 0 &&
                    ` · ${t.estimatedRows} request${t.estimatedRows === 1 ? "" : "s"} with estimated tokens (provider reported no usage)`}
                  .
                </p>
              </>
            )
          )}
        </>
      )}
    </div>
  );
}
