import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";

import { MAX_BATCH_SELECTION } from "../../constants";
import type { AudioItem } from "../../types";

type UseAudioSelectionOptions = {
  items: AudioItem[];
  notify: (message: string, tone?: "info" | "success" | "error") => void;
};

export function useAudioSelection({ items, notify }: UseAudioSelectionOptions) {
  const { t } = useTranslation();
  const [selectionMode, setSelectionMode] = useState(false);
  const [versions, setVersions] = useState<Map<number, string>>(() => new Map());
  const selectedAudioIds = useMemo(() => new Set(versions.keys()), [versions]);

  function clear() {
    setVersions(new Map());
  }

  function enter() {
    setSelectionMode(true);
  }

  function exit() {
    setSelectionMode(false);
    clear();
  }

  function reset() {
    setSelectionMode(false);
    clear();
  }

  function toggle(audioId: number) {
    if (
      !selectedAudioIds.has(audioId) &&
      selectedAudioIds.size >= MAX_BATCH_SELECTION
    ) {
      notify(t("library.selection.maximum", { count: MAX_BATCH_SELECTION }), "info");
      return;
    }

    const item = items.find((row) => row.id === audioId);
    setVersions((current) => {
      const next = new Map(current);
      if (next.has(audioId)) next.delete(audioId);
      else if (item) next.set(audioId, item.media_version);
      return next;
    });
  }

  function toggleAllLoaded() {
    const selectableItems = items.slice(0, MAX_BATCH_SELECTION);
    const allSelectableSelected =
      selectableItems.length > 0 &&
      selectableItems.every((item) => selectedAudioIds.has(item.id));

    if (!allSelectableSelected && items.length > MAX_BATCH_SELECTION) {
      notify(t("library.selection.firstSelected", { count: MAX_BATCH_SELECTION }), "info");
    }

    setVersions((current) => {
      const allLoadedSelected =
        selectableItems.length > 0 &&
        selectableItems.every((item) => current.has(item.id));
      return allLoadedSelected
        ? new Map()
        : new Map(selectableItems.map((item) => [item.id, item.media_version]));
    });
  }

  function remove(audioId: number) {
    setVersions((current) => {
      if (!current.has(audioId)) return current;
      const next = new Map(current);
      next.delete(audioId);
      return next;
    });
  }

  return {
    selectionMode,
    selectedAudioIds,
    versions,
    clear,
    enter,
    exit,
    reset,
    toggle,
    toggleAllLoaded,
    remove
  };
}
