import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import type { AgentConversationSummary, AgentScopePreview } from "../api/generated";
import { api } from "../api";
import type {
  AgentConversation,
  AgentRun,
  AgentScope,
  AudioItem,
  LibraryRoot,
  Playlist,
  SavedView,
  Tag
} from "../types";
import { formatDuration } from "../types";
import { Button, IconButton, MaterialIcon, SelectField, TextField, TextareaField } from "./ui";
import { useDialog } from "./dialog/UnifiedDialog";
import { useAgentDrafts } from "../hooks/useAgentDrafts";
import { usePolling } from "../hooks/usePolling";
import { changedSelection, serializeAgentScope, useAgentScopeOptions } from "../hooks/useAgentScopeOptions";
import { toErrorMessage } from "../i18n/errors";
import { TERMINAL_TASK_STATUSES } from "../constants";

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
  onPlayCitation: (audioId: number, seconds: number, mediaVersion: string) => Promise<void>;
};


export default function AgentPanel(props: Props) {
  const { t } = useTranslation();
  const [conversations, setConversations] = useState<AgentConversationSummary[]>([]);
  const [active, setActive] = useState<AgentConversation | null>(null);
  const [scope, setScope] = useState<AgentScope>({ kind: "library" });
  const [preview, setPreview] = useState<{ scope: AgentScope; data: AgentScopePreview } | null>(null);
  const [previewSequence, setPreviewSequence] = useState(0);
  const [previewConflict, setPreviewConflict] = useState(false);
  const [reviewedRevision, setReviewedRevision] = useState("");
  const [previewFailed, setPreviewFailed] = useState(false);
  const drafts = useAgentDrafts(active);
  const { question, setQuestion, sending } = drafts;
  const [activeRun, setActiveRun] = useState<AgentRun | null>(null);
  const [loading, setLoading] = useState(true);
  const [changingScope, setChangingScope] = useState(false);
  const [editingTitle, setEditingTitle] = useState(false);
  const [title, setTitle] = useState("");
  const dialog = useDialog();
  const [deleting, setDeleting] = useState(false);
  const [planAction, setPlanAction] = useState<"approve" | "reject" | null>(null);
  const messageEndRef = useRef<HTMLDivElement | null>(null);
  const conversationRequestSeqRef = useRef(0);
  const pendingNavigation = useRef<number | null>(null);
  const activeConversationIdRef = useRef<number | null>(null);
  const activeRunRef = useRef(activeRun);
  const latestDisplayedRun = useRef<number | null>(null);

  activeRunRef.current = activeRun;

  function selectionChanged(target: AgentScope, snapshot: AgentScopePreview) {
    return changedSelection(target, snapshot.members, props).length > 0;
  }

  const draftScope = preview?.scope === scope && !active ? preview.data : null;
  const needsReview = active ? drafts.needsReview
    : draftScope && reviewedRevision !== draftScope.scope_revision && (previewConflict || selectionChanged(scope, draftScope));
  const members = active?.scope_members ?? draftScope?.members ?? [];
  const needsRefresh = active ? drafts.needsRefresh : previewFailed;
  const scopeReady = Boolean((active || draftScope) && !active?.scope_error && !needsReview && !needsRefresh);

  function memberChange(member: AgentScopePreview["members"][number]) {
    if (!active || !drafts.versions) return "";
    const previous = drafts.versions.get(member.audio_id);
    if (!previous) return t("agent.scopeAdded");
    return previous !== member.media_version ? t("agent.scopeReplaced") : "";
  }

  useEffect(() => {
    if (active || loading) return;
    let current = true;
    setPreview(null);
    setReviewedRevision("");
    setPreviewFailed(false);
    api.previewAgentScope(scope).then(data => {
      if (current) setPreview({ scope, data });
    }).catch(error => {
      if (current) {
        setPreviewFailed(true);
        props.notify(toErrorMessage(error), "error");
      }
    });
    return () => { current = false; };
  }, [active, scope, loading, previewSequence]);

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
    roots: props.roots,
    currentLabel: active?.scope_label ?? draftScope?.scope_label
  });

  const runBusy = Boolean(
    activeRun && (
      !TERMINAL_TASK_STATUSES.has(activeRun.status) ||
      activeRun.operation_plan?.status === "awaiting_approval"
    )
  );

  function applyConversation(detail: AgentConversation) {
    drafts.loaded(detail);
    setActive(detail);
    activeConversationIdRef.current = detail.id;
    setScope(detail.scope);
    setTitle(detail.title);
    const latest = detail.runs?.[detail.runs.length - 1];
    latestDisplayedRun.current = latest?.id ?? null;
    setActiveRun(
      latest && (
        (latest.status !== "done" && latest.status !== "canceled") ||
        Boolean(latest.operation_plan)
      ) ? latest : null
    );
  }

  async function loadConversation(id: number, requestSeq?: number) {
    const seq = requestSeq ?? ++conversationRequestSeqRef.current;
    // Keep the displayed conversation usable if navigation fails.
    const detail = await api.getAgentConversation(id);
    if (seq !== conversationRequestSeqRef.current) return null;
    applyConversation(detail);
    return detail;
  }

  async function selectConversation(id: number) {
    const seq = ++conversationRequestSeqRef.current;
    pendingNavigation.current = seq;
    try {
      await loadConversation(id, seq);
    } catch (error) {
      if (seq === conversationRequestSeqRef.current) props.notify(toErrorMessage(error), "error");
    } finally {
      if (pendingNavigation.current === seq) pendingNavigation.current = null;
    }
  }

  async function loadOlderMessages() {
    const before = active?.messages?.[0]?.id;
    if (!active || !before) return;
    const seq = conversationRequestSeqRef.current;
    try {
      const page = await api.getAgentConversation(active.id, before);
      if (seq !== conversationRequestSeqRef.current || activeConversationIdRef.current !== page.id) return;
      setActive(current => current?.id === page.id && current.messages?.[0]?.id === before
        ? { ...current, has_older_messages: page.has_older_messages,
          messages: [...(page.messages ?? []), ...current.messages] }
        : current);
    } catch (error) {
      props.notify(toErrorMessage(error), "error");
    }
  }

  async function loadConversations(preferredId?: number | null) {
    // Refreshing the displayed conversation must not supersede an explicit selection.
    if (pendingNavigation.current !== null) return;
    const seq = ++conversationRequestSeqRef.current;
    const rows = await api.listAgentConversations();
    if (seq !== conversationRequestSeqRef.current) return;
    setConversations(rows);
    const id = preferredId === null ? rows[0]?.id : preferredId ?? active?.id ?? rows[0]?.id;
    if (id) await loadConversation(id, seq);
    else {
      activeConversationIdRef.current = null;
      setActive(null);
      setActiveRun(null);
    }
  }

  useEffect(() => {
    loadConversations()
      .catch((error) => props.notify(toErrorMessage(error), "error"))
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    if (typeof messageEndRef.current?.scrollIntoView === "function") {
      messageEndRef.current.scrollIntoView({ block: "nearest" });
    }
  }, [active?.messages?.[active.messages.length - 1]?.id, activeRun?.status]);

  useEffect(() => {
    setEditingTitle(false);
  }, [active?.id]);

  usePolling({
    enabled: Boolean(activeRun && !TERMINAL_TASK_STATUSES.has(activeRun.status)),
    intervalMs: 1000,
    task: async () => {
      if (!activeRun) return;
      const expectedRunId = activeRun.id;
      const expectedConversationId = activeRun.conversation_id;
      const expectedSeq = conversationRequestSeqRef.current;
      const run = await api.getAgentRunStatus(expectedRunId);
      if (
        expectedSeq !== conversationRequestSeqRef.current ||
        activeRunRef.current?.id !== expectedRunId ||
        activeConversationIdRef.current !== expectedConversationId
      ) return;
      if (TERMINAL_TASK_STATUSES.has(run.status)) {
        await loadConversations(run.conversation_id);
      } else {
        setActiveRun((current) => current?.id === run.id && current.status !== "cancel_requested"
          ? { ...current, ...run }
          : current);
      }
    },
    onError: (error) =>
      props.notify(toErrorMessage(error), "error")
  });

  async function cancelRun(run: AgentRun) {
    const seq = conversationRequestSeqRef.current;
    try {
      const result = await api.cancelAgentRun(run.id);
      if (
        seq !== conversationRequestSeqRef.current ||
        activeRunRef.current?.id !== run.id ||
        activeConversationIdRef.current !== run.conversation_id
      ) return;
      if (TERMINAL_TASK_STATUSES.has(result.status)) {
        await loadConversations(run.conversation_id);
      } else {
        setActiveRun(result);
      }
    } catch (error) {
      props.notify(toErrorMessage(error), "error");
    }
  }

  async function changeScope(value: string) {
    if (changingScope || sending || runBusy) return;
    const next = JSON.parse(value) as AgentScope;
    if (!active) {
      setScope(next);
      return;
    }
    const conversationId = active.id;
    setChangingScope(true);
    try {
      const snapshot = await api.previewAgentScope(next);
      if (activeConversationIdRef.current !== conversationId) return;
      if (selectionChanged(next, snapshot)) {
        props.notify(t("errors.agent.scope_changed"), "error");
        return;
      }
      const updated = await api.updateAgentConversation(conversationId, {
        scope: next, expected_scope_revision: active.scope_revision, next_scope_revision: snapshot.scope_revision
      });
      if (activeConversationIdRef.current !== conversationId) return;
      drafts.confirm(updated);
      setScope(updated.scope);
      setActive((current) => current?.id === conversationId ? { ...current, ...updated } : current);
      await loadConversations(updated.id);
    } catch (error) {
      props.notify(toErrorMessage(error), "error");
      await refreshChangedScope(error, conversationId);
    } finally {
      setChangingScope(false);
    }
  }

  async function refreshChangedScope(error: unknown, id?: number) {
    if (!id || (error as {code?: string})?.code !== "agent.scope_changed") return;
    drafts.invalidate(id);
    if (id !== activeConversationIdRef.current) return;
    await loadConversations(id).catch((failure) => props.notify(toErrorMessage(failure), "error"));
  }

  async function send() {
    const content = question.trim();
    if (active && active.id !== activeConversationIdRef.current) return;
    if (!content || !scopeReady || sending || changingScope || runBusy) return;
    const expectedSeq = conversationRequestSeqRef.current;
    let conversation = active;
    drafts.start();
    try {
      if (!conversation) {
        if (!draftScope) return;
        const created = await api.createAgentConversation({ scope, expected_scope_revision: draftScope.scope_revision });
        if (expectedSeq !== conversationRequestSeqRef.current) return;
        conversation = created;
        drafts.created(conversation);
        activeConversationIdRef.current = conversation.id;
        latestDisplayedRun.current = null;
        setActive(conversation);
        setTitle(conversation.title);
      }
      const run = await api.createAgentRun(
        conversation.id, content, conversation.scope_revision, conversation.scope_review_required
      );
      drafts.sent(conversation.id, question);
      // A failed navigation leaves the sender visible. Only a committed
      // selection or a newer detail containing this run supersedes the reply.
      if (activeConversationIdRef.current !== conversation.id ||
          (latestDisplayedRun.current ?? -1) >= run.id) return;
      latestDisplayedRun.current = run.id;
      setActiveRun(run);
      if (expectedSeq === conversationRequestSeqRef.current) {
        await loadConversations(conversation.id);
      }
    } catch (error) {
      props.notify(toErrorMessage(error), "error");
      if (!activeConversationIdRef.current && expectedSeq === conversationRequestSeqRef.current) {
        if ((error as {code?: string})?.code === "agent.scope_changed") setPreviewConflict(true);
        setPreview(null);
        setPreviewSequence(value => value + 1);
      }
      await refreshChangedScope(error, conversation?.id);
    } finally {
      drafts.finish(conversation?.id ?? 0);
    }
  }

  async function saveTitle() {
    if (!active || !title.trim()) return;
    const conversationId = active.id;
    try {
      await api.updateAgentConversation(conversationId, { title: title.trim() });
      if (activeConversationIdRef.current !== conversationId) return;
      setEditingTitle(false);
      await loadConversations(conversationId);
    } catch (error) {
      props.notify(toErrorMessage(error), "error");
    }
  }

  async function removeConversation() {
    if (!active || deleting || pendingNavigation.current !== null) return;
    const conversationId = active.id;
    const seq = conversationRequestSeqRef.current;
    setDeleting(true);
    try {
      const preview = await api.previewAgentConversationDeletion(conversationId);
      if (seq !== conversationRequestSeqRef.current) return;
      const confirmed = await dialog.confirm({
        title: t("agent.delete"),
        message: t("agent.confirmDelete", { name: preview.name, count: preview.entry_count }),
        confirmLabel: t("agent.delete"),
        cancelLabel: t("common.actions.cancel"),
        tone: "danger",
        destructive: true
      });
      if (!confirmed || seq !== conversationRequestSeqRef.current) return;
      await api.deleteAgentConversation(conversationId, preview.revision);
      drafts.discard(conversationId);
      if (activeConversationIdRef.current !== conversationId) return;
      conversationRequestSeqRef.current += 1;
      activeConversationIdRef.current = null;
      setActive(null);
      setActiveRun(null);
      await loadConversations(null);
    } catch (error) {
      props.notify(toErrorMessage(error), "error");
      if ((error as { status?: number }).status === 409 && activeConversationIdRef.current === conversationId) {
        await loadConversations(conversationId).catch(failure => props.notify(toErrorMessage(failure), "error"));
      }
    } finally {
      setDeleting(false);
    }
  }

  async function decideOperationPlan(decision: "approve" | "reject") {
    const plan = activeRun?.operation_plan;
    if (!plan || plan.status !== "awaiting_approval" || planAction) return;
    setPlanAction(decision);
    const conversationId = active?.id ?? null;
    try {
      const updated = decision === "approve"
        ? await api.approveAgentOperationPlan(plan.id, plan.fingerprint)
        : await api.rejectAgentOperationPlan(plan.id);
      if (activeConversationIdRef.current !== conversationId) return;
      setActiveRun((current) => current ? { ...current, operation_plan: updated } : current);
      props.notify(
        decision === "approve" ? t("agent.plan.executed") : t("agent.plan.rejected"),
        decision === "approve" ? "success" : "info"
      );
      if (conversationId) await loadConversations(conversationId);
    } catch (error) {
      props.notify(toErrorMessage(error), "error");
      if (conversationId && activeConversationIdRef.current === conversationId) {
        await loadConversations(conversationId).catch(() => undefined);
      }
    } finally {
      setPlanAction(null);
    }
  }

  const uploads = activeRun?.operation_plan?.items.filter(item => item.tool_name === "queue_transcription" && item.after.action !== "reuse") ?? [];
  const destination = uploads[0]?.after;

  return (
    <main className="workspace agent-workspace">
      <section className="agent-panel" aria-labelledby="agent-title">
        <header className="agent-header">
          <div>
            <p className="agent-eyebrow"><MaterialIcon name="verified" size={17} /> {t("agent.readOnly")}</p>
            <h1 id="agent-title">{t("agent.title")}</h1>
            <p>{t("agent.subtitle")}</p>
          </div>
          <Button variant="tonal" leadingIcon={<MaterialIcon name="add_comment" size={18} />} onClick={() => {
            conversationRequestSeqRef.current += 1;
            pendingNavigation.current = null;
            activeConversationIdRef.current = null;
            setActive(null);
            setActiveRun(null);
            setScope({ kind: "library" });
            drafts.discard(0);
            setPreviewConflict(false);
            setEditingTitle(false);
          }}>{t("agent.newConversation")}</Button>
        </header>

        <div className="agent-body">
          <aside className="agent-conversations" aria-label={t("agent.conversations")}>
            {loading && <p className="agent-empty">{t("common.status.running")}</p>}
            {!loading && conversations.length === 0 && <p className="agent-empty">{t("agent.noConversations")}</p>}
            {conversations.map((conversation) => (
              <button
                type="button"
                key={conversation.id}
                className={active?.id === conversation.id ? "agent-conversation active" : "agent-conversation"}
                aria-current={active?.id === conversation.id ? "page" : undefined}
                onClick={() => void selectConversation(conversation.id)}
              >
                <strong>{conversation.title}</strong>
                <span>{conversation.scope_label}</span>
              </button>
            ))}
          </aside>

          <div className="agent-chat">
            <div className="agent-toolbar">
              {editingTitle && active ? (
                <form onSubmit={(event) => { event.preventDefault(); void saveTitle(); }} className="agent-title-form">
                  <TextField hideLabel label={t("agent.rename")} value={title} onValueChange={setTitle} />
                  <Button size="sm" variant="filled" type="submit">{t("common.actions.save")}</Button>
                </form>
              ) : (
                <strong>{active?.title || t("agent.newConversation")}</strong>
              )}
              {active && !editingTitle && <div className="agent-actions">
                <IconButton size="sm" label={t("agent.rename")} onClick={() => setEditingTitle(true)}><MaterialIcon name="edit" size={18} /></IconButton>
                <a className="agent-export" title={t("agent.exportPrivacy")} aria-description={t("agent.exportPrivacy")} href={api.agentConversationExportUrl(active.id)} target="_blank" rel="noreferrer" aria-label={t("agent.export")}><MaterialIcon name="download" size={18} /></a>
                <IconButton size="sm" disabled={deleting} label={t("agent.delete")} onClick={() => void removeConversation()}><MaterialIcon name="delete" size={18} /></IconButton>
              </div>}
            </div>

            <div className="agent-messages" aria-live="polite">
              {active?.has_older_messages && <Button size="sm" onClick={() => void loadOlderMessages()}>{t("agent.olderMessages")}</Button>}
              {!active?.messages?.length && <div className="agent-welcome"><MaterialIcon name="travel_explore" size={36} /><h2>{t("agent.welcomeTitle")}</h2><p>{t("agent.welcomeBody")}</p></div>}
              {active?.messages?.map((message) => (
                <article key={message.id} className={`agent-message ${message.role}`}>
                  <span className="agent-message-role">{message.role === "user" ? t("agent.you") : t("agent.name")}</span>
                  <p>{message.content}</p>
                  {message.citations.length > 0 && <div className="agent-citations">
                    {message.citations.map((citation) => !citation.segment_id || citation.start_seconds == null ? (
                      <div className="agent-citation" key={citation.id}>
                        <span>[{citation.label}] {citation.audio_title} · {t(citation.transcript_id ? "agent.textOnly" : "agent.metadata")}</span>
                        <q>{citation.quote}</q>
                      </div>
                    ) : (
                      <button type="button" key={citation.id} className="agent-citation" onClick={() => void props.onPlayCitation(citation.audio_id, citation.start_seconds || 0, citation.media_version)}>
                        <span>[{citation.label}] {citation.audio_title} · {formatDuration(citation.start_seconds || 0)}</span>
                        <q>{citation.quote}</q>
                      </button>
                    ))}
                  </div>}
                </article>
              ))}
              {activeRun?.operation_plan && (
                <section className="agent-operation-plan" aria-label={t("agent.plan.title")}>
                  <div className="agent-operation-plan-heading">
                    <div>
                      <strong>{t("agent.plan.title")}</strong>
                      <p>{activeRun.operation_plan.summary}</p>
                    </div>
                    <span className={`agent-plan-status ${activeRun.operation_plan.status}`}>
                      {t(`agent.plan.status.${activeRun.operation_plan.status}`, { defaultValue: activeRun.operation_plan.status })}
                    </span>
                  </div>
                  <p className="agent-plan-warning">{t("agent.plan.warning")}</p>
                  {activeRun.operation_plan.status === "awaiting_approval" && destination && (
                    <p className="agent-plan-warning">
                      {t("submission.upload", {
                        count: uploads.length,
                        endpoint: destination.endpoint || t("submission.missing"),
                        model: destination.model_name || t("submission.missing"),
                        mode: t(destination.chunking_enabled ? "submission.chunks" : "submission.original")
                      })}
                    </p>
                  )}
                  {activeRun.operation_plan.source_revisions?.map(source => (
                    <p key={source.revision_id}>{t("agent.plan.source", { audio: source.audio_id, revision: source.revision_id })}</p>
                  ))}
                  <div className="agent-operation-items">
                    {activeRun.operation_plan.items.map((item) => (
                      <article key={item.id} className="agent-operation-item">
                        <strong>{t(`agent.plan.tool.${item.tool_name}`, { defaultValue: item.tool_name })}</strong>
                        {item.tool_name === "create_saved_view" && <p>{t("agent.plan.dynamicView")}</p>}
                        {item.tool_name === "queue_transcription" && item.after.action === "reuse" &&
                          <p>{t("agent.plan.reuseUpload")}</p>}
                        {item.audio_id && <span>audio_id: {item.audio_id}</span>}
                        <div className="agent-operation-diff">
                          <code>{JSON.stringify(item.before)}</code>
                          <MaterialIcon name="arrow_forward" size={16} />
                          <code>{JSON.stringify(item.after)}</code>
                        </div>
                      </article>
                    ))}
                  </div>
                  {activeRun.operation_plan.status === "awaiting_approval" && (
                    <div className="agent-plan-actions">
                      <Button variant="outlined" disabled={planAction !== null} onClick={() => void decideOperationPlan("reject")}>
                        {t("agent.plan.reject")}
                      </Button>
                      <Button variant="filled" disabled={planAction !== null} onClick={() => void decideOperationPlan("approve")}>
                        {t("agent.plan.approve")}
                      </Button>
                    </div>
                  )}
                  {activeRun.operation_plan.status === "failed" && (
                    <Button variant="tonal" onClick={() => {
                      const original = active?.messages?.find(row => row.id === activeRun.user_message_id);
                      if (original) setQuestion(original.content);
                    }}>{t("agent.plan.redraft")}</Button>
                  )}
                  {activeRun.operation_plan.error_message && <p className="agent-error">{activeRun.operation_plan.error_message}</p>}
                </section>
              )}
              {activeRun && !TERMINAL_TASK_STATUSES.has(activeRun.status) && <div className="agent-running"><span className="activity-spinner" /> {t("agent.running")} <Button size="sm" disabled={activeRun.status === "cancel_requested"} onClick={() => void cancelRun(activeRun)}>{t("common.actions.cancel")}</Button></div>}
              {activeRun?.status === "failed" && <div className="agent-error" role="alert">{activeRun.error_code === "agent.evidence_changed" ? t("errors.agent.evidence_changed") : activeRun.error_message || t("agent.failed")}</div>}
              <div ref={messageEndRef} />
            </div>

            <form className="agent-composer" onSubmit={(event) => { event.preventDefault(); void send(); }}>
              <div className="agent-composer-surface">
                <div className="agent-composer-context">
                  <div className="agent-scope-control">
                    <MaterialIcon name="filter_list" size={17} />
                    <SelectField
                      hideLabel
                      label={t("agent.scopeLabel")}
                      value={serializeAgentScope(scope)}
                      options={scopeOptions}
                      onValueChange={(value) => void changeScope(value)}
                      disabled={runBusy || sending || changingScope}
                      controlSize="mini"
                      controlMinWidth={180}
                      controlMaxWidth="min(100%, 360px)"
                      variant="outlined"
                    />
                  </div>
                  {draftScope && <span className="agent-scope-count">{t("agent.scopeCount", { count: draftScope.scope_audio_count })}</span>}
                  {needsRefresh && <Button type="button" size="sm" onClick={() => {
                    if (active) void loadConversation(active.id).catch(error => props.notify(toErrorMessage(error), "error"));
                    else setPreviewSequence(n => n + 1);
                  }}>{t("common.actions.retry")}</Button>}
                  <p className="agent-mode"><MaterialIcon name="search" size={16} /> {t("agent.retrievalMode", { mode: activeRun?.retrieval_mode?.toUpperCase() || "FTS" })}</p>
                </div>
                {active?.scope_error && <div className="agent-scope-review" role="alert">
                  {t("agent.scopeUnavailable")}
                </div>}
                {needsReview && !active?.scope_error && !needsRefresh && <div className="agent-scope-review" role="alert">
                  <p>{t("errors.agent.scope_changed")} {t("agent.scopeCount", {
                    count: active?.scope_audio_count ?? draftScope?.scope_audio_count ?? 0
                  })}</p>
                  <ul>{members.map(member => <li key={member.audio_id}>
                    #{member.audio_id} {member.title} <strong>{memberChange(member)}</strong>
                  </li>)}</ul>
                  <Button type="button" size="sm" onClick={() => {
                    if (active) drafts.confirm(active);
                    else if (draftScope) setReviewedRevision(draftScope.scope_revision);
                  }}>{t("agent.reviewScope")}</Button>
                </div>}
                <div className="agent-question-row">
                  <TextareaField
                    hideLabel
                    wrapperClassName="agent-question-field"
                    label={t("agent.question")}
                    placeholder={t("agent.placeholder")}
                    value={question}
                    onValueChange={setQuestion}
                    disabled={runBusy || sending}
                    rows={3}
                    onKeyDown={(event) => {
                      if (event.key === "Enter" && !event.shiftKey) {
                        event.preventDefault();
                        void send();
                      }
                    }}
                  />
                  <Button className="agent-send" type="submit" variant="filled" disabled={!question.trim() || !scopeReady || runBusy || sending || changingScope} leadingIcon={<MaterialIcon name="send" size={18} />}>{t("agent.send")}</Button>
                </div>
              </div>
              <p className="agent-composer-hint">{t("agent.inputHint")}</p>
            </form>
          </div>
        </div>
      </section>
    </main>
  );
}
