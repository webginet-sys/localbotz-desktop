/**
 * Service model settings client (Settings > Service model).
 *
 * Main / Flash / Acceptance / Memory embedding roles plus advanced
 * per-task overrides. Config + routing live in the sidecar
 * (sidecar/service_models.py); this module builds the model catalog
 * from configured hub providers (+ their live model lists) and
 * local Ollama models, and mirrors the vision/embedding heuristics
 * so the Acceptance picker lists vision models only.
 */
import { request, sidecar } from "./sidecar";
import { getHubInfo, hub } from "./hub";

export type ServiceRole = "main" | "flash" | "acceptance" | "embedding";
export type OverrideMode =
  | "follow-main"
  | "follow-flash"
  | "off"
  | "specific";

export interface TaskOverride {
  mode: OverrideMode;
  model?: string;
}

export interface ServiceModelConfig {
  main: string;
  flash: string;
  acceptance: string;
  embedding: string;
  overrides: Record<string, TaskOverride>;
}

export interface ServiceTask {
  id: string;
  label: string;
  role: "main" | "flash";
}

export interface ServiceModelState {
  config: ServiceModelConfig;
  roles: { id: ServiceRole; label: string; hint: string; alias: string }[];
  tasks: ServiceTask[];
  resolved: Record<
    string,
    { enabled: boolean; model: string; role: string; source: string }
  >;
  advanced: Record<string, string>;
  cost_notes: Record<string, string>;
  hub?: { applied: string[]; errors: string[] };
}

export interface CatalogEntry {
  /** Route value: hub alias or "<providerId>:<model>". */
  value: string;
  label: string;
  provider: string;
  providerType: string;
}

export const HUB_ALIAS_VALUES = [
  "hub-cheap",
  "hub-fast",
  "hub-quality",
  "hub-acceptance",
  "hub-embedding",
];

const VISION_HINTS = [
  "vision", "vl", "gpt-4o", "gpt-4.1", "gpt-5", "gemini", "claude",
  "llava", "moondream", "qwen2-vl", "qwen2.5-vl", "qwen3-vl",
  "pixtral", "llama-3.2-vision", "llama-4", "minicpm-v", "internvl",
  "glm-4v", "kimi-vl", "mllama", "bakllava", "cogvlm",
  "deepseek-vl", "grok-4", "grok-2-vision",
];
const EMBEDDING_HINTS = [
  "embedding", "embed", "text-embedding", "voyage", "bge-", "e5-",
  "nomic-embed", "mxbai-embed", "all-minilm", "gte-",
  "jina-embeddings", "snowflake-arctic-embed",
];
const VISION_EXCLUDES = [
  "embedding", "embed", "whisper", "tts", "dall-e", "imagen",
  "stable-diffusion",
];

export function modelName(value: string): string {
  if (HUB_ALIAS_VALUES.includes(value) || !value.includes(":"))
    return value;
  return value.split(":").slice(1).join(":");
}

export function isVisionModel(value: string): boolean {
  if (!value) return false;
  if (HUB_ALIAS_VALUES.includes(value)) return true;
  const name = modelName(value).toLowerCase();
  if (VISION_EXCLUDES.some((h) => name.includes(h))) return false;
  return VISION_HINTS.some((h) => name.includes(h));
}

export function isEmbeddingModel(value: string): boolean {
  if (!value) return false;
  if (value === "hub-embedding") return true;
  const name = modelName(value).toLowerCase();
  return EMBEDDING_HINTS.some((h) => name.includes(h));
}

export function filterForRole(
  catalog: CatalogEntry[],
  role: ServiceRole,
): CatalogEntry[] {
  return catalog.filter((entry) => {
    if (role === "acceptance") return isVisionModel(entry.value);
    if (role === "embedding") return isEmbeddingModel(entry.value);
    return (
      !isEmbeddingModel(entry.value) ||
      HUB_ALIAS_VALUES.includes(entry.value)
    );
  });
}

