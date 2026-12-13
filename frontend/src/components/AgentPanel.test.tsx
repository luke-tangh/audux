import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "../api";
import { LocaleProvider } from "../i18n/LocaleProvider";
import type { AgentConversation } from "../types";
import AgentPanel from "./AgentPanel";

vi.mock("../api", () => ({
  api: {
    listAgentConversations: vi.fn(),
    createAgentConversation: vi.fn(),
    getAgentConversation: vi.fn(),
    updateAgentConversation: vi.fn(),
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
    <LocaleProvider>
      <AgentPanel
        selected={null}
        selectedAudioIds={new Set()}
        selectedPlaylistId={null}
        activeSavedViewId={null}
        playlists={[]}
        savedViews={[]}
        tags={[]}
        roots={[]}
        notify={vi.fn()}
        onPlayCitation={onPlayCitation}
      />
    </LocaleProvider>
  );
  return onPlayCitation;
}

describe("AgentPanel", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.listAgentConversations).mockResolvedValue([]);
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
    fireEvent.change(question, { target: { value: "长期记忆有哪些建议？" } });
    fireEvent.click(screen.getByRole("button", { name: /发送|Send/ }));

    await waitFor(() => {
      expect(api.createAgentConversation).toHaveBeenCalledWith({ scope: { kind: "library" } });
      expect(api.createAgentRun).toHaveBeenCalledWith(7, "长期记忆有哪些建议？");
    });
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
    expect(onPlayCitation).toHaveBeenCalledWith(3, 42);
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
    vi.mocked(api.listAgentConversations).mockResolvedValue([{ ...conversation, runs: [run] }]);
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
