import { preferenceStorage } from "../../preferences";
import { useEffect, useRef, useState } from "react";
import type { Dispatch, SetStateAction } from "react";
import { api } from "../../api";
import type { AudioItem } from "../../types";
import { useDialog } from "../../components/dialog/UnifiedDialog";
import type { ToastType } from "../useToast";
import { useTranslation } from "react-i18next";
import {
  MAX_PLAYBACK_QUEUE_SIZE,
  readPlaybackSession,
  restoredCurrentIndex,
  writePlaybackSession
} from "./playbackSession";

type Notify = (message: string, type?: ToastType) => void;

type UsePlaybackQueueParams = {
  audioItems: AudioItem[];
  setAudioItems: Dispatch<SetStateAction<AudioItem[]>>;
  setSelected: Dispatch<SetStateAction<AudioItem | null>>;
  ensureBackendReady: () => Promise<void>;
  validationToken: number;
  notify: Notify;
};

function matchesEntry(row: AudioItem, item: AudioItem) {
  return row.id === item.id && row.media_version === item.media_version &&
    (item.playlist_item_id == null || row.playlist_item_id === item.playlist_item_id);
}

export const PLAYBACK_SESSION_STORAGE_KEY = "audux-playback-session";

export function usePlaybackQueue({
  audioItems,
  setAudioItems,
  setSelected,
  ensureBackendReady,
  validationToken,
  notify
}: UsePlaybackQueueParams) {
  const dialog = useDialog();
  const { t } = useTranslation();
  const preserveStoredSessionOnceRef = useRef(false);

  const [playing, setPlaying] = useState<AudioItem | null>(null);
  const [playbackQueue, setPlaybackQueue] = useState<AudioItem[]>([]);
  const [playingIndex, setPlayingIndex] = useState(-1);
  const [request, setRequest] = useState<{
    sequence: number; id: number; version: string; start?: number;
  }>({ sequence: 0, id: 0, version: "" });
  const playRequestId = playing?.id === request.id && playing.media_version === request.version
    ? request.sequence : 0;
  const [sessionHydrated, setSessionHydrated] = useState(false);
  const playbackQueueRef = useRef(playbackQueue);
  const playingRef = useRef(playing);
  const playIntent = useRef(0);
  const renderedIntent = playIntent.current;
  type SavedProgress = Pick<AudioItem, "media_version" | "last_played_at" | "last_position_seconds">;
  const savesDuringValidation = useRef<Map<number, SavedProgress> | null>(null);
  const indexRef = useRef(playingIndex);
  indexRef.current = playingIndex;

  playbackQueueRef.current = playbackQueue;
  playingRef.current = playing;

  useEffect(() => {
    const stored = readPlaybackSession(
      preferenceStorage,
      PLAYBACK_SESSION_STORAGE_KEY
    );
    let canceled = false;

    if (!stored || stored.audio_ids.length === 0) {
      setSessionHydrated(true);
      return () => {
        canceled = true;
      };
    }

    const intent = playIntent.current;
    async function restore() {
      try {
        await ensureBackendReady();
        const resolution = await api.resolvePlaybackQueue([...new Set(stored!.audio_ids)]);
        if (canceled || intent !== playIntent.current) return;

        const rows = new Map(resolution.items.map(row => [row.id, row]));
        const queue = stored!.audio_ids.flatMap((id, i) => {
          const row = rows.get(id);
          return row && row.media_version === stored!.media_versions[i] ? [row] : [];
        });
        const nextIndex = restoredCurrentIndex(
          stored!.audio_ids, stored!.current_audio_id, queue, stored!.current_index, stored!.media_versions
        );
        const current = nextIndex >= 0 ? queue[nextIndex] : null;

        setPlaybackQueue(queue);
        setPlayingIndex(nextIndex);
        setPlaying(current);

        const skipped = stored!.audio_ids.length - queue.length;
        if (skipped > 0) {
          notify(
            resolution.skipped.some(row => row.reason === "media_changed")
              ? t("queue.mediaChanged") : t("queue.restoredSkipped", { count: skipped }),
            "info"
          );
        }
      } catch (error) {
        if (canceled || intent !== playIntent.current) return;
        preserveStoredSessionOnceRef.current = true;
        notify(
          t("queue.restoreFailed", { error: error instanceof Error ? error.message : String(error) }),
          "error"
        );
      } finally {
        // A newer user choice still needs to be persisted when restoration loses.
        if (!canceled) setSessionHydrated(true);
      }
    }

    void restore();

    return () => {
      canceled = true;
    };
  }, [ensureBackendReady, notify]);

  useEffect(() => {
    if (!sessionHydrated) return;

    const queueSnapshot = playbackQueueRef.current;
    if (queueSnapshot.length === 0) return;

    const storedIds = queueSnapshot.map((item) => item.id);
    const saved = new Map<number, SavedProgress>();
    savesDuringValidation.current = saved;
    let canceled = false;

    async function validateQueue() {
      try {
        await ensureBackendReady();
        // Keep the current queue intact until every chunk has succeeded.
        const ids = Array.from(new Set(storedIds));
        const resolved: AudioItem[] = [];
        let changed = false;
        for (let start = 0; start < ids.length; start += MAX_PLAYBACK_QUEUE_SIZE) {
          const page = await api.resolvePlaybackQueue(ids.slice(start, start + MAX_PLAYBACK_QUEUE_SIZE));
          if (canceled) return;
          resolved.push(...page.items);
          changed ||= page.skipped.some(row => row.reason === "media_changed");
        }

        const latest = playbackQueueRef.current;
        if (latest.length !== queueSnapshot.length || latest.some((item, index) =>
          item.id !== queueSnapshot[index].id || item.media_version !== queueSnapshot[index].media_version
        )) return;

        const rows = new Map(resolved.map(item => [item.id, item]));
        const valid = latest.flatMap(entry => {
          const row = rows.get(entry.id);
          if (!row || row.media_version !== entry.media_version) return [];
          const progress = saved.get(entry.id);
          return [{
            ...row,
            ...(progress?.media_version === row.media_version ? progress : {}),
            playlist_item_id: entry.playlist_item_id,
            playlist_order_index: entry.playlist_order_index
          }];
        });
        const nextIndex = restoredCurrentIndex(storedIds, playingRef.current?.id ?? null, valid, indexRef.current, latest.map(item => item.media_version));
        setPlaybackQueue(valid);
        setPlayingIndex(nextIndex);
        setPlaying(nextIndex >= 0 ? valid[nextIndex] : null);

        if (valid.length < storedIds.length) {
          notify(
            changed ? t("queue.mediaChanged") : t("queue.updatedSkipped", { count: storedIds.length - valid.length }),
            "info"
          );
        }
      } catch (error) {
        console.error("Failed to validate playback queue", error);
      } finally {
        if (savesDuringValidation.current === saved) savesDuringValidation.current = null;
      }
    }

    void validateQueue();

    return () => {
      canceled = true;
      savesDuringValidation.current = null;
    };
  }, [sessionHydrated, validationToken, ensureBackendReady, notify]);

  useEffect(() => {
    if (!sessionHydrated) return;

    if (preserveStoredSessionOnceRef.current) {
      preserveStoredSessionOnceRef.current = false;
      return;
    }

    writePlaybackSession(
      preferenceStorage,
      PLAYBACK_SESSION_STORAGE_KEY,
      playbackQueue,
      playing?.id ?? null, playingIndex
    );
  }, [sessionHydrated, playbackQueue, playing?.id, playingIndex]);

  function handlePlaybackPositionSaved(audioId: number, position: number, mediaVersion: string) {
    const lastPlayedAt = new Date().toISOString();
    savesDuringValidation.current?.set(audioId, {
      media_version: mediaVersion, last_position_seconds: position, last_played_at: lastPlayedAt
    });

    const patch = (item: AudioItem): AudioItem =>
      item.id === audioId && item.media_version === mediaVersion
        ? {
            ...item,
            last_position_seconds: position,
            last_played_at: lastPlayedAt
          }
        : item;

    setAudioItems((rows) => rows.map(patch));
    setPlaybackQueue((rows) => rows.map(patch));
    setSelected((prev) => (prev ? patch(prev) : prev));
    setPlaying((prev) => (prev ? patch(prev) : prev));
  }

  function playQueueIndex(index: number, queue: AudioItem[] = playbackQueue, start?: number) {
    const item = queue[index];
    if (!item) return;

    playIntent.current++;
    playingRef.current = item;
    playbackQueueRef.current = queue;
    setPlaybackQueue(queue);
    setPlayingIndex(index);
    setPlaying(item);
    setRequest((previous) => ({
      sequence: previous.sequence + 1, id: item.id, version: item.media_version, start
    }));
  }

  async function playAudio(item: AudioItem, queue: AudioItem[] = audioItems, start?: number) {
    const index = queue.findIndex(row => matchesEntry(row, item));
    if (index < 0) playQueueIndex(0, [item], start);
    else playQueueIndex(index, queue, start);
  }

  function playAudioAt(item: AudioItem, startSeconds: number, queue: AudioItem[] = audioItems) {
    return playAudio(item, queue, Math.max(0, startSeconds));
  }

  async function playReferencedAudio(audioId: number, seconds: number, mediaVersion: string) {
    const intent = ++playIntent.current;
    try {
      // Resolve again on click. Both the displayed evidence and the queue can be stale.
      const { items, skipped } = await api.resolvePlaybackQueue([audioId]);
      if (intent !== playIntent.current) return;
      const item = items.find(row => row.id === audioId && row.media_version === mediaVersion);
      if (!item || item.is_missing) {
        notify(t(skipped.some(row => row.reason === "media_changed") ? "queue.mediaChanged" : "organization.evidenceUnavailable"), "error");
        return;
      }
      const current = playbackQueueRef.current;
      const queue = current.some(row => row.id === audioId)
        ? current.map(row => row.id === audioId
          ? { ...item, playlist_item_id: row.playlist_item_id, playlist_order_index: row.playlist_order_index }
          : row)
        : [item, ...current];
      await playAudioAt(item, seconds, queue);
    } catch (error) {
      if (intent === playIntent.current) {
        notify(error instanceof Error ? error.message : String(error), "error");
      }
    }
  }

  function addToQueue(item: AudioItem) {
    if (playbackQueue.some(row => matchesEntry(row, item))) {
      notify(t("queue.alreadyAdded"), "info");
      return;
    }

    if (playbackQueue.length >= MAX_PLAYBACK_QUEUE_SIZE) {
      notify(t("queue.maximum", { count: MAX_PLAYBACK_QUEUE_SIZE }), "info");
      return;
    }

    playIntent.current++;
    setPlaybackQueue((rows) => [...rows, item]);
    notify(t("queue.added"), "success");
  }

  function playNextAudio(item: AudioItem) {
    if (playing && matchesEntry(playing, item)) {
      notify(t("queue.playing"), "info");
      return;
    }

    const existing = playbackQueue.findIndex(row => matchesEntry(row, item));
    if (playbackQueue.length >= MAX_PLAYBACK_QUEUE_SIZE && existing < 0) {
      notify(t("queue.maximum", { count: MAX_PLAYBACK_QUEUE_SIZE }), "info");
      return;
    }

    const nextQueue = [...playbackQueue];
    if (existing >= 0) nextQueue.splice(existing, 1);
    const currentIndex = existing >= 0 && existing < playingIndex ? playingIndex - 1 : playingIndex;
    const insertionIndex = currentIndex + 1;

    playIntent.current++;
    nextQueue.splice(insertionIndex, 0, item);
    setPlaybackQueue(nextQueue);
    setPlayingIndex(currentIndex);
    notify(t("queue.playNext"), "success");
  }

  function playPrevious() {
    if (playingIndex <= 0) return;
    void playQueueIndex(playingIndex - 1, playbackQueue);
  }

  function playNext(source: "ended" | "manual" = "manual") {
    // A delayed ended event belongs to the old play intent. A click supersedes it.
    if (source === "ended" && (renderedIntent !== playIntent.current || playingIndex !== indexRef.current)) return;
    const queue = playbackQueueRef.current;
    const index = indexRef.current;
    if (index < 0 || index >= queue.length - 1) return;
    playQueueIndex(index + 1, queue);
  }

  async function removeQueueItem(index: number) {
    if (index < 0 || index >= playbackQueue.length) return;

    playIntent.current++;
    const nextQueue = playbackQueue.filter((_, rowIndex) => rowIndex !== index);

    if (index === playingIndex) {
      if (nextQueue.length === 0) {
        setPlaybackQueue([]);
        setPlayingIndex(-1);
        setPlaying(null);
        notify(t("queue.cleared"), "info");
        return;
      }

      const nextIndex = Math.min(index, nextQueue.length - 1);
      await playQueueIndex(nextIndex, nextQueue);
      notify(t("queue.removedCurrent"), "info");
      return;
    }

    setPlaybackQueue(nextQueue);

    if (index < playingIndex) {
      setPlayingIndex((value) => value - 1);
    }

    notify(t("queue.removed"), "success");
  }

  async function clearQueue() {
    if (playbackQueue.length === 0) return;

    const ok = await dialog.confirm({
      title: t("queue.clearTitle"),
      message: t("queue.clearMessage"),
      confirmLabel: t("queue.clearConfirm"),
      cancelLabel: t("common.actions.cancel"),
      tone: "warning"
    });

    if (!ok) return;
    playIntent.current++;

    setPlaybackQueue([]);
    setPlayingIndex(-1);
    setPlaying(null);
    notify(t("queue.cleared"), "info");
  }

  function moveQueueItem(sourceIndex: number, targetIndex: number) {
    if (
      sourceIndex < 0 ||
      targetIndex < 0 ||
      sourceIndex >= playbackQueue.length ||
      targetIndex >= playbackQueue.length ||
      sourceIndex === targetIndex
    ) {
      return;
    }

    playIntent.current++;
    const nextQueue = [...playbackQueue];
    const [moved] = nextQueue.splice(sourceIndex, 1);
    nextQueue.splice(targetIndex, 0, moved);

    let nextPlayingIndex = playingIndex;

    if (sourceIndex === playingIndex) {
      nextPlayingIndex = targetIndex;
    } else if (sourceIndex < playingIndex && targetIndex >= playingIndex) {
      nextPlayingIndex = playingIndex - 1;
    } else if (sourceIndex > playingIndex && targetIndex <= playingIndex) {
      nextPlayingIndex = playingIndex + 1;
    }

    setPlaybackQueue(nextQueue);
    setPlayingIndex(nextPlayingIndex);
    notify(t("queue.orderUpdated"), "success");
  }

  function handleAudioDeleted(audioId: number) {
    setSelected((prev) => (prev?.id === audioId ? null : prev));

    const nextQueue = playbackQueue.filter(item => item.id !== audioId);
    if (nextQueue.length === playbackQueue.length) return;
    playIntent.current++;
    const index = restoredCurrentIndex(playbackQueue.map(row => row.id), playing?.id ?? null, nextQueue, playingIndex);
    setPlaybackQueue(nextQueue);
    setPlayingIndex(index);
    setPlaying(nextQueue[index] ?? null);
  }

  return {
    playing,
    playbackQueue,
    playingIndex,
    playRequestId,
    playStartSeconds: playRequestId ? request.start : undefined,
    playQueueIndex,
    playAudio,
    playAudioAt,
    playReferencedAudio,
    addToQueue,
    playNextAudio,
    playPrevious,
    playNext,
    removeQueueItem,
    moveQueueItem,
    clearQueue,
    handlePlaybackPositionSaved,
    handleAudioDeleted
  };
}