const RECOMMEND_HINTS: Record<ServiceRole, string[]> = {
  main: ["opus", "gpt-5", "pro", "sonnet", "large", "70b", "32b", "max", "ultra"],
  flash: ["flash", "mini", "haiku", "luna", "nano", "small", "lite", "fast", "8b", "4b"],
  acceptance: ["flash", "mini", "haiku", "vision", "vl", "gemini", "gpt-4o", "claude"],
  embedding: ["text-embedding-3-small", "voyage", "nomic", "bge", "embedding"],
};

/** System-recommended pick for a role from the live catalog. */
export function recommend(
  catalog: CatalogEntry[],
  role: ServiceRole,
): string {
  const candidates = filterForRole(catalog, role);
  const concrete = candidates.filter(
    (c) => !HUB_ALIAS_VALUES.includes(c.value),
  );
  const pool = concrete.length ? concrete : candidates;
  if (!pool.length) return "";
  const hints = RECOMMEND_HINTS[role];
  const score = (value: string) => {
    const name = modelName(value).toLowerCase();
    return hints.reduce(
      (sum, hint, i) => sum + (name.includes(hint) ? 10 - i : 0),
      0,
    );
  };
  return [...pool].sort((a, b) => score(b.value) - score(a.value))[0]
    .value;
}

async function providerModels(providerId: string): Promise<string[]> {
  const info = await getHubInfo();
  const res = await fetch(
    `${info.url}/api/admin/providers/${encodeURIComponent(providerId)}/models`,
    {
      headers: info.token
        ? { Authorization: `Bearer ${info.token}` }
        : {},
    },
  );
  if (!res.ok) return [];
  const data = (await res.json().catch(() => ({}))) as {
    models?: unknown;
  };
  return Array.isArray(data.models)
    ? data.models.filter((m): m is string => typeof m === "string")
    : [];
}

/**
 * Catalog = hub aliases + every enabled hub provider's live model
 * list + local Ollama models (as ollama-provider routes when an
 * Ollama hub provider exists, else listed for reference under the
 * first local provider). Failures degrade to aliases only.
 */
export async function loadCatalog(): Promise<CatalogEntry[]> {
  const entries: CatalogEntry[] = HUB_ALIAS_VALUES.map((alias) => ({
    value: alias,
    label: alias,
    provider: "Creator Hub alias",
    providerType: "alias",
  }));
  let providers: Awaited<ReturnType<typeof hub.providers>>["providers"] =
    [];
  try {
    providers = (await hub.providers()).providers.filter(
      (p) => p.enabled,
    );
  } catch {
    providers = [];
  }
  const lists = await Promise.all(
    providers.map(async (p) => ({
      provider: p,
      models: await providerModels(p.id).catch(() => [] as string[]),
    })),
  );
  for (const { provider, models } of lists) {
    for (const model of models) {
      entries.push({
        value: `${provider.id}:${model}`,
        label: model,
        provider: provider.name,
        providerType: provider.type,
      });
    }
  }
  // Local Ollama models not already covered by a hub provider list.
  try {
    const ollama = await sidecar.ollamaModels();
    const ollamaProvider = providers.find((p) => p.type === "ollama");
    if (ollamaProvider) {
      const known = new Set(entries.map((e) => e.value));
      for (const m of ollama.models || []) {
        const value = `${ollamaProvider.id}:${m.name}`;
        if (!known.has(value)) {
          entries.push({
            value,
            label: m.name,
            provider: `${ollamaProvider.name} (local)`,
            providerType: "ollama",
          });
        }
      }
    }
  } catch {
    /* Ollama not running — catalog stays hub-only. */
  }
  return entries;
}

export const serviceModels = {
  get: () => request<ServiceModelState>("GET", "/service-models"),
  save: (config: ServiceModelConfig) =>
    request<ServiceModelState>("POST", "/service-models", { config }),
  verify: (goal: string, evidence: string, screenshot?: string) =>
    request<{
      verdict: "pass" | "fail" | "uncertain" | "skipped";
      reasons: string[];
      model: string;
      screenshot_checked?: boolean;
    }>("POST", "/service-models/verify", { goal, evidence, screenshot }),
};
