import { useState } from "react";
import type { AgentConversation } from "../types";

type Draft = {
  text: string;
  confirmed?: string;
  versions?: ReadonlyMap<number, string>;
  sending?: boolean;
  needsRefresh?: boolean;
};

function confirmation(detail: AgentConversation) {
  return {
    confirmed: detail.scope_revision,
    versions: new Map(detail.scope_members?.map(item => [item.audio_id, item.media_version])),
    needsRefresh: false
  };
}

// Zero belongs to the composer before it has a persistent conversation.
export function useAgentDrafts(active: AgentConversation | null) {
  const [drafts, setDrafts] = useState<Partial<Record<number, Draft>>>({});
  const key = active?.id ?? 0;
  const draft = drafts[key];

  function patch(id: number, change: Partial<Draft>) {
    setDrafts(all => ({ ...all, [id]: { text: "", ...all[id], ...change } }));
  }

  function loaded(detail: AgentConversation) {
    setDrafts(all => ({
      ...all,
      [detail.id]: {
        text: "",
        ...(detail.scope_review_required ? {} : confirmation(detail)),
        ...all[detail.id],
        needsRefresh: false
      }
    }));
  }

  function created(detail: AgentConversation) {
    setDrafts(all => {
      const { 0: pending, ...rest } = all;
      return { ...rest, [detail.id]: { text: pending?.text ?? "", sending: true, ...confirmation(detail) } };
    });
  }

  function discard(id: number) {
    setDrafts(all => {
      const next = { ...all };
      delete next[id];
      return next;
    });
  }

  function sent(id: number, submitted: string) {
    setDrafts(all => all[id]?.text === submitted
      ? { ...all, [id]: { ...all[id], text: "" } }
      : all);
  }

  return {
    question: draft?.text ?? "",
    versions: draft?.versions,
    sending: draft?.sending ?? false,
    start: () => patch(key, { sending: true }),
    finish: (id: number) => setDrafts(all => all[id]
      ? { ...all, [id]: { ...all[id], sending: false } }
      : all),
    setQuestion: (text: string) => patch(key, { text }),
    needsRefresh: draft?.needsRefresh ?? false,
    needsReview: Boolean(active && draft?.confirmed !== active.scope_revision),
    invalidate: (id: number) => patch(id, { confirmed: undefined, needsRefresh: true }),
    confirm: (detail: AgentConversation) => patch(detail.id, confirmation(detail)),
    loaded, created, sent, discard
  };
}
