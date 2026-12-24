import type { AudioItem } from "../../types";

export type PlaybackSession = {
  version: 2;
  media_versions: string[];
  audio_ids: number[];
  current_audio_id: number | null;
  current_index?: number;
};

export const MAX_PLAYBACK_QUEUE_SIZE = 500;

export function parsePlaybackSession(raw: string | null): PlaybackSession | null {
  if (!raw) return null;

  try {
    const value = JSON.parse(raw) as Partial<PlaybackSession>;
    const versions = value.media_versions;
    if (value.version !== 2 || !Array.isArray(value.audio_ids) ||
        !Array.isArray(versions) || versions.length !== value.audio_ids.length) return null;
    const audioIds: number[] = [];
    const mediaVersions: string[] = [];
    for (const [index, id] of value.audio_ids.entries()) {
      const version = versions[index];
      if (!Number.isSafeInteger(id) || id < 1 || typeof version !== "string" ||
          !version || version.length > 128) return null;
      audioIds.push(id);
      mediaVersions.push(version);
      if (audioIds.length === MAX_PLAYBACK_QUEUE_SIZE) break;
    }
    const currentAudioId =
      Number.isInteger(value.current_audio_id) && Number(value.current_audio_id) > 0
        ? Number(value.current_audio_id)
        : null;

    return {
      version: 2,
      media_versions: mediaVersions,
      audio_ids: audioIds,
      current_audio_id: currentAudioId,
      ...(value.current_index != null && Number.isInteger(value.current_index) &&
        audioIds[value.current_index] === currentAudioId ? { current_index: value.current_index } : {})
    };
  } catch {
    return null;
  }
}

export function readPlaybackSession(
  storage: Pick<Storage, "getItem">,
  key: string
): PlaybackSession | null {
  try {
    return parsePlaybackSession(storage.getItem(key));
  } catch {
    return null;
  }
}

export function writePlaybackSession(
  storage: Pick<Storage, "setItem" | "removeItem">,
  key: string,
  queue: AudioItem[],
  currentAudioId: number | null,
  currentIndex = queue.findIndex(item => item.id === currentAudioId)
) {
  try {
    if (queue.length === 0) {
      storage.removeItem(key);
      return;
    }

    // Playing from a long list can create a queue larger than the restore limit.
    const start = Math.max(0, currentIndex - MAX_PLAYBACK_QUEUE_SIZE + 1);
    const entries = queue.slice(start, start + MAX_PLAYBACK_QUEUE_SIZE);
    const session: PlaybackSession = {
      version: 2,
      audio_ids: entries.map(item => item.id),
      media_versions: entries.map(item => item.media_version),
      current_audio_id: currentAudioId,
      ...(currentIndex >= 0 ? { current_index: currentIndex - start } : {})
    };
    storage.setItem(key, JSON.stringify(session));
  } catch (error) {
    console.error("Failed to persist playback session", error);
  }
}

export function restoredCurrentIndex(
  storedIds: number[],
  currentAudioId: number | null,
  resolved: AudioItem[],
  storedIndex = storedIds.indexOf(currentAudioId ?? -1),
  versions?: string[]
): number {
  if (currentAudioId === null || resolved.length === 0) return -1;

  if (storedIndex < 0 || storedIds[storedIndex] !== currentAudioId) return -1;
  const valid = new Map(resolved.map(item => [item.id, item.media_version]));
  // The resolved queue has been expanded back to the original occurrence order.
  // A removed current item falls forward to its successor, or back at the end.
  const preceding = storedIds.slice(0, storedIndex).filter((id, i) =>
    valid.has(id) && (!versions || valid.get(id) === versions[i])
  ).length;
  return Math.min(preceding, resolved.length - 1);
}
