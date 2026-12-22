/**
 * Client for the LocalBotz user profile (Settings > Profile).
 * The profile feeds the Home greeting, quotation contact email,
 * the Marketplace creator profile and interest-based
 * personalisation. Passwords are hashed in the sidecar (scrypt);
 * connected Google/GitHub/Microsoft accounts use official OAuth
 * with PKCE and keep only the verified identity.
 * Original Webginet Team implementation.
 */
import { request } from "./sidecar";

export interface InterestOption {
  id: string;
  label: string;
}

export interface ConnectedAccount {
  label: string;
  connected: boolean;
  email: string;
  name: string;
  connected_at: string;
  client_id_set: boolean;
  setup: string;
}

export interface Personalisation {
  feed_topics: string[];
  ideas_categories: string[];
  suggested_agent_departments: string[];
  home_suggestions: string[];
}

export interface UserProfile {
  fullname: string;
  username: string;
  email: string;
  interests: string[];
  interest_catalog: InterestOption[];
  avatar: {
    initial: string;
    color: string;
    colors: string[];
    data_uri: string;
  };
  password_set: boolean;
  password_updated_at: string;
  connected: Record<string, ConnectedAccount>;
  signin_methods: string[];
  redirect_uri: string;
  personalisation: Personalisation;
}

export interface ProfilePatch {
  fullname?: string;
  username?: string;
  email?: string;
  interests?: string[];
  avatar_color?: string;
}

/** Client-side mirror of the sidecar username rules, for instant
 * feedback. The sidecar re-validates on save. */
export function usernameProblems(username: string): string[] {
  const name = username.trim();
  const problems: string[] = [];
  if (!name) return problems; // empty = not set yet
  if (name.length < 3) problems.push("Use at least 3 characters.");
  if (name.length > 30) problems.push("Use at most 30 characters.");
  if (!/^[A-Za-z]/.test(name)) problems.push("Start with a letter.");
  if (!/^[A-Za-z0-9_.-]+$/.test(name)) {
    problems.push(
      "Use only letters, numbers, dots, dashes and underscores.",
    );
  }
  if (name.includes("..") || /[._-]$/.test(name)) {
    problems.push(
      "Do not end with a dot, dash or underscore, and avoid double dots.",
    );
  }
  return problems;
}

export function emailProblems(email: string): string[] {
  const value = email.trim();
  if (!value) return [];
  return /^[^@\s]+@[^@\s]+\.[^@\s]{2,}$/.test(value)
    ? []
    : ["That email address does not look valid."];
}

export const profileApi = {
  get: () => request<{ profile: UserProfile }>("GET", "/profile"),
  update: (patch: ProfilePatch) =>
    request<{ profile: UserProfile; synced?: Record<string, unknown> }>(
      "POST",
      "/profile",
      patch,
    ),
  setAvatar: (dataUri: string) =>
    request<{ profile: UserProfile }>("POST", "/profile/avatar", {
      data_uri: dataUri,
    }),
  removeAvatar: () =>
    request<{ profile: UserProfile }>(
      "POST",
      "/profile/avatar/remove",
      {},
    ),
  setPassword: (newPassword: string, currentPassword = "") =>
    request<{ profile: UserProfile }>("POST", "/profile/password", {
      new_password: newPassword,
      confirm_password: newPassword,
      current_password: currentPassword,
    }),
  removePassword: (currentPassword: string) =>
    request<{ profile: UserProfile }>("POST", "/profile/password", {
      remove: true,
      current_password: currentPassword,
    }),
  oauthStart: (provider: string, clientId = "") =>
    request<{
      provider: string;
      auth_url: string;
      state: string;
      redirect_uri: string;
      note: string;
    }>("POST", "/profile/oauth/start", {
      provider,
      client_id: clientId,
    }),
  oauthComplete: (provider: string, code: string, state = "") =>
    request<{ profile: UserProfile }>(
      "POST",
      "/profile/oauth/complete",
      { provider, code, state },
    ),
  disconnect: (provider: string) =>
    request<{ profile: UserProfile }>(
      "POST",
      "/profile/oauth/disconnect",
      { provider },
    ),
  personalisation: () =>
    request<{
      personalisation: Personalisation;
      profile: UserProfile;
    }>("GET", "/profile/personalisation"),
};
