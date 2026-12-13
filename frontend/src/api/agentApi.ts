import type {
  AgentConversation,
  AgentOperationPlan,
  AgentRun,
  AgentScope,
  OrganizationProposal,
  OrganizationProposalKind,
  OrganizationRun,
  OrganizationRunOptions
} from "../types";
import type { AgentRunStatusResponse, OrganizationPreviewResponse, OrganizationProposalPage } from "./generated";
import type { ApiContext } from "./context";

export function createAgentApi(context: ApiContext) {
  const { request, appendAccessToken, getApiBase } = context;

  return {
    listAgentConversations: () =>
      request<AgentConversation[]>("/agent/conversations"),

    createAgentConversation: (payload: { title?: string; scope: AgentScope }) =>
      request<AgentConversation>("/agent/conversations", {
        method: "POST",
        body: JSON.stringify(payload)
      }),

    getAgentConversation: (id: number) =>
      request<AgentConversation>(`/agent/conversations/${id}`),

    updateAgentConversation: (
      id: number,
      payload: { title?: string; scope?: AgentScope }
    ) => request<AgentConversation>(`/agent/conversations/${id}`, {
      method: "PATCH",
      body: JSON.stringify(payload)
    }),

    deleteAgentConversation: (id: number) =>
      request<{ ok: boolean }>(`/agent/conversations/${id}`, { method: "DELETE" }),

    createAgentRun: (conversationId: number, content: string) =>
      request<AgentRun>(`/agent/conversations/${conversationId}/runs`, {
        method: "POST",
        body: JSON.stringify({ content })
      }),

    getAgentRun: (id: number) => request<AgentRun>(`/agent/runs/${id}`),

    getAgentRunStatus: (id: number) => request<AgentRunStatusResponse>(`/agent/runs/${id}/status`),

    cancelAgentRun: (id: number) =>
      request<AgentRun>(`/agent/runs/${id}/cancel`, { method: "POST" }),

    approveAgentOperationPlan: (id: number, fingerprint: string) =>
      request<AgentOperationPlan>(`/agent/operation-plans/${id}/approve`, {
        method: "POST",
        body: JSON.stringify({ fingerprint })
      }),

    rejectAgentOperationPlan: (id: number) =>
      request<AgentOperationPlan>(`/agent/operation-plans/${id}/reject`, {
        method: "POST"
      }),

    listOrganizationRuns: (offset = 0) =>
      request<OrganizationRun[]>(offset ? `/organization-runs?offset=${offset}` : "/organization-runs"),

    previewOrganizationRun: (scope: AgentScope, options: OrganizationRunOptions) =>
      request<OrganizationPreviewResponse>("/organization-runs/preview", {
        method: "POST",
        body: JSON.stringify({ scope, options })
      }),

    previewOrganizationRetry: (id: number) =>
      request<OrganizationPreviewResponse>(`/organization-runs/${id}/retry-preview`),

    deleteOrganizationRun: (id: number) =>
      request<{ ok: boolean }>(`/organization-runs/${id}?confirm=true`, { method: "DELETE" }),

    createOrganizationRun: (scope: AgentScope, options: OrganizationRunOptions, preview_fingerprint: string) =>
      request<OrganizationRun>("/organization-runs?overview=true", {
        method: "POST",
        body: JSON.stringify({ scope, options, preview_fingerprint })
      }),

    getOrganizationRun: (id: number) =>
      request<OrganizationRun>(`/organization-runs/${id}?overview=true`),

    getOrganizationRunStatus: (id: number) =>
      request<OrganizationRun>(`/organization-runs/${id}/status`),

    listOrganizationProposals: (id: number, offset: number) =>
      request<Omit<OrganizationProposalPage, "items"> & { items: OrganizationProposal[] }>(
        `/organization-runs/${id}/proposals?limit=50&offset=${offset}`
      ),

    cancelOrganizationRun: (id: number) =>
      request<OrganizationRun>(`/organization-runs/${id}/cancel?overview=true`, { method: "POST" }),

    retryOrganizationRun: (id: number, fingerprint: string) =>
      request<OrganizationRun>(`/organization-runs/${id}/retry?overview=true&fingerprint=${fingerprint}`, { method: "POST" }),

    decideOrganizationProposal: (
      id: number,
      decision: "accepted" | "rejected" | "skipped",
      editedValue?: unknown,
      note?: string
    ) => request<OrganizationProposal>(`/organization-proposals/${id}`, {
      method: "PATCH",
      body: JSON.stringify({ decision, edited_value: editedValue, note })
    }),

    applyOrganizationRun: (id: number, categories: OrganizationProposalKind[]) =>
      request<OrganizationRun>(`/organization-runs/${id}/apply?overview=true`, {
        method: "POST",
        body: JSON.stringify({ categories })
      }),

    agentConversationExportUrl: (id: number) =>
      appendAccessToken(`${getApiBase()}/agent/conversations/${id}/export`)
  };
}
