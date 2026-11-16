/**
 * Client for the Library endpoints (connectors + messaging + plan).
 * All calls go through the exported `request` from ./sidecar.
 */
import { request } from "./sidecar";

export interface ConnectorField {
  key: string;
  label: string;
  secret: boolean;
  optional?: boolean;
}

export interface Connector {
  name: string;
  label: string;
  category: string;
  note: string;
  fields: ConnectorField[];
  status: "Not connected" | "Saved, not checked" | "Connected";
  checked: boolean;
  has_config: boolean;
  config: Record<string, string>;
  checked_at: number;
  error?: string;
}

export interface MessagingService {
  name: string;
  label: string;
  needs: string;
  fields: ConnectorField[];
  state: "disabled" | "connected" | "pending_restart" | "saved";
  status: string;
  has_config: boolean;
  config: Record<string, string>;
  detail: string;
  error?: string;
  note?: string;
}

export interface MessagingState {
  enabled: boolean;
  allow_unattended: boolean;
  folder: string;
  deliver_to_bot: string;
  services: Record<string, MessagingService>;
  approved_chats: string[];
}

export interface LibraryPlan {
  plan: string;
  features: string[];
  messaging: boolean;
  mcp_servers: number | null;
  read_only: boolean;
  reason: string;
}

export const library = {
  plan: () => request<LibraryPlan>("GET", "/library/plan"),

  listConnectors: () =>
    request<{ connectors: Connector[] }>("GET", "/library/connectors"),
  saveConnector: (name: string, config: Record<string, string>) =>
    request<Connector>("POST", "/library/connectors", { name, config }),
  testConnector: (name: string) =>
    request<Connector>("POST", `/library/connectors/${encodeURIComponent(name)}/test`),
  deleteConnector: (name: string) =>
    request<{ ok: boolean }>("DELETE", `/library/connectors/${encodeURIComponent(name)}`),

  getMessaging: () => request<MessagingState>("GET", "/library/messaging"),
  updateMessaging: (body: Partial<MessagingState> & {
    approved_add?: string;
    approved_remove?: string;
  }) => request<MessagingState>("PUT", "/library/messaging", body),
  connectService: (svc: string, config: Record<string, string>) =>
    request<MessagingService>("POST", `/library/messaging/${encodeURIComponent(svc)}/connect`, { config }),
  disconnectService: (svc: string) =>
    request<MessagingService>("POST", `/library/messaging/${encodeURIComponent(svc)}/disconnect`),
  testService: (svc: string) =>
    request<MessagingService>("POST", `/library/messaging/${encodeURIComponent(svc)}/test`),
};
