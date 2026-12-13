import { DialogProvider } from "./dialog/UnifiedDialog";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "../api";
import { LocaleProvider } from "../i18n/LocaleProvider";
import type { OrganizationRun } from "../types";
import OrganizationPanel from "./OrganizationPanel";

vi.mock("../api", () => ({
  api: {
    listOrganizationRuns: vi.fn(),
    deleteOrganizationRun: vi.fn(),
    previewOrganizationRun: vi.fn(),
    getOrganizationRun: vi.fn(),
    getOrganizationRunStatus: vi.fn(),
    listOrganizationProposals: vi.fn(),
    createOrganizationRun: vi.fn(),
    decideOrganizationProposal: vi.fn(),
    applyOrganizationRun: vi.fn()
  }
}));

const run: OrganizationRun = {
  id: 8,
  status: "awaiting_review",
  current_stage: "review",
  scope: { kind: "audio", audio_id: 7 },
  options: {
    transcribe_missing: false,
    generate_corrections: true,
    generate_tags: true,
    generate_description: true,
    generate_chapters: true
  },
  target_count: 1,
  processed_count: 1,
  failed_count: 0,
  pending_review_count: 1,
  remote_characters: 12,
  created_at: "2026-08-23T00:00:00Z",
  updated_at: "2026-08-23T00:00:01Z",
  steps: [{
    id: 1,
    run_id: 8,
    stage: "review",
    step_index: 3,
    status: "running",
    processed_count: 1,
    failed_count: 0,
    updated_at: "2026-08-23T00:00:01Z"
  }],
  proposals: [{
    id: 20,
    run_id: 8,
    audio_id: 7,
    audio_title: "Synthetic recording",
    source_transcript_id: 3,
    source_segment_id: 4,
    kind: "correction",
    status: "pending",
    original_value: { text: "Audx" },
    proposed_value: { text: "Audux" },
    evidence: [{ segment_id: 4, start_seconds: 2, end_seconds: 3, quote: "Audx" }],
    diff: [{ op: "insert", before: "", after: "u" }],
    rationale: "品牌名拼写",
    confidence: "high",
    created_at: "2026-08-23T00:00:01Z",
    updated_at: "2026-08-23T00:00:01Z"
  }]
};

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((next) => {
    resolve = next;
  });
  return { promise, resolve };
}

const props = {
  selected: { id: 7, file_path: "/library/a.mp3", file_name: "a.mp3", title_original: "A", transcript_status: "done", ai_status: "none", play_count: 0, last_position_seconds: 0, is_favorite: false, is_missing: false, created_at: "", updated_at: "" },
  selectedAudioIds: new Set<number>(),
  selectedPlaylistId: null,
  activeSavedViewId: null,
  playlists: [],
  savedViews: [],
  tags: [],
  roots: [],
  notify: vi.fn(),
  onPlayEvidence: vi.fn().mockResolvedValue(undefined)
};

function renderPanel() {
  return render(
    <LocaleProvider><DialogProvider>
      <OrganizationPanel {...props} />
    </DialogProvider></LocaleProvider>
  );
}

