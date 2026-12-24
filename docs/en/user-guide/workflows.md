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
   Repeating validation on the same revision preserves decisions for unchanged evidence. New
   evidence or a new revision can raise an issue again.
   Check chapter boundaries and run previous questions again to get citations for the new revision.

A new revision clears the previous AI summary and tag suggestions. Run analysis again to
regenerate them. If you cancel a transcription retry, the existing revision stays available
in search and transcript filters.

Only suggestions from the current analysis can be accepted. Save or discard an edited
description before accepting a suggestion. If another window replaces the recording, review
the new recording before trying to edit or remove it.

You can accept the description and tags from one analysis in either order. If the recording
changes, refresh the library before playing it or choosing a replacement path. Single and batch
tag edits reuse the same tag regardless of ASCII letter case and repeated spaces.
If a recording changes before you add it to a manual playlist, select it again after refreshing.
If a scan cannot read a folder, it reports an incomplete scan and preserves availability
inside that folder. A readable copy elsewhere cannot take over a recording while its original
location cannot be checked. Restore access and scan again.
When a rename and a copy occur together, the scanner checks other registered folders for
the original before transferring a record to a copy with matching contents.
If it cannot uniquely identify the original, use the library health
panel to relink it. Choose **Continue searching remaining files** if the search is incomplete.

For a move between roots that changes the file identity, scan the original folder to confirm
the old file is missing, then scan the destination. If you scanned the destination first, scan it
again after the source. Finish or cancel synchronous and background scans before removing a folder.
Playback failure only tells you the old path is unavailable. Complete a scan of the source
folder to confirm a move. If filenames are swapped or a new file takes the old name,
the scanner checks file identity and the content digest to match the original recording.

The scanner can follow a swap across registered folders. If a move overwrites another recording
or several paths could be the original, its record and transcript stay available for manual
relinking. Duplicate verification skips recordings that changed or disappeared during the check.
Scan again before repeating the check.

When both a parent and a subfolder are registered, the most specific registered folder owns
the recording. Scanning the parent keeps recordings in disabled subfolders out of the default list.
If a moved file has multiple hard links, relink it manually or scan again once only one link remains.
Each relink candidate appears once. If the original reappears during the check, refresh the list
and review the locations again. Refresh **Library Health** to pick up files restored outside Audux.
When another file has taken the old name, scan the folder before playing the recording.

Playing a search hit or a citation waits for the requested file to load and starts at its timestamp,
skipping the resume prompt. When new content replaces a file, the play count, position and listening
statistics start over for that version. Earlier playback events remain in the database.

## Process the current results

If another window changes the same saved filters, Audux keeps your local filters and refreshes
the sidebar. Save your changes as a new view to keep both versions, or select the view again
to load its latest filters. If another window changes the order, check the new neighbors before
moving a view again.

Wait for the search to finish. Batch transcription and analysis include results on later pages.
Check the destination, count and up to five recording IDs and titles before confirming.
If the results change before preview, review the refreshed list. After an interruption, retry
the same submission to finish pending pages. Temporary file errors can prompt a separate
review of failed recordings. A replacement recording needs a new selection and confirmation.

Repair missing tag or folder references before exporting a smart playlist. Each export uses
one snapshot, even if another window changes the order. Long playback queues are checked in
groups of up to 500. Choosing a recording during startup takes precedence over queue restore.

Before removing a recording or playlist, check the name and counts in the confirmation.
If another window changes the contents, refresh and review them before confirming again.
Deletion of saved views and merging of tags also check for concurrent changes.
In **Settings → Library Health**, select **Check now** to refresh missing files and duplicate
candidates. Each page shows up to 100 groups. Choose **Next duplicate groups** to see more.
Hash confirmation compares every item in a group, including groups larger than 50.
Active tasks appear above the 20 most recent completed tasks and can be canceled there.

