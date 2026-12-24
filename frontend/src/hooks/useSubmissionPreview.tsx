import { useTranslation } from "react-i18next";

import { api } from "../api";
import type { OrganizationPreviewResponse } from "../api/generated";
import { useDialog } from "../components/dialog/UnifiedDialog";

export function useSubmissionPreview() {
  const { t } = useTranslation();
  const dialog = useDialog();

  function uploadMode(chunked: boolean) {
    return t(chunked ? "submission.chunks" : "submission.original");
  }

  async function upload(target: Parameters<typeof api.previewUpload>[0]) {
    const preview = await api.previewUpload(target);
    const confirmed = await dialog.confirm({
      title: t("batch.transcribe.title"),
      message: t("submission.upload", {
        count: 1, endpoint: preview.endpoint, model: preview.model_name,
        mode: uploadMode(preview.chunking_enabled)
      }),
      details: <><p>{t("organization.audioTarget", { id: preview.audio_id })} · {preview.title}</p>
        {preview.revision_id != null && <p>{t("detail.transcript.revisionNumber")} #{preview.revision_id}</p>}
        {"task_id" in target && <p>{t("submission.resubmit")}</p>}</>,
      confirmLabel: t("submission.confirm"),
      tone: "privacy"
    });
    return confirmed ? preview.fingerprint : null;
  }

  async function organization(preview: OrganizationPreviewResponse, retry = false) {
    const { asr_ids, llm_ids, providers, resume_review } = preview;
    const missing = t("submission.missing");
    const targets = (ids: number[]) => (
      <details>
        <summary>{t("submission.targets", { count: ids.length })}</summary>
        <p style={{ overflowWrap: "anywhere", maxHeight: 150, overflowY: "auto" }}>{ids.join(", ")}</p>
      </details>
    );
    return dialog.confirm({
      title: t(resume_review ? "submission.resume" : "submission.review"),
      message: resume_review ? t("submission.noUpload") : t("submission.retention"),
      details: <>
        {preview.members.length > 0 && <ul style={{ maxHeight: 150, overflowY: "auto" }}>
          {preview.members.map(member => <li key={member.audio_id}>#{member.audio_id} · {member.title}</li>)}
        </ul>}
        {retry && !resume_review && <p>{t("submission.resubmit")}</p>}
        {asr_ids.length > 0 && <>
          <p>{t("submission.upload", {
            count: asr_ids.length, endpoint: providers.asr?.endpoint || missing,
            model: providers.asr?.model || missing, mode: uploadMode(!!providers.asr?.chunked)
          })}</p>
          {targets(asr_ids)}
        </>}
        {llm_ids.length > 0 && <>
          <p>{t("submission.llm", {
            count: llm_ids.length, endpoint: providers.llm?.endpoint || missing,
            model: providers.llm?.model || missing, limit: preview.character_limit
          })}</p>
          {targets(llm_ids)}
        </>}
        {!resume_review && llm_ids.length === 0 && <p>{t("submission.noLlm")}</p>}
        {!resume_review && preview.text_only > 0 && <p>{t("submission.noSegments", { count: preview.text_only })}</p>}
      </>,
      confirmLabel: t(resume_review ? "submission.resume" : "submission.confirm"),
      tone: "privacy"
    });
  }

  async function retryOrganization(id: number) {
    const preview = await api.previewOrganizationRetry(id);
    if (!(await organization(preview, true))) return null;
    return api.retryOrganizationRun(id, preview.fingerprint);
  }

  return { upload, organization, retryOrganization };
}
