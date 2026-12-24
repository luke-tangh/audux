import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "../api";
import { LocaleProvider } from "../i18n/LocaleProvider";
import type { AgentConversation } from "../types";
import AgentPanel from "./AgentPanel";
import { DialogProvider } from "./dialog/UnifiedDialog";

vi.mock("../api", () => ({
  api: {
    listAgentConversations: vi.fn(),
    createAgentConversation: vi.fn(),
    previewAgentScope: vi.fn(),
    getAgentConversation: vi.fn(),
    updateAgentConversation: vi.fn(),
    previewAgentConversationDeletion: vi.fn(),
    deleteAgentConversation: vi.fn(),
    createAgentRun: vi.fn(),
    getAgentRun: vi.fn(),
    getAgentRunStatus: vi.fn(),
    cancelAgentRun: vi.fn(),
    approveAgentOperationPlan: vi.fn(),
    rejectAgentOperationPlan: vi.fn(),
    agentConversationExportUrl: vi.fn((id: number) => `http://test/agent/${id}`)
  }
}));

const conversation: AgentConversation = {
  id: 7,
  title: "新会话",
  scope: { kind: "library" },
  scope_label: "整个资料库",
  scope_revision: "fixture",
  scope_review_required: false,
  scope_audio_count: 2,
  created_at: "2026-08-20T00:00:00Z",
  updated_at: "2026-08-20T00:00:00Z",
  messages: [],
  runs: []
};

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((next) => {
    resolve = next;
  });
  return { promise, resolve };
}

function renderPanel(onPlayCitation = vi.fn().mockResolvedValue(undefined)) {
  render(
    <LocaleProvider><DialogProvider>
      <AgentPanel
        selected={null}
        selectedAudioIds={new Set()}
        selectedMediaVersions={new Map()}
        selectedPlaylistId={null}
        activeSavedViewId={null}
        playlists={[]}
        savedViews={[]}
        tags={[]}
        roots={[]}
        notify={vi.fn()}
        onPlayCitation={onPlayCitation}
      />
    </DialogProvider></LocaleProvider>
  );
  return onPlayCitation;
}