If the order changes while you load more results, Lite refreshes the list. Check the new
order before submitting a batch. Filtering and changing tracks leave the current editor
open. In a manual playlist, each occurrence of the same recording has its own position.

Playlist JSON contains local file paths and playback metadata. Search excerpts are excluded.
M3U flattens multiline titles. If a path contains a line break, export JSON instead.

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
   A failed item rolls back the plan. Each metadata field can be changed only once per recording
   in a plan. Changes to the source metadata used as evidence, cited revision, proposed fields
   or target membership invalidate the preview. Check the latest values and resubmit.
   If an old plan still awaits approval, reject it first. A direct instruction without transcript
   evidence checks the affected fields, membership or task state and upload destination.

A plan queues each recording for transcription at most once. If a model response has more
than 20 tool calls, no plan is created. Split the request and review each plan separately.

Deleting a tag and recreating it under the same name invalidates a plan that referred to
the old tag. Review a new plan before applying it. Saved views need a nonblank name.

The Agent can propose actions on individual recordings only when their IDs were listed for
the model. In a scope of more than 100 recordings, the list contains only the sources shown
to the model. Narrow the scope to specify other targets. The effective recording title is
part of the evidence even when the search matched only a transcript segment.

Transcription plans identify attempts they can reuse. Wait for a cancellation to finish and
request a fresh plan if a task is being canceled.

Before the first question, check the recording count. If the recording you selected was replaced,
check the updated titles and choose **Confirm updated recordings** before sending. Repair deleted
tag or folder filters before using a view or smart playlist for a task. A task stops if the filter
can no longer be applied, even when the library browser can show the remaining results.

Drafts stay with each conversation while the panel is open. If another window changes the scope
or a recording in it is added, removed or replaced, review the refreshed scope. Single recordings
and selections show their IDs and titles. Choose **Confirm updated recordings** even if titles are
unchanged. Reloading an existing conversation keeps the last confirmed scope version.
In a new conversation, confirm any scope conflict even when the count stays the same.
If a source changes or disappears before the model request, ask again. Data already sent
cannot be recalled. Use **Retry** if the refresh fails. Search tool audits retain only the scope kind,
retrieval mode and source IDs. Displayed quotations are checked against current evidence.

Only the whole-library scope
can propose a saved view. The view also includes future recordings that match its query.

Only timed segments have playback links. Full-text and metadata sources display separate labels.
For a timed citation, all query terms must occur in one segment. A library search can also
find terms spread across different segments.
If any cited source is invalid, the answer is withheld. This also applies to earlier answers after
their sources change. Ask again to use the latest revision.

Before deleting a conversation, check its title and total message count. Deletion includes the
full history, runs and operation records. If anything changed, refresh and review it again.

Conversations open at the latest 50 messages. Select **Load earlier messages** to read older
pages. Export includes the entire conversation and rechecks the evidence for each answer.
Conversation export v2 shows folder IDs and operation statuses. It omits service addresses,
approval parameters, tool arguments and tool outputs. Check messages and quotations for
private information before sharing.

## Apply organization proposals

Choose the scope and tasks, then select **Create organization run**. Check the IDs, services,
upload mode and character limit in the preview. With **Transcribe missing items** alone, only
missing audio needs ASR and no LLM is called. No LLM configuration is needed for that operation.
Each confirmation for analysis or organization is valid once for 24 hours. If a response is lost,
check the activity center before starting a new task. An interrupted run imported from an archive
is historical. Check the current scope and provider, then create a new run.

For a single recording or a selection, check the titles as well as the count. If a recording
changed after selection, review the new titles before confirming submission. Canceling the
dialog keeps your options. A retry starts a new attempt, even when it only resumes review.
Refresh an older window before canceling the new attempt or retrying a failed analysis.

Review the preview again before retrying. Retries use the original recording IDs. If the
media, source revision or title used for generation has changed, select the recordings again
and start a new run. If a title or transcript changes after confirmation,
the run skips generation for that item. For a missing transcript, the run uses only the revision
published by its linked transcription task. When retrying a partially canceled batch, Audux
verifies completed revisions against the linked attempts and uploads only recordings still missing
a transcript. Resuming a canceled review makes no new model calls.

