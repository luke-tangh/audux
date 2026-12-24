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
import type {
  DeletionPreview, DeleteRequest, OrganizationDeletionPreview, AgentScopePreview, AgentConversationSummary, AgentRunCreate, AgentRunStatusResponse, OrganizationPreviewResponse,
  OrganizationFailurePage, OrganizationProposalDecision, OrganizationProposalPage
} from "./generated";
import type { ApiContext } from "./context";

export function createAgentApi(context: ApiContext) {
  const { request, appendAccessToken, getApiBase } = context;

  return {
    listAgentConversations: () =>
      request<AgentConversationSummary[]>("/agent/conversations"),

    previewAgentScope: (scope: AgentScope) =>
      request<AgentScopePreview>("/agent/scope-preview", { method: "POST", body: JSON.stringify(scope) }),

    createAgentConversation: (payload: { title?: string; scope: AgentScope; expected_scope_revision: string }) =>
      request<AgentConversation>("/agent/conversations", {
        method: "POST",
        body: JSON.stringify(payload)
      }),

    getAgentConversation: (id: number, before?: number) =>
      request<AgentConversation>(`/agent/conversations/${id}${before ? `?before_message_id=${before}` : ""}`),

    updateAgentConversation: (
      id: number,
      payload: { title: string } | { scope: AgentScope; expected_scope_revision: string; next_scope_revision: string }
    ) => request<AgentConversation>(`/agent/conversations/${id}`, {
      method: "PATCH",
      body: JSON.stringify(payload)
    }),

    previewAgentConversationDeletion: (id: number) =>
      request<DeletionPreview>(`/agent/conversations/${id}/deletion-preview`),

    deleteAgentConversation: (id: number, revision: string) =>
      request<{ ok: boolean }>(`/agent/conversations/${id}`, {
        method: "DELETE", body: JSON.stringify({ expected_revision: revision } satisfies DeleteRequest)
      }),

    createAgentRun: (conversationId: number, content: string, scopeRevision: string, confirmChange = false) =>
      request<AgentRun>(`/agent/conversations/${conversationId}/runs`, {
        method: "POST",
        body: JSON.stringify({
          content, expected_scope_revision: scopeRevision,
          ...(confirmChange ? { confirm_scope_change: true } : {})
        } satisfies AgentRunCreate)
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
      request<OrganizationPreviewResponse>(`/organization-runs/${id}/retry-preview`, { method: "POST" }),

    previewOrganizationDeletion: (id: number) =>
      request<OrganizationDeletionPreview>(`/organization-runs/${id}/deletion-preview`),
    deleteOrganizationRun: (id: number, expected_revision: string) =>
      request<{ ok: boolean }>(`/organization-runs/${id}?confirm=true`, {
        method: "DELETE", body: JSON.stringify({ expected_revision } satisfies DeleteRequest)
      }),

    createOrganizationRun: (scope: AgentScope, options: OrganizationRunOptions, preview_fingerprint: string) =>
      request<OrganizationRun>("/organization-runs?overview=true", {
        method: "POST",
        body: JSON.stringify({ scope, options, preview_fingerprint })
      }),

    getOrganizationRun: (id: number) =>
      request<OrganizationRun>(`/organization-runs/${id}?overview=true`),

    getOrganizationRunStatus: (id: number) =>
      request<OrganizationRun>(`/organization-runs/${id}/status`),

    listOrganizationFailures: (id: number, offset: number) =>
      request<OrganizationFailurePage>(`/organization-runs/${id}/failures?limit=50&offset=${offset}`),

    listOrganizationProposals: (id: number, offset: number) =>
      request<Omit<OrganizationProposalPage, "items"> & { items: OrganizationProposal[] }>(
        `/organization-runs/${id}/proposals?limit=50&offset=${offset}`
      ),

    cancelOrganizationRun: (id: number, attempt: number) =>
      request<OrganizationRun>(`/organization-runs/${id}/cancel?overview=true&expected_attempt=${attempt}`, { method: "POST" }),

    retryOrganizationRun: (id: number, fingerprint: string) =>
      request<OrganizationRun>(`/organization-runs/${id}/retry?overview=true&fingerprint=${fingerprint}`, { method: "POST" }),

    decideOrganizationProposal: (
      id: number,
      decision: OrganizationProposalDecision["decision"],
      revision: string,
      editedValue?: unknown,
      note?: string
    ) => request<OrganizationProposal>(`/organization-proposals/${id}`, {
      method: "PATCH",
      body: JSON.stringify({ decision, expected_review_revision: revision, edited_value: editedValue, note })
    }),

    applyOrganizationRun: (id: number, categories: OrganizationProposalKind[], revision: string) =>
      request<OrganizationRun>(`/organization-runs/${id}/apply?overview=true`, {
        method: "POST",
        body: JSON.stringify({ categories, expected_review_revision: revision })
      }),

    agentConversationExportUrl: (id: number) =>
      appendAccessToken(`${getApiBase()}/agent/conversations/${id}/export`)
  };
}
