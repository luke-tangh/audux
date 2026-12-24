import { operationClient } from "./operations";
import type { TranscriptChapterUpdate, TranscriptEntryVersion, TranscriptChapterMerge, BatchPreviewRequest, AudioTaskStatusResponse } from "./generated";
import type {
  AITask,
  BatchOrganizationPayload,
  BatchOrganizationResult,
  LLMConfigPayload,
  LLMModelDiscoveryPayload,
  LLMModelDiscoveryResult,
  LLMTestResult,
  Transcript,
  TranscriptSegmentEdit
} from "../types";
import type { ApiContext } from "./context";

export function createAiApi(context: ApiContext) {
  const { request, appendAccessToken, getApiBase } = context;

  const call = operationClient(request);
  return {
    previewUpload: (body: { task_id: number } | { audio_id: number; media_version: string }) =>
      call("POST /asr/preview", { body }),
    transcribe: (audioId: number, fingerprint: string) => request<AITask>(`/audio-items/${audioId}/transcribe?fingerprint=${fingerprint}`, {
      method: "POST"
    }),
    previewAnalysis: (audioId: number, mediaVersion: string) =>
      call("POST /audio-items/{audio_id}/analysis-preview", { path: { audio_id: audioId }, query: { media_version: mediaVersion } }),
    analyze: (audioId: number, fingerprint: string) =>
      call("POST /audio-items/{audio_id}/analyze", { path: { audio_id: audioId }, query: { fingerprint } }),
    taskStatuses: (audioIds: number[]) => request<AudioTaskStatusResponse[]>(
      "/audio-items/batch/task-status",
      { method: "POST", body: JSON.stringify({ audio_ids: audioIds }) }
    ),
    previewBatch: (body: BatchPreviewRequest) => call("POST /task-batches/preview", { body }),
    submitBatch: (batchId: string) =>
      call("POST /task-batches/{batch_id}/submit", { path: { batch_id: batchId } }),
    organizeAudioBatch: (payload: BatchOrganizationPayload) =>
      request<BatchOrganizationResult>("/audio-items/batch/organize", {
        method: "POST",
        body: JSON.stringify(payload)
      }),
    testLlm: (payload: LLMConfigPayload) => request<LLMTestResult>("/ai/test-llm", {
      method: "POST",
      body: JSON.stringify(payload)
    }),
    discoverLlmModels: (payload: LLMModelDiscoveryPayload) =>
      request<LLMModelDiscoveryResult>("/ai/models", {
        method: "POST",
        body: JSON.stringify(payload)
      }),

    getTranscript: (audioId: number) =>
      request<Transcript>(`/audio-items/${audioId}/transcript`),
    listTranscriptRevisions: (audioId: number) =>
      request<Transcript["transcript"][]>(`/audio-items/${audioId}/transcript/revisions`),
    updateTranscript: (audioId: number, fullText: string, expectedUpdatedAt: string) =>
      request<Transcript>(`/audio-items/${audioId}/transcript`, {
        method: "PATCH",
        body: JSON.stringify({ full_text: fullText, expected_updated_at: expectedUpdatedAt })
      }),
    updateTranscriptSegments: (
      audioId: number,
      segments: TranscriptSegmentEdit[],
      expectedUpdatedAt: string
    ) => request<Transcript>(`/audio-items/${audioId}/transcript/segments`, {
      method: "PATCH",
      body: JSON.stringify({ expected_updated_at: expectedUpdatedAt, segments })
    }),
    validateTranscript: (audioId: number) =>
      request<Transcript>(`/audio-items/${audioId}/transcript/validate`, { method: "POST" }),
    updateTranscriptIssue: (
      audioId: number,
      issueId: number,
      version: TranscriptEntryVersion,
      status: "open" | "resolved" | "dismissed",
      closedReason?: string
    ) => request<NonNullable<Transcript["issues"]>[number]>(
      `/audio-items/${audioId}/transcript/issues/${issueId}`,
      { method: "PATCH", body: JSON.stringify({ ...version, status, closed_reason: closedReason }) }
    ),
    createTranscriptChapter: (
      audioId: number,
      payload: {
        expected_revision_id: number;
        title: string;
        start_seconds: number;
        end_seconds: number;
      }
    ) => request<NonNullable<Transcript["chapters"]>[number]>(
      `/audio-items/${audioId}/transcript/chapters`,
      { method: "POST", body: JSON.stringify(payload) }
    ),
    updateTranscriptChapter: (
      audioId: number,
      chapterId: number,
      payload: TranscriptChapterUpdate
    ) => request<NonNullable<Transcript["chapters"]>[number]>(
      `/audio-items/${audioId}/transcript/chapters/${chapterId}`,
      { method: "PATCH", body: JSON.stringify(payload) }
    ),
    deleteTranscriptChapter: (audioId: number, chapterId: number, version: TranscriptEntryVersion) =>
      request<{ ok: boolean }>(`/audio-items/${audioId}/transcript/chapters/${chapterId}`, {
        method: "DELETE", body: JSON.stringify(version)
      }),
    mergeTranscriptChapters: (audioId: number, payload: TranscriptChapterMerge) =>
      request<NonNullable<Transcript["chapters"]>[number]>(
        `/audio-items/${audioId}/transcript/chapters/merge`,
        { method: "POST", body: JSON.stringify(payload) }
      ),
    transcriptExportUrl: (audioId: number, format: "txt" | "json" | "srt") =>
      appendAccessToken(
        `${getApiBase()}/audio-items/${audioId}/transcript/export?format=${encodeURIComponent(format)}`
      ),
    metadataExportUrl: (format: "json" | "csv") => appendAccessToken(
      `${getApiBase()}/export/metadata?format=${encodeURIComponent(format)}`
    ),

    listTasks: (params?: {
      status?: string;
      task_type?: string;
      audio_id?: number;
      limit?: number;
      offset?: number;
    }) => {
      const query = new URLSearchParams();
      if (params?.status) query.set("status", params.status);
      if (params?.task_type) query.set("task_type", params.task_type);
      if (params?.audio_id !== undefined) query.set("audio_id", String(params.audio_id));
      if (params?.limit !== undefined) query.set("limit", String(params.limit));
      if (params?.offset !== undefined) query.set("offset", String(params.offset));
      const suffix = query.toString();
      return request<AITask[]>(`/ai-tasks${suffix ? `?${suffix}` : ""}`);
    },
    retryTask: (taskId: number, attempt: number, fingerprint?: string) =>
      call("POST /ai-tasks/{task_id}/retry", { path: { task_id: taskId }, query: { expected_attempt: attempt, fingerprint } }),
    cancelTask: (taskId: number, attempt: number) =>
      call("POST /ai-tasks/{task_id}/cancel", { path: { task_id: taskId }, query: { expected_attempt: attempt } })
  };
}
