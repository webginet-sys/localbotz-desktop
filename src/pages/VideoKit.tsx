import { useCallback, useEffect, useState } from "react";
import SecretField from "../components/SecretField";
import {
  SECRET_AI33,
  SECRET_ELEVENLABS,
  sidecar,
  type VideoKitProject,
  type VideoKitStep,
  type VoiceProvider,
} from "../lib/sidecar";

function unwrap(
  r: VideoKitProject | { project: VideoKitProject },
): VideoKitProject {
  return "project" in r ? r.project : r;
}

function progressPct(p: VideoKitProject): number {
  const v = typeof p.progress === "number" ? p.progress : 0;
  return Math.max(0, Math.min(100, Math.round(v <= 1 ? v * 100 : v)));
}

function isActive(p: VideoKitProject): boolean {
  return /run|queue|process|render|pending/i.test(p.status ?? "");
}

function stepLabel(s: VideoKitStep): string {
  if (typeof s === "string") return s;
  const name = s.name || s.step || "step";
  const bits = [name];
  if (s.status) bits.push(s.status);
  if (s.detail) bits.push(s.detail);
  if (s.error) bits.push(s.error);
  return bits.join(" — ");
}

function when(v: string | number): string {
  if (typeof v === "number" && v > 0)
    return new Date(v < 1e12 ? v * 1000 : v).toLocaleString();
  if (typeof v === "string" && v) {
    const d = new Date(v);
    return Number.isNaN(d.getTime()) ? v : d.toLocaleString();
  }
  return "";
}

/** Video Kit — script + your media + an official voice API in,
 * a finished 1440p video at −14 LUFS out. Voice keys live in the
 * secret store; media stays on this PC. */