describe("OrganizationPanel", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.previewOrganizationRun).mockResolvedValue({
      target_ids: [7], asr_ids: [], llm_ids: [7], text_only: 0, resume_review: false,
      character_limit: 12000, providers: { llm: { endpoint: "http://localhost/v1", model: "stub" } }, fingerprint: "preview"
    });
    vi.mocked(api.listOrganizationRuns).mockResolvedValue([run]);
    vi.mocked(api.getOrganizationRun).mockResolvedValue(run);
    const { proposals: _page, ...status } = run;
    vi.mocked(api.getOrganizationRunStatus).mockResolvedValue({ ...status, pending_review_count: 0 });
    vi.mocked(api.createOrganizationRun).mockResolvedValue({ ...run, id: 9, status: "pending", proposals: [] });
    vi.mocked(api.decideOrganizationProposal).mockResolvedValue({ ...run.proposals![0], status: "accepted" });
    vi.mocked(api.applyOrganizationRun).mockResolvedValue({ ...run, status: "done", pending_review_count: 0 });
  });

  it("requires explicit confirmation to remove finished history", async () => {
    const done = { ...run, status: "done", pending_review_count: 0 };
    vi.mocked(api.listOrganizationRuns).mockResolvedValueOnce([done]).mockResolvedValue([]);
    vi.mocked(api.getOrganizationRun).mockResolvedValue(done);
    renderPanel();
    expect(await screen.findByText(/Synthetic recording/)).toBeInTheDocument();
    const name = /删除整理记录|Delete run history/;
    fireEvent.click(screen.getByRole("button", { name }));
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent(/已应用的改动|Applied changes/);
    expect(api.deleteOrganizationRun).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole("button", { name }));
    await waitFor(() => expect(api.deleteOrganizationRun).toHaveBeenCalledWith(8));
    await waitFor(() => expect(screen.queryByText(/Synthetic recording/)).not.toBeInTheDocument());
  });

  it("keeps loaded pages while reviewing later proposals", async () => {
    const second = { ...run.proposals![0], id: 21, proposed_value: { text: "Second" } };
    vi.mocked(api.getOrganizationRun).mockResolvedValue({
      ...run, proposal_counts: { pending: 2 }, pending_review_count: 2
    });
    const { proposals: _page, ...status } = run;
    vi.mocked(api.getOrganizationRunStatus).mockResolvedValue(status);
    vi.mocked(api.listOrganizationProposals).mockResolvedValue({ items: [second], total: 2, offset: 1, limit: 50 });
    vi.mocked(api.decideOrganizationProposal).mockResolvedValue({ ...second, status: "accepted" });
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: /1\/2/ }));
    await screen.findByText("Second", { selector: "strong" });
    expect(api.listOrganizationProposals).toHaveBeenCalledWith(8, 1);
    fireEvent.click(screen.getAllByRole("button", { name: /^(接受|Accept)$/ })[1]);
    await waitFor(() => expect(api.getOrganizationRunStatus).toHaveBeenCalledWith(8));
    expect(screen.getByText("Second", { selector: "strong" })).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /^(接受|Accept)$/ })).toHaveLength(1);
    expect(api.getOrganizationRun).toHaveBeenCalledTimes(1);
  });

  it("polls status until review and then requests the first page", async () => {
    vi.mocked(api.getOrganizationRun).mockResolvedValueOnce({ ...run, status: "running", proposals: [] });
    vi.mocked(api.getOrganizationRunStatus).mockResolvedValue(run);
    renderPanel();
    await waitFor(() => expect(api.getOrganizationRunStatus).toHaveBeenCalledWith(8), { timeout: 3000 });
    await screen.findByRole("textbox", { name: /接受前编辑|Edit before accepting/ });
    expect(api.getOrganizationRun).toHaveBeenCalledTimes(2);
  });

  it("creates a frozen run for the selected scope", async () => {
    renderPanel();
    await screen.findByText(/整理 Run #8|Organization run #8/);
    fireEvent.click(screen.getByRole("button", { name: /创建整理 Run|Create organization run/ }));

    expect(await screen.findByText(/12,000/)).toBeInTheDocument();
    expect(api.createOrganizationRun).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: /确认并开始|Confirm and start/ }));
    await waitFor(() => expect(api.createOrganizationRun).toHaveBeenCalledWith(
      { kind: "library" },
      expect.objectContaining({ generate_corrections: true, transcribe_missing: false }), "preview"
    ));
  });

  it("accepts an edited correction and plays its evidence", async () => {
    renderPanel();
    const editor = await screen.findByRole("textbox", { name: /接受前编辑|Edit before accepting/ });
    expect(screen.getByLabelText(/逐字勘误差异|Exact correction diff/)).toHaveTextContent("u");
    fireEvent.change(editor, { target: { value: "Audux App" } });
    fireEvent.click(screen.getByRole("button", { name: /^(接受|Accept)$/ }));
    await waitFor(() => expect(api.decideOrganizationProposal).toHaveBeenCalledWith(
      20,
      "accepted",
      { text: "Audux App" }
    ));

    fireEvent.click(screen.getByRole("button", { name: /Audx/ }));
    expect(props.onPlayEvidence).toHaveBeenCalledWith(7, 2);
  });

  it("keeps the last selected run when responses arrive out of order", async () => {
    const second = { ...run, id: 9 };
    vi.mocked(api.listOrganizationRuns).mockResolvedValue([run, second]);
    vi.mocked(api.getOrganizationRun).mockResolvedValue(run);
    renderPanel();

    await screen.findByText(/整理 Run #8|Organization run #8/);
    const firstButton = screen.getByRole("button", { name: /#8/ });
    const secondButton = screen.getByRole("button", { name: /#9/ });
    const pendingSecond = deferred<OrganizationRun>();
    vi.mocked(api.getOrganizationRun).mockReset();
    vi.mocked(api.getOrganizationRun)
      .mockImplementationOnce(() => pendingSecond.promise)
      .mockResolvedValueOnce(run);

    fireEvent.click(secondButton);
    fireEvent.click(firstButton);
    await waitFor(() => expect(screen.getByRole("heading", {
      name: /整理 Run #8|Organization run #8/
    })).toBeInTheDocument());

    await act(async () => {
      pendingSecond.resolve(second);
      await pendingSecond.promise;
    });

    expect(screen.getByRole("heading", {
      name: /整理 Run #8|Organization run #8/
    })).toBeInTheDocument();
  });
});
