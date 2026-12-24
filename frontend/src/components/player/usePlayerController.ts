import { preferenceStorage } from "../../preferences";
import { useEffect, useRef, useState } from "react";
import { api } from "../../api";
import type { AudioItem } from "../../types";
import { useDialog } from "../dialog/UnifiedDialog";
import { useTranslation } from "react-i18next";
import {
  readStoredPlaybackRate,
  readStoredVolume,
  writePlayerPreference
} from "./playerPreferences";

type UsePlayerControllerParams = {
  audio: AudioItem | null;
  playRequestId: number;
  playStartSeconds?: number;
  canNext: boolean;
  onNext: () => void;
  onPositionSaved: (audioId: number, position: number, mediaVersion: string) => void;
};

type PlaybackTracker = {
  starting?: Promise<unknown>;
  audioId: number;
  mediaVersion: string;
  eventId: number | null;
  listenedSeconds: number;
  activeSinceMs: number | null;
  endPositionSeconds: number;
  finished: boolean;
  completed: boolean;
  endReason?: "paused" | "ended" | "track_change" | "closed";
};

function shouldPromptRestart(audio: AudioItem): boolean {
  const saved = audio.last_position_seconds || 0;
  const total = audio.duration_seconds || 0;

  if (saved <= 0 || total <= 0) return false;
  if (saved >= total) return true;

  const remain = total - saved;
  const threshold = Math.max(10, total * 0.02);

  return remain <= threshold;
}

