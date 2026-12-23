import { useCallback, useEffect, useState } from "react";
import {
  download, downloadBase64, fileToBase64, marketing,
  type Asset, type Campaign, type Dna,
} from "../lib/marketing";

type Tab = "dna" | "campaigns" | "photoshoot" | "video" | "brand";
const TABS: { id: Tab; label: string }[] = [
  { id: "dna", label: "Business DNA" },
  { id: "campaigns", label: "Campaigns" },
  { id: "photoshoot", label: "Photoshoot" },
  { id: "video", label: "Video" },
  { id: "brand", label: "Website & Brand Book" },
];
type Act = (fn: () => Promise<string>) => Promise<void>;

export default function MarketingStudio(
  { readOnly }: { readOnly?: boolean }) {
  const [tab, setTab] = useState<Tab>("dna");
  const [dnaList, setDnaList] = useState<Dna[]>([]);
  const [palettes, setPalettes] = useState<Record<string, string[]>>({});
  const [campaigns, setCampaigns] = useState<Campaign[]>([]);
  const [templates, setTemplates] = useState<Record<string, unknown>[]>([]);
  const [selectedDna, setSelectedDna] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const [d, c, t] = await Promise.all([
        marketing.dnaList(), marketing.campaigns(),
        marketing.templates()]);
      setDnaList(d.dna); setPalettes(d.choices.palettes);
      setCampaigns(c.campaigns); setTemplates(t.templates);
      setSelectedDna((prev) => prev || d.dna[0]?.id || "");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, []);
  useEffect(() => { void refresh(); }, [refresh]);

  const act: Act = async (fn) => {
    setBusy(true); setError("");
    try {
      setNotice(await fn());
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally { setBusy(false); }
  };
  const dna = dnaList.find((d) => d.id === selectedDna) ?? null;

  return (
    <div>
      <h1 className="page-title">Marketing Studio</h1>
      <p className="page-sub">
        Your Business DNA drives on-brand campaigns, photoshoots,
        video, a website and a brand book.
      </p>
      <div className="mt-4 flex flex-wrap items-center gap-1">
        {TABS.map((t) => (
          <button key={t.id}
            className={tab === t.id ? "btn-primary" : "btn-ghost"}
            onClick={() => setTab(t.id)}>{t.label}</button>
        ))}
        {dnaList.length > 0 && (
          <select className="input ml-2" style={{ width: "auto" }}
            value={selectedDna}
            onChange={(e) => setSelectedDna(e.target.value)}>
            {dnaList.map((d) => (
              <option key={d.id} value={d.id}>
                {d.name} · {d.completeness}% DNA
              </option>
            ))}
          </select>
        )}
      </div>
      {notice && <div className="card mt-4 border-emerald-300">{notice}</div>}
      {error && (
        <div className="card mt-4 border-red-300 text-red-700">{error}</div>
      )}
      <div className="mt-4">
        {tab === "dna" && (
          <DnaTab dna={dna} palettes={palettes} templates={templates}
            busy={busy} readOnly={readOnly} act={act}
            select={setSelectedDna} />
        )}
        {tab === "campaigns" && (
          <CampaignsTab dna={dna} campaigns={campaigns} busy={busy}
            readOnly={readOnly} act={act} />
        )}
        {tab === "photoshoot" && (
          <PhotoshootTab dna={dna} busy={busy} readOnly={readOnly}
            act={act} />
        )}
        {tab === "video" && (
          <VideoTab dna={dna} busy={busy} readOnly={readOnly}
            act={act} />
        )}
        {tab === "brand" && (
          <BrandTab dna={dna} busy={busy} act={act} />
        )}
      </div>
    </div>
  );
}

function Swatches({ colors }: { colors: string[] }) {
  return (
    <span className="inline-flex gap-1">
      {colors.map((c) => (
        <span key={c} title={c} className="inline-block h-5 w-5 rounded"
          style={{ background: c, border: "1px solid #0002" }} />
      ))}
    </span>
  );
}

