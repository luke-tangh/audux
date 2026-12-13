# Review transcripts, approve changes and migrate a library

[User guide](README.md) · [English documentation home](../README.md) ·
[简体中文](../../zh-CN/user-guide/workflows.md)

## Correct a transcript without losing timestamps

1. Open an audio item’s **Transcript** tab. Under **Revision and quality**, check the current
   revision and source. Open the revision history to see earlier revision numbers and dates.
2. Play the relevant segment, choose **Edit segments**, correct its text and **Save segment edits**.
   This creates a revision with the timeline intact. **Save full replacement removes the existing
   time segments from the new revision.** Use it only when you intend to replace the timeline.
3. If the transcript changed while you were editing, keep a private copy of your draft, load
   the latest revision and review your edits again. Wait for active transcription to finish.
4. Choose **Validate again** and inspect each issue. Resolve or dismiss it after review.
   Check chapter boundaries and run previous questions again to get citations for the new revision.

A new revision clears the previous AI summary and tag suggestions. Run analysis again to
regenerate them. If you cancel a transcription retry, the existing revision stays available
in search and transcript filters.

## Ask the Agent and review a plan

[Configure a tool-capable LLM](configuration.md) first. With a remote provider, relevant
metadata and transcript text may leave your computer.

1. Open **Grounded Agent**, choose **New conversation** and check **Search scope** before sending.
   For example, select two audio items, choose that selection and ask which recommendations they share.
2. Play the citations and check the source. If the evidence is insufficient, narrow your question
   or change scope deliberately. If the model supplies no valid citation, the Agent explains
   that it could not verify the answer. You can stop the run without approving a change.
3. For a change such as adding a tag, review every frozen target and before/after value in
   **Operation plan**. Choose **Reject plan** or **Approve and execute**. Approval is single-use.
   A failed item rolls back the plan. Changes to the cited revision, proposed fields or target
   membership invalidate the preview. Restore the request, check the latest values and resubmit.
   If an old plan still awaits approval, reject it first. A direct instruction without transcript
   evidence checks the affected fields, membership or task state and upload destination.

Only timed segments have playback links. Full-text and metadata sources display separate labels.
If any cited source is invalid, the answer is withheld. This also applies to earlier answers after
their sources change. Ask again to use the latest revision.

## Apply organization proposals

Choose the scope and tasks, then select **Create organization run**. Check the IDs, services,
upload mode and character limit in the preview. With **Transcribe missing items** alone, only
missing audio needs ASR and no LLM is called. No LLM configuration is needed for that operation.

Generation sends the options, a title of up to 500 characters and the first 12,000 characters of
numbered, timed segments per item. The end of a long recording may be omitted. Full text without
segments cannot support proposals. A run distinguishes prepared text, attempts and responses.
An attempt does not establish that the server received or billed the request.

The selected categories are generated together. Review the audio ID, previous description,
suggestion, correction diff and evidence. **Load more** continues after 50 proposals. Edit as needed
and **Accept**, **Reject** or **Skip**. **Apply accepted in this category** covers all pages.
A newer manual description stops the batch. Check the latest value and generate a new run.
Applying corrections creates a revision and invalidates outstanding suggestions from the old one.
Review the new revision and start another run for remaining categories. When no proposals need
review or application, the review closes and no longer blocks restore.

**Retry** after canceling a review resumes existing proposals without sending more data.
Other retries can resubmit audio or text and incur charges. Inspect the preview before proceeding.
For fresh suggestions or a changed destination, start a new run.

Run history stays until explicitly cleared and can block audio or transcript deletion.
Finish or cancel the relevant runs. In **Organization**, select each finished run and confirm
**Delete run history**. This permanently removes its proposals and audit records, releasing only
that run’s references. Applied changes, transcripts and original media remain intact.

## Move a library using a portable archive

1. Read the [privacy and size limits](data-and-security.md#portable-archives-and-diagnostics).
   In **Settings → Maintenance**, choose **Export current-format archive**. Keep the downloaded
   ZIP and original media private and backed up separately. Quit Lite and stop its MCP clients.
2. Start Lite with a **new, empty** data directory. For example, run
   `AUDUX_DATA_DIR="$HOME/audux-import" ./audux-lite` on Linux or macOS. In PowerShell, set
   `$env:AUDUX_DATA_DIR = "$HOME\audux-import"` and then run `.\audux-lite.exe`.
   Use an unused directory and skip adding folders during onboarding.
3. Under **Maintenance**, select **Choose archive and dry-run**. Check the schema, missing audio
   count and blockers. If the library contains data, switch to an empty directory. Never clear
   your existing library to pass this check. If the ZIP changes, run preflight again.
4. Select **Import transactionally**. Refresh the page. Imported records initially have missing audio and
   disabled roots. Add the actual media folder in **Settings → Library**. Wait for scanning to
   match files by fingerprint. For remaining missing files, review the candidate and confirm a
   safe relink in the library health panel. Stop if the path conflicts or the fingerprint differs.
5. Check playback, tags, transcript revisions and search. Reconfigure providers as needed.
   To reopen the original library, quit the new instance and restore your previous
   `AUDUX_DATA_DIR` setting or unset it if you used the default.
