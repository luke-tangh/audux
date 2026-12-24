import { useDialog } from "./dialog/UnifiedDialog";
import { useSubmissionPreview } from "../hooks/useSubmissionPreview";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { toErrorMessage } from "../i18n/errors";

import { api } from "../api";
import type { OrganizationProposalDecision } from "../api/generated";
import type {
  AgentScope,
  AudioItem,
  LibraryRoot,
  OrganizationProposal,
  OrganizationProposalKind,
  OrganizationRun,
  OrganizationRunOptions,
  Playlist,
  SavedView,
  Tag
} from "../types";
import {
  Button,
  CheckboxField,
  MaterialIcon,
  SelectField,
  StatusPill,
  TextField,
  TextareaField
} from "./ui";
import { usePolling } from "../hooks/usePolling";
import { changedSelection, serializeAgentScope, useAgentScopeOptions } from "../hooks/useAgentScopeOptions";
import { TERMINAL_ORGANIZATION_STATUSES } from "../constants";

type Props = {
  selected: AudioItem | null;
  selectedAudioIds: Set<number>;
  selectedMediaVersions: ReadonlyMap<number, string>;
  selectedPlaylistId: number | null;
  activeSavedViewId: number | null;
  selectedTag?: string;
  selectedLibraryRootId?: number;
  playlists: Playlist[];
  savedViews: SavedView[];
  tags: Tag[];
  roots: LibraryRoot[];
  notify: (message: string, tone?: "info" | "success" | "error") => void;
  onPlayEvidence: (audioId: number, seconds: number, mediaVersion: string) => Promise<void>;
};

const DEFAULT_OPTIONS: OrganizationRunOptions = {
  transcribe_missing: false,
  generate_corrections: true,
  generate_tags: true,
  generate_description: true,
  generate_chapters: true
};

function objectValue(value: unknown, key: string): string {
  if (!value || typeof value !== "object") return "";
  const result = (value as Record<string, unknown>)[key];
  return result === undefined || result === null ? "" : String(result);
}

function proposalSummary(proposal: OrganizationProposal): string {
  if (proposal.kind === "tag") return `#${objectValue(proposal.proposed_value, "name")}`;
  if (proposal.kind === "chapter") {
    return `${objectValue(proposal.proposed_value, "title")} · ${objectValue(proposal.proposed_value, "start_seconds")}–${objectValue(proposal.proposed_value, "end_seconds")}s`;
  }
  return objectValue(proposal.proposed_value, "text");
}

