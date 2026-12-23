import { useState } from "react";
import SecretField from "../components/SecretField";
import { SECRET_YOUTUBE, sidecar, type YouTubeResult } from "../lib/sidecar";

type TabId = "outliers" | "titles" | "competitors" | "trends" | "transcript";

const TABS: { id: TabId; label: string; hint: string }[] = [
  {
    id: "outliers",
    label: "Outliers",
    hint: "Videos performing far above the channel's own average — the ideas worth studying.",
  },
  {
    id: "titles",
    label: "Titles",
    hint: "Title patterns from the channel's strongest videos.",
  },
  {
    id: "competitors",
    label: "Competitors",
    hint: "Side-by-side channel comparison: size, cadence and top videos.",
  },
  {
    id: "trends",
    label: "Trends",
    hint: "Most popular videos right now for a region and category.",
  },
  {
    id: "transcript",
    label: "Transcript",
    hint: "Captions/transcript text for one video, for research and quoting.",
  },
];

/** Keys that usually hold the row list, in priority order. */
const ROW_KEYS = [
  "results", "videos", "outliers", "titles", "channels",
  "competitors", "trends", "items", "segments", "data",
];

/** Columns shown first when present; anything else scalar follows. */
const PREFERRED_COLUMNS = [
  "title", "channel", "channelTitle", "channel_title", "name",
  "outlierScore", "outlier_score", "score", "ratio",
  "views", "viewCount", "view_count", "avgViews", "averageViews",
  "likes", "likeCount", "comments", "commentCount",
  "subscribers", "subscriberCount", "videoCount", "videos",
  "publishedAt", "published_at", "date", "duration",
  "start", "text", "url", "videoId", "video_id", "id",
];

function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

function extractRows(result: YouTubeResult): Record<string, unknown>[] {
  if (Array.isArray(result)) return result.filter(isRecord);
  for (const key of ROW_KEYS) {
    const v = result[key];
    if (Array.isArray(v) && v.some(isRecord)) return v.filter(isRecord);
  }
  return [];
}

function scalarColumns(rows: Record<string, unknown>[]): string[] {
  const seen = new Set<string>();
  for (const row of rows) {
    for (const [k, v] of Object.entries(row)) {
      if (v === null || ["string", "number", "boolean"].includes(typeof v))
        seen.add(k);
    }
  }
  const preferred = PREFERRED_COLUMNS.filter((c) => seen.has(c));
  const rest = [...seen].filter((c) => !preferred.includes(c));
  return [...preferred, ...rest].slice(0, 8);
}

function cellText(v: unknown): string {
  if (v === null || v === undefined) return "—";
  if (typeof v === "number")
    return Number.isInteger(v) ? v.toLocaleString() : v.toFixed(2);
  if (typeof v === "boolean") return v ? "yes" : "no";
  return String(v);
}

