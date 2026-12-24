import { useImperativeHandle, type Ref } from "react";
import type { AudioItem } from "../types";
import PlaybackControls from "./player/PlaybackControls";
import PlayerNowCard from "./player/PlayerNowCard";
import PlayerOptions from "./player/PlayerOptions";
import { usePlayerController } from "./player/usePlayerController";

type Props = {
  beforeQuitRef?: Ref<() => Promise<void>>;
  audio: AudioItem | null;
  queue: AudioItem[];
  queueIndex: number;
  playRequestId: number;
  playStartSeconds?: number;
  canPrevious: boolean;
  canNext: boolean;
  onPrevious: () => void;
  onNext: (source: "ended" | "manual") => void;
  onQueueSelect: (index: number) => void;
  onQueueRemove: (index: number) => void;
  onQueueMove: (sourceIndex: number, targetIndex: number) => void;
  onQueueClear: () => void;
  onPositionSaved: (audioId: number, position: number, mediaVersion: string) => void;
};

export default function PlayerBar({
  beforeQuitRef,
  audio,
  queue,
  queueIndex,
  playRequestId,
  playStartSeconds,
  canPrevious,
  canNext,
  onPrevious,
  onNext,
  onQueueSelect,
  onQueueRemove,
  onQueueMove,
  onQueueClear,
  onPositionSaved
}: Props) {
  const player = usePlayerController({
    audio,
    playRequestId,
    playStartSeconds,
    canNext,
    onNext: () => onNext("ended"),
    onPositionSaved
  });
  useImperativeHandle(beforeQuitRef, () => player.prepareForQuit);

  const metadataDuration = Number.isFinite(player.duration)
    ? player.duration
    : 0;
  const catalogDuration = Number.isFinite(audio?.duration_seconds)
    ? Math.max(0, audio?.duration_seconds || 0)
    : 0;
  const safeDuration = metadataDuration > 0 ? metadataDuration : catalogDuration;
  const progress =
    safeDuration > 0 ? Math.min(100, (player.current / safeDuration) * 100) : 0;

  return (
    <footer
      className={`player-dock ${audio ? "has-audio" : queue.length ? "queued" : "empty"}`}
    >
      <audio
        key={JSON.stringify([audio?.id, audio?.media_version, playRequestId])}
        ref={player.audioRef}
        onPlaying={player.handleAudioPlay}
        onError={player.handleAudioError}
        onPause={(event) => player.handleAudioPause(event.currentTarget.currentTime)}
        onTimeUpdate={(event) => player.handleTimeUpdate(event.currentTarget.currentTime)}
        onLoadedMetadata={(event) => player.handleLoadedMetadata(event.currentTarget.duration || 0)}
        onEnded={player.handleEnded}
      />

      <PlayerNowCard audio={audio} />

      <PlaybackControls
        hasAudio={Boolean(audio)}
        isPlaying={player.isPlaying}
        canPrevious={canPrevious}
        canNext={canNext}
        current={player.current}
        duration={safeDuration}
        progress={progress}
        onPrevious={onPrevious}
        onNext={() => onNext("manual")}
        onToggle={player.toggle}
        onSeek={player.seek}
      />

      <PlayerOptions
        rate={player.rate}
        volume={player.volume}
        queue={queue}
        queueIndex={queueIndex}
        queueOpen={player.queueOpen}
        onRateChange={player.setRate}
        onVolumeChange={player.setVolume}
        onQueueOpenChange={player.setQueueOpen}
        onQueueSelect={onQueueSelect}
        onQueueRemove={onQueueRemove}
        onQueueMove={onQueueMove}
        onQueueClear={onQueueClear}
      />
    </footer>
  );
}
