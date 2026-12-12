import { useCallback, useRef, useState } from "react";
import { api } from "../../api";
import type { LibraryRoot, Playlist, SavedView, Tag } from "../../types";

type Navigation = {
  tags: Tag[];
  playlists: Playlist[];
  roots: LibraryRoot[];
  savedViews: SavedView[];
};

export function useNavigationData() {
  const [data, setData] = useState<Navigation>({
    tags: [], playlists: [], roots: [], savedViews: []
  });
  const [navigationReady, setNavigationReady] = useState(false);
  const latest = useRef(data);
  const cached = useRef(false);
  const inFlight = useRef<Promise<Navigation> | null>(null);
  const version = useRef(0);

  const invalidateNavigation = useCallback(() => {
    version.current++;
    cached.current = false;
    inFlight.current = null;
  }, []);

  const loadNavigation = useCallback(async () => {
    if (inFlight.current) return inFlight.current;
    const requestVersion = version.current;
    inFlight.current = (async () => {
      const results = await Promise.allSettled([
        api.listTags(), api.listPlaylists(), api.listLibraryRoots(), api.listSavedViews()
      ]);
      if (requestVersion !== version.current) return latest.current;
      const [tags, playlists, roots, savedViews] = results;
      const previous = latest.current;
      const next: Navigation = {
        tags: tags.status === "fulfilled" ? tags.value : previous.tags,
        playlists: playlists.status === "fulfilled" ? playlists.value : previous.playlists,
        roots: roots.status === "fulfilled" ? roots.value : previous.roots,
        savedViews: savedViews.status === "fulfilled" ? savedViews.value : previous.savedViews
      };
      latest.current = next;
      setData(next);
      const failure = results.find(
        (result): result is PromiseRejectedResult => result.status === "rejected"
      );
      cached.current = !failure;
      if (failure) throw failure.reason;
      setNavigationReady(true);
      return next;
    })().finally(() => {
      if (requestVersion === version.current) inFlight.current = null;
    });
    return inFlight.current;
  }, []);

  const ensureNavigation = useCallback(async () =>
    cached.current ? latest.current : loadNavigation(), [loadNavigation]);

  return { ...data, navigationReady, loadNavigation, ensureNavigation, invalidateNavigation };
}
