/**
 * Client for LocalBotz Marketing Studio: Business DNA from a
 * website scan / guided choices / uploads, on-brand campaign
 * assets, photoshoot variations, promo video, website + brand
 * book generators and fictional sample templates.
 */
import { request } from "./sidecar";

export interface Dna {
  id: string; name: string; tagline: string; industry: string;
  audience: string; description: string; website: string;
  colors: string[]; palette: string; fonts: string[]; tone: string;
  values: string[]; aesthetic: string; products: string[];
  images: string[]; logo_url: string; source: string;
  completeness: number;
}

export interface Asset {
  id: string; kind: string; label: string; width: number;
  height: number; aspect: string; headline: string; sub: string;
  cta: string; copy: string; hashtags: string[];
  seo_keywords: string[];
  design: { width: number; height: number; headline: string;
    sub: string; cta: string; brand: string; bg: string; fg: string;
    accent: string; font: string };
}

export interface Campaign {
  id: string; dna_id: string; goal: string; brief: string;
  assets: Asset[]; ai_used: boolean; status: string;
}

const get = <T,>(path: string) => request<T>("GET", path);
const post = <T,>(path: string, body: unknown = {}) =>
  request<T>("POST", path, body);

export const marketing = {
  dnaList: () => get<{ dna: Dna[];
    choices: { palettes: Record<string, string[]> } }>(
    "/marketing/dna"),
  saveDna: (data: Record<string, unknown>) =>
    post<{ dna: Dna }>("/marketing/dna", data),
  deleteDna: (id: string) =>
    post<{ ok: boolean }>("/marketing/dna/delete", { id }),
  scan: (url: string) =>
    post<{ dna: Dna; note: string }>("/marketing/dna/scan", { url }),
  scratch: (data: Record<string, unknown>) =>
    post<{ dna: Dna }>("/marketing/dna/scratch", data),
  upload: (data: Record<string, unknown>) =>
    post<{ dna: Dna }>("/marketing/dna/upload", data),
  templates: () => get<{ templates: Record<string, unknown>[] }>(
    "/marketing/templates"),
  useTemplate: (index: number) =>
    post<{ dna: Dna }>("/marketing/templates/use", { index }),

  campaigns: () => get<{ campaigns: Campaign[] }>(
    "/marketing/campaigns"),
  createCampaign: (dnaId: string, goal: string) =>
    post<{ campaign: Campaign }>("/marketing/campaigns",
      { dna_id: dnaId, goal }),
  updateAsset: (campaignId: string, assetId: string,
                data: Record<string, unknown>) =>
    post<{ asset: Asset }>("/marketing/campaigns/asset/update",
      { campaign_id: campaignId, asset_id: assetId, ...data }),
  assetPng: (campaignId: string, assetId: string) =>
    post<{ filename: string; png_base64: string }>(
      "/marketing/campaigns/asset/png",
      { campaign_id: campaignId, asset_id: assetId }),
  assetSvg: (campaignId: string, assetId: string) =>
    post<{ filename: string; svg: string }>(
      "/marketing/campaigns/asset/svg",
      { campaign_id: campaignId, asset_id: assetId }),
  assetToLibrary: (campaignId: string, assetId: string) =>
    post<{ item: unknown }>("/marketing/campaigns/asset/library",
      { campaign_id: campaignId, asset_id: assetId }),
  schedule: (campaignId: string, when: string) =>
    post<{ campaign: Campaign }>("/marketing/campaigns/schedule",
      { campaign_id: campaignId, when }),

  photoshoot: (data: Record<string, unknown>) =>
    post<{ method: string; honest_label: string; before: string;
           variations: string[] }>("/marketing/photoshoot", data),
  promo: (data: Record<string, unknown>) =>
    post<{ filename: string; video_base64: string; music: string;
           scenes: number }>("/marketing/video/promo", data),
  reel: (data: Record<string, unknown>) =>
    post<{ filename: string; video_base64: string }>(
      "/marketing/video/reel", data),
  loop: (data: Record<string, unknown>) =>
    post<{ filename: string; video_base64: string }>(
      "/marketing/video/loop", data),
  website: (dnaId: string) =>
    post<{ filename: string; html: string }>("/marketing/website",
      { dna_id: dnaId }),
  brandBook: (dnaId: string) =>
    post<{ filename: string; html: string; pdf_base64: string;
           pdf_note: string }>("/marketing/brand-book",
      { dna_id: dnaId }),
};

export function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result ?? ""));
    reader.onerror = () => reject(new Error("Could not read file"));
    reader.readAsDataURL(file);
  });
}

export function download(name: string, content: string | Blob,
                         type = "text/plain") {
  const blob = content instanceof Blob
    ? content : new Blob([content], { type });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url; a.download = name; a.click();
  URL.revokeObjectURL(url);
}

export function downloadBase64(name: string, base64: string,
                               type: string) {
  const bytes = Uint8Array.from(atob(base64),
    (c) => c.charCodeAt(0));
  download(name, new Blob([bytes], { type }));
}