function ResultView({ result }: { result: YouTubeResult }) {
  const rows = extractRows(result);
  const columns = rows.length ? scalarColumns(rows) : [];
  const transcriptText =
    isRecord(result) && typeof result.transcript === "string"
      ? result.transcript
      : isRecord(result) && typeof result.text === "string" && rows.length === 0
        ? result.text
        : "";
  const summary =
    isRecord(result) && typeof result.summary === "string" ? result.summary : "";

  return (
    <div className="mt-4">
      {summary && <p className="mb-2 text-sm">{summary}</p>}
      {transcriptText && (
        <div className="max-h-96 overflow-y-auto whitespace-pre-wrap rounded-md border border-gray-200 px-3 py-2 text-sm dark:border-slate-700">
          {transcriptText}
        </div>
      )}
      {rows.length > 0 && columns.length > 0 ? (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b border-gray-200 dark:border-slate-700">
                {columns.map((c) => (
                  <th key={c} className="px-2 py-1.5 font-semibold">{c}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, i) => (
                <tr
                  key={i}
                  className="border-b border-gray-100 align-top dark:border-slate-800"
                >
                  {columns.map((c) => {
                    const v = row[c];
                    const text = cellText(v);
                    return (
                      <td key={c} className="max-w-xs px-2 py-1.5">
                        {typeof v === "string" && /^https?:\/\//.test(v) ? (
                          <a
                            className="break-all underline"
                            href={v}
                            target="_blank"
                            rel="noopener noreferrer"
                          >
                            {text}
                          </a>
                        ) : (
                          <span className="line-clamp-3">{text}</span>
                        )}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
          <p className="mt-1 text-xs text-gray-500">{rows.length} rows</p>
        </div>
      ) : (
        !transcriptText && (
          <p className="text-sm text-gray-500">
            No table rows in this response — the full result is below.
          </p>
        )
      )}
      <details className="mt-3">
        <summary className="cursor-pointer text-sm font-medium">
          Full result (JSON)
        </summary>
        <pre className="mt-1 max-h-80 overflow-auto rounded-md border border-gray-200 px-3 py-2 text-xs dark:border-slate-700">
          {JSON.stringify(result, null, 2)}
        </pre>
      </details>
    </div>
  );
}

/** YouTube Research — official YouTube Data API with the user's own
 * key (secret store). Research only: study outliers and titles,
 * then make original videos. */
export default function YouTubeResearch({ readOnly }: { readOnly: boolean }) {
  const [tab, setTab] = useState<TabId>("outliers");
  const [channel, setChannel] = useState("");
  const [channelsText, setChannelsText] = useState("");
  const [region, setRegion] = useState("US");
  const [categoryId, setCategoryId] = useState("0");
  const [video, setVideo] = useState("");
  const [result, setResult] = useState<YouTubeResult | null>(null);
  const [resultTab, setResultTab] = useState<TabId | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const run = async () => {
    setBusy(true);
    setError("");
    try {
      let r: YouTubeResult;
      if (tab === "outliers") {
        if (!channel.trim()) throw new Error("Enter a channel handle, ID or URL first.");
        r = await sidecar.youtubeOutliers(channel.trim());
      } else if (tab === "titles") {
        if (!channel.trim()) throw new Error("Enter a channel handle, ID or URL first.");
        r = await sidecar.youtubeTitles(channel.trim());
      } else if (tab === "competitors") {
        const channels = channelsText
          .split(/[\n,]+/)
          .map((c) => c.trim())
          .filter(Boolean);
        if (channels.length === 0)
          throw new Error("Enter at least one channel (one per line).");
        r = await sidecar.youtubeCompetitors(channels);
      } else if (tab === "trends") {
        r = await sidecar.youtubeTrends(region.trim() || "US", categoryId.trim() || "0");
      } else {
        if (!video.trim()) throw new Error("Enter a video URL or ID first.");
        r = await sidecar.youtubeTranscript(video.trim());
      }
      setResult(r);
      setResultTab(tab);
    } catch (e) {
      setError((e as Error).message);
      setResult(null);
      setResultTab(null);
    } finally {
      setBusy(false);
    }
  };

  const active = TABS.find((t) => t.id === tab) ?? TABS[0];

  return (
    <div className="mx-auto max-w-5xl px-6 py-8">
      <h1 className="page-title">YouTube Research</h1>
      <p className="page-sub">
        Find what is working — outlier videos, title patterns, competitor
        channels and trends — through the official YouTube Data API with
        your own key, then make original videos from what you learn.
      </p>

      <div className="card mt-4">
        <h2 className="section-title">YouTube API key</h2>
        <SecretField
          label="YouTube Data API key"
          secretName={SECRET_YOUTUBE}
          hint="Create one free in Google Cloud Console (enable “YouTube Data API v3”). It is stored in the secret store on this PC, never displayed back, and each search spends a little of your daily quota."
          readOnly={readOnly}
        />
      </div>

      <div className="card mt-4">
        <div className="flex flex-wrap gap-2" role="tablist" aria-label="Research tools">
          {TABS.map((t) => (
            <button
              key={t.id}
              role="tab"
              aria-selected={tab === t.id}
              className={tab === t.id ? "btn-primary !py-1 text-sm" : "btn-ghost !py-1 text-sm"}
              onClick={() => setTab(t.id)}
            >
              {t.label}
            </button>
          ))}
        </div>
        <p className="mt-2 text-sm text-gray-500">{active.hint}</p>

        <div className="mt-3 grid gap-3 sm:grid-cols-2">
          {(tab === "outliers" || tab === "titles") && (
            <div className="sm:col-span-2">
              <label className="label" htmlFor="yt-channel">Channel</label>
              <input
                id="yt-channel"
                className="input"
                value={channel}
                onChange={(e) => setChannel(e.target.value)}
                placeholder="@handle, channel ID, or channel URL"
                disabled={readOnly}
              />
            </div>
          )}
          {tab === "competitors" && (
            <div className="sm:col-span-2">
              <label className="label" htmlFor="yt-channels">Channels (one per line)</label>
              <textarea
                id="yt-channels"
                className="input"
                rows={4}
                value={channelsText}
                onChange={(e) => setChannelsText(e.target.value)}
                placeholder={"@FirstChannel\n@SecondChannel\n@ThirdChannel"}
                disabled={readOnly}
              />
            </div>
          )}
          {tab === "trends" && (
            <>
              <div>
                <label className="label" htmlFor="yt-region">Region code</label>
                <input
                  id="yt-region"
                  className="input"
                  value={region}
                  onChange={(e) => setRegion(e.target.value.toUpperCase())}
                  placeholder="US"
                  maxLength={2}
                  disabled={readOnly}
                />
              </div>
              <div>
                <label className="label" htmlFor="yt-category">Category ID</label>
                <input
                  id="yt-category"
                  className="input"
                  value={categoryId}
                  onChange={(e) => setCategoryId(e.target.value)}
                  placeholder="0 = all categories"
                  inputMode="numeric"
                  disabled={readOnly}
                />
                <p className="mt-1 text-xs text-gray-500">
                  Common IDs: 0 all · 1 film · 10 music · 20 gaming ·
                  24 entertainment · 27 education · 28 science &amp; tech.
                </p>
              </div>
            </>
          )}
          {tab === "transcript" && (
            <div className="sm:col-span-2">
              <label className="label" htmlFor="yt-video">Video</label>
              <input
                id="yt-video"
                className="input"
                value={video}
                onChange={(e) => setVideo(e.target.value)}
                placeholder="Video URL or video ID"
                disabled={readOnly}
              />
            </div>
          )}
        </div>

        <button
          className="btn-primary mt-4"
          onClick={() => void run()}
          disabled={readOnly || busy}
        >
          {busy ? "Searching…" : `Run ${active.label}`}
        </button>
        {readOnly && (
          <p className="mt-2 text-xs text-gray-500">
            Read-only mode: activate your license to run research.
          </p>
        )}

        {error && (
          <p className="mt-3 rounded-md bg-red-50 px-3 py-2 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
            {error}
          </p>
        )}
        {result !== null && resultTab === tab && <ResultView result={result} />}
        {result !== null && resultTab !== tab && (
          <p className="mt-3 text-sm text-gray-500">
            Run {active.label} to see its results here.
          </p>
        )}
      </div>
    </div>
  );
}