Generation sends the options, a title of up to 500 characters and the first 12,000 characters of
numbered, timed segments per item. The end of a long recording may be omitted. Full text without
segments cannot support proposals. A run distinguishes prepared text, attempts and responses.
An attempt does not establish that the server received or billed the request.

If another run fails to load, you can continue reviewing the run on screen. Deleting a finished
run preserves drafts for other runs while the panel stays open.

Failure details are shown 50 at a time. If a run is interrupted, Audux cancels its pending
uploads when no other active run needs them. If another window edits, accepts or withdraws
a proposal on any page, Audux blocks the old decision or category application. Review the
refreshed values alongside your drafts before trying again. The audit keeps the values before
and after a decision. Applied chapters are ordered by start time.

The selected categories are generated together. Review the audio ID, previous description,
suggestion, correction diff and evidence. **Load more** continues after 50 proposals. Edit as needed
and **Accept**, **Reject** or **Skip**. **Apply accepted in this category** covers all pages.
Each segment can have only one accepted correction. Choose **Undo acceptance** to reconsider
a choice before applying it. A proposed description can contain up to 4,000 characters and
a tag up to 80. Invalid chapter times are excluded. If the duration changes, undo acceptance
and reject the affected chapter before applying the remaining ones.

If a source is missing, replaced or superseded, its historical proposal remains readable
with playback disabled. Accepting a tag records whether you intend to create a new tag
or reuse a particular existing tag. A rename, merge, deletion or conflicting creation
stops the entire batch. Undo acceptance and review the affected tags again.

If a recording's displayed title changes, you can still read the previous suggestions.
Undo any acceptance, reject the affected suggestions and generate a new run for the current title.

A newer manual description stops the batch. Check the latest value and generate a new run.
Applying corrections creates a revision and invalidates outstanding suggestions from the old one.
Review the new revision and start another run for remaining categories. When no proposals need
review or application, the review closes and no longer blocks restore.

**Retry** after canceling a review resumes existing proposals without sending more data.
Other retries can resubmit audio or text and incur charges. Inspect the preview before proceeding.
A retry that regenerates suggestions starts a separate review. Earlier suggestions stay in
history. Canceling the last organization run that needs a queued upload also cancels that
upload if organization created it. Transcriptions queued separately remain independent.
For fresh suggestions or a changed destination, start a new run.

Run history stays until explicitly cleared and can block audio or transcript deletion.
Finish or cancel the relevant runs. In **Organization**, select each finished run and confirm
**Delete run history**. Review the current attempt number and the counts for all attempts.
Deletion permanently removes that run’s proposals and audit records and releases its references.
Applied changes, transcripts and original media remain intact. If another window retries the run
or changes the history, review the new counts before confirming again. The same protection
applies if a tag is renamed or its linked recordings change while you confirm deletion.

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
   safe relink in the library health panel. Exporting again before relinking preserves the original
   folder ID and relative path. After relinking, exports use the new folder and path.
   These fields cannot open a media file. Records without a mapped folder remain visible after
   a health check. Use **Next missing recordings** to look past the first 200 without having
   to relink them first. Stop if the path conflicts or the fingerprint differs.
5. For each imported folder, choose **Map to local folder** in **Settings → Library** and
   confirm the full destination path. This updates saved views and smart playlists and removes
   the placeholder. Audux does not infer a match from the folder name. If a folder was split,
   leave it unmapped and edit the individual filters. Unmapped filters and deleted tag
   references remain invalid for tasks. New tags cannot take over those references.
6. Check playback, tags, transcript revisions and search. Reconfigure providers as needed.
   To reopen the original library, quit the new instance and restore your previous
   `AUDUX_DATA_DIR` setting or unset it if you used the default.
