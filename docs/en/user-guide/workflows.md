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

## Ask the Agent and review a plan

[Configure a tool-capable LLM](configuration.md) first. With a remote provider, relevant
metadata and transcript text may leave your computer.

1. Open **Grounded Agent**, choose **New conversation** and check **Search scope** before sending.
   For example, select two audio items, choose that selection and ask which recommendations they share.
2. Play the citations and check the source. If the evidence is insufficient, narrow your question
   or change scope deliberately. You can stop the run without approving a change.
3. For a change such as adding a tag, review every frozen target and before/after value in
   **Operation plan**. Choose **Reject plan** or **Approve and execute**. Approval is single-use.
   A failed item rolls back the plan. If targets changed or the plan expired, refresh the library,
   check the current values and request a new preview. Never repeat an approval blindly.

## Apply organization proposals

Open **Organization**, choose **Target scope** and enable the tasks you want. **Transcribe missing
items** can start transcription when the run is created. Check the provider before starting.
Choose **Create organization run** and review the frozen count, failures and pending items.

Use **Play evidence** and inspect the correction diff. Edit a proposal where available, then
**Accept**, **Reject** or **Skip** it. To write accepted proposals, select **Apply accepted in this
category** for each category. Check the resulting revisions and tags before proceeding.
Reassess any proposals invalidated by corrections. For a failed, interrupted or canceled run,
check what was applied, address the cause and use **Retry**.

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
