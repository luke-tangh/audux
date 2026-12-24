import { act, renderHook } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import "../../i18n";
import { useBatchTasks } from "./useBatchTasks";

const mocks = vi.hoisted(() => ({
  previewBatch: vi.fn(), submitBatch: vi.fn(), confirm: vi.fn()
}));
vi.mock("../../api", () => ({ api: mocks }));
vi.mock("../../components/dialog/UnifiedDialog", () => ({ useDialog: () => mocks }));

it("freezes all matches once, resumes the same batch and previews only failed items", async () => {
  const plan = { sample: [{ audio_id: 1, title: "first" }], limits: { title: 500, author: 500, album: 500, language: 64, existing_description: 20000, transcript: 12000 }, batch_id: "first", count: 501, skipped: {}, model_name: "fixture", endpoint: "http://localhost" };
  mocks.previewBatch.mockResolvedValueOnce(plan)
    .mockResolvedValueOnce({ ...plan, count: 1, batch_id: "retry" });
  mocks.confirm.mockResolvedValue(true);
  mocks.submitBatch.mockRejectedValueOnce(new Error("interrupted"))
    .mockResolvedValueOnce({ created: 500, skipped: 0, errors: [{ audio_id: 501, error: "audio.unavailable" }] })
    .mockResolvedValueOnce({ created: 1, skipped: 0, errors: [] });
  const { result } = renderHook(() => useBatchTasks({
    batchRevision: "snapshot", queryKey: "library", view: "library", activeSavedViewId: 6, selectedPlaylistId: null, searchLimited: false, searchLimit: null,
    debouncedQ: "", ensureBackendReady: async () => {}, notify: vi.fn(), refresh: vi.fn(),
    buildAudioListParams: () => ({ favorite: true, limit: 20, offset: 20 }),
    buildPlaylistListParams: () => ({})
  }));
  await act(async () => {
    await Promise.all([result.current.batchAnalyzeCurrentList(), result.current.batchAnalyzeCurrentList()]);
  });
  expect(mocks.confirm.mock.calls[0][0].message).toMatch(/已有描述|existing description/);
  expect(mocks.confirm.mock.calls[0][0].message).toContain("20000");
  expect(mocks.confirm.mock.calls[0][0].message).toContain("12000");
  expect(mocks.confirm.mock.calls[0][0].details).toContain("#1 · first");
  expect(mocks.previewBatch.mock.calls).toEqual([
    [{ kind: "analyze", result_revision: "snapshot", saved_view_id: 6, filters: { favorite: true } }],
    [{ kind: "analyze", result_revision: "snapshot", saved_view_id: 6, filters: { favorite: true }, retry_batch_id: "first" }]
  ]);
  expect(mocks.submitBatch.mock.calls).toEqual([["first"], ["first"], ["retry"]]);
});

it("drops a confirmation if a refresh changes members of the same query", async () => {
  vi.clearAllMocks();
  mocks.previewBatch.mockResolvedValueOnce({
    sample: [{ audio_id: 1, title: "first" }], batch_id: "old", count: 1, skipped: {}
  });
  const { result, rerender } = renderHook((revision: string) => useBatchTasks({
    batchRevision: revision, queryKey: "library", view: "library", activeSavedViewId: null,
    selectedPlaylistId: null, searchLimited: false, searchLimit: null, debouncedQ: "",
    ensureBackendReady: async () => {}, notify: vi.fn(), refresh: vi.fn(),
    buildAudioListParams: () => ({}), buildPlaylistListParams: () => ({})
  }), { initialProps: "first" });
  let confirm!: (answer: boolean) => void;
  mocks.confirm.mockImplementationOnce(() => new Promise(resolve => { confirm = resolve; }));
  const pending = result.current.batchTranscribeCurrentList();
  await vi.waitFor(() => expect(mocks.confirm).toHaveBeenCalledOnce());
  rerender("updated");
  confirm(true);
  await pending;
  expect(mocks.submitBatch).not.toHaveBeenCalled();
});

it.each(["audio.media_changed", "ai.source_changed", "batch.destination_changed"])(
  "requires a new selection for %s", async error => {
    vi.clearAllMocks();
    mocks.previewBatch.mockResolvedValueOnce({ sample: [{ audio_id: 1, title: "first" }], batch_id: "old", count: 1, skipped: {} });
    mocks.confirm.mockResolvedValue(true);
    mocks.submitBatch.mockResolvedValueOnce({ created: 0, skipped: 0, errors: [{ audio_id: 1, error }] });
    const refresh = vi.fn();
    const { result } = renderHook(() => useBatchTasks({
      batchRevision: "snapshot", queryKey: "playlist", view: "playlist", activeSavedViewId: null,
      selectedPlaylistId: 7, searchLimited: false, searchLimit: null, debouncedQ: "",
      ensureBackendReady: async () => {}, notify: vi.fn(), refresh,
      buildAudioListParams: () => ({}), buildPlaylistListParams: () => ({ favorite: true })
    }));
    await act(async () => result.current.batchTranscribeCurrentList());
    expect(mocks.previewBatch.mock.calls).toEqual([
      [{ kind: "transcribe", result_revision: "snapshot", playlist_id: 7, filters: { favorite: true } }]
    ]);
    expect(mocks.confirm).toHaveBeenCalledTimes(1);
    expect(mocks.submitBatch).toHaveBeenCalledTimes(1);
    expect(refresh).toHaveBeenCalled();
  }
);
