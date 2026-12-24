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
    previewOrganizationDeletion: vi.fn(),
    deleteOrganizationRun: vi.fn(),
    previewOrganizationRun: vi.fn(),
    getOrganizationRun: vi.fn(),
    getOrganizationRunStatus: vi.fn(),
    listOrganizationFailures: vi.fn(),
    listOrganizationProposals: vi.fn(),
    createOrganizationRun: vi.fn(),
    decideOrganizationProposal: vi.fn(),
    applyOrganizationRun: vi.fn()
  }
}));

const run: OrganizationRun = {
  id: 8,
  attempt: 1,
  status: "awaiting_review",
  can_retry: false,
  review_revision: "initial",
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
    evidence_media_version: "fixture",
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
  selected: { id: 7, media_version: "fixture", cover_revision: "cover", file_path: "/library/a.mp3", file_name: "a.mp3", title_original: "A", transcript_status: "done", ai_status: "none", play_count: 0, last_position_seconds: 0, is_favorite: false, is_missing: false, created_at: "", updated_at: "" },
  selectedAudioIds: new Set<number>(),
  selectedMediaVersions: new Map<number, string>(),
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
    vi.mocked(api.previewOrganizationDeletion).mockResolvedValue({
      attempt: 2, proposal_count: 7, audit_count: 31, revision: "deletion-version"
    });
    vi.mocked(api.previewOrganizationRun).mockResolvedValue({
      members: [], target_ids: [7], asr_ids: [], llm_ids: [7], text_only: 0, resume_review: false,
      character_limit: 12000, providers: { llm: { endpoint: "http://localhost/v1", model: "stub" } }, fingerprint: "preview"
    });
    vi.mocked(api.listOrganizationRuns).mockResolvedValue([run]);
    vi.mocked(api.getOrganizationRun).mockResolvedValue(run);
    const { proposals: _page, review_revision: _revision, ...status } = run;
    vi.mocked(api.getOrganizationRunStatus).mockResolvedValue({ ...status, pending_review_count: 0 });
    vi.mocked(api.createOrganizationRun).mockResolvedValue({ ...run, id: 9, status: "pending", proposals: [] });
    vi.mocked(api.decideOrganizationProposal).mockResolvedValue({ ...run.proposals![0], review_revision: "next", status: "accepted" });
    vi.mocked(api.applyOrganizationRun).mockResolvedValue({ ...run, status: "done", pending_review_count: 0 });
  });

  it("keeps drafts and reloads the latest value after a conflicting decision", async () => {
    vi.mocked(api.getOrganizationRun).mockResolvedValueOnce(run).mockResolvedValueOnce({
      ...run, review_revision: "changed",
      proposals: [{ ...run.proposals![0], proposed_value: { text: "new value" } }]
    });
    vi.mocked(api.decideOrganizationProposal).mockRejectedValueOnce(
      Object.assign(new Error("Review changed"), { code: "organization.review_changed" })
    );
    renderPanel();
    const editor = await screen.findByRole("textbox", { name: /接受前编辑|Edit before accepting/ });
    fireEvent.change(editor, { target: { value: "draft" } });
    fireEvent.click(screen.getByRole("button", { name: /^(接受|Accept)$/ }));
    expect(await screen.findByText(/new value/)).toBeInTheDocument();
    expect(editor).toHaveValue("draft");
    fireEvent.click(screen.getByRole("button", { name: /^(接受|Accept)$/ }));
    await waitFor(() => expect(api.decideOrganizationProposal).toHaveBeenLastCalledWith(
      20, "accepted", "changed", { text: "draft" }
    ));
  });

  it("replaces the visible failure page even when thousands of targets failed", async () => {
    const target = (id: number) => ({ id, audio_id: id, status: "failed", title: String(id), error_message: "missing" });
    vi.mocked(api.getOrganizationRun).mockResolvedValueOnce({
      ...run, failure_counts: { failed: 10000 }, targets: Array.from({ length: 50 }, (_, i) => target(i))
    });
    vi.mocked(api.listOrganizationFailures).mockResolvedValueOnce({
      items: Array.from({ length: 50 }, (_, i) => target(i + 50)), offset: 50, limit: 50,
      total: 10000, counts: { failed: 10000 }
    });
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: /下一页失败记录|Next failures/ }));
    expect(await screen.findByText("51–100 / 10000")).toBeInTheDocument();
    expect(api.listOrganizationFailures).toHaveBeenCalledWith(8, 50);
    expect(screen.getAllByText(/missing/, { selector: ".organization-target-errors p" })).toHaveLength(50);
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
    expect(dialog).toHaveTextContent(/2.*7.*31/);
    expect(api.deleteOrganizationRun).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole("button", { name }));
    await waitFor(() => expect(api.deleteOrganizationRun).toHaveBeenCalledWith(8, "deletion-version"));
    await waitFor(() => expect(screen.queryByText(/Synthetic recording/)).not.toBeInTheDocument());
  });

  it("keeps loaded pages while reviewing later proposals", async () => {
    const second = { ...run.proposals![0], id: 21, proposed_value: { text: "Second" } };
    vi.mocked(api.getOrganizationRun).mockResolvedValue({
      ...run, proposal_counts: { pending: 2 }, pending_review_count: 2
    });
    const { proposals: _page, review_revision: _revision, ...status } = run;
    vi.mocked(api.getOrganizationRunStatus).mockResolvedValue(status);
    vi.mocked(api.listOrganizationProposals).mockResolvedValue({ items: [second], review_revision: "initial", total: 2, offset: 1, limit: 50 });
    vi.mocked(api.decideOrganizationProposal).mockResolvedValue({ ...second, review_revision: "next", status: "accepted" });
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

  it.each(["audio", "selection"])("requires review of changed %s before submission", async (kind) => {
    vi.mocked(api.previewOrganizationRun).mockResolvedValueOnce({
      members: [{ audio_id: 7, media_version: "new", title: "Replacement" }],
      target_ids: [7], asr_ids: [7], llm_ids: [], text_only: 0, resume_review: false,
      character_limit: 0, providers: { asr: { model: "stub" } }, fingerprint: "replacement"
    });
    render(<LocaleProvider><DialogProvider>
      <OrganizationPanel {...props} selectedAudioIds={new Set([7])} selectedMediaVersions={new Map([[7, "fixture"]])} />
    </DialogProvider></LocaleProvider>);
    fireEvent.click(await screen.findByRole("combobox", { name: /目标范围|Target scope/ }));
    const label = kind === "audio" ? /当前音频|Current audio/ : /已选择的|selected audio items/;
    fireEvent.click(await screen.findByRole("option", { name: label }));
    fireEvent.click(screen.getByRole("button", { name: /创建整理 Run|Create organization run/ }));
    expect(await screen.findByText(/Replacement/)).toBeInTheDocument();
    expect(api.createOrganizationRun).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: /核对并继续预览|Review and continue/ }));
    const submit = await screen.findByRole("button", { name: /确认并开始|Confirm and start/ });
    expect(api.createOrganizationRun).not.toHaveBeenCalled();
    fireEvent.click(submit);
    await waitFor(() => expect(api.createOrganizationRun).toHaveBeenCalledTimes(1));
    expect(api.createOrganizationRun).toHaveBeenCalledWith(expect.objectContaining({ kind }), expect.anything(), "replacement");
  });

  it("keeps stale evidence readable without playing a replacement", async () => {
    vi.mocked(api.getOrganizationRun).mockResolvedValueOnce({
      ...run, proposals: [{ ...run.proposals![0], status: "stale", evidence_media_version: null }]
    });
    renderPanel();
    const button = await screen.findByRole("button", { name: /Audx/ });
    expect(button).toBeDisabled();
    fireEvent.click(button);
    expect(props.onPlayEvidence).not.toHaveBeenCalled();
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
      "initial",
      { text: "Audux App" }
    ));

    fireEvent.click(screen.getByRole("button", { name: /Audx/ }));
    expect(props.onPlayEvidence).toHaveBeenCalledWith(7, 2, "fixture");
  });

  it("allows withdrawal before applying and preserves the proposal", async () => {
    vi.mocked(api.getOrganizationRun).mockResolvedValueOnce({
      ...run, proposal_counts: { accepted: 1 }, pending_review_count: 0,
      proposals: [{ ...run.proposals![0], review_revision: "next", status: "accepted" }]
    });
    vi.mocked(api.decideOrganizationProposal).mockResolvedValueOnce(run.proposals![0]);
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: /撤回接受|Undo acceptance/ }));
    expect(api.decideOrganizationProposal).toHaveBeenCalledWith(20, "pending", "initial", undefined);
    expect(await screen.findByRole("textbox", { name: /接受前编辑|Edit before accepting/ })).toHaveValue("Audux");
    expect(api.applyOrganizationRun).not.toHaveBeenCalled();
  });

  const otherRun: OrganizationRun = {
    ...run, id: 9, status: "done", pending_review_count: 0, proposals: [], steps: []
  };
  const editor = () => screen.findByRole("textbox", { name: /接受前编辑|Edit before accepting/ });
  const pick = (id: number) => fireEvent.click(screen.getByText("#" + id, { selector: ".organization-run strong" }));

  it.each([false, true])("handles a decision on the displayed run after switching fails (conflict=%s)", async (conflict) => {
    vi.mocked(api.listOrganizationRuns).mockResolvedValue([run, otherRun]);
    vi.mocked(api.getOrganizationRun).mockImplementation(async id => {
      if (id === 9) throw Object.assign(new Error("Unavailable"), { status: 404 });
      return run;
    });
    if (conflict) {
      vi.mocked(api.decideOrganizationProposal).mockRejectedValueOnce(
        Object.assign(new Error("Review changed"), { code: "organization.review_changed" })
      );
    }
    renderPanel();
    await editor();
    pick(9);
    await waitFor(() => expect(props.notify).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole("button", { name: /^(接受|Accept)$/ }));
    expect(api.decideOrganizationProposal).toHaveBeenCalledWith(20, "accepted", "initial", undefined);
    if (conflict) {
      await waitFor(() => expect(props.notify).toHaveBeenCalledTimes(2));
      expect(api.getOrganizationRun).toHaveBeenLastCalledWith(8);
    } else {
      await screen.findByRole("button", { name: /撤回接受|Undo acceptance/ });
      expect(api.getOrganizationRunStatus).toHaveBeenCalledWith(8);
    }
  });

  it("resumes status polling on the displayed run after another run fails to load", async () => {
    const running = { ...run, status: "running", proposals: [] };
    vi.mocked(api.listOrganizationRuns).mockResolvedValue([running, otherRun]);
    vi.mocked(api.getOrganizationRun).mockResolvedValueOnce(running).mockRejectedValueOnce(new Error("Unavailable"));
    vi.mocked(api.getOrganizationRunStatus).mockResolvedValue(run);
    renderPanel();
    await screen.findByText(/整理 Run #8|Organization run #8/);
    pick(9);
    await waitFor(() => expect(props.notify).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(api.getOrganizationRunStatus).toHaveBeenCalledWith(8), { timeout: 3000 });
    expect(await editor()).toBeInTheDocument();
    expect(api.getOrganizationRun).toHaveBeenLastCalledWith(8);
  });

  it.each([true, false])("keeps drafts of other runs when deleting history (success=%s)", async (success) => {
    vi.mocked(api.listOrganizationRuns).mockResolvedValueOnce([run, otherRun]).mockResolvedValue([run]);
    vi.mocked(api.getOrganizationRun).mockImplementation(async id => id === 9 ? otherRun : run);
    if (success) vi.mocked(api.deleteOrganizationRun).mockResolvedValue({ ok: true });
    else vi.mocked(api.deleteOrganizationRun).mockRejectedValueOnce(new Error("Unavailable"));
    renderPanel();
    fireEvent.change(await editor(), { target: { value: "draft" } });
    pick(9);
    const name = /^(删除整理记录|Delete run history)$/;
    fireEvent.click(await screen.findByRole("button", { name }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name }));
    await waitFor(() => expect(api.deleteOrganizationRun).toHaveBeenCalledWith(9, "deletion-version"));
    if (!success) {
      await waitFor(() => expect(props.notify).toHaveBeenCalledTimes(1));
      pick(8);
    }
    expect(await editor()).toHaveValue("draft");
  });

  it.each(["organization.review_changed", "organization.review_closed"])(
    "keeps the new selection when an earlier decision fails with %s", async code => {
      let reject!: (failure: Error) => void;
      let resolve!: (value: OrganizationRun) => void;
      const loading = new Promise<OrganizationRun>(ok => { resolve = ok; });
      vi.mocked(api.listOrganizationRuns).mockResolvedValue([run, otherRun]);
      vi.mocked(api.getOrganizationRun).mockImplementation(id => id === 9 ? loading : Promise.resolve(run));
      vi.mocked(api.decideOrganizationProposal).mockReturnValueOnce(new Promise((_, bad) => { reject = bad; }));
      renderPanel();
      fireEvent.click(await screen.findByRole("button", { name: /^(接受|Accept)$/ }));
      pick(9);
      await waitFor(() => expect(api.getOrganizationRun).toHaveBeenCalledWith(9));
      await act(async () => reject(Object.assign(new Error("stale"), { code })));
      await act(async () => resolve(otherRun));
      expect(document.querySelector(".organization-run.active strong")).toHaveTextContent("#9");
      expect(vi.mocked(api.getOrganizationRun).mock.calls.map(([id]) => id)).toEqual([8, 9]);
    }
  );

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
