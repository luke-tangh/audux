import { useSubmissionPreview } from "../hooks/useSubmissionPreview";
import { useEffect, useState } from "react";
import { ApiError, api, endpointPrivacyWarning } from "../api";
import type { AudioItem, Playlist, TranscriptSegmentEdit } from "../types";
import { Button, PanelCard, Tabs } from "./ui";
import { useDialog } from "./dialog/UnifiedDialog";
import AiTab from "./detail/AiTab";
import DetailEmptyState from "./detail/DetailEmptyState";
import DetailHero from "./detail/DetailHero";
import FileTab from "./detail/FileTab";
import OverviewTab from "./detail/OverviewTab";
import TranscriptTab from "./detail/TranscriptTab";
import {
  INSPECTOR_TABS,
  type InspectorTab,
  type ToastType
} from "./detail/types";
import { useTranslation } from "react-i18next";
import { localizedPrivacyWarning, toErrorMessage } from "../i18n/errors";
import { useAudioDetailController } from "../hooks/useAudioDetailController";
import { isActiveTaskStatus } from "../constants";

const metadataLabels: Partial<Record<keyof AudioItem, string>> = {
  title_user: "detail.overview.customTitle",
  author_user: "detail.overview.customAuthor",
  album_user: "detail.overview.customAlbum",
  description_user: "detail.overview.customDescription",
  language: "detail.overview.language",
  is_favorite: "detail.overview.favorite"
};

type Props = {
  audio: AudioItem | null;
  refresh: () => void;
  onPlay: (a: AudioItem) => void;
  onPlayAt: (a: AudioItem, seconds: number) => void;
  onAddToQueue: (a: AudioItem) => void;
  onPlayNext: (a: AudioItem) => void;
  playlists: Playlist[];
  selectedPlaylistId?: number | null;
  onDeleted: (audioId: number) => void;
  onClose: () => void;
  onDirtyChange?: (dirty: boolean) => void;
  notify?: (message: string, type?: ToastType) => void;
};

export default function DetailPanel(props: Props) {
  return <AudioDetails key={props.audio?.id} {...props} />;
}

