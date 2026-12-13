import type { Dispatch, SetStateAction } from "react";
import type { PlaylistItemMove } from "../../api/generated";
import { api } from "../../api";
import type { AudioItem } from "../../types";
import { displayTitle } from "../../types";
import { useDialog } from "../../components/dialog/UnifiedDialog";
import type { ToastType } from "../useToast";
import { useTranslation } from "react-i18next";

type Notify = (message: string, type?: ToastType) => void;

type UsePlaylistActionsParams = {
  selectedPlaylistId: number | null;
  setAudioItems: Dispatch<SetStateAction<AudioItem[]>>;
  setAudioTotal: Dispatch<SetStateAction<number>>;
  selected: AudioItem | null;
  setSelected: Dispatch<SetStateAction<AudioItem | null>>;
  notify: Notify;
  refresh: () => void;
};

export function usePlaylistActions({
  selectedPlaylistId,
  setAudioItems,
  setAudioTotal,
  selected,
  setSelected,
  notify,
  refresh
}: UsePlaylistActionsParams) {
  const dialog = useDialog();
  const { t } = useTranslation();

  async function removeFromCurrentPlaylist(item: AudioItem) {
    if (!selectedPlaylistId || !item.playlist_item_id) return;

    const ok = await dialog.confirm({
      title: t("playlist.remove.title"),
      message: t("playlist.remove.message", { title: displayTitle(item) }),
      confirmLabel: t("common.actions.remove"),
      cancelLabel: t("common.actions.cancel"),
      tone: "warning"
    });

    if (!ok) return;

    try {
      await api.removePlaylistItem(selectedPlaylistId, item.playlist_item_id);

      setAudioItems((rows) =>
        rows.filter((row) => row.playlist_item_id !== item.playlist_item_id)
      );

      setAudioTotal((value) => Math.max(0, value - 1));

      if (selected?.id === item.id) {
        setSelected(null);
      }

      notify(t("playlist.removed"), "success");
      refresh();
    } catch (err) {
      notify(err instanceof Error ? err.message : String(err), "error");
    }
  }

  async function move(item: AudioItem, destination: PlaylistItemMove) {
    if (!selectedPlaylistId || !item.playlist_item_id) return;
    try {
      await api.movePlaylistItem(selectedPlaylistId, item.playlist_item_id, destination);
      notify(t("playlist.orderUpdated"), "success");
      refresh();
    } catch (err) {
      notify(err instanceof Error ? err.message : String(err), "error");
    }
  }

  async function movePlaylistItem(item: AudioItem, direction: "up" | "down") {
    await move(item, { direction });
  }

  async function movePlaylistItemTo(source: AudioItem, target: AudioItem) {
    if (!target.playlist_item_id || source.playlist_item_id === target.playlist_item_id) return;
    const down = (source.playlist_order_index ?? 0) < (target.playlist_order_index ?? 0);
    await move(source, down
      ? { after_item_id: target.playlist_item_id }
      : { before_item_id: target.playlist_item_id });
  }

  return {
    removeFromCurrentPlaylist,
    movePlaylistItem,
    movePlaylistItemTo
  };
}
