import client from "./client";

/** Whether this server's MCP endpoint is on, and where it lives. */
export interface IntegrationStatus {
  enabled: boolean;
  resource_url: string | null;
  issuer: string | null;
}

/** One external client allowed to act for the signed-in author. */
export interface IntegrationGrant {
  id: string;
  label: string;
  issuer: string;
  subject: string;
  client_id: string | null;
  scopes: string[];
  created_at: string | null;
  last_used_at: string | null;
  revoked_at: string | null;
}

export const getIntegrationStatus = () =>
  client.get<IntegrationStatus>("/integrations/status").then((r) => r.data);

export const listIntegrationGrants = () =>
  client.get<IntegrationGrant[]>("/integrations").then((r) => r.data);

export const createIntegrationGrant = (body: { label: string; subject: string; client_id: string }) =>
  client.post<IntegrationGrant>("/integrations", body).then((r) => r.data);

/**
 * Switch a grant's optional permissions. Adding comments also needs the
 * client's token to carry the Typecast.Review role, which the operator assigns.
 */
export const setIntegrationScopes = (id: string, body: { comments_write: boolean }) =>
  client.patch<IntegrationGrant>(`/integrations/${id}`, body).then((r) => r.data);

export const revokeIntegrationGrant = (id: string) =>
  client.delete<IntegrationGrant>(`/integrations/${id}`).then((r) => r.data);
