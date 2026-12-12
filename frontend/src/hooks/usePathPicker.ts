import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { api } from "../api";
import { BROWSER_LITE_MODE } from "../runtime";

export function usePathPicker(
  kind: "folder" | "audio",
  onSelect: (path: string) => void,
  enabled = true
) {
  const { t } = useTranslation();
  const [available, setAvailable] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const active = useRef<AbortController | null>(null);

  useEffect(() => {
    if (!enabled) return;
    const probe = new AbortController();
    if (BROWSER_LITE_MODE) {
      void api.litePickerStatus(probe.signal)
        .then((status) => {
          if (!probe.signal.aborted) setAvailable(status.available);
        })
        .catch(() => {
          if (!probe.signal.aborted) setAvailable(false);
        });
    }
    setError("");
    setPending(false);
    return () => {
      probe.abort();
      active.current?.abort();
      active.current = null;
    };
  }, [enabled]);

  async function choose() {
    if (!enabled || !available || active.current) return;
    const controller = new AbortController();
    active.current = controller;
    setError("");
    setPending(true);
    try {
      const { path } = await api.pickLitePath(kind, controller.signal);
      if (path && !controller.signal.aborted) onSelect(path);
    } catch (reason) {
      if (!controller.signal.aborted) {
        setError(reason instanceof Error && "code" in reason
          ? reason.message
          : t("errors.lite.picker_unavailable"));
      }
    } finally {
      if (active.current === controller) {
        active.current = null;
        setPending(false);
      }
    }
  }

  return { available, pending, error, choose };
}