function DnaTab({ dna, palettes, templates, busy, readOnly, act, select }: {
  dna: Dna | null; palettes: Record<string, string[]>;
  templates: Record<string, unknown>[]; busy: boolean;
  readOnly?: boolean; act: Act; select: (id: string) => void;
}) {
  const [url, setUrl] = useState("www.webginet.com");
  const [form, setForm] = useState<Record<string, string>>({
    name: "", industry: "", tagline: "", audience: "",
    palette: "ocean", aesthetic: "minimal", tone: "friendly",
    values: "trust, quality", products: "",
  });
  const [edit, setEdit] = useState<Record<string, string>>({});
  const field = (key: string) =>
    edit[key] ?? String((dna as unknown as Record<string, unknown>)
      ?.[key] ?? "");

  return (
    <div className="space-y-4">
      <section className="card">
        <h2 className="section-title">Scan your website</h2>
        <p className="text-sm text-gray-500">
          Reads the public homepage and its CSS: colors, fonts, tone,
          tagline, images and products.
        </p>
        <div className="mt-2 flex flex-wrap gap-2">
          <input className="input" style={{ width: 320 }} value={url}
            onChange={(e) => setUrl(e.target.value)} />
          <button className="btn-primary" disabled={readOnly || busy}
            onClick={() => act(async () => {
              const r = await marketing.scan(url);
              select(r.dna.id);
              return `${r.dna.name} DNA created — ` +
                `${r.dna.completeness}% complete. ${r.note}`;
            })}>Scan website</button>
        </div>
      </section>

      {dna && (
        <section className="card">
          <div className="flex flex-wrap items-center gap-3">
            <h2 className="section-title" style={{ margin: 0 }}>
              {dna.name}
            </h2>
            <span className="text-sm">{dna.completeness}% complete</span>
            <div className="h-2 w-40 overflow-hidden rounded-full bg-gray-100">
              <div className="h-full bg-emerald-500"
                style={{ width: `${dna.completeness}%` }} />
            </div>
            <Swatches colors={dna.colors} />
            <span className="text-xs text-gray-500">
              source: {dna.source}
            </span>
          </div>
          <div className="mt-3 grid gap-3 md:grid-cols-2">
            {(["name", "tagline", "industry", "audience", "tone",
               "aesthetic", "website"] as const).map((key) => (
              <label key={key}>
                <span className="label">{key}</span>
                <input className="input" value={field(key)}
                  onChange={(e) => setEdit(
                    { ...edit, [key]: e.target.value })} />
              </label>
            ))}
            <label>
              <span className="label">Products (comma separated)</span>
              <input className="input"
                value={edit.products ?? dna.products.join(", ")}
                onChange={(e) => setEdit(
                  { ...edit, products: e.target.value })} />
            </label>
            <label>
              <span className="label">Values (comma separated)</span>
              <input className="input"
                value={edit.values ?? dna.values.join(", ")}
                onChange={(e) => setEdit(
                  { ...edit, values: e.target.value })} />
            </label>
            <label>
              <span className="label">Palette</span>
              <select className="input" value={field("palette")}
                onChange={(e) => setEdit(
                  { ...edit, palette: e.target.value })}>
                <option value="">Scanned colors</option>
                {Object.keys(palettes).map((name) => (
                  <option key={name} value={name}>{name}</option>
                ))}
              </select>
            </label>
          </div>
          <div className="mt-2 text-sm text-gray-500">
            Fonts: {dna.fonts.join(", ") || "—"} · Colors:{" "}
            {dna.colors.join(" ")}
          </div>
          {dna.images.length > 0 && (
            <div className="mt-2 flex flex-wrap gap-2">
              {dna.images.slice(0, 4).map((src) => (
                <img key={src} src={src} alt=""
                  className="h-20 rounded object-cover" />
              ))}
            </div>
          )}
          <div className="mt-3 flex gap-2">
            <button className="btn-primary" disabled={readOnly || busy}
              onClick={() => act(async () => {
                const data: Record<string, unknown> = {
                  ...dna, ...edit,
                  products: (edit.products ?? dna.products.join(","))
                    .split(",").map((s) => s.trim()).filter(Boolean),
                  values: (edit.values ?? dna.values.join(","))
                    .split(",").map((s) => s.trim()).filter(Boolean),
                };
                if (edit.palette && palettes[edit.palette]) {
                  data.colors = palettes[edit.palette];
                }
                const r = await marketing.saveDna(data);
                setEdit({});
                return `DNA saved — ${r.dna.completeness}% complete.`;
              })}>Save DNA</button>
            <button className="btn-ghost" disabled={readOnly || busy}
              onClick={() => act(async () => {
                await marketing.deleteDna(dna.id);
                return "DNA deleted.";
              })}>Delete</button>
          </div>
        </section>
      )}

      <section className="card">
        <h2 className="section-title">Build from scratch</h2>
        <div className="grid gap-3 md:grid-cols-2">
          {(["name", "industry", "tagline", "audience"] as const)
            .map((key) => (
              <label key={key}>
                <span className="label">{key}</span>
                <input className="input" value={form[key]}
                  onChange={(e) => setForm(
                    { ...form, [key]: e.target.value })} />
              </label>
            ))}
          <label>
            <span className="label">Palette</span>
            <select className="input" value={form.palette}
              onChange={(e) => setForm(
                { ...form, palette: e.target.value })}>
              {Object.entries(palettes).map(([name, colors]) => (
                <option key={name} value={name}>
                  {name} ({colors[0]})
                </option>
              ))}
            </select>
          </label>
          <label>
            <span className="label">Aesthetic</span>
            <select className="input" value={form.aesthetic}
              onChange={(e) => setForm(
                { ...form, aesthetic: e.target.value })}>
              {["minimal", "bold", "elegant", "playful", "corporate",
                "luxury", "rustic", "tech"].map((a) => (
                <option key={a} value={a}>{a}</option>
              ))}
            </select>
          </label>
          <label>
            <span className="label">Values</span>
            <input className="input" value={form.values}
              onChange={(e) => setForm(
                { ...form, values: e.target.value })} />
          </label>
          <label>
            <span className="label">Products</span>
            <input className="input" value={form.products}
              onChange={(e) => setForm(
                { ...form, products: e.target.value })} />
          </label>
        </div>
        <div className="mt-2">
          <Swatches colors={palettes[form.palette] ?? []} />
        </div>
        <button className="btn-primary mt-3" disabled={readOnly || busy}
          onClick={() => act(async () => {
            const r = await marketing.scratch({
              ...form,
              values: form.values.split(",").map((s) => s.trim())
                .filter(Boolean),
              products: form.products.split(",").map((s) => s.trim())
                .filter(Boolean),
            });
            select(r.dna.id);
            return `${r.dna.name} DNA created.`;
          })}>Create DNA</button>
        <div className="mt-4">
          <span className="label">
            Or upload a document / photo to seed the DNA
          </span>
          <input type="file" accept=".txt,.md,.html,image/*"
            onChange={(e) => {
              const file = e.target.files?.[0];
              if (!file) return;
              void act(async () => {
                const isImage = file.type.startsWith("image/");
                const r = await marketing.upload({
                  name: form.name || file.name.replace(/\.[^.]+$/, ""),
                  ...(isImage
                    ? { photo_base64: await fileToBase64(file) }
                    : { document_text: await file.text() }),
                });
                select(r.dna.id);
                return `DNA seeded from ${file.name}.`;
              });
            }} />
        </div>
      </section>

      <section>
        <h2 className="section-title">
          Sample businesses (fictional templates)
        </h2>
        <div className="grid gap-3 md:grid-cols-2">
          {templates.map((t, i) => (
            <div key={i} className="card">
              <strong>{String(t.name)}</strong>
              <div className="text-sm">{String(t.tagline)}</div>
              <div className="text-xs text-gray-500">
                {String(t.industry)} · {String(t.aesthetic)}
              </div>
              <button className="btn-ghost mt-2"
                disabled={readOnly || busy}
                onClick={() => act(async () => {
                  const r = await marketing.useTemplate(i);
                  select(r.dna.id);
                  return `${r.dna.name} DNA loaded — edit it to ` +
                    "make it yours.";
                })}>Use template</button>
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}

function AssetCard({ campaign, asset, busy, readOnly, act }: {
  campaign: Campaign; asset: Asset; busy: boolean;
  readOnly?: boolean; act: Act;
}) {
  const [edit, setEdit] = useState<Record<string, string>>({});
  const d = asset.design;
  const ratio = asset.width / asset.height;
  return (
    <div className="card">
      <div className="flex items-center justify-between text-sm">
        <strong>{asset.label}</strong>
        <span className="text-gray-500">
          {asset.width}×{asset.height}
        </span>
      </div>
      <div className="relative mt-2 overflow-hidden rounded"
        style={{
          aspectRatio: String(ratio),
          background: `linear-gradient(180deg, ${edit.bg ?? d.bg}, ${edit.bg ?? d.bg}cc)`,
          color: d.fg, fontFamily: d.font,
        }}>
        <div className="absolute rounded-full opacity-50"
          style={{
            width: "45%", paddingTop: "45%", right: "-10%",
            top: "-15%", background: edit.accent ?? d.accent,
          }} />
        <div className="relative p-4">
          <div className="text-xs font-bold"
            style={{ color: edit.accent ?? d.accent }}>{d.brand}</div>
          <div className="mt-6 text-xl font-extrabold leading-tight">
            {edit.headline ?? asset.headline}
          </div>
          <div className="mt-1 text-sm">
            {edit.sub ?? asset.sub}
          </div>
          <div className="mt-3 text-sm font-bold"
            style={{ color: edit.accent ?? d.accent }}>
            {edit.cta ?? asset.cta}
          </div>
        </div>
        <div className="absolute bottom-0 left-0 right-0"
          style={{ height: 8, background: edit.accent ?? d.accent }} />
      </div>
      <p className="mt-2 whitespace-pre-wrap text-sm">{asset.copy}</p>
      <p className="text-xs text-sky-700">
        {asset.hashtags.join(" ")}
      </p>
      <p className="text-xs text-gray-500">
        SEO: {asset.seo_keywords.filter(Boolean).join(", ")}
      </p>
      <details className="mt-2">
        <summary className="cursor-pointer text-sm font-medium">
          Edit design
        </summary>
        <div className="mt-2 space-y-2">
          {(["headline", "sub", "cta"] as const).map((key) => (
            <input key={key} className="input" placeholder={key}
              value={edit[key] ?? asset[key]}
              onChange={(e) => setEdit(
                { ...edit, [key]: e.target.value })} />
          ))}
          <div className="flex items-center gap-3 text-sm">
            <label>Background{" "}
              <input type="color" value={edit.bg ?? d.bg}
                onChange={(e) => setEdit(
                  { ...edit, bg: e.target.value })} /></label>
            <label>Accent{" "}
              <input type="color" value={edit.accent ?? d.accent}
                onChange={(e) => setEdit(
                  { ...edit, accent: e.target.value })} /></label>
          </div>
          <button className="btn-primary" disabled={readOnly || busy}
            onClick={() => act(async () => {
              await marketing.updateAsset(campaign.id, asset.id, {
                headline: edit.headline ?? asset.headline,
                sub: edit.sub ?? asset.sub,
                cta: edit.cta ?? asset.cta,
                design: { bg: edit.bg ?? d.bg,
                          accent: edit.accent ?? d.accent },
              });
              setEdit({});
              return "Design saved.";
            })}>Save design</button>
        </div>
      </details>
      <div className="mt-2 flex flex-wrap gap-2">
        <button className="btn-ghost" disabled={busy}
          onClick={() => act(async () => {
            const r = await marketing.assetPng(campaign.id, asset.id);
            downloadBase64(r.filename, r.png_base64, "image/png");
            return `Downloaded ${r.filename}.`;
          })}>Download PNG</button>
        <button className="btn-ghost" disabled={busy}
          onClick={() => act(async () => {
            const r = await marketing.assetSvg(campaign.id, asset.id);
            download(r.filename, r.svg, "image/svg+xml");
            return `Downloaded ${r.filename}.`;
          })}>Download SVG</button>
        <button className="btn-ghost" disabled={readOnly || busy}
          onClick={() => act(async () => {
            await marketing.assetToLibrary(campaign.id, asset.id);
            return "Saved to Library → Images.";
          })}>Save to Library</button>
      </div>
    </div>
  );
}

function CampaignsTab({ dna, campaigns, busy, readOnly, act }: {
  dna: Dna | null; campaigns: Campaign[]; busy: boolean;
  readOnly?: boolean; act: Act;
}) {
  const [goal, setGoal] = useState("");
  const [when, setWhen] = useState("");
  if (!dna) {
    return <p className="text-sm">Create a Business DNA first.</p>;
  }
  return (
    <div className="space-y-4">
      <section className="card">
        <h2 className="section-title">New campaign for {dna.name}</h2>
        <div className="flex flex-wrap gap-2">
          <input className="input" style={{ flex: 1, minWidth: 280 }}
            placeholder="Goal in plain words — e.g. Fill weekday appointments"
            value={goal} onChange={(e) => setGoal(e.target.value)} />
          <button className="btn-primary" disabled={readOnly || busy}
            onClick={() => act(async () => {
              const r = await marketing.createCampaign(dna.id, goal);
              setGoal("");
              return `Campaign created with ` +
                `${r.campaign.assets.length} assets` +
                `${r.campaign.ai_used ? " (model copy)" : ""}.`;
            })}>Generate campaign</button>
        </div>
      </section>
      {campaigns.filter((c) => c.dna_id === dna.id).map((campaign) => (
        <section key={campaign.id}>
          <h2 className="section-title">{campaign.goal}</h2>
          <p className="mb-3 text-sm text-gray-600">
            {campaign.brief} · {campaign.status}
          </p>
          <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
            {campaign.assets.map((asset) => (
              <AssetCard key={asset.id} campaign={campaign}
                asset={asset} busy={busy} readOnly={readOnly}
                act={act} />
            ))}
          </div>
          <div className="mt-3 flex flex-wrap items-center gap-2">
            <input type="datetime-local" className="input"
              style={{ width: "auto" }} value={when}
              onChange={(e) => setWhen(e.target.value)} />
            <button className="btn-ghost" disabled={readOnly || busy}
              onClick={() => act(async () => {
                await marketing.schedule(campaign.id,
                  new Date(when).toISOString());
                return "Posting reminder set — see Reminders/Calendar.";
              })}>Schedule posting reminder</button>
          </div>
        </section>
      ))}
    </div>
  );
}

function PhotoshootTab({ dna, busy, readOnly, act }: {
  dna: Dna | null; busy: boolean; readOnly?: boolean; act: Act;
}) {
  const [photo, setPhoto] = useState("");
  const [style, setStyle] = useState(
    "clean studio background, soft light");
  const [provider, setProvider] = useState("none");
  const [apiKey, setApiKey] = useState("");
  const [result, setResult] = useState<{
    method: string; honest_label: string; before: string;
    variations: string[] } | null>(null);
  return (
    <div className="space-y-4">
      <section className="card">
        <h2 className="section-title">Product photoshoot</h2>
        <p className="text-sm text-gray-500">
          With your OpenAI/Gemini image key: AI variations. Without:
          local studio-background enhancement, honestly labelled.
        </p>
        <div className="mt-3 space-y-2">
          <input type="file" accept="image/*"
            onChange={(e) => {
              const file = e.target.files?.[0];
              if (file) void fileToBase64(file).then(setPhoto);
            }} />
          <input className="input" value={style}
            onChange={(e) => setStyle(e.target.value)}
            placeholder="Style — e.g. lifestyle kitchen scene" />
          <div className="flex flex-wrap gap-2">
            <select className="input" style={{ width: "auto" }}
              value={provider}
              onChange={(e) => setProvider(e.target.value)}>
              <option value="none">Local enhancement (free)</option>
              <option value="openai">OpenAI image (your key)</option>
              <option value="gemini">Gemini image (your key)</option>
            </select>
            {provider !== "none" && (
              <input className="input" style={{ width: 280 }}
                type="password" placeholder="API key (secret store)"
                value={apiKey}
                onChange={(e) => setApiKey(e.target.value)} />
            )}
            <button className="btn-primary"
              disabled={readOnly || busy || !photo}
              onClick={() => act(async () => {
                const r = await marketing.photoshoot({
                  dna_id: dna?.id, photo_base64: photo, style,
                  provider,
                  ...(provider === "openai" && apiKey
                    ? { openai_api_key: apiKey } : {}),
                  ...(provider === "gemini" && apiKey
                    ? { gemini_api_key: apiKey } : {}),
                });
                setResult(r); setApiKey("");
                return r.honest_label;
              })}>Create variations</button>
          </div>
        </div>
      </section>
      {result && (
        <section>
          <h2 className="section-title">
            Before / after · {result.method}
          </h2>
          <p className="mb-2 text-sm text-gray-500">
            {result.honest_label}
          </p>
          <div className="grid gap-3 md:grid-cols-3">
            <figure>
              <img src={result.before} alt="Before"
                className="w-full rounded" />
              <figcaption className="text-xs">Before</figcaption>
            </figure>
            {result.variations.map((src, i) => (
              <figure key={i}>
                <img src={src} alt={`Variation ${i + 1}`}
                  className="w-full rounded" />
                <figcaption className="text-xs">
                  Variation {i + 1}{" "}
                  <button className="underline"
                    onClick={() => downloadBase64(
                      `photoshoot-${i + 1}.png`,
                      src.split(",")[1] ?? "", "image/png")}>
                    download
                  </button>
                </figcaption>
              </figure>
            ))}
          </div>
        </section>
      )}
    </div>
  );
}

function VideoTab({ dna, busy, readOnly, act }: {
  dna: Dna | null; busy: boolean; readOnly?: boolean; act: Act;
}) {
  const [photos, setPhotos] = useState<string[]>([]);
  const [scenes, setScenes] = useState("");
  const [music, setMusic] = useState("");
  const [video, setVideo] = useState("");
  const [footage, setFootage] = useState("");
  const [segments, setSegments] = useState("0-5, 12-18");
  return (
    <div className="space-y-4">
      <section className="card">
        <h2 className="section-title">
          Photos → vertical promo (9:16)
        </h2>
        <div className="space-y-2">
          <input type="file" accept="image/*" multiple
            onChange={(e) => {
              const files = [...(e.target.files ?? [])];
              void Promise.all(files.map(fileToBase64))
                .then(setPhotos);
            }} />
          <textarea className="input" rows={3} value={scenes}
            placeholder={"One caption per line\nWebsites that sell\nIT that works"}
            onChange={(e) => setScenes(e.target.value)} />
          <label className="block text-sm">
            Music file (optional, your own){" "}
            <input type="file" accept="audio/*"
              onChange={(e) => {
                const file = e.target.files?.[0];
                if (file) void fileToBase64(file).then(setMusic);
              }} />
          </label>
          <div className="flex flex-wrap gap-2">
            <button className="btn-primary"
              disabled={readOnly || busy || photos.length === 0}
              onClick={() => act(async () => {
                const r = await marketing.promo({
                  dna_id: dna?.id, photos_base64: photos,
                  scenes: scenes.split("\n").filter(Boolean),
                  music_base64: music,
                  create_videokit_project: true,
                });
                if (r.video_base64) {
                  setVideo(`data:video/mp4;base64,${r.video_base64}`);
                }
                return `Promo ready (${r.scenes} scenes). ${r.music}`;
              })}>Create promo video</button>
            <button className="btn-ghost"
              disabled={readOnly || busy || photos.length === 0}
              onClick={() => act(async () => {
                const r = await marketing.loop(
                  { photo_base64: photos[0], seconds: 4 });
                if (r.video_base64) {
                  setVideo(`data:video/mp4;base64,${r.video_base64}`);
                }
                return "Looping animation ready.";
              })}>Looping animation from first photo</button>
          </div>
        </div>
      </section>
      <section className="card">
        <h2 className="section-title">Highlight reel from footage</h2>
        <div className="space-y-2">
          <input type="file" accept="video/*"
            onChange={(e) => {
              const file = e.target.files?.[0];
              if (file) void fileToBase64(file).then(setFootage);
            }} />
          <input className="input" value={segments}
            placeholder="Segments in seconds — 0-5, 12-18"
            onChange={(e) => setSegments(e.target.value)} />
          <button className="btn-primary"
            disabled={readOnly || busy || !footage}
            onClick={() => act(async () => {
              const parsed = segments.split(",").map((part) => {
                const [start, end] = part.split("-").map(Number);
                return { start: start || 0, end: end || 5 };
              });
              const r = await marketing.reel(
                { video_base64: footage, segments: parsed });
              if (r.video_base64) {
                setVideo(`data:video/mp4;base64,${r.video_base64}`);
              }
              return "Highlight reel ready.";
            })}>Create highlight reel</button>
        </div>
      </section>
      {video && (
        <video src={video} controls className="max-h-[70vh] rounded" />
      )}
    </div>
  );
}

function BrandTab({ dna, busy, act }: {
  dna: Dna | null; busy: boolean; act: Act;
}) {
  const [preview, setPreview] = useState("");
  if (!dna) return <p className="text-sm">Create a Business DNA first.</p>;
  return (
    <div className="space-y-4">
      <section className="card">
        <h2 className="section-title">Website &amp; Brand Book</h2>
        <p className="text-sm text-gray-500">
          Generated from {dna.name}&apos;s DNA ({dna.completeness}%
          complete).
        </p>
        <div className="mt-3 flex flex-wrap gap-2">
          <button className="btn-primary" disabled={busy}
            onClick={() => act(async () => {
              const r = await marketing.website(dna.id);
              setPreview(r.html);
              download(r.filename, r.html, "text/html");
              return "Landing page downloaded (index.html).";
            })}>Generate website</button>
          <button className="btn-ghost" disabled={busy}
            onClick={() => act(async () => {
              const r = await marketing.brandBook(dna.id);
              setPreview(r.html);
              download(r.filename, r.html, "text/html");
              if (r.pdf_base64) {
                downloadBase64("brand-book.pdf", r.pdf_base64,
                  "application/pdf");
              }
              return `Brand book downloaded.${r.pdf_note
                ? " " + r.pdf_note : ""}`;
            })}>Generate brand book</button>
        </div>
      </section>
      {preview && (
        <iframe title="Preview" srcDoc={preview}
          className="h-[70vh] w-full rounded border" />
      )}
    </div>
  );
}
