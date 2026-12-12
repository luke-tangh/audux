import { useState } from "react";
import { buildAudioListParams, buildPlaylistListParams, isSmartView } from "./filters";
import type { MissingFilter, SortMode, TranscriptFilter, ViewMode } from "./types";
import { useDebouncedValue } from "./useDebouncedValue";

export function useLibraryQuery() {
  const [view, setView] = useState<ViewMode>("library");
  const [q, setQ] = useState("");
  const debouncedQ = useDebouncedValue(q, 240);
  const [selectedTag, setSelectedTagState] = useState<string | undefined>();
  const [includedTagIds, setIncludedTagIds] = useState<number[]>([]);
  const [excludedTagIds, setExcludedTagIds] = useState<number[]>([]);
  const [tagMode, setTagMode] = useState<"and" | "or">("and");
  const [selectedLibraryRootId, setSelectedLibraryRootId] = useState<number | undefined>();
  const [selectedPlaylistId, setSelectedPlaylistId] = useState<number | null>(null);

  const [hasTranscriptFilter, setHasTranscriptFilter] = useState<TranscriptFilter>("all");
  const [missingFilter, setMissingFilter] = useState<MissingFilter>("all");
  const [sortMode, setSortMode] = useState<SortMode>("default");

  function setSelectedTag(tag?: string) {
    setSelectedTagState(tag);
    setIncludedTagIds([]);
    setExcludedTagIds([]);
    setTagMode("and");
  }

  function setTagFilterState(
    tagId: number,
    state: "neutral" | "include" | "exclude"
  ) {
    setSelectedTagState(undefined);
    setIncludedTagIds((current) =>
      state === "include"
        ? Array.from(new Set([...current, tagId]))
        : current.filter((id) => id !== tagId)
    );
    setExcludedTagIds((current) =>
      state === "exclude"
        ? Array.from(new Set([...current, tagId]))
        : current.filter((id) => id !== tagId)
    );
  }

  const filters = {
    debouncedQ, selectedTag, includedTagIds, excludedTagIds, tagMode,
    selectedLibraryRootId, hasTranscriptFilter, missingFilter, sortMode
  };
  const queryKey = JSON.stringify([view, selectedPlaylistId, filters]);

  function clearFilters() {
    setQ("");
    setSelectedTag(undefined);
    setSelectedLibraryRootId(undefined);
    setHasTranscriptFilter("all");
    setMissingFilter("all");

    if (isSmartView(view)) {
      setView("library");
    }
  }

  const hasActiveFilter =
    Boolean(q.trim()) ||
    Boolean(selectedTag) ||
    includedTagIds.length > 0 ||
    excludedTagIds.length > 0 ||
    Boolean(selectedLibraryRootId) ||
    hasTranscriptFilter !== "all" ||
    missingFilter !== "all" ||
    isSmartView(view);

  return {
    view, setView, queryKey, hasActiveFilter, clearFilters,
    q, setQ, debouncedQ, selectedTag, setSelectedTag, setTagFilterState,
    includedTagIds, setIncludedTagIds, excludedTagIds, setExcludedTagIds,
    tagMode, setTagMode, selectedLibraryRootId, setSelectedLibraryRootId,
    selectedPlaylistId, setSelectedPlaylistId, hasTranscriptFilter, setHasTranscriptFilter,
    missingFilter, setMissingFilter, sortMode, setSortMode,
    currentAudioListParams: () => buildAudioListParams({ ...filters, view }),
    currentPlaylistListParams: () => buildPlaylistListParams(filters)
  };
}