describe("AgentPanel", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.listAgentConversations).mockResolvedValue([]);
    vi.mocked(api.previewAgentScope).mockResolvedValue({ ...conversation, members: [] });
    vi.mocked(api.createAgentConversation).mockResolvedValue(conversation);
    vi.mocked(api.getAgentConversation).mockResolvedValue(conversation);
    vi.mocked(api.createAgentRun).mockResolvedValue({
      id: 9,
      conversation_id: 7,
      user_message_id: 8,
      status: "pending",
      scope: { kind: "library" },
      retrieval_mode: "fts",
      created_at: "2026-08-20T00:00:00Z",
      updated_at: "2026-08-20T00:00:00Z"
    });
  });

  it("prepends older messages using the oldest visible id", async () => {
    const message = { id: 8, conversation_id: 7, role: "user" as const, content: "recent",
      created_at: conversation.created_at, citations: [] };
    vi.mocked(api.listAgentConversations).mockResolvedValueOnce([conversation]);
    vi.mocked(api.getAgentConversation)
      .mockResolvedValueOnce({ ...conversation, messages: [message], has_older_messages: true })
      .mockResolvedValueOnce({ ...conversation, messages: [{ ...message, id: 1, content: "earlier" }] });
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: /加载较早的消息|Load earlier messages/ }));
    expect(await screen.findByText("earlier")).toBeInTheDocument();
    expect(screen.getByText("recent")).toBeInTheDocument();
    expect(api.getAgentConversation).toHaveBeenLastCalledWith(7, 8);
    expect(screen.queryByRole("button", { name: /加载较早的消息|Load earlier messages/ })).toBeNull();
  });

  it("submits the displayed deletion preview revision", async () => {
    vi.mocked(api.listAgentConversations).mockResolvedValueOnce([conversation]);
    vi.mocked(api.previewAgentConversationDeletion).mockResolvedValue({
      name: "Sample", entry_count: 12, revision: "confirmed"
    });
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: /删除会话|Delete conversation/ }));
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("Sample");
    expect(dialog).toHaveTextContent("12");
    expect(api.deleteAgentConversation).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole("button", { name: /删除会话|Delete conversation/ }));
    await waitFor(() => expect(api.deleteAgentConversation).toHaveBeenCalledWith(7, "confirmed"));
  });

  it("keeps a pending selection when the previous run finishes during navigation", async () => {
    const other = { ...conversation, title: "Other", id: 10 };
    const pending = deferred<AgentConversation>();
    const run = {
      id: 9, conversation_id: 7, user_message_id: 8, status: "running" as const,
      scope: conversation.scope, retrieval_mode: "fts", created_at: "", updated_at: ""
    };
    vi.mocked(api.listAgentConversations).mockResolvedValue([conversation, other]);
    vi.mocked(api.getAgentConversation).mockResolvedValueOnce({ ...conversation, runs: [run] })
      .mockImplementation(id => id === 10 ? pending.promise : Promise.resolve(conversation));
    vi.mocked(api.getAgentRunStatus).mockResolvedValue({
      id: 9, conversation_id: 7, status: "done", updated_at: ""
    });
    renderPanel();
    const button = await screen.findByRole("button", { name: /Other/ });
    fireEvent.click(button);
    await waitFor(() => expect(api.getAgentRunStatus).toHaveBeenCalledWith(9), { timeout: 3000 });
    await act(async () => pending.resolve(other));
    expect(button).toHaveAttribute("aria-current", "page");
    expect(vi.mocked(api.getAgentConversation).mock.calls.map(([id]) => id)).toEqual([7, 10]);
  });

  it("polls the small status response and reloads the conversation on completion", async () => {
    const run = {
      id: 9, conversation_id: 7, user_message_id: 8, status: "running" as const,
      scope: conversation.scope, retrieval_mode: "fts", created_at: "", updated_at: ""
    };
    vi.mocked(api.listAgentConversations).mockResolvedValue([conversation]);
    vi.mocked(api.getAgentConversation).mockResolvedValueOnce({ ...conversation, runs: [run] });
    vi.mocked(api.getAgentRunStatus).mockResolvedValue({
      id: 9, conversation_id: 7, status: "done", updated_at: ""
    });
    renderPanel();
    await waitFor(() => expect(api.getAgentRunStatus).toHaveBeenCalledWith(9), { timeout: 3000 });
    expect(api.getAgentRun).not.toHaveBeenCalled();
    expect(api.getAgentConversation).toHaveBeenCalledTimes(2);
  });

  it("creates a scoped conversation and starts a persistent run", async () => {
    renderPanel();
    const question = await screen.findByLabelText(/问题|Question/);
    expect(question.closest(".agent-composer-surface")).toBeInTheDocument();
    expect(screen.getByText(/Shift \+ Enter/)).toBeInTheDocument();
    await screen.findByText(/2 条录音|2 recordings/);
    fireEvent.change(question, { target: { value: "长期记忆有哪些建议？" } });
    fireEvent.click(screen.getByRole("button", { name: /发送|Send/ }));

    await waitFor(() => {
      expect(api.createAgentConversation).toHaveBeenCalledWith({ scope: { kind: "library" }, expected_scope_revision: "fixture" });
      expect(api.createAgentRun).toHaveBeenCalledWith(7, "长期记忆有哪些建议？", "fixture", false);
    });
  });

  it("preserves the first question when the scope changes after preview", async () => {
    vi.mocked(api.createAgentConversation).mockRejectedValueOnce({ code: "agent.scope_changed" });
    renderPanel();
    await screen.findByText(/2 条录音|2 recordings/);
    const question = screen.getByLabelText(/问题|Question/);
    fireEvent.change(question, { target: { value: "draft" } });
    fireEvent.click(screen.getByRole("button", { name: /发送|Send/ }));
    await waitFor(() => expect(api.previewAgentScope).toHaveBeenCalledTimes(2));
    const confirm = await screen.findByRole("button", { name: /确认最新录音|Confirm updated recordings/ });
    fireEvent.keyDown(question, { key: "Enter" });
    expect(api.createAgentConversation).toHaveBeenCalledTimes(1);
    expect(api.createAgentRun).not.toHaveBeenCalled();
    expect(question).toHaveValue("draft");
    fireEvent.click(confirm);
    fireEvent.keyDown(question, { key: "Enter" });
    await waitFor(() => expect(api.createAgentRun).toHaveBeenCalledTimes(1));
  });

  it("requires confirmation on reopening a changed conversation", async () => {
    vi.mocked(api.listAgentConversations).mockResolvedValue([conversation]);
    vi.mocked(api.getAgentConversation).mockResolvedValue({
      ...conversation, scope_review_required: true
    });
    renderPanel();
    const confirm = await screen.findByRole("button", { name: /确认最新录音|Confirm updated recordings/ });
    const input = screen.getByLabelText(/问题|Question/);
    fireEvent.change(input, { target: { value: "draft" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(api.createAgentRun).not.toHaveBeenCalled();
    fireEvent.click(confirm);
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(api.createAgentRun).toHaveBeenCalledWith(7, "draft", "fixture", true));
  });

  it("keeps the visible draft usable after failed navigation and ignores late responses", async () => {
    const other = { ...conversation, id: 11, title: "Other" };
    const slow = deferred<AgentConversation>();
    vi.mocked(api.listAgentConversations).mockResolvedValue([conversation, other]);
    vi.mocked(api.getAgentConversation).mockResolvedValueOnce(conversation)
      .mockReturnValueOnce(slow.promise).mockRejectedValueOnce(new Error("missing"));
    renderPanel();
    const button = await screen.findByRole("button", { name: /Other/ });
    const input = screen.getByLabelText(/问题|Question/);
    fireEvent.change(input, { target: { value: "draft" } });
    fireEvent.click(button);
    fireEvent.click(button);
    slow.resolve(other);
    await waitFor(() => expect(api.getAgentConversation).toHaveBeenCalledTimes(3));
    expect(input).toHaveValue("draft");
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(api.createAgentRun).toHaveBeenCalledWith(7, "draft", "fixture", false));
  });

  it("refreshes a conflicting scope without sending again or losing the draft", async () => {
    vi.mocked(api.listAgentConversations).mockResolvedValue([conversation]);
    vi.mocked(api.createAgentRun).mockRejectedValueOnce({ code: "agent.scope_changed" });
    renderPanel();
    const question = await screen.findByLabelText(/问题|Question/);
    await waitFor(() => expect(api.getAgentConversation).toHaveBeenCalledTimes(1));
    fireEvent.change(question, { target: { value: "draft" } });
    fireEvent.click(screen.getByRole("button", { name: /发送|Send/ }));
    await waitFor(() => expect(api.getAgentConversation).toHaveBeenCalledTimes(2));
    expect(question).toHaveValue("draft");
    expect(api.createAgentRun).toHaveBeenCalledTimes(1);
  });

  it("requires review on each changed selection, including a same-title replacement", async () => {
    const selected = { ...conversation, scope: { kind: "selection" as const, audio_ids: [1, 2] } };
    const changed = (revision: string) => ({
      ...selected, scope_revision: revision, scope_review_required: revision !== "original",
      scope_members: [1, 2].map(audio_id => ({ audio_id, title: "Same title", media_version: revision }))
    });
    vi.mocked(api.listAgentConversations).mockResolvedValue([selected]);
    vi.mocked(api.getAgentConversation).mockResolvedValueOnce(changed("original"))
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce(changed("next")).mockResolvedValueOnce(changed("last"));
    vi.mocked(api.createAgentRun).mockRejectedValue({ code: "agent.scope_changed" });
    renderPanel();
    const input = await screen.findByLabelText(/问题|Question/);
    const send = screen.getByRole("button", { name: /发送|Send/ });
    fireEvent.change(input, { target: { value: "draft" } });
    await waitFor(() => expect(send).toBeEnabled());
    fireEvent.click(send);
    const retry = await screen.findByRole("button", { name: /重试|Retry/ });
    expect(send).toBeDisabled();
    fireEvent.click(retry);
    const confirm = await screen.findByRole("button", { name: /确认最新录音|Confirm updated recordings/ });
    expect(screen.getByRole("alert")).toHaveTextContent("#2 Same title");
    expect(screen.getByRole("alert")).toHaveTextContent(/录音已替换|Recording replaced/);
    fireEvent.keyDown(input, { key: "Enter" });
    expect(api.createAgentRun).toHaveBeenCalledTimes(1);
    fireEvent.click(confirm);
    fireEvent.click(send);
    await screen.findByRole("button", { name: /确认最新录音|Confirm updated recordings/ });
    expect(api.createAgentRun).toHaveBeenLastCalledWith(7, "draft", "next", true);
    expect(send).toBeDisabled();
    expect(input).toHaveValue("draft");
  });

  it("shows changed members even when the selection count is unchanged", async () => {
    const selection = (id: number) => ({
      ...conversation, scope: { kind: "selection" as const, audio_ids: [1, id] },
      scope_revision: String(id),
      scope_members: [1, id].map(audio_id => ({ audio_id, title: "item", media_version: String(audio_id) }))
    });
    vi.mocked(api.listAgentConversations).mockResolvedValue([selection(2)]);
    vi.mocked(api.getAgentConversation).mockResolvedValueOnce(selection(2)).mockResolvedValueOnce(selection(3));
    vi.mocked(api.createAgentRun).mockRejectedValueOnce({ code: "agent.scope_changed" });
    renderPanel();
    const input = await screen.findByLabelText(/问题|Question/);
    const send = screen.getByRole("button", { name: /发送|Send/ });
    fireEvent.change(input, { target: { value: "draft" } });
    await waitFor(() => expect(send).toBeEnabled());
    fireEvent.click(send);
    const review = await screen.findByRole("alert");
    expect(review).toHaveTextContent(/#3 item (新加入|Added)/);
    expect(send).toBeDisabled();
  });

  it.each(["failed", "returned"])("keeps a pending run visible after %s navigation", async mode => {
    const other = { ...conversation, title: "Other", id: 10 };
    const pending = deferred<Awaited<ReturnType<typeof api.createAgentRun>>>();
    vi.mocked(api.listAgentConversations).mockResolvedValue([conversation, other]);
    vi.mocked(api.getAgentConversation).mockImplementation(async id => {
      if (id !== other.id) return conversation;
      if (mode === "failed") throw new Error("unavailable");
      return other;
    });
    vi.mocked(api.createAgentRun).mockReturnValueOnce(pending.promise);
    vi.mocked(api.getAgentRunStatus).mockResolvedValue({
      id: 9, conversation_id: 7, status: "running", updated_at: ""
    });
    renderPanel();
    const input = await screen.findByLabelText(/问题|Question/);
    const send = screen.getByRole("button", { name: /发送|Send/ });
    fireEvent.change(input, { target: { value: "first" } });
    await waitFor(() => expect(send).toBeEnabled());
    fireEvent.click(send);
    fireEvent.click(screen.getByRole("button", { name: /Other/ }));
    if (mode === "returned") {
      await waitFor(() => expect(input).toHaveValue(""));
      fireEvent.click(document.querySelector(".agent-conversation")!);
      await waitFor(() => expect(input).toHaveValue("first"));
    }
    await act(async () => pending.resolve({
      id: 9, conversation_id: 7, user_message_id: 8, status: "running",
      scope: conversation.scope, retrieval_mode: "fts", created_at: "", updated_at: ""
    }));
    expect(input).toBeDisabled();
    expect(document.querySelector(".agent-running")).toBeInTheDocument();
    await waitFor(() => expect(api.getAgentRunStatus).toHaveBeenCalledWith(9), { timeout: 3000 });
  });

  it("keeps drafts with their conversation during a delayed submission", async () => {
    const other = { ...conversation, title: "Other", id: 10 };
    const pending = deferred<Awaited<ReturnType<typeof api.createAgentRun>>>();
    vi.mocked(api.listAgentConversations).mockResolvedValue([conversation, other]);
    vi.mocked(api.getAgentConversation).mockImplementation(async id => id === other.id ? other : conversation);
    vi.mocked(api.createAgentRun).mockReturnValueOnce(pending.promise);
    renderPanel();
    const input = await screen.findByLabelText(/问题|Question/);
    const send = screen.getByRole("button", { name: /发送|Send/ });
    fireEvent.change(input, { target: { value: "first" } });
    await waitFor(() => expect(send).toBeEnabled());
    fireEvent.click(send);
    fireEvent.click(screen.getByRole("button", { name: /Other/ }));
    await waitFor(() => expect(input).toHaveValue(""));
    expect(input).toBeEnabled();
    fireEvent.change(input, { target: { value: "second" } });
    await act(async () => pending.resolve({
      id: 1, conversation_id: 7, user_message_id: 8, status: "done",
      scope: conversation.scope, retrieval_mode: "fts", created_at: "", updated_at: ""
    }));
    expect(input).toHaveValue("second");
    fireEvent.click(document.querySelector(".agent-conversation")!);
    await waitFor(() => expect(input).toHaveValue(""));
    fireEvent.click(screen.getByRole("button", { name: /Other/ }));
    await waitFor(() => expect(input).toHaveValue("second"));
  });

  it("opens a validated citation at its timestamp", async () => {
    const withCitation: AgentConversation = {
      ...conversation,
      messages: [{
        id: 11,
        conversation_id: 7,
        role: "assistant",
        content: "练习有帮助。[C1]",
        created_at: "2026-08-20T00:00:01Z",
        citations: [{
          id: 12,
          run_id: 9,
          message_id: 11,
          audio_id: 3,
          media_version: "fixture",
          audio_title: "记忆访谈",
          transcript_id: 5,
          segment_id: 6,
          start_seconds: 42,
          end_seconds: 48,
          quote: "间隔练习能改善长期记忆",
          label: "C1",
          created_at: "2026-08-20T00:00:01Z"
        }]
      }]
    };
    vi.mocked(api.listAgentConversations).mockResolvedValue([conversation]);
    vi.mocked(api.getAgentConversation).mockResolvedValue(withCitation);
    const onPlayCitation = renderPanel();

    fireEvent.click(await screen.findByRole("button", { name: /C1.*记忆访谈/ }));
    expect(onPlayCitation).toHaveBeenCalledWith(3, 42, "fixture");
  });

  it("shows the exact frozen operation diff before one-time approval", async () => {
    const plan = {
      id: 21,
      run_id: 9,
      status: "awaiting_approval" as const,
      failure_policy: "atomic" as const,
      target_audio_ids: [3],
      fingerprint: "a".repeat(64),
      summary: "2 项低风险资料库变更，涉及 1 条音频",
      created_at: "2026-08-20T00:00:01Z",
      updated_at: "2026-08-20T00:00:01Z",
      items: [{
        id: 22,
        plan_id: 21,
        item_index: 0,
        tool_name: "update_metadata",
        audio_id: 3,
        before: { title_user: null },
        after: { title_user: "新标题" },
        status: "pending"
      }, {
        id: 23,
        plan_id: 21,
        item_index: 1,
        tool_name: "queue_transcription",
        audio_id: 3,
        before: { transcript_status: "none", active_task: false },
        after: { endpoint: "http://127.0.0.1:8000/v1", model_name: "offline", chunking_enabled: true },
        status: "pending"
      }]
    };
    const run = {
      id: 9,
      conversation_id: 7,
      user_message_id: 8,
      status: "done" as const,
      scope: { kind: "library" as const },
      retrieval_mode: "fts",
      created_at: "2026-08-20T00:00:00Z",
      updated_at: "2026-08-20T00:00:01Z",
      operation_plan: plan
    };
    vi.mocked(api.listAgentConversations).mockResolvedValue([conversation]);
    vi.mocked(api.getAgentConversation).mockResolvedValue({ ...conversation, runs: [run] });
    vi.mocked(api.approveAgentOperationPlan).mockResolvedValue({ ...plan, status: "done" });
    renderPanel();

    expect(await screen.findByText(/新标题/)).toBeInTheDocument();
    const warning = screen.getByText(/WAV 切片|WAV chunks/);
    expect(warning).toHaveTextContent("http://127.0.0.1:8000/v1");
    expect(warning).toHaveTextContent("offline");
    fireEvent.click(screen.getByRole("button", { name: /批准并执行|Approve and execute/ }));
    await waitFor(() => {
      expect(api.approveAgentOperationPlan).toHaveBeenCalledWith(21, "a".repeat(64));
    });
  });

  it("keeps the last selected conversation when responses arrive out of order", async () => {
    const second = { ...conversation, id: 8, title: "第二会话" };
    vi.mocked(api.listAgentConversations).mockResolvedValue([conversation, second]);
    vi.mocked(api.getAgentConversation).mockResolvedValue(conversation);
    renderPanel();

    const firstButton = await screen.findByRole("button", { name: /新会话/ });
    const secondButton = screen.getByRole("button", { name: /第二会话/ });
    const pendingSecond = deferred<AgentConversation>();
    vi.mocked(api.getAgentConversation).mockReset();
    vi.mocked(api.getAgentConversation)
      .mockImplementationOnce(() => pendingSecond.promise)
      .mockResolvedValueOnce(conversation);

    fireEvent.click(secondButton);
    fireEvent.click(firstButton);
    await waitFor(() => expect(firstButton).toHaveAttribute("aria-current", "page"));

    await act(async () => {
      pendingSecond.resolve(second);
      await pendingSecond.promise;
    });

    expect(firstButton).toHaveAttribute("aria-current", "page");
    expect(secondButton).not.toHaveAttribute("aria-current");
  });
});
