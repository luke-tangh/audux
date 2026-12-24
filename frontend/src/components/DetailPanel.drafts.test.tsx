import { act, render, screen, fireEvent, waitFor } from "@testing-library/react";
import { beforeEach, it, vi, expect } from "vitest";
import "../i18n";
import { ApiError } from "../api";
import type { AudioItem } from "../types";
import DetailPanel from "./DetailPanel";

const api = vi.hoisted(() => ({
  getAudioDetail: vi.fn(), getTranscript: vi.fn(), updateTranscript: vi.fn(),
  acceptSuggestion: vi.fn(), updateAudio: vi.fn(), getAiSuggestions: vi.fn(), listTags: vi.fn(), listTranscriptRevisions: vi.fn()
}));
vi.mock("./dialog/UnifiedDialog", () => ({ useDialog: () => ({ confirm: async () => true }) }));
vi.mock("./detail/DetailHero", () => ({ default: () => null }));
vi.mock("./detail/OverviewTab", () => ({
  default: ({ onEditingChange }: { onEditingChange: (value: Partial<AudioItem>) => void }) =>
    <button onClick={() => onEditingChange({ title_user: "changed" })}>edit</button>
}));
vi.mock("../api", async (original) => ({ ...await original<typeof import("../api")>(), api }));

const onDirtyChange = vi.fn();
const revision = (id: number) => ({
  transcript: { id, updated_at: String(id), full_text: String(id * 101) },
  segments: [], chapters: [], issues: []
});

function panel(id: number, updated_at = "0", media_version = "fixture") {
  return <DetailPanel audio={{ id, updated_at, media_version } as AudioItem} refresh={vi.fn()}
    onDirtyChange={onDirtyChange} playlists={[]} onPlay={vi.fn()} onPlayAt={vi.fn()}
    onAddToQueue={vi.fn()} onPlayNext={vi.fn()} onClose={vi.fn()} onDeleted={vi.fn()} />;
}

beforeEach(() => {
  vi.resetAllMocks();
  api.getAudioDetail.mockImplementation(async id => ({ audio: { id, media_version: "fixture" }, tags: [] }));
  api.listTags.mockResolvedValue([]);
  api.getAiSuggestions.mockResolvedValue(null);
  api.listTranscriptRevisions.mockResolvedValue([]);
  api.getTranscript.mockImplementation(async id => revision(id));
});

const tab = () => screen.getByRole("tab", { name: /转写文本|Transcript/ });

async function editTranscript() {
  fireEvent.click(tab());
  fireEvent.click(await screen.findByRole("button", { name: /编辑全文|Edit full text/ }));
  fireEvent.change(screen.getByRole("textbox"), { target: { value: String(303) } });
}

it("keeps an unsaved transcript when switching tabs and reports it to the shell", async () => {
  render(panel(1));
  await editTranscript();
  fireEvent.click(screen.getByRole("tab", { name: /概览|Overview/ }));
  fireEvent.click(tab());
  expect(screen.getByRole("textbox")).toHaveValue(String(303));
  expect(onDirtyChange).toHaveBeenLastCalledWith(true);
});

it("never offers to write a discarded draft to an item that fails to load", async () => {
  const { rerender } = render(panel(1));
  fireEvent.click(await screen.findByText("edit"));
  expect(screen.getByRole("button", { name: /保存元数据|Save metadata/ })).toBeEnabled();
  api.getAudioDetail.mockRejectedValueOnce(new Error("offline"));
  rerender(panel(2));
  await screen.findByRole("alert");
  expect(screen.queryByRole("button", { name: /保存元数据|Save metadata/ })).toBeNull();
  await waitFor(() => expect(onDirtyChange).toHaveBeenLastCalledWith(false));
  expect(api.updateAudio).not.toHaveBeenCalled();
});

it("ignores a late transcript response after switching recordings", async () => {
  let finish!: (value: ReturnType<typeof revision>) => void;
  api.updateTranscript.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  const { rerender } = render(panel(1));
  await editTranscript();
  fireEvent.click(screen.getByRole("button", { name: /保存全文替换|Save full replacement/ }));
  expect(api.updateTranscript).toHaveBeenCalled();
  rerender(panel(2));
  fireEvent.click(tab());
  await screen.findByText(String(202));
  await act(async () => finish(revision(3)));
  expect(screen.getByText(String(202))).toBeInTheDocument();
});

it("keeps a retired revision draft available to copy or discard", async () => {
  const { rerender } = render(panel(1));
  await editTranscript();
  api.getTranscript.mockResolvedValueOnce(null);
  rerender(panel(1, "1"));
  await screen.findByRole("alert");
  expect(screen.getByRole("textbox")).toHaveValue(String(303));
  expect(screen.getByRole("textbox")).toHaveAttribute("readonly");
  expect(screen.getByRole("button", { name: /保存全文替换|Save full replacement/ })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: /取消|Cancel/ }));
  await waitFor(() => expect(onDirtyChange).toHaveBeenLastCalledWith(false));
});

