import { act, renderHook, waitFor } from "@testing-library/react";
import { expect, vi, it } from "vitest";
import "../../i18n";
import { useIntelligenceSettings } from "./useIntelligenceSettings";

const { setSection, snapshot } = vi.hoisted(() => ({
  setSection: vi.fn(),
  snapshot: { revision: "before", items: [
    { key: "llm.endpoint", value: "https://example.test/v1" },
    { key: "llm.model_name", value: "fixture" },
    { key: "llm.allow_remote_endpoint", value: "true" },
    { key: "llm.has_api_key", value: "true" }
  ] }
}));
vi.mock("../../api", () => ({
  api: {
    health: async () => ({}),
    getExternalAsrPreprocessingStatus: async () => ({}),
    providerSection: async (section: string) => section === "llm" ? snapshot : { revision: "before", items: [] },
    setSettingsSection: setSection
  },
  endpointPrivacyWarning: () => true, asrEndpointPrivacyWarning: () => false
}));

it("uses the acknowledged revision and sends a credential action only once", async () => {
  setSection.mockResolvedValue({ revision: "after", items: snapshot.items.slice(0, 3) });
  const { result } = renderHook(() => useIntelligenceSettings({}));
  await waitFor(() => expect(result.current.llm.hasCredential).toBe(true));
  act(() => result.current.clearLlmKey());
  await act(async () => { await result.current.llmAutoSave.flush(); });
  expect(result.current.llm.hasCredential).toBe(false);
  act(() => result.current.setLlmField("timeout", "62"));
  await act(async () => { await result.current.llmAutoSave.flush(); });
  expect(setSection.mock.calls.map(([, form, revision, approval]) =>
    [form.clearCredential, revision, approval])).toEqual([
    ["true", "before", undefined], [undefined, "after", undefined]
  ]);
  expect(result.current.isDirty).toBe(false);
});

it("retains edits after a version conflict until the user reloads", async () => {
  setSection.mockRejectedValueOnce({ status: 409 });
  const { result } = renderHook(() => useIntelligenceSettings({}));
  await waitFor(() => expect(result.current.llm.allowRemoteEndpoint).toBe(true));
  act(() => result.current.setLlmField("timeout", "61"));
  await act(async () => { await result.current.llmAutoSave.flush(); });
  expect(result.current.conflict).toBe("llm");
  expect(result.current.llm.timeout).toBe("61");
  expect(result.current.isDirty).toBe(true);
  await act(async () => { await result.current.reload(); });
  expect(result.current.conflict).toBeNull();
  expect(result.current.isDirty).toBe(false);
});
