import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { api, ApiError } from "../api";
import type { AISuggestions, AudioItem, Tag, Transcript } from "../types";
import type { EditingPatch, NumericSelection, ToastType } from "../components/detail/types";
import { toErrorMessage } from "../i18n/errors";

type Options = {
  audio: AudioItem | null;
  refresh: () => void;
  notify?: (message: string, type?: ToastType) => void;
  onDirtyChange?: (dirty: boolean) => void;
};

const METADATA_KEYS: Array<keyof AudioItem> = [
  "title_user",
  "author_user",
  "album_user",
  "description_user",
  "language",
  "is_favorite"
];

function metadataFor(audio: AudioItem): Partial<AudioItem> {
  return {
    media_version: audio.media_version,
    title_user: audio.title_user || "",
    author_user: audio.author_user || "",
    album_user: audio.album_user || "",
    description_user: audio.description_user || "",
    language: audio.language || "",
    is_favorite: audio.is_favorite
  };
}

async function optionalNotFound<T>(request: Promise<T>): Promise<T | null> {
  try {
    return await request;
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return null;
    throw error;
  }
}

export function useAudioDetailController({
  audio,
  refresh,
  notify,
  onDirtyChange
}: Options) {
  const { t } = useTranslation();
  const [tags, setTags] = useState<Tag[]>([]);
  const [allTags, setAllTags] = useState<Tag[]>([]);
  const [tagInput, setTagInput] = useState("");
  const [editing, setEditing] = useState<Partial<AudioItem>>({});
  const [metadataBaseline, setMetadataBaseline] = useState<Partial<AudioItem>>({});
  const latestMetadata = useRef<Partial<AudioItem>>({});
  const [conflict, setConflict] = useState<Partial<AudioItem> | null>(null);
  const [metadataLoaded, setMetadataLoaded] = useState(false);
  const [metadataLoadError, setMetadataLoadError] = useState("");
  const [detailLoadAttempt, setDetailLoadAttempt] = useState(0);
  const [isSavingMetadata, setIsSavingMetadata] = useState(false);
  const [metadataSaveError, setMetadataSaveError] = useState("");
  const [transcript, setTranscript] = useState<Transcript | null>(null);
  const [suggestions, setAiSuggestions] = useState<AISuggestions | null>(null);
  const [selectedPlaylist, setSelectedPlaylist] = useState<NumericSelection>("");
  const [relocatePath, setRelocatePath] = useState("");
  const [coverVersion, setCoverVersion] = useState(Date.now());
  const lastLoadedAudioIdRef = useRef<number | null>(null);

  const acceptedTagNames = useMemo(
    () => new Set(tags.map((tag) => tag.name)),
    [tags]
  );
  const availableExistingTags = useMemo(
    () => allTags.filter((tag) => !acceptedTagNames.has(tag.name)),
    [allTags, acceptedTagNames]
  );
  const metadataDirty = METADATA_KEYS.some(
    (key) => editing[key] !== metadataBaseline[key]
  );

  const mediaChanged = metadataLoaded && (
    audio?.media_version !== metadataBaseline.media_version ||
    (conflict !== null && conflict.media_version !== metadataBaseline.media_version)
  );
  const canSaveMetadata = Boolean(audio && metadataLoaded && !metadataLoadError &&
    !isSavingMetadata && !mediaChanged && !conflict && metadataBaseline.media_version &&
    lastLoadedAudioIdRef.current === audio.id);

  const aiSuggestions = suggestions && suggestions.media_version === audio?.media_version
    && suggestions.task_id != null && suggestions.attempt != null ? suggestions : null;
  const canAcceptDescription = canSaveMetadata && Boolean(aiSuggestions?.description)
    && editing.description_user === metadataBaseline.description_user;

  const dirtyRef = useRef(false);
  dirtyRef.current = metadataDirty;

  useEffect(() => {
    onDirtyChange?.(metadataDirty);
    return () => onDirtyChange?.(false);
  }, [metadataDirty, onDirtyChange]);

  useEffect(() => {
    let canceled = false;

    async function load() {
      if (lastLoadedAudioIdRef.current !== audio?.id) setTranscript(null);
      setAiSuggestions(null);
      if (!audio) {
        setTags([]);
        setAllTags([]);
        setEditing({});
        setMetadataBaseline({});
        setMetadataLoaded(false);
        setMetadataLoadError("");
        setRelocatePath("");
        setTagInput("");
        setSelectedPlaylist("");
        setMetadataSaveError("");
        lastLoadedAudioIdRef.current = null;
        return;
      }

      const audioIdChanged = lastLoadedAudioIdRef.current !== audio.id;
      setMetadataLoadError("");
      if (audioIdChanged) {
        lastLoadedAudioIdRef.current = null;
        setEditing({});
        setMetadataBaseline({});
        latestMetadata.current = {};
        setConflict(null);
        setMetadataLoaded(false);
        setRelocatePath("");
        setTagInput("");
        setSelectedPlaylist("");
        setMetadataSaveError("");
        setCoverVersion(Date.now());
      }
      const [detail, tagRows, transcriptValue, suggestionsValue] = await Promise.all([
        api.getAudioDetail(audio.id),
        api.listTags(),
        optionalNotFound(api.getTranscript(audio.id)),
        api.getAiSuggestions(audio.id)
      ]);
      if (canceled) return;
      lastLoadedAudioIdRef.current = audio.id;
      setTags(detail.tags);
      setAllTags(tagRows);
      setTranscript(transcriptValue);
      setAiSuggestions(suggestionsValue);
      const metadata = metadataFor(detail.audio);
      latestMetadata.current = metadata;
      if (audioIdChanged || !dirtyRef.current) {
        setConflict(null);
        setEditing(metadata);
        setMetadataBaseline(metadata);
        setMetadataLoaded(true);
      } else {
        setConflict((previous) => previous || metadata.media_version !== metadataBaseline.media_version ? metadata : null);
      }
    }

    load().catch((error) => {
      if (canceled) return;
      const message = toErrorMessage(error);
      setMetadataLoadError(message);
      notify?.(message, "error");
    });
    return () => {
      canceled = true;
    };
  }, [
    audio?.id,
    audio?.media_version,
    audio?.updated_at,
    audio?.ai_status,
    audio?.transcript_status,
    detailLoadAttempt
  ]);

  function updateEditing(patch: EditingPatch) {
    setMetadataSaveError("");
    setEditing((current) => ({ ...current, ...patch }));
  }

  function discardMetadataChanges() {
    setEditing(latestMetadata.current);
    setMetadataBaseline(latestMetadata.current);
    setConflict(null);
    setMetadataSaveError("");
  }

  const changes = METADATA_KEYS.filter((key) => editing[key] !== metadataBaseline[key]);

  function keepDraftOnLatest() {
    if (!conflict || mediaChanged) return;
    setEditing({ ...conflict, ...Object.fromEntries(changes.map((key) => [key, editing[key]])) });
    setMetadataBaseline(conflict);
    setConflict(null);
    setMetadataSaveError("");
  }

  async function saveMetadata() {
    if (!audio || !canSaveMetadata || !metadataBaseline.media_version) return;
    setIsSavingMetadata(true);
    setMetadataSaveError("");
    try {
      const keys = changes;
      if (!keys.length) return;
      const saved = await api.updateAudio(audio.id, {
        media_version: metadataBaseline.media_version,
        changes: Object.fromEntries(keys.map((key) => [key, editing[key]])),
        expected: Object.fromEntries(keys.map((key) => [key, metadataBaseline[key]]))
      });
      if (lastLoadedAudioIdRef.current !== audio.id || latestMetadata.current.media_version !== saved.media_version) return;
      const next = metadataFor(saved);
      latestMetadata.current = next;
      setEditing((current) => ({
        ...next,
        ...Object.fromEntries(METADATA_KEYS.filter((key) => current[key] !== editing[key])
          .map((key) => [key, current[key]]))
      }));
      setMetadataBaseline(next);
      notify?.(t("detail.notifications.metadataSaved"), "success");
      refresh();
    } catch (error) {
      if (lastLoadedAudioIdRef.current !== audio.id) return;
      if (error instanceof ApiError && error.status === 409) {
        const latest = await api.getAudioDetail(audio.id).catch(() => null);
        if (lastLoadedAudioIdRef.current !== audio.id) return;
        if (latest) {
          latestMetadata.current = metadataFor(latest.audio);
          setConflict(latestMetadata.current);
        }
      }
      const message = toErrorMessage(error);
      setMetadataSaveError(message);
      notify?.(message, "error");
    } finally {
      setIsSavingMetadata(false);
    }
  }

  // Refresh through the same cancellable load as a selection or media change.
  function reloadTagsAndSuggestions() {
    setDetailLoadAttempt((value) => value + 1);
  }

  async function acceptSuggestion(tags?: string[]) {
    if (!audio || !aiSuggestions || !canSaveMetadata || (!tags && !canAcceptDescription)) return false;
    const { task_id, attempt, media_version } = aiSuggestions;
    if (task_id == null || attempt == null) return false;
    setIsSavingMetadata(true);
    try {
      const saved = await api.acceptSuggestion(audio.id, {
        task_id, attempt, media_version,
        ...(tags ? { kind: "tags", tags } : {
          kind: "description", expected_description: metadataBaseline.description_user ?? ""
        })
      });
      if (lastLoadedAudioIdRef.current !== audio.id || latestMetadata.current.media_version !== media_version
          || saved.media_version !== media_version) return false;
      if (!tags) {
        const description_user = saved.description_user ?? "";
        latestMetadata.current = metadataFor(saved);
        setMetadataBaseline((old) => ({ ...old, description_user }));
        setEditing((old) => old.description_user === editing.description_user
          ? { ...old, description_user } : old);
      }
      reloadTagsAndSuggestions();
      return true;
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) reloadTagsAndSuggestions();
      throw error;
    } finally {
      setIsSavingMetadata(false);
    }
  }

  return {
    acceptSuggestion,
    canAcceptDescription,
    mediaChanged,
    canSaveMetadata,
    tags,
    tagInput,
    setTagInput,
    editing,
    metadataLoaded,
    metadataLoadError,
    retryMetadataLoad: () => setDetailLoadAttempt((value) => value + 1),
    isSavingMetadata,
    metadataSaveError,
    conflict,
    conflictValues: conflict ? changes.filter((key) => conflict[key] !== metadataBaseline[key])
      .map((key) => ({ key, value: conflict[key] })) : [],
    keepDraftOnLatest,
    metadataDirty,
    transcript,
    setTranscript,
    aiSuggestions,
    selectedPlaylist,
    setSelectedPlaylist,
    relocatePath,
    setRelocatePath,
    coverVersion,
    refreshCover: () => setCoverVersion(Date.now()),
    acceptedTagNames,
    availableExistingTags,
    updateEditing,
    discardMetadataChanges,
    saveMetadata,
    reloadTagsAndSuggestions
  };
}
