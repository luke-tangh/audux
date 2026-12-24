import { expect, it, vi } from "vitest";

import { createAgentApi } from "./agentApi";
import { createAiApi } from "./aiApi";
import type { ApiContext } from "./context";
import { createLibraryApi } from "./libraryApi";

function client() {
  const request = vi.fn().mockResolvedValue({});
  const context: ApiContext = {
    request,
    appendAccessToken: url => url,
    appendQuery: url => url,
    getApiBase: () => ""
  };
  return { request, ...createAgentApi(context), ...createAiApi(context), ...createLibraryApi(context) };
}

it("sends the displayed task attempt even for the first cancellation", async () => {
  const api = client();
  await api.cancelTask(9, 0);
  expect(api.request).toHaveBeenCalledWith(
    "/ai-tasks/9/cancel?expected_attempt=0", expect.objectContaining({ method: "POST" })
  );
});

it("checks both the recording and cover versions on deletion", async () => {
  const api = client();
  await api.deleteCover({ id: 6, media_version: "media", cover_revision: "cover" });
  expect(api.request).toHaveBeenCalledWith(
    "/audio-items/6/cover?media_version=media&expected_cover_revision=cover", { method: "DELETE" }
  );
});

it("keeps the displayed revision on scope changes and questions", async () => {
  const api = client();
  const expected_scope_revision = "1".repeat(64);
  const scope = { kind: "selection" as const, audio_ids: [4, 8] };
  await api.updateAgentConversation(7, { scope, expected_scope_revision, next_scope_revision: "2".repeat(64) });
  await api.createAgentRun(7, "draft", expected_scope_revision);
  expect(api.request).toHaveBeenCalledWith("/agent/conversations/7", {
    method: "PATCH", body: JSON.stringify({ scope, expected_scope_revision, next_scope_revision: "2".repeat(64) })
  });
  expect(api.request).toHaveBeenCalledWith("/agent/conversations/7/runs", {
    method: "POST", body: JSON.stringify({ content: "draft", expected_scope_revision })
  });
});

it("sends the recording version on removal and identifies an analysis by attempt", async () => {
  const api = client();
  const media_version = "fixture";
  const source = { media_version, task_id: 2, attempt: 0, kind: "description" as const, expected_description: "" };
  await api.acceptSuggestion(5, source);
  await api.deleteAudio(5, media_version, "version");
  expect(api.request).toHaveBeenCalledWith("/audio-items/5/ai-suggestions/accept", {
    method: "POST", body: JSON.stringify(source)
  });
  expect(api.request).toHaveBeenCalledWith("/audio-items/5", {
    method: "DELETE", body: JSON.stringify({ media_version, expected_revision: "version" })
  });
});