it("keeps a conflicted draft until an explicit reload succeeds", async () => {
  render(panel(1));
  await editTranscript();
  api.updateTranscript.mockRejectedValueOnce(new ApiError("conflict", 409));
  api.getTranscript.mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce(revision(9));
  fireEvent.click(screen.getByRole("button", { name: /保存全文替换|Save full replacement/ }));
  const reload = await screen.findByRole("button", { name: /放弃草稿并加载最新版本|Discard draft and load latest/ });
  fireEvent.click(reload);
  await screen.findByText(/无法读取最新版本|Could not load the latest/);
  expect(screen.getByRole("textbox")).toHaveValue(String(303));
  expect(onDirtyChange).toHaveBeenLastCalledWith(true);
  fireEvent.click(reload);
  await waitFor(() => expect(screen.getByRole("textbox")).toHaveValue(String(909)));
  expect(screen.getByRole("textbox")).not.toHaveAttribute("readonly");
  await waitFor(() => expect(onDirtyChange).toHaveBeenLastCalledWith(false));
});

it("keeps an old draft copyable without applying it to replacement media", async () => {
  const { rerender } = render(panel(1));
  fireEvent.click(await screen.findByText("edit"));
  api.getAudioDetail.mockResolvedValueOnce({ audio: { id: 1, media_version: "next" }, tags: [] });
  rerender(panel(1, "1", "next"));
  await screen.findByText(/音频内容已替换|recording was replaced/);
  expect(screen.getByRole("button", { name: /保存元数据|Save metadata/ })).toBeDisabled();
  expect(onDirtyChange).toHaveBeenLastCalledWith(true);
  expect(api.updateAudio).not.toHaveBeenCalled();
});

it("disables AI acceptance when loading the metadata baseline fails", async () => {
  const notify = vi.fn();
  api.getAudioDetail.mockRejectedValueOnce(new Error("offline"));
  render(<DetailPanel audio={{ id: 1, media_version: "fixture", description_ai: "suggestion" } as AudioItem}
    refresh={vi.fn()} notify={notify} onDirtyChange={onDirtyChange} playlists={[]}
    onPlay={vi.fn()} onPlayAt={vi.fn()} onAddToQueue={vi.fn()} onPlayNext={vi.fn()}
    onClose={vi.fn()} onDeleted={vi.fn()} />);
  await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("tab", { name: "AI" }));
  const acceptName = /接受为用户描述|Use as user description/;
  expect(screen.queryByRole("button", { name: acceptName })).toBeNull();
  expect(api.acceptSuggestion).not.toHaveBeenCalled();
  api.getAiSuggestions.mockResolvedValue({ task_id: 8, attempt: 2, media_version: "fixture", description: "suggestion", tags: [] });
  api.acceptSuggestion.mockResolvedValueOnce({ id: 1, media_version: "fixture", description_user: "suggestion" });
  fireEvent.click(screen.getByRole("button", { name: /重试|Retry/ }));
  fireEvent.click(await screen.findByRole("button", { name: acceptName }));
  await waitFor(() => expect(notify).toHaveBeenCalledWith(expect.any(String), "success"));
  expect(api.acceptSuggestion).toHaveBeenCalledWith(1, {
    task_id: 8, attempt: 2, media_version: "fixture", kind: "description", expected_description: ""
  });
  expect(api.updateAudio).not.toHaveBeenCalled();
});

it("discards a late tag refresh after replacement under the same id", async () => {
  const old = { task_id: 7, attempt: 0, media_version: "fixture", description: "previous", tags: ["fixture"] };
  let finish!: () => void;
  api.getAiSuggestions.mockResolvedValueOnce(old)
    .mockImplementationOnce(() => new Promise(resolve => { finish = () => resolve(old); }))
    .mockResolvedValue({ media_version: "next", description: null, tags: [] });
  api.acceptSuggestion.mockResolvedValue({ id: 1, media_version: "fixture" });
  const { rerender } = render(panel(1));
  await screen.findByText("edit");
  fireEvent.click(screen.getByRole("tab", { name: "AI" }));
  await screen.findByText(/#fixture/);
  fireEvent.click(document.querySelector("button.tag-text-action")!);
  await waitFor(() => expect(api.getAiSuggestions).toHaveBeenCalledTimes(2));
  api.getAudioDetail.mockResolvedValue({ audio: { id: 1, media_version: "next" }, tags: [] });
  rerender(panel(1, "1", "next"));
  await waitFor(() => expect(api.getAiSuggestions).toHaveBeenCalledTimes(3));
  await act(async () => finish());
  expect(screen.queryByText("previous")).toBeNull();
  expect(api.acceptSuggestion).toHaveBeenCalledTimes(1);
  expect(api.acceptSuggestion).toHaveBeenCalledWith(1, {
    task_id: 7, attempt: 0, media_version: "fixture", kind: "tags", tags: ["fixture"]
  });
});