function AudioDetails({
  audio,
  refresh,
  onPlay,
  onPlayAt,
  onAddToQueue,
  onPlayNext,
  playlists,
  selectedPlaylistId,
  onDeleted,
  onClose,
  onDirtyChange,
  notify
}: Props) {
  const dialog = useDialog();
  const preview = useSubmissionPreview();
  const { t } = useTranslation();

  const [activeTab, setActiveTab] = useState<InspectorTab>("overview");
  const [transcriptDirty, setTranscriptDirty] = useState(false);
  const detail = useAudioDetailController({ audio, refresh, notify });
  useEffect(() => {
    onDirtyChange?.(detail.metadataDirty || transcriptDirty);
    return () => onDirtyChange?.(false);
  }, [detail.metadataDirty, transcriptDirty, onDirtyChange]);
  const {
    tags,
    tagInput,
    setTagInput,
    editing,
    metadataLoaded,
    metadataLoadError,
    retryMetadataLoad,
    isSavingMetadata,
    metadataSaveError,
    metadataDirty,
    transcript,
    setTranscript,
    aiSuggestions,
    selectedPlaylist,
    setSelectedPlaylist,
    relocatePath,
    setRelocatePath,
    coverVersion,
    refreshCover,
    acceptedTagNames,
    availableExistingTags,
    updateEditing,
    discardMetadataChanges,
    saveMetadata,
    reloadTagsAndSuggestions
  } = detail;

  if (!audio) {
    return <DetailEmptyState />;
  }

  async function addTags() {
    const names = tagInput
      .split(",")
      .map((value) => value.trim())
      .filter(Boolean);

    if (names.length === 0) return;

    try {
      await api.addTags(audio!, names, "user");
      setTagInput("");

      reloadTagsAndSuggestions();
      notify?.(t("detail.notifications.tagsAdded"), "success");
      refresh();
    } catch (err) {
      notify?.(toErrorMessage(err), "error");
    }
  }

  async function removeTag(tagId: number) {
    try {
      await api.removeTag(audio!, tagId);

      reloadTagsAndSuggestions();
      notify?.(t("detail.notifications.tagRemoved"), "success");
      refresh();
    } catch (err) {
      notify?.(toErrorMessage(err), "error");
    }
  }

  async function transcribe() {
    try {
      const fingerprint = await preview.upload({ audio_id: audio!.id, media_version: audio!.media_version });
      if (!fingerprint) return;
      await api.transcribe(audio!.id, fingerprint);
      refresh();
      notify?.(t("detail.notifications.transcribeCreated"), "success");
    } catch (err) {
      notify?.(toErrorMessage(err), "error");
    }
  }

  async function saveTranscriptEdit(
    fullText: string,
    expectedUpdatedAt: string
  ): Promise<"saved" | "conflict" | "error"> {
    if (!transcript) return "error";

    if (transcript.segments.length > 0) {
      const ok = await dialog.confirm({
        title: t("detail.saveTranscript.title"),
        message: t("detail.saveTranscript.message", { count: transcript.segments.length }),
        confirmLabel: t("detail.saveTranscript.confirm"),
        cancelLabel: t("common.actions.cancel"),
        tone: "warning"
      });

      if (!ok) return "error";
    }

    try {
      const updated = await api.updateTranscript(
        audio!.id,
        fullText,
        expectedUpdatedAt
      );
      setTranscript(updated);
      refresh();
      notify?.(
        updated.cleared_segments
          ? t("detail.notifications.transcriptSavedCleared", { count: updated.cleared_segments })
          : t("detail.notifications.transcriptSaved"),
        "success"
      );
      return "saved";
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        notify?.(t("detail.notifications.transcriptConflict"), "error");
        return "conflict";
      }

      notify?.(toErrorMessage(err), "error");
      return "error";
    }
  }

  async function saveTranscriptSegments(
    segments: TranscriptSegmentEdit[],
    expectedUpdatedAt: string
  ): Promise<"saved" | "conflict" | "error"> {
    if (!transcript || segments.length === 0) return "error";

    try {
      const updated = await api.updateTranscriptSegments(
        audio!.id,
        segments,
        expectedUpdatedAt
      );
      setTranscript(updated);
      refresh();
      notify?.(t("detail.notifications.segmentsSaved", { count: updated.updated_segments || segments.length }), "success");
      return "saved";
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        notify?.(t("detail.notifications.transcriptConflict"), "error");
        return "conflict";
      }

      notify?.(toErrorMessage(err), "error");
      return "error";
    }
  }

  async function analyze() {
    try {
      const { endpoint, model_name, fingerprint, limits } = await api.previewAnalysis(audio!.id, audio!.media_version);
      const warning = endpointPrivacyWarning(endpoint);
      if (warning) {
        const ok = await dialog.confirm({
          title: t("detail.analyze.remoteTitle"),
          message: t("submission.analysis", { ...limits, endpoint, model: model_name, count: 1 }),
          details: <>
            <p>{t("organization.audioTarget", { id: audio!.id })} · {audio!.title_user || audio!.title_original || audio!.file_name}</p>
            {warning}
          </>,
          confirmLabel: t("detail.analyze.continue"),
          cancelLabel: t("common.actions.cancel"),
          tone: "privacy"
        });

        if (!ok) return;
      }

      const task = await api.analyze(audio!.id, fingerprint);

      if (task.privacy_warning) {
        notify?.(
          localizedPrivacyWarning(t, task.privacy_warning_code, task.privacy_warning),
          "error"
        );
      }

      refresh();
      notify?.(t("detail.notifications.analyzeCreated"), "success");
      setActiveTab("ai");
    } catch (err) {
      notify?.(toErrorMessage(err), "error");
    }
  }

  async function addToPlaylist() {
    if (!selectedPlaylist) return;

    try {
      await api.addToPlaylist(Number(selectedPlaylist), audio!.id, audio!.media_version);
      notify?.(t("detail.notifications.playlistAdded"), "success");
    } catch (err) {
      if ((err as { code?: string }).code === "audio.media_changed") {
        setSelectedPlaylist("");
        refresh();
      }
      notify?.(toErrorMessage(err), "error");
    }
  }

  async function acceptAiDescription() {
    try {
      if (!await detail.acceptSuggestion()) return;
      notify?.(t("detail.notifications.descriptionAccepted"), "success");
      refresh();
    } catch (err) {
      notify?.(toErrorMessage(err), "error");
    }
  }

  async function acceptAiTag(tagName: string) {
    try {
      if (!await detail.acceptSuggestion([tagName])) return;
      notify?.(t("detail.notifications.tagAccepted", { name: tagName }), "success");
      refresh();
    } catch (err) {
      notify?.(toErrorMessage(err), "error");
    }
  }

  async function acceptAllAiTags() {
    const names =
      aiSuggestions?.tags
        .map((value) => value.trim())
        .filter((value) => value && !acceptedTagNames.has(value)) || [];

    if (names.length === 0) return;

    try {
      if (!await detail.acceptSuggestion(names)) return;
      notify?.(t("detail.notifications.tagsAccepted", { count: names.length }), "success");
      refresh();
    } catch (err) {
      notify?.(toErrorMessage(err), "error");
    }
  }

  function jumpToSegment(startSeconds: number) {
    onPlayAt(audio!, startSeconds);
  }

  async function uploadCover(file?: File) {
    if (!file) return;

    try {
      await api.uploadCover(audio!, file);
      refreshCover();
      notify?.(t("detail.notifications.coverUploaded"), "success");
      refresh();
    } catch (err) {
      notify?.(toErrorMessage(err), "error");
    }
  }

  async function deleteCover() {
    const ok = await dialog.confirm({
      title: t("detail.deleteCover.title"),
      message: t("detail.deleteCover.message"),
      confirmLabel: t("detail.file.deleteCover"),
      cancelLabel: t("common.actions.cancel"),
      tone: "danger",
      destructive: true
    });

    if (!ok) return;

    try {
      await api.deleteCover(audio!);
      refreshCover();
      notify?.(t("detail.notifications.coverDeleted"), "success");
      refresh();
    } catch (err) {
      notify?.(toErrorMessage(err), "error");
    }
  }

  async function relocate() {
    const path = relocatePath.trim();
    if (!path) return;

    try {
      await api.relocateAudio(audio!, path);
      setRelocatePath("");
      notify?.(t("detail.notifications.relocated"), "success");
      refresh();
    } catch (err) {
      notify?.(toErrorMessage(err), "error");
    }
  }

  async function deleteFromDatabase() {
    try {
      const preview = await api.previewAudioDeletion(audio!.id);
      if (preview.media_version !== audio!.media_version) {
        refresh();
        notify?.(t("errors.audio.media_changed"), "error");
        return;
      }
      const ok = await dialog.confirm({
        title: t("detail.deleteAudio.title"),
        message: t("detail.deleteAudio.message", { name: preview.name, revisions: preview.transcript_count, count: preview.entry_count }),
        confirmLabel: t("detail.deleteAudio.confirm"),
        cancelLabel: t("common.actions.cancel"),
        tone: "danger",
        destructive: true
      });

      if (!ok) return;
      await api.deleteAudio(audio!.id, audio!.media_version, preview.revision);
      notify?.(t("detail.notifications.audioRemoved"), "success");
      onDeleted(audio!.id);
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) refresh();
      notify?.(toErrorMessage(err), "error");
    }
  }

  function exportTranscript(format: "txt" | "json" | "srt") {
    window.open(api.transcriptExportUrl(audio!.id, format), "_blank");
  }

  function exportPlaylist(format: "json" | "m3u") {
    if (!selectedPlaylistId) return;
    const list = playlists.find(item => item.id === selectedPlaylistId);
    if (list?.invalid_references?.length) {
      notify?.(t("errors.scope.invalid_references"), "error");
      return;
    }
    window.open(api.playlistExportUrl(selectedPlaylistId, format), "_blank");
  }

  const aiDescription = aiSuggestions?.description;
  const aiTags = aiSuggestions?.tags || [];
  return (
    <aside
      className="inspector-panel"
      aria-label={t("detail.panelLabel")}
      onKeyDown={(event) => {
        if (event.key === "Escape" && !event.defaultPrevented) {
          event.stopPropagation();
          onClose();
        }
      }}
    >
      <DetailHero
        audio={audio}
        coverVersion={coverVersion}
        onPlay={onPlay}
        onAddToQueue={onAddToQueue}
        onPlayNext={onPlayNext}
        onTranscribe={transcribe}
        onAnalyze={analyze}
        onClose={onClose}
      />

      <Tabs
        className="inspector-tabs"
        items={INSPECTOR_TABS.map((id) => ({
          id,
          label: (
            <span className="inspector-tab-label">
              {t(`detail.tabs.${id}`)}
              {id === "overview" && metadataDirty ? (
                <span className="inspector-tab-dirty" aria-hidden="true" />
              ) : null}
            </span>
          )
        }))}
        activeId={activeTab}
        onChange={setActiveTab}
        ariaLabel={t("detail.tabsLabel")}
        idPrefix="inspector"
      />

      <div
        className="inspector-body"
        role="tabpanel"
        id={`inspector-panel-${activeTab}`}
        aria-labelledby={`inspector-tab-${activeTab}`}
      >
        {(activeTab === "overview" || activeTab === "ai") && (!metadataLoaded || metadataLoadError) && (
          <PanelCard title={t("common.technical.metadata")}>
            {metadataLoadError ? (
              <div className="detail-load-error" role="alert">
                <p>{metadataLoadError}</p>
                <Button variant="outlined" onClick={retryMetadataLoad}>
                  {t("common.actions.retry")}
                </Button>
              </div>
            ) : (
              <p className="muted" role="status">{t("detail.overview.loading")}</p>
            )}
          </PanelCard>
        )}

        {activeTab === "overview" && metadataLoaded && (
          <OverviewTab
            audio={audio}
            editing={editing}
            onEditingChange={updateEditing}
            tags={tags}
            availableExistingTags={availableExistingTags}
            tagInput={tagInput}
            onTagInputChange={setTagInput}
            onAddTags={addTags}
            onRemoveTag={removeTag}
            playlists={playlists.filter(item => item.kind !== "smart")}
            selectedPlaylist={selectedPlaylist}
            onSelectedPlaylistChange={setSelectedPlaylist}
            selectedPlaylistId={selectedPlaylistId}
            onAddToPlaylist={addToPlaylist}
            onExportPlaylist={exportPlaylist}
            transcriptLanguage={transcript?.transcript.language}
            isSaving={isSavingMetadata}
          />
        )}

        {activeTab === "ai" && (
          <AiTab
            description={aiDescription}
            aiTags={aiTags}
            acceptedTagNames={acceptedTagNames}
            rawContent={aiSuggestions?.raw_content}
            onAnalyze={analyze}
            canAcceptDescription={detail.canAcceptDescription}
            canAcceptTags={detail.canSaveMetadata}
            onAcceptDescription={acceptAiDescription}
            onAcceptTag={acceptAiTag}
            onAcceptAllTags={acceptAllAiTags}
          />
        )}

        {(activeTab === "transcript" || transcriptDirty) && (
          <div hidden={activeTab !== "transcript"}>
          <TranscriptTab
            key={audio.id}
            onDirtyChange={setTranscriptDirty}
            audioId={audio.id}
            transcript={transcript}
            onTranscriptChanged={setTranscript}
            onTranscribe={transcribe}
            onExportTranscript={exportTranscript}
            onJumpToSegment={jumpToSegment}
            onSaveFullTranscript={saveTranscriptEdit}
            onSaveTranscriptSegments={saveTranscriptSegments}
            canEdit={!isActiveTaskStatus(
              audio.transcript_status
            )}
          />
          </div>
        )}

        {activeTab === "file" && (
          <FileTab
            key={audio.id}
            audio={audio}
            relocatePath={relocatePath}
            onRelocatePathChange={setRelocatePath}
            onRelocate={relocate}
            onUploadCover={uploadCover}
            onDeleteCover={deleteCover}
            onDeleteFromDatabase={deleteFromDatabase}
          />
        )}
      </div>

      {metadataLoaded && metadataDirty && (
        <div className="detail-save-bar" role="status">
          <div className="detail-save-message">
            <span>{t("detail.overview.unsavedChanges")}</span>
            {metadataSaveError ? <span role="alert">{metadataSaveError}</span> : null}
            {detail.mediaChanged && <span role="alert">{t("detail.overview.mediaChanged")}</span>}
            {detail.conflict && !detail.mediaChanged && (
              <details>
                <summary>{t("detail.overview.latest")}</summary>
                {detail.conflictValues.map(({ key, value }) => (
                  <p key={key} style={{ overflowWrap: "anywhere", maxHeight: 120, overflowY: "auto" }}>
                    {t(metadataLabels[key] ?? key)} · {String(value ?? "") || "—"}
                  </p>
                ))}
              </details>
            )}
          </div>
          <div className="detail-save-actions">
            <Button
              variant="text"
              onClick={discardMetadataChanges}
              disabled={isSavingMetadata}
            >
              {t("detail.overview.discardChanges")}
            </Button>
            {detail.conflict && !detail.mediaChanged ? (
              <Button variant="filled" onClick={detail.keepDraftOnLatest}>
                {t("detail.overview.keepDraft")}
              </Button>
            ) : <Button variant="filled" onClick={saveMetadata} disabled={!detail.canSaveMetadata}>
              {isSavingMetadata
                ? t("detail.overview.saving")
                : t("detail.overview.saveMetadata")}
            </Button>}
          </div>
        </div>
      )}
    </aside>
  );
}