export function usePlayerController({
  audio,
  playRequestId,
  playStartSeconds,
  canNext,
  onNext,
  onPositionSaved
}: UsePlayerControllerParams) {
  const dialog = useDialog();
  const { t } = useTranslation();

  const audioRef = useRef<HTMLAudioElement | null>(null);
  const lastSavedRef = useRef<{ audioId: number; mediaVersion: string; position: number } | null>(null);
  const pendingSaveRef = useRef<{
    audioId: number;
    mediaVersion: string;
    position: number;
    promise: Promise<void>;
  } | null>(null);
  const endedAudioIdRef = useRef<number | null>(null);
  const endSequence = useRef(0);
  const playbackTrackerRef = useRef<PlaybackTracker | null>(null);

  const [rate, setRate] = useState(() => readStoredPlaybackRate(preferenceStorage));
  const [volume, setVolume] = useState(() => readStoredVolume(preferenceStorage));
  const [current, setCurrent] = useState(0);
  const [duration, setDuration] = useState(0);
  const [isPlaying, setIsPlaying] = useState(false);
  const [queueOpen, setQueueOpen] = useState(false);

  function accrueListening(tracker: PlaybackTracker) {
    if (tracker.activeSinceMs === null) return;
    const now = Date.now();
    tracker.listenedSeconds += Math.max(0, (now - tracker.activeSinceMs) / 1000);
    tracker.activeSinceMs = now;
  }

  function syncPlaybackEvent(tracker: PlaybackTracker) {
    if (tracker.eventId === null) return;

    return api.updatePlaybackEvent(tracker.eventId, {
      listened_seconds: tracker.listenedSeconds,
      end_position_seconds: tracker.endPositionSeconds,
      completed: tracker.completed,
      finish: tracker.finished,
      end_reason: tracker.endReason
    }).catch(console.error);
  }

  function finishPlaybackEvent(
    reason: "ended" | "track_change" | "closed",
    completed = false,
    positionOverride?: number
  ) {
    const tracker = playbackTrackerRef.current;
    if (!tracker || tracker.finished) return;

    accrueListening(tracker);
    tracker.activeSinceMs = null;
    tracker.endPositionSeconds = Math.max(
      0,
      positionOverride ?? audioRef.current?.currentTime ?? tracker.endPositionSeconds
    );
    tracker.finished = true;
    tracker.completed = completed;
    tracker.endReason = reason;
    const saved = syncPlaybackEvent(tracker);

    if (playbackTrackerRef.current === tracker) {
      playbackTrackerRef.current = null;
    }
    return saved ?? tracker.starting;
  }

  function startOrResumePlaybackEvent(item: AudioItem, position: number) {
    const { id: audioId, media_version: mediaVersion } = item;
    const currentTracker = playbackTrackerRef.current;
    if (currentTracker && currentTracker.audioId === audioId && currentTracker.mediaVersion === mediaVersion && !currentTracker.finished) {
      currentTracker.endPositionSeconds = Math.max(0, position);
      if (currentTracker.activeSinceMs === null) currentTracker.activeSinceMs = Date.now();
      return;
    }

    if (currentTracker && !currentTracker.finished) {
      finishPlaybackEvent("track_change", false, position);
    }

    const tracker: PlaybackTracker = {
      audioId,
      mediaVersion,
      eventId: null,
      listenedSeconds: 0,
      activeSinceMs: Date.now(),
      endPositionSeconds: Math.max(0, position),
      finished: false,
      completed: false
    };
    playbackTrackerRef.current = tracker;

    tracker.starting = api.startPlaybackEvent(audioId, tracker.endPositionSeconds, mediaVersion)
      .then((event) => {
        if (!event || !Number.isInteger(event.id)) {
          if (playbackTrackerRef.current === tracker) playbackTrackerRef.current = null;
          return;
        }
        tracker.eventId = event.id;
        return syncPlaybackEvent(tracker);
      })
      .catch((error) => {
        console.error(error);
        if (playbackTrackerRef.current === tracker) playbackTrackerRef.current = null;
      });
  }

  async function savePositionFor(item: AudioItem, position: number) {
    const { id: audioId, media_version: mediaVersion } = item;
    if (!Number.isFinite(position)) return;

    const normalized = Math.max(0, position);
    // A queued write supersedes the last acknowledgement, even when seeking back.
    const pending = pendingSaveRef.current;
    const latest = pending ?? lastSavedRef.current;
    if (
      latest && latest.audioId === audioId && latest.mediaVersion === mediaVersion &&
      Math.abs(latest.position - normalized) < 0.5
    ) {
      return pending?.promise;
    }

    const waitForPrevious = pending?.promise.catch(() => undefined)
      ?? Promise.resolve();
    const promise = waitForPrevious
      .then(() => api.updatePlaybackPosition(audioId, normalized, mediaVersion))
      .then(() => {
        lastSavedRef.current = {
          audioId,
          mediaVersion,
          position: normalized
        };
        onPositionSaved(audioId, normalized, mediaVersion);
      })
      .finally(() => {
        if (pendingSaveRef.current?.promise === promise) {
          pendingSaveRef.current = null;
        }
      });
    pendingSaveRef.current = { audioId, mediaVersion, position: normalized, promise };
    return promise;
  }

  function saveCurrentPosition(positionOverride?: number) {
    const el = audioRef.current;
    if (!el || !audio) return;

    const position = positionOverride ?? el.currentTime;
    void savePositionFor(audio, position).catch(console.error);
  }

  async function prepareForQuit() {
    const el = audioRef.current;
    if (!el || !audio) return;
    el.pause();
    if (el.readyState >= 1 && endedAudioIdRef.current !== audio.id) {
      await savePositionFor(audio, el.currentTime);
    }
    await pendingSaveRef.current?.promise;
    await finishPlaybackEvent("closed");
  }

  useEffect(() => {
    const el = audioRef.current;
    const currentAudio = audio;

    if (!el) return;

    if (!currentAudio) {
      el.pause();
      el.removeAttribute("src");
      el.load();
      setCurrent(0);
      setDuration(0);
      setIsPlaying(false);
      return;
    }

    const activeAudio = currentAudio;
    const audioElement = el;
    let canceled = false;
    const shouldAutoPlay = playRequestId > 0;
    let startSeconds = playStartSeconds ?? activeAudio.last_position_seconds ?? 0;
    let ready = false;

    endedAudioIdRef.current = null;
    setIsPlaying(false);
    setCurrent(startSeconds);
    setDuration(0);

    const onLoadedMetadataOnce = () => {
      if (canceled || audioElement !== audioRef.current) return;
      try {
        audioElement.currentTime = startSeconds;
        ready = true;
        if (shouldAutoPlay) {
          void audioElement.play().catch(error => {
            if (!canceled) {
              console.error(error);
              setIsPlaying(false);
            }
          });
        }
      } catch (error) {
        console.error(error);
      }
    };

    async function prepareAndPlay() {
      if (shouldAutoPlay && playStartSeconds === undefined && shouldPromptRestart(activeAudio)) {
        const restart = await dialog.confirm({
          title: t("player.restartTitle"),
          message: t("player.restartMessage"),
          confirmLabel: t("player.restartConfirm"),
          cancelLabel: t("player.restartCancel"),
          tone: "warning"
        });

        if (canceled) return;

        if (restart) {
          startSeconds = 0;
          void savePositionFor(activeAudio, 0).catch(console.error);
        }
      }

      if (canceled) return;

      // Loading a new source resets playbackRate to the element's default.
      audioElement.defaultPlaybackRate = rate;
      audioElement.src = api.audioFileUrl(activeAudio.id, activeAudio.media_version);
      audioElement.playbackRate = rate;
      audioElement.volume = volume;

      setCurrent(startSeconds);
      setDuration(0);

      audioElement.addEventListener("loadedmetadata", onLoadedMetadataOnce, { once: true });

      audioElement.load();
    }

    void prepareAndPlay();

    return () => {
      canceled = true;
      audioElement.removeEventListener("loadedmetadata", onLoadedMetadataOnce);
      audioElement.pause();

      const tracker = playbackTrackerRef.current;
      if (tracker?.audioId === activeAudio.id) {
        finishPlaybackEvent("track_change", false, audioElement.currentTime);
      }

      if (!ready || endedAudioIdRef.current === activeAudio.id) return;

      const latestPosition = Number.isFinite(audioElement.currentTime)
        ? audioElement.currentTime
        : startSeconds;
      void savePositionFor(activeAudio, latestPosition).catch(console.error);
    };
  }, [audio?.id, audio?.media_version, playRequestId, playStartSeconds, dialog]);

  useEffect(() => {
    const el = audioRef.current;
    if (el) {
      el.defaultPlaybackRate = rate;
      el.playbackRate = rate;
    }

    writePlayerPreference(preferenceStorage, "playbackRate", rate);
  }, [rate]);

  useEffect(() => {
    const el = audioRef.current;
    if (el) el.volume = volume;

    writePlayerPreference(preferenceStorage, "volume", volume);
  }, [volume]);

  useEffect(() => {
    const timer = setInterval(() => {
      const el = audioRef.current;
      if (!el || !audio || el.paused) return;

      saveCurrentPosition(el.currentTime);
      const tracker = playbackTrackerRef.current;
      if (tracker?.audioId === audio.id && !tracker.finished) {
        accrueListening(tracker);
        tracker.endPositionSeconds = Math.max(0, el.currentTime);
        syncPlaybackEvent(tracker);
      }
    }, 5000);

    return () => clearInterval(timer);
  }, [audio?.id, audio?.media_version]);

  function toggle() {
    const el = audioRef.current;
    if (!el) return;

    if (!el.getAttribute("src")) return;
    if (el.paused) {
      el.play().catch(console.error);
    } else {
      el.pause();
    }
  }

  function seek(value: number) {
    const el = audioRef.current;
    if (!el) return;

    endSequence.current++;
    endedAudioIdRef.current = null;
    el.currentTime = value;
    setCurrent(value);
  }

  async function handleEnded() {
    const element = audioRef.current;
    if (!audio || !element || endedAudioIdRef.current === audio.id) return;
    const seq = ++endSequence.current;
    endedAudioIdRef.current = audio.id;
    finishPlaybackEvent("ended", true, element.currentTime);
    setCurrent(0);
    await savePositionFor(audio, 0).catch(console.error);
    // The element is keyed by recording, media version and play request.
    if (element === audioRef.current && seq === endSequence.current && canNext) onNext();
  }

  function handleAudioPause(position: number) {
    setIsPlaying(false);

    const tracker = playbackTrackerRef.current;
    if (audio && tracker?.audioId === audio.id && !tracker.finished) {
      accrueListening(tracker);
      tracker.activeSinceMs = null;
      tracker.endPositionSeconds = Math.max(0, position);
      tracker.endReason = "paused";
      syncPlaybackEvent(tracker);
    }

    if (audio && endedAudioIdRef.current !== audio.id) {
      saveCurrentPosition(position);
    }
  }

  return {
    audioRef,
    current,
    duration,
    isPlaying,
    queueOpen,
    rate,
    volume,
    setRate,
    setVolume,
    setQueueOpen,
    prepareForQuit,
    toggle,
    seek,
    handleEnded,
    handleAudioPause,
    handleAudioError: () => {
      if (!audio || !audioRef.current?.getAttribute("src")) return;
      audioRef.current.pause();
      setIsPlaying(false);
      void dialog.alert({ title: t("player.mediaUnavailable"), message: t("player.refreshMedia"), tone: "warning" });
    },
    handleAudioPlay: () => {
      endSequence.current++;
      endedAudioIdRef.current = null;
      setIsPlaying(true);
      if (audio) {
        startOrResumePlaybackEvent(audio, audioRef.current?.currentTime || 0);
      }
    },
    handleTimeUpdate: (position: number) => {
      setCurrent(position);
      const tracker = playbackTrackerRef.current;
      if (audio && tracker?.audioId === audio.id) {
        tracker.endPositionSeconds = Math.max(0, position);
      }
    },
    handleLoadedMetadata: setDuration
  };
}