export default function VideoKit({ readOnly }: { readOnly: boolean }) {
  const [title, setTitle] = useState("");
  const [script, setScript] = useState("");
  const [voiceProvider, setVoiceProvider] = useState<VoiceProvider>("elevenlabs");
  const [voiceId, setVoiceId] = useState("");
  const [mediaText, setMediaText] = useState("");
  const [projects, setProjects] = useState<VideoKitProject[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");

  const refresh = useCallback(async () => {
    try {
      const r = await sidecar.videokitList();
      setProjects(Array.isArray(r.projects) ? r.projects : []);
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

  // While any project is running, poll so progress/steps move.
  const anyActive = projects.some(isActive);
  useEffect(() => {
    if (!anyActive) return;
    const timer = setInterval(() => void refresh(), 3000);
    return () => clearInterval(timer);
  }, [anyActive, refresh]);

  const create = async () => {
    if (!title.trim() || !script.trim()) {
      setNotice("Give the project a title and a script first.");
      return;
    }
    setBusy("create");
    setNotice("");
    try {
      const media = mediaText
        .split("\n")
        .map((l) => l.trim())
        .filter(Boolean);
      const project = unwrap(
        await sidecar.videokitCreate({
          title: title.trim(),
          script: script.trim(),
          voice_provider: voiceProvider,
          voice_id: voiceProvider === "none" ? "" : voiceId.trim(),
          media,
        }),
      );
      setNotice(
        `Project “${project.title}” created. Press Run pipeline on it below when you're ready.`,
      );
      await refresh();
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const run = async (p: VideoKitProject) => {
    setBusy(p.id);
    setNotice("");
    try {
      unwrap(await sidecar.videokitRun(p.id));
      setNotice(`Pipeline started for “${p.title}”. Progress updates here automatically.`);
      await refresh();
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  return (
    <div className="mx-auto max-w-5xl px-6 py-8">
      <h1 className="page-title">Video Kit</h1>
      <p className="page-sub">
        Turn a script and your own media into a finished video: scenes are
        matched to your clips, narration comes from an official voice API
        with your own key, and the export targets <strong>1440p</strong>{" "}
        (2560×1440) with loudness normalised to <strong>−14 LUFS</strong>{" "}
        integrated — the level YouTube and most social platforms aim for,
        so your video is neither buried nor turned down.
      </p>

      {notice && (
        <p className="mt-4 rounded-md bg-teal-50 px-4 py-2 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
          {notice}
        </p>
      )}

      <div className="card mt-4">
        <h2 className="section-title">New project</h2>
        <div className="grid gap-3 sm:grid-cols-2">
          <div>
            <label className="label" htmlFor="vk-title">Title</label>
            <input
              id="vk-title"
              className="input"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="e.g. The Last Day of the Dinosaurs — Part 5"
              disabled={readOnly}
            />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="label" htmlFor="vk-voice-provider">Voice provider</label>
              <select
                id="vk-voice-provider"
                className="input"
                value={voiceProvider}
                onChange={(e) => setVoiceProvider(e.target.value as VoiceProvider)}
                disabled={readOnly}
              >
                <option value="elevenlabs">ElevenLabs</option>
                <option value="ai33">ai33</option>
                <option value="none">None (no narration)</option>
              </select>
            </div>
            <div>
              <label className="label" htmlFor="vk-voice-id">Voice ID</label>
              <input
                id="vk-voice-id"
                className="input"
                value={voiceId}
                onChange={(e) => setVoiceId(e.target.value)}
                placeholder={voiceProvider === "none" ? "not needed" : "voice id from the provider"}
                disabled={readOnly || voiceProvider === "none"}
              />
            </div>
          </div>
        </div>

        <div className="mt-3">
          <label className="label" htmlFor="vk-script">Script</label>
          <textarea
            id="vk-script"
            className="input"
            rows={8}
            value={script}
            onChange={(e) => setScript(e.target.value)}
            placeholder="Paste the narration script. It is split into scenes and matched against your media."
            disabled={readOnly}
          />
          <p className="mt-1 text-xs text-gray-500">
            {script.trim() ? `${script.trim().split(/\s+/).length} words` : "No script yet"}
            {" · "}one scene per paragraph works best.
          </p>
        </div>

        <div className="mt-3">
          <label className="label" htmlFor="vk-media">Media paths (one per line)</label>
          <textarea
            id="vk-media"
            className="input font-mono text-sm"
            rows={4}
            value={mediaText}
            onChange={(e) => setMediaText(e.target.value)}
            placeholder={"C:\\Videos\\clips\\intro.mp4\nC:\\Videos\\clips\\valley.jpg"}
            disabled={readOnly}
          />
          <p className="mt-1 text-xs text-gray-500">
            Full paths to your own clips/images on this PC. They are read
            locally and never uploaded.
          </p>
        </div>

        <button
          className="btn-primary mt-4"
          onClick={() => void create()}
          disabled={readOnly || busy === "create" || !title.trim() || !script.trim()}
        >
          {busy === "create" ? "Creating…" : "Create project"}
        </button>
        {readOnly && (
          <p className="mt-2 text-xs text-gray-500">
            Read-only mode: activate your license to create and run projects.
          </p>
        )}
      </div>

      <div className="card mt-4">
        <h2 className="section-title">Voice API keys</h2>
        <p className="mb-3 text-sm text-gray-500">
          Your own official API keys, entered here only. They are stored in
          the secret store on this PC and never displayed back.
        </p>
        <div className="grid gap-4 sm:grid-cols-2">
          <SecretField
            label="ElevenLabs API key"
            secretName={SECRET_ELEVENLABS}
            hint="From your ElevenLabs account → API keys."
            readOnly={readOnly}
          />
          <SecretField
            label="ai33 API key"
            secretName={SECRET_AI33}
            hint="From your ai33 account settings."
            readOnly={readOnly}
          />
        </div>
      </div>

      <div className="card mt-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="section-title !mb-0">Projects</h2>
          <button className="btn-ghost !py-1 text-sm" onClick={() => void refresh()}>
            Refresh
          </button>
        </div>

        {loading && <p className="mt-3 text-sm text-gray-500">Loading projects…</p>}
        {error && !loading && (
          <p className="mt-3 rounded-md bg-red-50 px-3 py-2 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
            Could not load projects: {error}
          </p>
        )}
        {!loading && !error && projects.length === 0 && (
          <p className="mt-3 text-sm text-gray-500">
            No projects yet — create your first one above.
          </p>
        )}

        <div className="mt-3 space-y-3">
          {projects.map((p) => {
            const pct = progressPct(p);
            const active = isActive(p);
            return (
              <div
                key={p.id}
                className="rounded-md border border-gray-200 px-3 py-3 dark:border-slate-700"
              >
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="font-semibold">{p.title}</div>
                    <div className="text-xs text-gray-500">
                      voice: {p.voice_provider}
                      {p.voice_id ? ` · ${p.voice_id}` : ""}
                      {p.encoder ? ` · encoder ${p.encoder}` : ""}
                      {when(p.updated_at) ? ` · updated ${when(p.updated_at)}` : ""}
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    <span
                      className={`pill ${
                        /fail|error/i.test(p.status) ? "bad" : active ? "warn" : ""
                      }`}
                    >
                      {p.status || "draft"}
                    </span>
                    <button
                      className="btn-primary !py-1 text-sm"
                      onClick={() => void run(p)}
                      disabled={readOnly || active || busy === p.id}
                    >
                      {busy === p.id ? "Starting…" : active ? "Running…" : "Run pipeline"}
                    </button>
                  </div>
                </div>

                {(active || pct > 0) && (
                  <div className="mt-2">
                    <div className="flex justify-between text-xs text-gray-500">
                      <span>Progress</span>
                      <span>{pct}%</span>
                    </div>
                    <div
                      className="mt-1 h-2 overflow-hidden rounded-full bg-gray-200 dark:bg-slate-700"
                      role="progressbar"
                      aria-valuenow={pct}
                      aria-valuemin={0}
                      aria-valuemax={100}
                      aria-label={`${p.title} progress`}
                    >
                      <div
                        className="h-full rounded-full"
                        style={{ width: `${pct}%`, background: "var(--accent)" }}
                      />
                    </div>
                  </div>
                )}

                {p.error && (
                  <p className="mt-2 rounded-md bg-red-50 px-3 py-2 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
                    {p.error}
                  </p>
                )}
                {p.output && (
                  <p className="mt-2 text-sm">
                    Output: <code className="break-all text-xs">{p.output}</code>
                  </p>
                )}

                {p.steps?.length > 0 && (
                  <ul className="mt-2 space-y-0.5 text-sm text-gray-600 dark:text-gray-300">
                    {p.steps.map((s, i) => (
                      <li key={i}>• {stepLabel(s)}</li>
                    ))}
                  </ul>
                )}

                {p.scenes?.length > 0 && (
                  <details className="mt-2">
                    <summary className="cursor-pointer text-sm font-medium">
                      Scenes ({p.scenes.length})
                    </summary>
                    <ol className="mt-1 list-decimal space-y-1 pl-5 text-sm text-gray-600 dark:text-gray-300">
                      {p.scenes.map((sc, i) => (
                        <li key={i}>
                          {sc.text}
                          <span className="text-xs text-gray-500">
                            {sc.media ? ` · ${sc.media}` : " · no media matched"}
                            {typeof sc.score === "number"
                              ? ` · match ${sc.score.toFixed(2)}`
                              : ""}
                          </span>
                        </li>
                      ))}
                    </ol>
                  </details>
                )}
              </div>
            );
          })}
        </div>

        <p className="mt-3 text-xs text-gray-500">
          Export notes: 1440p gives YouTube a higher-quality encode than
          1080p uploads, and −14 LUFS integrated loudness matches platform
          normalisation. Keep true peaks at or below −1 dBTP to avoid
          clipping after re-encoding.
        </p>
      </div>
    </div>
  );
}