export default function OrganizationPanel(props: Props) {
  const { t } = useTranslation();
  const preview = useSubmissionPreview();
  const dialog = useDialog();
  const [moreRuns, setMoreRuns] = useState(false);
  const [runs, setRuns] = useState<OrganizationRun[]>([]);
  const [active, setActive] = useState<OrganizationRun | null>(null);
  const [scope, setScope] = useState<AgentScope>({ kind: "library" });
  const [options, setOptions] = useState(DEFAULT_OPTIONS);
  const [draftsByRun, setDraftsByRun] = useState<Record<number, Record<number, string>>>({});
  const drafts = (active && draftsByRun[active.id]) ?? {};
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const runRequestSeqRef = useRef(0);
  const pendingSelectionRef = useRef<number | null>(null);
  // A requested run only owns the panel once its detail has loaded.
  const displayedRunRef = useRef<{ id: number } | null>(null);

  const scopeOptions = useAgentScopeOptions({
    scope,
    selected: props.selected,
    selectedAudioIds: props.selectedAudioIds,
    selectedPlaylistId: props.selectedPlaylistId,
    activeSavedViewId: props.activeSavedViewId,
    selectedTag: props.selectedTag,
    selectedLibraryRootId: props.selectedLibraryRootId,
    playlists: props.playlists,
    savedViews: props.savedViews,
    tags: props.tags,
    roots: props.roots
  });

  const [failureOffset, setFailureOffset] = useState(0);

  async function selectRun(id: number, requestSeq?: number) {
    const seq = requestSeq ?? ++runRequestSeqRef.current;
    pendingSelectionRef.current = seq;
    try {
      const run = await api.getOrganizationRun(id);
      if (seq !== runRequestSeqRef.current) return;
      displayedRunRef.current = { id: run.id };
      setFailureOffset(0);
      setActive(run);
    } catch (error) {
      if (seq === runRequestSeqRef.current) throw error;
    } finally {
      if (pendingSelectionRef.current === seq) pendingSelectionRef.current = null;
    }
  }

  async function loadRuns(preferredId?: number) {
    const seq = ++runRequestSeqRef.current;
    const rows = await api.listOrganizationRuns();
    if (seq !== runRequestSeqRef.current) return;
    setRuns(rows);
    setMoreRuns(rows.length === 50);
    const runId = preferredId ?? displayedRunRef.current?.id ?? rows[0]?.id;
    if (runId) await selectRun(runId, seq);
    else {
      displayedRunRef.current = null;
      setActive(null);
    }
  }

  useEffect(() => {
    loadRuns()
      .catch((error) => props.notify(toErrorMessage(error), "error"))
      .finally(() => setLoading(false));
  }, []);

  usePolling({
    enabled: Boolean(
      active &&
        !TERMINAL_ORGANIZATION_STATUSES.has(active.status) &&
        active.status !== "awaiting_review"
    ),
    intervalMs: 1200,
    task: async () => {
      if (!active || pendingSelectionRef.current !== null) return;
      const expectedRunId = active.id;
      const expectedSeq = runRequestSeqRef.current;
      const run = await api.getOrganizationRunStatus(expectedRunId);
      if (
        expectedSeq !== runRequestSeqRef.current ||
        displayedRunRef.current?.id !== expectedRunId
      ) return;
      if (
        TERMINAL_ORGANIZATION_STATUSES.has(run.status) ||
        run.status === "awaiting_review"
      ) {
        await loadRuns(run.id);
      } else {
        setActive((current) => current?.id === run.id ? { ...current, ...run } : current);
      }
    },
    onError: (error) =>
      props.notify(toErrorMessage(error), "error")
  });

  async function createRun() {
    if (busy) return;
    const expectedSeq = runRequestSeqRef.current;
    setBusy(true);
    try {
      const info = await api.previewOrganizationRun(scope, options);
      if (expectedSeq !== runRequestSeqRef.current) return;
      const changed = changedSelection(scope, info.members, props);
      if (changed.length && !await dialog.confirm({
        title: t("organization.changedTitle", { count: changed.length }),
        message: t("organization.changedMessage"),
        details: <ul>{changed.map(member =>
          <li key={member.audio_id}>#{member.audio_id} · {member.title}</li>
        )}</ul>,
        confirmLabel: t("organization.reviewChanges"),
        cancelLabel: t("common.actions.cancel"),
        tone: "privacy"
      })) return;
      if (expectedSeq !== runRequestSeqRef.current || !await preview.organization(info)) return;
      if (expectedSeq !== runRequestSeqRef.current) return;
      const run = await api.createOrganizationRun(scope, options, info.fingerprint);
      if (expectedSeq !== runRequestSeqRef.current) return;
      await loadRuns(run.id);
      props.notify(t("organization.created"), "success");
    } catch (error) {
      props.notify(toErrorMessage(error), "error");
    } finally {
      setBusy(false);
    }
  }

  function editProposal(proposal: OrganizationProposal, value: string) {
    setDraftsByRun((current) => ({
      ...current,
      [proposal.run_id]: { ...current[proposal.run_id], [proposal.id]: value }
    }));
  }

  function editedValue(proposal: OrganizationProposal): unknown {
    const draft = drafts[proposal.id];
    if (draft === undefined) return undefined;
    if (proposal.kind === "tag") return { ...(proposal.proposed_value as object), name: draft };
    if (proposal.kind === "correction" || proposal.kind === "description") {
      return { ...(proposal.proposed_value as object), text: draft };
    }
    return undefined;
  }

  async function reviewError(error: unknown, runId: number) {
    if (displayedRunRef.current?.id !== runId) return;
    props.notify(toErrorMessage(error), "error");
    if (pendingSelectionRef.current !== null) return;
    if (["organization.review_changed", "organization.review_closed"].includes((error as {code?: string})?.code ?? "")) {
      await selectRun(runId).catch(err => props.notify(toErrorMessage(err), "error"));
    }
  }

  async function decide(proposal: OrganizationProposal, decision: OrganizationProposalDecision["decision"]) {
    if (!active?.review_revision) return;
    const runId = proposal.run_id;
    const displayed = displayedRunRef.current;
    if (displayed?.id !== runId) return;
    const draft = drafts[proposal.id];
    if (decision === "accepted" && draft !== undefined) {
      const limit = proposal.kind === "description" ? 4000 : proposal.kind === "tag" ? 80 : 20000;
      if (!draft.trim() || Array.from(draft).length > limit) {
        props.notify(t("errors.organization.invalid_text", { limit }), "error");
        return;
      }
    }
    setBusy(true);
    try {
      const updated = await api.decideOrganizationProposal(
        proposal.id, decision, active.review_revision, decision === "accepted" ? editedValue(proposal) : undefined
      );
      if (displayedRunRef.current !== displayed) return;
      setActive((current) => {
        if (!current || current.id !== runId) return current;
        const counts = { ...current.proposal_counts };
        counts.pending ??= current.pending_review_count;
        counts[proposal.status] = Math.max(0, (counts[proposal.status] ?? 1) - 1);
        counts[updated.status] = (counts[updated.status] ?? 0) + 1;
        return {
          ...current,
          review_revision: updated.review_revision,
          proposal_counts: counts,
          pending_review_count: counts.pending,
          proposals: current.proposals?.map((item) => item.id === updated.id ? updated : item)
        };
      });
      const status = await api.getOrganizationRunStatus(runId);
      if (displayedRunRef.current !== displayed) return;
      setActive((current) => current?.id === runId ? { ...current, ...status } : current);
      setRuns((rows) => rows.map((row) => row.id === runId ? { ...row, ...status } : row));
    } catch (error) {
      if (displayedRunRef.current === displayed) await reviewError(error, runId);
    } finally {
      setBusy(false);
    }
  }

  async function applyCategory(kind: OrganizationProposalKind) {
    if (!active?.review_revision) return;
    const runId = active.id;
    setBusy(true);
    try {
      const run = await api.applyOrganizationRun(runId, [kind], active.review_revision);
      if (displayedRunRef.current?.id !== runId || pendingSelectionRef.current !== null) return;
      await loadRuns(run.id);
      props.notify(t("organization.applied"), "success");
    } catch (error) {
      await reviewError(error, runId);
    } finally {
      setBusy(false);
    }
  }

  async function runAction(action: "cancel" | "retry") {
    if (!active) return;
    const runId = active.id;
    setBusy(true);
    try {
      const run = action === "cancel"
        ? await api.cancelOrganizationRun(runId, active.attempt)
        : await preview.retryOrganization(runId);
      if (!run) return;
      if (displayedRunRef.current?.id !== runId || pendingSelectionRef.current !== null) return;
      await loadRuns(run.id);
    } catch (error) {
      props.notify(toErrorMessage(error), "error");
    } finally {
      setBusy(false);
    }
  }

  async function clearHistory(id: number) {
    setBusy(true);
    try {
      const preview = await api.previewOrganizationDeletion(id);
      if (displayedRunRef.current?.id !== id || pendingSelectionRef.current !== null) return;
      if (!await dialog.confirm({
        title: t("organization.deleteTitle", { id }),
        message: t("organization.deleteNotice", {
          attempt: preview.attempt, proposals: preview.proposal_count, events: preview.audit_count
        }),
        destructive: true, tone: "danger", confirmLabel: t("organization.delete")
      })) return;
      await api.deleteOrganizationRun(id, preview.revision);
      if (displayedRunRef.current?.id === id) {
        displayedRunRef.current = null;
        setActive(null);
      }
      setDraftsByRun((current) => {
        const next = { ...current };
        delete next[id];
        return next;
      });
      if (pendingSelectionRef.current === null) await loadRuns();
      else setRuns(rows => rows.filter(row => row.id !== id));
    } catch (error) {
      props.notify(toErrorMessage(error), "error");
    } finally {
      setBusy(false);
    }
  }

  async function loadMoreRuns() {
    setBusy(true);
    try {
      const rows = await api.listOrganizationRuns(runs.length);
      setMoreRuns(rows.length === 50);
      setRuns((current) => [...current, ...rows.filter(row => !current.some(prev => prev.id === row.id))]);
    } catch (error) {
      props.notify(toErrorMessage(error), "error");
    } finally {
      setBusy(false);
    }
  }

  async function loadMoreProposals() {
    if (!active || busy) return;
    const seq = runRequestSeqRef.current;
    setBusy(true);
    try {
      const page = await api.listOrganizationProposals(active.id, active.proposals?.length ?? 0);
      if (seq !== runRequestSeqRef.current || displayedRunRef.current?.id !== active.id) return;
      if (page.review_revision !== active.review_revision) {
        props.notify(t("errors.organization.review_changed"), "error");
        await selectRun(active.id);
        return;
      }
      setActive({ ...active, proposals: [...(active.proposals || []), ...page.items] });
    } catch (error) {
      props.notify(toErrorMessage(error), "error");
    } finally {
      setBusy(false);
    }
  }

  const failureTotal = Object.values(active?.failure_counts ?? {}).reduce((sum, count) => sum + count, 0);

  async function loadFailures(offset: number) {
    if (!active || busy) return;
    const seq = runRequestSeqRef.current;
    setBusy(true);
    try {
      const page = await api.listOrganizationFailures(active.id, offset);
      if (seq !== runRequestSeqRef.current || displayedRunRef.current?.id !== active.id) return;
      setFailureOffset(page.offset);
      setActive(current => current?.id === active.id
        ? { ...current, targets: page.items, failure_counts: page.counts } : current);
    } catch (error) {
      props.notify(toErrorMessage(error), "error");
    } finally {
      setBusy(false);
    }
  }

  const requests = active?.steps?.find(step => step.stage === "enrich")?.detail;
  const reviewing = active?.status === "awaiting_review";
  const proposalCount = Object.values(active?.proposal_counts ?? {}).reduce((sum, count) => sum + count, 0);
  const proposalsByKind = (active?.proposals || []).reduce<Record<string, OrganizationProposal[]>>((groups, proposal) => {
    (groups[proposal.kind] ||= []).push(proposal);
    return groups;
  }, {});

  return (
    <main className="workspace organization-workspace">
      <section className="organization-panel" aria-labelledby="organization-title">
        <header className="organization-header">
          <div>
            <p className="organization-eyebrow"><MaterialIcon name="task_alt" size={17} /> {t("organization.eyebrow")}</p>
            <h1 id="organization-title">{t("organization.title")}</h1>
            <p>{t("organization.subtitle")}</p>
          </div>
        </header>

        <div className="organization-layout">
          <aside className="organization-runs" aria-label={t("organization.runs") }>
            <SelectField
              label={t("organization.scope")}
              value={serializeAgentScope(scope)}
              options={scopeOptions}
              onValueChange={(value) => setScope(JSON.parse(value) as AgentScope)}
              disabled={busy}
            />
            <div className="organization-options">
              {(Object.keys(options) as Array<keyof OrganizationRunOptions>).map((key) => (
                <CheckboxField
                  key={key}
                  checked={options[key]}
                  label={t(`organization.options.${key}`)}
                  onCheckedChange={(checked) => setOptions((current) => ({ ...current, [key]: checked }))}
                  disabled={busy}
                />
              ))}
            </div>
            <Button variant="filled" onClick={() => void createRun()} disabled={busy}>
              {t("organization.create")}
            </Button>
            <div className="organization-run-list">
              {loading && <p className="muted">{t("activities.loading")}</p>}
              {!loading && runs.length === 0 && <p className="muted">{t("organization.emptyRuns")}</p>}
              {runs.map((run) => (
                <Button preserveChildren key={run.id} className={active?.id === run.id ? "organization-run active" : "organization-run"} onClick={() => void selectRun(run.id).catch((error) => props.notify(toErrorMessage(error), "error"))}>
                  <span><strong>#{run.id}</strong><em>{run.current_stage}</em></span>
                  <StatusPill value={run.status} />
                </Button>
              ))}
              {moreRuns && <Button disabled={busy} onClick={() => void loadMoreRuns()}>{t("audioList.loadMore")}</Button>}
            </div>
          </aside>

          <div className="organization-review">
            {!active ? <div className="organization-empty">{t("organization.emptyReview")}</div> : (
              <>
                <div className="organization-summary">
                  <div><h2>{t("organization.runTitle", { id: active.id })}</h2><p>{t("organization.counts", { targets: active.target_count, failed: active.failed_count, review: active.pending_review_count })}</p></div>
                  <div className="organization-run-actions">
                    {!TERMINAL_ORGANIZATION_STATUSES.has(active.status) && <Button size="sm" variant="text" disabled={busy || active.status === "cancel_requested"} onClick={() => void runAction("cancel")}>{t("common.actions.cancel")}</Button>}
                    {active.error_code === "archive.imported_interrupted" && <span>{t("organization.imported")}</span>}
                    {active.can_retry && <Button size="sm" variant="tonal" disabled={busy} onClick={() => void runAction("retry")}>{t("common.actions.retry")}</Button>}
                    {TERMINAL_ORGANIZATION_STATUSES.has(active.status) && <Button size="sm" variant="text" disabled={busy} onClick={() => void clearHistory(active.id)}>{t("organization.delete")}</Button>}
                    <StatusPill value={active.status} />
                  </div>
                </div>
                <p className="organization-privacy">{t("organization.remoteCharacters", {
                  count: active.remote_characters, prepared: requests?.prepared ?? 0,
                  attempted: requests?.attempted ?? 0, completed: requests?.completed ?? 0
                })}</p>
                {(active.targets || []).some((target) => target.error_message) && (
                  <div className="organization-target-errors" role="status">
                    {(active.targets || []).filter((target) => target.error_message).map((target) => (
                      <p key={target.id}><strong>{target.title}</strong> · {target.error_message}</p>
                    ))}
                  </div>
                )}
                {failureTotal > 50 && <div className="organization-decisions">
                  <Button size="sm" disabled={busy || !failureOffset} onClick={() => void loadFailures(failureOffset - 50)}>{t("organization.previousFailures")}</Button>
                  <span>{failureOffset + 1}–{failureOffset + (active.targets?.length ?? 0)} / {failureTotal}</span>
                  <Button size="sm" disabled={busy || failureOffset + 50 >= failureTotal} onClick={() => void loadFailures(failureOffset + 50)}>{t("organization.nextFailures")}</Button>
                </div>}
                <ol className="organization-steps">
                  {(active.steps || []).map((step) => (
                    <li key={step.stage} className={step.stage === active.current_stage ? "current" : ""}>
                      <span>{t(`organization.stages.${step.stage}`)}</span>
                      <StatusPill value={step.status} />
                      <small>{step.processed_count || step.failed_count ? `${step.processed_count} / ${step.failed_count}` : ""}</small>
                    </li>
                  ))}
                </ol>

                {(["correction", "tag", "description", "chapter"] as OrganizationProposalKind[]).map((kind) => {
                  const rows = proposalsByKind[kind] || [];
                  if (!rows.length) return null;
                  const accepted = reviewing && rows.some((row) => row.status === "accepted") &&
                    !rows.some((row) => row.status === "accepted" && row.title_changed);
                  return (
                    <section className="organization-proposal-group" key={kind}>
                      <header><h3>{t(`organization.kinds.${kind}`)}</h3>{accepted && <Button size="sm" variant="tonal" disabled={busy} onClick={() => void applyCategory(kind)}>{t("organization.applyCategory")}</Button>}</header>
                      {rows.map((proposal) => (
                        <article className="organization-proposal" key={proposal.id}>
                          <div className="organization-proposal-heading"><strong>{proposalSummary(proposal)}</strong><StatusPill value={proposal.status} /></div>
                          <small>
                            {proposal.audio_title && proposal.audio_title + " · "}
                            {t("organization.audioTarget", { id: proposal.audio_id })}
                          </small>
                          {proposal.title_changed && <p role="alert">{t("errors.organization.title_changed")}</p>}
                          {proposal.kind === "description" && <p className="organization-original">
                            {t("organization.before", { value: objectValue(proposal.original_value, "text") || "—" })}
                          </p>}
                          <small className="organization-confidence">{t("organization.confidence", { value: proposal.confidence })}</small>
                          {proposal.kind === "correction" && <p className="organization-original"><del>{objectValue(proposal.original_value, "text")}</del></p>}
                          {proposal.kind === "correction" && proposal.diff.length > 0 && (
                            <div className="organization-diff" aria-label={t("organization.exactDiff")}>
                              {proposal.diff.map((change, index) => (
                                <span key={`${proposal.id}-diff-${index}`}>
                                  {change.before && <del>{change.before}</del>}
                                  {change.after && <ins>{change.after}</ins>}
                                </span>
                              ))}
                            </div>
                          )}
                          {reviewing && proposal.status === "pending" && (proposal.kind === "correction" || proposal.kind === "description") && (
                            <TextareaField label={t("organization.editProposal")} value={drafts[proposal.id] ?? objectValue(proposal.proposed_value, "text")} onValueChange={(value) => editProposal(proposal, value)} />
                          )}
                          {reviewing && proposal.status === "pending" && proposal.kind === "tag" && (
                            <TextField label={t("organization.editProposal")} value={drafts[proposal.id] ?? objectValue(proposal.proposed_value, "name")} onValueChange={(value) => editProposal(proposal, value)} />
                          )}
                          {proposal.rationale && <p>{proposal.rationale}</p>}
                          <div className="organization-evidence">
                            {proposal.evidence.length > 0 && !proposal.evidence_media_version &&
                              <span>{t("organization.evidenceUnavailable")}</span>}
                            {proposal.evidence.map((evidence, index) => (
                              <Button key={`${proposal.id}-${index}`} size="sm" variant="text"
                                disabled={!proposal.evidence_media_version}
                                onClick={() => proposal.evidence_media_version &&
                                  void props.onPlayEvidence(proposal.audio_id, evidence.start_seconds || 0, proposal.evidence_media_version)}>
                                <MaterialIcon name="play_arrow" size={16} /> {evidence.quote || t("organization.playEvidence")}
                              </Button>
                            ))}
                          </div>
                          {reviewing && proposal.status === "accepted" && (
                            <Button size="sm" variant="text" disabled={busy} onClick={() => void decide(proposal, "pending")}>
                              {t("organization.undoAcceptance")}
                            </Button>
                          )}
                          {reviewing && proposal.status === "pending" && <div className="organization-decisions">
                            <Button size="sm" variant="filled" disabled={busy || proposal.title_changed} onClick={() => void decide(proposal, "accepted")}>{t("organization.accept")}</Button>
                            <Button size="sm" variant="outlined" disabled={busy} onClick={() => void decide(proposal, "rejected")}>{t("organization.reject")}</Button>
                            <Button size="sm" variant="text" disabled={busy} onClick={() => void decide(proposal, "skipped")}>{t("organization.skip")}</Button>
                          </div>}
                        </article>
                      ))}
                    </section>
                  );
                })}
                {(reviewing || TERMINAL_ORGANIZATION_STATUSES.has(active.status)) && (active.proposals?.length ?? 0) < proposalCount && (
                  <Button disabled={busy} onClick={() => void loadMoreProposals()}>
                    {t("audioList.loadMore")} ({active.proposals?.length ?? 0}/{proposalCount})
                  </Button>
                )}
              </>
            )}
          </div>
        </div>
      </section>
    </main>
  );
}
