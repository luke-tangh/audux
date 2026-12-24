import { expect, test } from "./test-fixtures";
import type { Page } from "@playwright/test";
import type { Playlist, SavedView, SavedViewQuery } from "../../src/types";

const NOW = "2026-08-08T00:00:00Z";

type Mutation = {
  method: string;
  path: string;
  body: unknown;
};

type MockState = {
  savedViews: SavedView[];
  roots: Array<{
    id: number;
    path: string;
    is_enabled: boolean;
    created_at: string;
    updated_at: string;
    search_hits?: Array<{
      field: string;
      label: string;
      text: string;
      start_seconds?: number;
      end_seconds?: number;
      segment_index?: number;
      context_before?: string;
      context_after?: string;
    }>;
  }>;
  playlists: Playlist[];
  tags: Array<{
    id: number;
    name: string;
    source: string;
    created_at: string;
  }>;
  audioItems: Array<{
    id: number;
    media_version: string;
    file_path: string;
    file_name: string;
    title_user: string;
    duration_seconds: number;
    transcript_status: string;
    ai_status: string;
    play_count: number;
    last_position_seconds: number;
    is_favorite: boolean;
    is_missing: boolean;
    created_at: string;
    updated_at: string;
    tags?: Array<{
      id: number;
      name: string;
      source: string;
      created_at: string;
    }>;
  }>;
  transcript: {
    transcript: {
      id: number;
      audio_id: number;
      language: string;
      full_text: string;
      model_name: string;
      status: string;
      generated_at: string;
      updated_at: string;
    };
    segments: Array<{
      id: number;
      transcript_id: number;
      segment_index: number;
      start_seconds: number;
      end_seconds: number;
      text: string;
    }>;
    cleared_segments?: number;
    updated_segments?: number;
  };
  mutations: Mutation[];
  batchErrors: Array<{ audio_id: number; error: string }>;
  transcriptConflictOnce: boolean;
  backups: Array<{
    id: string;
    name: string;
    kind: string;
    created_at: string;
    app_version: string;
    schema_version: number;
    size_bytes: number;
    integrity_status: string;
    integrity_error: null;
    sha256: string;
    restore_compatible: boolean;
    compatibility_error: null;
  }>;
  pendingRestore: null | {
    snapshot_id: string;
    safety_snapshot_id: string;
    requested_at: string;
  };
  healthMissing: boolean;
};

function createMockState(): MockState {
  return {
    savedViews: [],
    roots: [
      {
        id: 7,
        path: "/library/podcasts",
        is_enabled: true,
        created_at: NOW,
        updated_at: NOW
      }
    ],
    playlists: [
      {
        id: 11,
        name: "晨间播放",
        description: "测试列表",
        created_at: NOW,
        updated_at: NOW
      }
    ],
    tags: [
      { id: 21, name: "待整理", source: "user", created_at: NOW },
      { id: 22, name: "知识", source: "user", created_at: NOW }
    ],
    audioItems: [
      {
        id: 1,
        media_version: "fixture",
        file_path: "/library/podcasts/one.mp3",
        file_name: "one.mp3",
        title_user: "测试音频 1",
        duration_seconds: 120,
        transcript_status: "done",
        ai_status: "none",
        play_count: 0,
        last_position_seconds: 0,
        is_favorite: false,
        is_missing: false,
        created_at: NOW,
        updated_at: NOW
      },
      {
        id: 2,
        media_version: "fixture",
        file_path: "/library/podcasts/two.mp3",
        file_name: "two.mp3",
        title_user: "测试音频 2",
        duration_seconds: 180,
        transcript_status: "none",
        ai_status: "none",
        play_count: 0,
        last_position_seconds: 0,
        is_favorite: false,
        is_missing: false,
        created_at: NOW,
        updated_at: NOW
      }
    ],
    transcript: {
      transcript: {
        id: 31,
        audio_id: 1,
        language: "zh",
        full_text: "开场内容\n原始分段文字\n收尾内容",
        model_name: "test-model",
        status: "done",
        generated_at: NOW,
        updated_at: NOW
      },
      segments: [
        {
          id: 40,
          transcript_id: 31,
          segment_index: 0,
          start_seconds: 0,
          end_seconds: 2.5,
          text: "开场内容"
        },
        {
          id: 41,
          transcript_id: 31,
          segment_index: 1,
          start_seconds: 2.5,
          end_seconds: 5,
          text: "原始分段文字"
        },
        {
          id: 42,
          transcript_id: 31,
          segment_index: 2,
          start_seconds: 5,
          end_seconds: 7.5,
          text: "收尾内容"
        }
      ]
    },
    mutations: [],
    batchErrors: [],
    transcriptConflictOnce: false,
    backups: [],
    pendingRestore: null,
    healthMissing: true
  };
}

function parseRequestBody(request: import("@playwright/test").Request): unknown {
  const body = request.postData();
  return body ? JSON.parse(body) : null;
}

async function mockManagementApi(page: Page, state: MockState) {
  await page.route("http://127.0.0.1:8765/**", async (route) => {
    const request = route.request();
    const method = request.method();
    const url = new URL(request.url());
    const headers = {
      "Access-Control-Allow-Origin": "*",
      "Access-Control-Allow-Headers":
        "Content-Type, X-Audux-Client, X-Audux-Token",
      "Access-Control-Allow-Methods": "GET, POST, PUT, PATCH, DELETE, OPTIONS"
    };

    if (method === "OPTIONS") {
      await route.fulfill({ status: 204, headers });
      return;
    }

    if (url.pathname === "/health") {
      await route.fulfill({ json: { status: "ok" }, headers });
      return;
    }

    if (url.pathname === "/auth/token") {
      await route.fulfill({ json: { token: "management-test-token" }, headers });
      return;
    }

    if (method === "GET" && url.pathname === "/audio-items") {
      const hasQuery = Boolean(url.searchParams.get("q"));
      await route.fulfill({
        json: {
          items: state.audioItems.map((item) =>
            hasQuery && item.id === 1
              ? {
                  ...item,
                  search_hits: [
                    {
                      field: "transcript",
                      label: "Transcript",
                      text: "原始分段文字",
                      start_seconds: 2.5,
                      end_seconds: 5,
                      segment_index: 1,
                      context_before: "开场内容",
                      context_after: "收尾内容"
                    }
                  ]
                }
              : item
          ),
          total: state.audioItems.length,
          limit: 120,
          offset: 0,
          result_revision: "a".repeat(64),
          has_more: false
        },
        headers
      });
      return;
    }

    if (method === "GET" && url.pathname === "/library-roots") {
      await route.fulfill({ json: state.roots, headers });
      return;
    }

    if (method === "GET" && url.pathname === "/library-health") {
      const missing = state.healthMissing
        ? [{
            id: 2,
            title: "测试音频 2",
            media_version: "fixture",
            file_path: "/library/podcasts/two.mp3",
            library_root_id: 7,
            file_size: 1024,
            duration_seconds: 180,
            updated_at: NOW
          }]
        : [];
      await route.fulfill({
        json: {
          generated_at: NOW,
          roots: [{
            root: state.roots[0],
            path_available: true,
            database_total: 2,
            available: state.healthMissing ? 1 : 2,
            missing: missing.length,
            unsupported_count: 0,
            unsupported_examples: [],
            supported_files_on_disk: 2,
            failed_scan_count: 0,
            latest_scan: null
          }],
          totals: {
            roots: 1,
            disabled_roots: 0,
            available: state.healthMissing ? 1 : 2,
            missing: missing.length,
            unsupported: 0,
            scan_failures: 0,
            duplicate_groups: 0,
            detached_audio: 0
          },
          missing_audio: missing,
          duplicate_groups: [],
          active_tasks: [],
          latest_task: null
        },
        headers
      });
      return;
    }

    if (method === "GET" && url.pathname === "/library-health/tasks") {
      await route.fulfill({ json: [], headers });
      return;
    }

    if (method === "GET" && url.pathname === "/library-health/audio/2/relink-candidates") {
      await route.fulfill({
        json: {
          audio: { id: 2, title: "测试音频 2", file_path: "/library/podcasts/two.mp3", updated_at: NOW },
          candidates: [{
            path: "/library/podcasts/moved/two.mp3",
            library_root_id: 7,
            library_root_path: "/library/podcasts",
            file_size: 1024,
            mtime_ns: 123,
            duration_seconds: 180,
            title: "测试音频 2",
            checks: { size: true, duration: true, metadata: true, fingerprint: true },
            eligible: true,
            confidence: "high",
            conflict_audio_id: null
          }]
        },
        headers
      });
      return;
    }

    if (method === "POST" && url.pathname === "/library-health/audio/2/relink-preview") {
      await route.fulfill({
        json: {
          audio: { id: 2, title: "测试音频 2", old_path: "/library/podcasts/two.mp3", updated_at: NOW },
          candidate: { path: "/library/podcasts/moved/two.mp3" },
          impacts: {
            transcript_preserved: true,
            transcript_segments: 3,
            tags_preserved: 2,
            manual_playlists_preserved: 1,
            cover_preserved: true,
            cover_source: "user",
            play_count_preserved: 8,
            playback_position_preserved: 42,
            user_metadata_preserved: true,
            files_deleted: 0,
            database_records_deleted: 0
          },
          confirmation: { expected_audio_updated_at: NOW, expected_candidate_revision: "b".repeat(64), expected_file_size: 1024, expected_mtime_ns: "1760000000123456789" }
        },
        headers
      });
      return;
    }

    if (method === "POST" && url.pathname === "/library-health/audio/2/relink") {
      state.healthMissing = false;
      state.mutations.push({ method, path: url.pathname, body: parseRequestBody(request) });
      await route.fulfill({ json: { preserved: true }, headers });
      return;
    }

    if (method === "GET" && ["/settings", "/settings/asr", "/settings/llm"].includes(url.pathname)) {
      await route.fulfill({ json: url.pathname === "/settings" ? [] : { revision: "before", items: [] }, headers });
      return;
    }

    if (method === "PUT" && url.pathname === "/settings") {
      const body = parseRequestBody(request) as { key: string; value: string };
      state.mutations.push({ method, path: url.pathname, body });
      await route.fulfill({ json: { ...body, updated_at: NOW }, headers });
      return;
    }

    if (method === "PUT" && url.pathname.startsWith("/settings/")) {
      const body = parseRequestBody(request) as { values: Record<string, string> };
      state.mutations.push({ method, path: url.pathname, body });
      await route.fulfill({
        json: { revision: "after", items: Object.entries(body.values).map(([key, value]) => ({
          key,
          value,
          updated_at: NOW
        })) },
        headers
      });
      return;
    }

    if (method === "GET" && url.pathname === "/maintenance/database-backups") {
      await route.fulfill({ json: state.backups, headers });
      return;
    }

    if (method === "GET" && url.pathname === "/maintenance/database-restore") {
      await route.fulfill({
        json: { pending: state.pendingRestore, last_result: null },
        headers
      });
      return;
    }

    if (method === "POST" && url.pathname === "/maintenance/database-backups") {
      const body = parseRequestBody(request) as { name?: string };
      const backup = {
        id: "database.manual-visual.sqlite",
        name: body.name || "手动备份",
        kind: "manual",
        created_at: NOW,
        app_version: "0.5.0-beta.1",
        schema_version: 1,
        size_bytes: 1048576,
        integrity_status: "valid",
        integrity_error: null,
        sha256: "visual-sha256",
        restore_compatible: true,
        compatibility_error: null
      };
      state.backups = [backup, ...state.backups];
      state.mutations.push({ method, path: url.pathname, body });
      await route.fulfill({ json: backup, headers });
      return;
    }

    const backupActionMatch = url.pathname.match(
      /^\/maintenance\/database-backups\/([^/]+)\/(validate|restore(?:\/preflight)?)$/
    );
    if (method === "POST" && backupActionMatch) {
      const backup = state.backups.find((row) => row.id === backupActionMatch[1])!;
      const action = backupActionMatch[2];
      state.mutations.push({ method, path: url.pathname, body: action === "restore" ? route.request().postDataJSON() : null });
      if (action === "validate") {
        await route.fulfill({ json: backup, headers });
        return;
      }
      if (action === "restore/preflight") {
        await route.fulfill({
          json: {
            ok: true,
            backup,
            blockers: [],
            snapshot_queue: { ai_tasks: 0, agent_runs: 0, organization_runs: 0 },
            active_ai_tasks: 0,
            active_scan_tasks: 0,
            active_health_tasks: 0,
            required_bytes: 2097152,
            free_bytes: 1073741824,
            restart_required: true
          },
          headers
        });
        return;
      }
      state.pendingRestore = {
        snapshot_id: backup.id,
        safety_snapshot_id: "database.pre-restore-visual.sqlite",
        requested_at: NOW
      };
      await route.fulfill({
        json: { ...state.pendingRestore, status: "pending", restart_required: true },
        headers
      });
      return;
    }

    if (method === "GET" && url.pathname === "/scan-tasks") {
      await route.fulfill({ json: [], headers });
      return;
    }

    if (method === "GET" && url.pathname === "/asr/external-preprocessing") {
      await route.fulfill({
        json: {
          available: true,
          ffmpeg_available: true,
          ffprobe_available: true,
          missing: []
        },
        headers
      });
      return;
    }

    if (method === "GET" && url.pathname === "/logs/app") {
      await route.fulfill({ json: { file: "app.log", content: "" }, headers });
      return;
    }

    if (method === "GET" && url.pathname === "/tags") {
      await route.fulfill({ json: state.tags, headers });
      return;
    }

    if (method === "GET" && url.pathname === "/playlists") {
      await route.fulfill({ json: state.playlists, headers });
      return;
    }

    if (method === "POST" && url.pathname === "/playlists") {
      const body = parseRequestBody(request) as { name: string };
      const playlist: Playlist = {
        id: Math.max(0, ...state.playlists.map((row) => row.id)) + 1,
        name: body.name,
        kind: "manual",
        created_at: NOW,
        updated_at: NOW
      };
      state.playlists.push(playlist);
      state.mutations.push({ method, path: url.pathname, body });
      await route.fulfill({ json: playlist, headers });
      return;
    }

    if (method === "POST" && url.pathname === "/playlists/smart") {
      const body = parseRequestBody(request) as {
        saved_view_id: number;
        name?: string;
      };
      const savedView = state.savedViews.find((row) => row.id === body.saved_view_id)!;
      const playlist: Playlist = {
        id: Math.max(0, ...state.playlists.map((row) => row.id)) + 1,
        name: body.name || savedView.name,
        kind: "smart",
        query_schema_version: 1,
        query: savedView.query,
        tag_name: savedView.tag_name,
        library_root_path: savedView.library_root_path,
        invalid_references: [],
        definition_error: null,
        current_count: state.audioItems.length,
        last_refreshed_at: null,
        created_at: NOW,
        updated_at: NOW
      };
      state.playlists.push(playlist);
      state.mutations.push({ method, path: url.pathname, body });
      await route.fulfill({ json: playlist, headers });
      return;
    }

    const playlistItemsMatch = url.pathname.match(/^\/playlists\/(\d+)\/items$/);
    if (method === "GET" && playlistItemsMatch) {
      await route.fulfill({
        json: {
          items: state.audioItems,
          total: state.audioItems.length,
          limit: Number(url.searchParams.get("limit") || 120),
          offset: Number(url.searchParams.get("offset") || 0),
          result_revision: "a".repeat(64),
          has_more: false,
          playlist_kind: "smart",
          refreshed_at: "2026-08-08T00:10:00Z"
        },
        headers
      });
      return;
    }

    if (method === "GET" && url.pathname === "/saved-views") {
      await route.fulfill({ json: state.savedViews, headers });
      return;
    }

    if (method === "POST" && url.pathname === "/saved-views") {
      const body = parseRequestBody(request) as { name: string; query: SavedViewQuery };
      state.mutations.push({ method, path: url.pathname, body });
      const savedView: SavedView = {
        id: Math.max(0, ...state.savedViews.map((row) => row.id)) + 1,
        name: body.name,
        schema_version: 1,
        query_revision: "initial",
        sort_order: state.savedViews.length,
        created_at: NOW,
        updated_at: NOW,
        query: body.query,
        tag_name: body.query.tag_id
          ? state.tags.find((tag) => tag.id === body.query.tag_id)?.name || null
          : null,
        library_root_path: body.query.library_root_id
          ? state.roots.find((root) => root.id === body.query.library_root_id)?.path || null
          : null,
        invalid_references: [],
        definition_error: null
      };
      state.savedViews.push(savedView);
      await route.fulfill({ json: savedView, headers });
      return;
    }

    const moveView = url.pathname.match(/^\/saved-views\/(\d+)\/position$/);
    if (method === "PATCH" && moveView) {
      const body = parseRequestBody(request) as { direction: string; expected_neighbor_id: number };
      state.mutations.push({ method, path: url.pathname, body });
      const rows = state.savedViews;
      const i = rows.findIndex(row => row.id === Number(moveView[1]));
      const j = i + (body.direction === "up" ? -1 : 1);
      expect(rows[j].id).toBe(body.expected_neighbor_id);
      [rows[i], rows[j]] = [rows[j], rows[i]];
      rows.forEach((row, index) => { row.sort_order = index; });
      await route.fulfill({ json: { ok: true }, headers });
      return;
    }

    const savedViewMatch = url.pathname.match(/^\/saved-views\/(\d+)$/);
    if (method === "PATCH" && savedViewMatch) {
      const body = parseRequestBody(request) as {
        name?: string;
        query?: SavedViewQuery;
      };
      state.mutations.push({ method, path: url.pathname, body });
      const index = state.savedViews.findIndex(
        (row) => row.id === Number(savedViewMatch[1])
      );
      state.savedViews[index] = {
        ...state.savedViews[index],
        ...body,
        updated_at: "2026-08-08T00:05:00Z"
      };
      await route.fulfill({ json: state.savedViews[index], headers });
      return;
    }

    if (method === "DELETE" && savedViewMatch) {
      state.mutations.push({ method, path: url.pathname, body: null });
      state.savedViews = state.savedViews.filter(
        (row) => row.id !== Number(savedViewMatch[1])
      );
      await route.fulfill({ json: { ok: true }, headers });
      return;
    }

    const audioDetailMatch = url.pathname.match(/^\/audio-items\/(\d+)$/);
    if (method === "PATCH" && audioDetailMatch) {
      const body = parseRequestBody(request) as { changes: Partial<MockState["audioItems"][number]> };
      const index = state.audioItems.findIndex(
        (item) => item.id === Number(audioDetailMatch[1])
      );
      state.audioItems[index] = {
        ...state.audioItems[index],
        ...body.changes,
        updated_at: "2026-08-08T00:10:00Z"
      };
      state.mutations.push({ method, path: url.pathname, body });
      await route.fulfill({ json: state.audioItems[index], headers });
      return;
    }

    if (method === "GET" && audioDetailMatch) {
      const audio = state.audioItems.find(
        (item) => item.id === Number(audioDetailMatch[1])
      );
      await route.fulfill({ json: { audio, tags: [] }, headers });
      return;
    }

    if (method === "GET" && /^\/audio-items\/\d+\/ai-suggestions$/.test(url.pathname)) {
      await route.fulfill({ json: { media_version: "fixture", task_id: null, attempt: null, tags: [] }, headers });
      return;
    }

    if (method === "GET" && url.pathname === "/audio-items/1/transcript") {
      await route.fulfill({ json: state.transcript, headers });
      return;
    }

    if (method === "GET" && url.pathname === "/audio-items/2/transcript") {
      await route.fulfill({ json: null, headers });
      return;
    }

    if (
      method === "GET" &&
      url.pathname === "/audio-items/1/transcript/revisions"
    ) {
      await route.fulfill({ json: [state.transcript.transcript], headers });
      return;
    }

    if (method === "POST" && url.pathname === "/audio-items/batch/organize") {
      const body = parseRequestBody(request) as {
        audio_ids: number[];
        action: "add_tags" | "remove_tags" | "add_to_playlist" | "set_favorite";
        tag_names?: string[];
        tag_ids?: number[];
        playlist_id?: number;
        is_favorite?: boolean;
      };
      state.mutations.push({ method, path: url.pathname, body });

      if (body.action === "add_tags") {
        for (const name of body.tag_names || []) {
          if (!state.tags.some((tag) => tag.name === name)) {
            state.tags.push({
              id: 100 + state.tags.length,
              name,
              source: "user",
              created_at: NOW
            });
          }
        }
      }

      if (body.action === "set_favorite") {
        state.audioItems = state.audioItems.map((item) =>
          body.audio_ids.includes(item.id)
            ? { ...item, is_favorite: Boolean(body.is_favorite) }
            : item
        );
      }

      await route.fulfill({
        json: {
          action: body.action,
          requested_count: body.audio_ids.length,
          matched_count: body.audio_ids.length,
          changed_count: Math.max(0, body.audio_ids.length - state.batchErrors.length),
          unchanged_count: 0,
          duplicate_count: 0,
          relationship_changes: Math.max(
            0,
            body.audio_ids.length - state.batchErrors.length
          ),
          errors: state.batchErrors
        },
        headers
      });
      return;
    }

    if (method === "PATCH" && url.pathname === "/playlists/11") {
      const body = parseRequestBody(request) as { name?: unknown };
      state.mutations.push({ method, path: url.pathname, body });
      const playlist = state.playlists.find((item) => item.id === 11)!;
      playlist.name = String(body.name);
      playlist.updated_at = "2026-08-08T00:01:00Z";
      await route.fulfill({ json: playlist, headers });
      return;
    }

    if (method === "GET" && url.pathname === "/playlists/11/deletion-preview") {
      await route.fulfill({ json: { name: "通勤精选", entry_count: 2, revision: "preview" }, headers });
      return;
    }

    if (method === "DELETE" && url.pathname === "/playlists/11") {
      state.mutations.push({ method, path: url.pathname, body: parseRequestBody(request) });
      state.playlists = state.playlists.filter((item) => item.id !== 11);
      await route.fulfill({ json: { ok: true, removed_items: 2 }, headers });
      return;
    }

    if (method === "POST" && url.pathname === "/library-roots/9/map/7") {
      state.mutations.push({ method, path: url.pathname, body: null });
      state.roots = state.roots.filter(item => item.id !== 9);
      await route.fulfill({ json: state.roots[0], headers });
      return;
    }

    if (method === "DELETE" && url.pathname === "/library-roots/7") {
      state.mutations.push({ method, path: url.pathname, body: null });
      state.roots = state.roots.filter((item) => item.id !== 7);
      await route.fulfill({
        json: { ok: true, detached_audio_items: 1, removed_scan_tasks: 3 },
        headers
      });
      return;
    }

    if (method === "POST" && url.pathname === "/tags/21/merge") {
      const body = parseRequestBody(request);
      state.mutations.push({ method, path: url.pathname, body });
      const targetTag = state.tags.find((item) => item.id === 22)!;
      state.tags = state.tags.filter((item) => item.id !== 21);
      await route.fulfill({
        json: {
          ok: true,
          target_tag: targetTag,
          affected_audio_items: 4,
          created_links: 3
        },
        headers
      });
      return;
    }

    if (method === "PATCH" && url.pathname === "/audio-items/1/transcript") {
      const body = parseRequestBody(request) as {
        full_text?: unknown;
        expected_updated_at?: unknown;
      };
      state.mutations.push({ method, path: url.pathname, body });
      const clearedSegments = state.transcript.segments.length;
      state.transcript = {
        transcript: {
          ...state.transcript.transcript,
          full_text: String(body.full_text),
          updated_at: "2026-08-08T00:02:00Z"
        },
        segments: [],
        cleared_segments: clearedSegments
      };
      await route.fulfill({ json: state.transcript, headers });
      return;
    }

    if (
      method === "PATCH" &&
      url.pathname === "/audio-items/1/transcript/segments"
    ) {
      const body = parseRequestBody(request) as {
        expected_updated_at: string;
        segments: Array<{ id: number; text: string }>;
      };
      state.mutations.push({ method, path: url.pathname, body });

      if (state.transcriptConflictOnce) {
        state.transcriptConflictOnce = false;
        state.transcript = {
          transcript: {
            ...state.transcript.transcript,
            full_text: "开场内容\n服务器较新版本\n收尾内容",
            updated_at: "2026-08-08T00:03:00Z"
          },
          segments: state.transcript.segments.map((segment) =>
            segment.id === 41 ? { ...segment, text: "服务器较新版本" } : segment
          )
        };
        await route.fulfill({
          status: 409,
          json: { detail: "Transcript has changed since it was loaded" },
          headers
        });
        return;
      }

      const edits = new Map(body.segments.map((segment) => [segment.id, segment.text]));
      const segments = state.transcript.segments.map((segment) =>
        edits.has(segment.id)
          ? { ...segment, text: String(edits.get(segment.id)) }
          : segment
      );
      state.transcript = {
        transcript: {
          ...state.transcript.transcript,
          full_text: segments.map((segment) => segment.text).join("\n"),
          updated_at: "2026-08-08T00:02:00Z"
        },
        segments,
        updated_segments: body.segments.length
      };
      await route.fulfill({ json: state.transcript, headers });
      return;
    }

    await route.fulfill({
      status: 404,
      json: { detail: `Unhandled test request: ${method} ${url.pathname}` },
      headers
    });
  });
}

async function openSettings(page: Page) {
  await page.goto("/");
  await page.getByRole("button", { name: "设置中心" }).click();
  await expect(
    page
      .getByLabel("设置分类")
      .getByRole("button", { name: "资料库", exact: true })
  ).toHaveAttribute("aria-current", "page");
}

test.describe("v0.5 management workflows", () => {
  test("accepts paths without native file pickers in the browser", async ({ page }) => {
    await mockManagementApi(page, createMockState());
    await page.goto("/");
    await page.getByRole("listitem", { name: "音频：测试音频 1" }).click();
    await page.getByRole("tab", { name: "文件", exact: true }).click();
    const file = page.getByRole("textbox", { name: "新的音频文件路径" });
    await expect(file).toBeEditable();
    await expect(page.getByRole("button", { name: "选择", exact: true })).toHaveCount(0);
    const relocate = page.getByRole("button", { name: "重新定位文件" });
    await file.fill("  ");
    await expect(relocate).toBeDisabled();
    await file.fill("/library/episode.wav");
    await expect(relocate).toBeEnabled();
    await expect(page.locator('input[type="file"][accept*="image/"]')).toHaveCount(1);

    await openSettings(page);
    const folder = page.getByRole("textbox", { name: "资料库路径" });
    await expect(folder).toBeEditable();
    await expect(page.getByRole("button", { name: "选择文件夹" })).toHaveCount(0);
    const add = page.getByRole("button", { name: "添加目录" });
    await expect(add).toBeDisabled();
    await folder.fill("/library/new");
    await expect(add).toBeEnabled();
  });

  test("shows the members of the displayed result before any batch submission", async ({ page }) => {
    await mockManagementApi(page, createMockState());
    const submissions: string[] = [];
    page.on("request", (request) => {
      if (request.method() === "POST" && request.url().endsWith("/submit")) {
        submissions.push(request.url());
      }
    });
    await page.route("**/task-batches/preview", async (route) => {
      if (route.request().method() !== "POST") return route.fallback();
      expect(route.request().postDataJSON()).toMatchObject({
        kind: "transcribe", result_revision: "a".repeat(64)
      });
      await route.fulfill({
        headers: { "Access-Control-Allow-Origin": "*" },
        json: {
          batch_id: "preview", count: 2, skipped: {}, limits: {},
          endpoint: "http://localhost", model_name: "fixture", chunking_enabled: false,
          sample: [{ audio_id: 1, title: "测试音频 1" }, { audio_id: 2, title: "测试音频 2" }]
        }
      });
    });
    await page.goto("/");
    await page.getByRole("button", { name: "处理当前结果中的 2 个音频" }).click();
    await page.getByRole("menuitem", { name: "转写当前结果中的 2 项" }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toContainText("#1 · 测试音频 1");
    await expect(dialog).toContainText("#2 · 测试音频 2");
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
    expect(submissions).toEqual([]);
  });

  test("keeps the library workspace usable across compact desktop sizes", async ({
    page
  }) => {
    const state = createMockState();
    await mockManagementApi(page, state);
    await page.goto("/");
    await expect(page.locator(".audio-row").first()).toBeVisible();
    await expect(page.locator(".inspector-panel")).toHaveCount(0);
    await expect(page.getByText("未知作者").first()).toBeVisible();
    await expect(page.getByText("Unknown", { exact: true })).toHaveCount(0);
    const processResults = page.getByRole("button", { name: "处理当前结果中的 2 个音频" });
    await expect(processResults).toContainText("处理全部 2 项");
    await processResults.click();
    const processMenu = page.getByRole("menu", { name: "处理当前结果中的 2 个音频" });
    await expect(page.getByRole("menuitem", { name: "转写当前结果中的 2 项" })).toBeVisible();
    await expect(page.getByRole("menuitem", { name: "AI 分析当前结果中的 2 项" })).toBeVisible();
    await expect(processMenu).toBeVisible();
    expect(
      await processMenu.evaluate((menu) => menu.parentElement === document.body)
    ).toBe(true);
    await page.keyboard.press("Escape");
    await expect(
      page.getByRole("button", { name: "测试音频 1 的更多操作" })
    ).toBeVisible();

    const viewports = [
      { width: 1280, height: 800 },
      { width: 1024, height: 640 },
      { width: 760, height: 800 }
    ];

    for (const viewport of viewports) {
      await page.setViewportSize(viewport);
      await expect(page.locator(".audio-list-panel")).toBeVisible();

      const geometry = await page.locator(".app-shell").evaluate((shell) => {
        const topbar = shell.querySelector<HTMLElement>(".top-command-bar")!;
        const list = shell.querySelector<HTMLElement>(".audio-list-panel")!;
        const player = shell.querySelector<HTMLElement>(".player-dock")!;
        const topbarRect = topbar.getBoundingClientRect();
        const listRect = list.getBoundingClientRect();
        const playerRect = player.getBoundingClientRect();

        return {
          topbarBeforeList: topbarRect.bottom <= listRect.top + 1,
          listBeforePlayer: listRect.bottom <= playerRect.top + 1,
          listHeight: listRect.height,
          fitsViewport: shell.scrollWidth <= window.innerWidth + 1
        };
      });

      expect(geometry.topbarBeforeList).toBe(true);
      expect(geometry.listBeforePlayer).toBe(true);
      expect(geometry.listHeight).toBeGreaterThan(180);
      expect(geometry.fitsViewport).toBe(true);
    }

    await page.setViewportSize({ width: 1164, height: 727 });
    const listBoundsBefore = await page.locator(".audio-list-panel").boundingBox();
    await page.getByRole("listitem", { name: "音频：测试音频 1" }).click();
    const inspector = page.locator(".inspector-panel");
    await expect(inspector).toBeVisible();
    await expect(page.getByRole("button", { name: "收起详情" })).toBeVisible();
    const listBoundsWithDrawer = await page.locator(".audio-list-panel").boundingBox();
    expect(listBoundsWithDrawer).toEqual(listBoundsBefore);

    await page.getByRole("button", { name: "收起详情" }).click();
    await expect(inspector).toHaveCount(0);
    await expect(
      page.getByRole("listitem", { name: "音频：测试音频 1" }).locator(".audio-row-primary")
    ).toBeFocused();
  });

  test("creates and opens a rule-driven smart playlist from a saved view", async ({
    page
  }) => {
    const state = createMockState();
    await mockManagementApi(page, state);
    await page.goto("/");

    await page.getByRole("combobox", { name: "按音频处理状态筛选" }).click();
    await page.getByRole("option", { name: "文件 · 可播放" }).click();
    await page.getByRole("button", { name: "保存视图", exact: true }).click();
    let dialog = page.getByRole("dialog", { name: "保存当前视图" });
    await dialog.getByRole("textbox", { name: "视图名称" }).fill("动态通勤规则");
    await dialog.getByRole("button", { name: "保存视图" }).click();

    await page.getByRole("button", { name: /从视图.*创建智能播放列表/ }).click();
    dialog = page.getByRole("dialog", { name: "创建智能播放列表" });
    await dialog.getByRole("textbox", { name: "智能播放列表名称" }).fill("动态通勤");
    await dialog.getByRole("button", { name: "创建", exact: true }).click();

    await expect(page.getByRole("heading", { name: "动态通勤" })).toBeVisible();
    await expect(page.getByText(/智能播放列表.*2 项动态结果/)).toBeVisible();
    await expect(page.getByRole("searchbox", { name: /搜索标题/ })).toBeDisabled();
    const smartRow = page.getByRole("button", { name: /动态通勤.*2 项动态结果/ });
    await expect(smartRow).toHaveClass(/smart-playlist-row/);
    expect(state.mutations).toContainEqual({
      method: "POST",
      path: "/playlists/smart",
      body: { saved_view_id: 1, name: "动态通勤" }
    });
  });

  test("reveals metadata save actions only after the detail form changes", async ({
    page
  }) => {
    const state = createMockState();
    await mockManagementApi(page, state);
    await page.goto("/");

    await page.getByRole("listitem", { name: "音频：测试音频 1" }).click();
    const inspector = page.locator(".inspector-panel");
    await expect(page.getByRole("textbox", { name: "自定义标题" })).toBeVisible();
    await expect(
      page.getByRole("button", { name: "采用转写检测值 zh" })
    ).toBeVisible();
    await expect(inspector).toHaveScreenshot("metadata-overview-wide.png");

    await page.setViewportSize({ width: 760, height: 800 });
    await expect(inspector).toHaveScreenshot("metadata-overview-compact.png");
    await page.setViewportSize({ width: 1280, height: 800 });

    await expect(page.getByText("有未保存的修改")).toHaveCount(0);
    await page.getByRole("textbox", { name: "自定义标题" }).fill("更新后的标题");
    await expect(page.getByText("有未保存的修改")).toBeVisible();
    await page.getByRole("tab", { name: "AI" }).click();
    await expect(page.getByText("有未保存的修改")).toBeVisible();
    await page.getByRole("button", { name: "保存元数据" }).click();
    await expect(page.getByText("有未保存的修改")).toHaveCount(0);

    expect(state.mutations).toContainEqual({
      method: "PATCH",
      path: "/audio-items/1",
      body: { media_version: "fixture", changes: { title_user: "更新后的标题" }, expected: { title_user: "测试音频 1" } }
    });
  });

  test("protects unsaved metadata when switching audio or closing details", async ({
    page
  }) => {
    const state = createMockState();
    await mockManagementApi(page, state);
    await page.goto("/");

    await page.getByRole("listitem", { name: "音频：测试音频 1" }).click();
    const titleField = page.getByRole("textbox", { name: "自定义标题" });
    await titleField.fill("尚未保存的标题");

    await page.getByRole("listitem", { name: "音频：测试音频 2" }).click();
    let dialog = page.getByRole("dialog", { name: "放弃未保存的更改？" });
    await expect(dialog).toBeVisible();
    await dialog.getByRole("button", { name: "继续编辑" }).click();
    await expect(titleField).toHaveValue("尚未保存的标题");

    await page.getByRole("button", { name: "收藏", exact: true }).click();
    dialog = page.getByRole("dialog", { name: "放弃未保存的更改？" });
    await expect(dialog).toBeVisible();
    await dialog.getByRole("button", { name: "继续编辑" }).click();
    await expect(titleField).toHaveValue("尚未保存的标题");

    await page.getByRole("button", { name: "收起详情" }).click();
    dialog = page.getByRole("dialog", { name: "放弃未保存的更改？" });
    await dialog.getByRole("button", { name: "放弃修改" }).click();
    await expect(page.locator(".inspector-panel")).toHaveCount(0);
  });

  test("saves, applies and explicitly updates a database-backed view", async ({
    page
  }) => {
    const state = createMockState();
    await mockManagementApi(page, state);
    await page.goto("/");

    await page.getByRole("searchbox", { name: /搜索标题/ }).fill("meeting");
    await page.getByRole("combobox", { name: "按音频处理状态筛选" }).click();
    await page.getByRole("option", { name: "文件 · 可播放" }).click();
    await page.getByRole("button", { name: "保存视图", exact: true }).click();
    let dialog = page.getByRole("dialog", { name: "保存当前视图" });
    await dialog.getByRole("textbox", { name: "视图名称" }).fill("播客会议");
    await dialog.getByRole("button", { name: "保存视图" }).click();

    await expect(page.getByRole("button", { name: "播客会议", exact: true })).toBeVisible();
    await expect(page.getByRole("heading", { name: "播客会议" })).toBeVisible();

    await page.getByRole("searchbox", { name: /搜索标题/ }).fill("lecture");
    const updateButton = page.getByRole("button", { name: "更新此视图" });
    await expect(updateButton).toBeEnabled();
    await updateButton.click();

    await page.getByRole("button", { name: "资料库" }).first().click();
    await page.getByRole("button", { name: "播客会议", exact: true }).click();
    await expect(page.getByRole("searchbox", { name: /搜索标题/ })).toHaveValue("lecture");
    await expect(page.getByRole("combobox", { name: "按音频处理状态筛选" })).toContainText(
      "文件 · 可播放"
    );

    const createMutation = state.mutations.find(
      (mutation) => mutation.method === "POST" && mutation.path === "/saved-views"
    );
    expect(createMutation?.body).toMatchObject({
      name: "播客会议",
      query: {
        schema_version: 1,
        q: "meeting",
        library_root_id: null,
        missing_filter: "available",
        sort: "default",
        display_mode: "list"
      }
    });
    expect(state.mutations).toContainEqual({
      method: "PATCH",
      path: "/saved-views/1",
      body: expect.objectContaining({
        expected_query_revision: "initial",
        query: expect.objectContaining({
          q: "lecture",
          library_root_id: null,
          missing_filter: "available"
        })
      })
    });
  });

  test("selects only loaded audio and submits a batch tag operation", async ({
    page
  }) => {
    const state = createMockState();
    await mockManagementApi(page, state);
    await page.goto("/");

    await page.getByRole("button", { name: "多选整理" }).click();
    await page.getByRole("button", { name: "全选已加载 (2)" }).click();
    await expect(page.getByText("已选择 2 个")).toBeVisible();
    const selectedCheckboxes = page.getByRole("checkbox", { name: /选择 测试音频/ });
    await expect(selectedCheckboxes).toHaveCount(2);
    await expect(selectedCheckboxes.first()).toBeChecked();
    await expect(selectedCheckboxes.last()).toBeChecked();

    await page.getByRole("button", { name: "添加标签" }).click();
    const dialog = page.getByRole("dialog", { name: "批量添加标签" });
    await dialog.getByRole("textbox", { name: "标签名称" }).fill("课程, 重点");
    await dialog.getByRole("button", { name: "添加标签" }).click();

    await expect(page.getByText("已选择 0 个")).toBeVisible();
    await expect(page.getByText(/批量添加标签完成：修改 2 个/)).toBeVisible();
    expect(state.mutations).toContainEqual({
      method: "POST",
      path: "/audio-items/batch/organize",
      body: {
        audio_ids: [1, 2],
        media_versions: { 1: "fixture", 2: "fixture" },
        action: "add_tags",
        tag_names: ["课程", "重点"]
      }
    });
  });

  test("submits remove-tag, playlist and favorite actions for explicit selection", async ({
    page
  }) => {
    const state = createMockState();
    await mockManagementApi(page, state);
    await page.goto("/");
    await page.getByRole("button", { name: "多选整理" }).click();

    const firstCheckbox = page.getByRole("checkbox", { name: "选择 测试音频 1" });
    await firstCheckbox.check();
    await page.getByRole("button", { name: "收藏状态" }).click();
    await page.getByRole("menuitem", { name: "收藏", exact: true }).click();
    let dialog = page.getByRole("dialog", { name: "批量收藏？" });
    await dialog.getByRole("button", { name: "取消", exact: true }).click();
    await expect(page.getByText("已选择 1 个")).toBeVisible();
    expect(
      state.mutations.filter(
        (mutation) => mutation.path === "/audio-items/batch/organize"
      )
    ).toHaveLength(0);

    await page.getByRole("button", { name: "移除标签" }).click();
    dialog = page.getByRole("dialog", { name: "批量移除标签" });
    await dialog.getByRole("textbox", { name: "标签完整名称" }).fill("待整理");
    await dialog.getByRole("button", { name: "移除标签" }).click();
    await expect(page.getByText(/批量移除标签完成/)).toBeVisible();
    await expect(page.getByText("已选择 0 个")).toBeVisible();

    await firstCheckbox.check();
    await page.getByRole("button", { name: "加入播放列表" }).click();
    dialog = page.getByRole("dialog", { name: "批量加入播放列表" });
    await dialog
      .getByRole("textbox", { name: "播放列表名称或 #ID" })
      .fill("#11");
    await dialog.getByRole("button", { name: "加入播放列表" }).click();
    await expect(page.getByText(/批量加入播放列表完成/)).toBeVisible();
    await expect(page.getByText("已选择 0 个")).toBeVisible();

    await firstCheckbox.check();
    state.batchErrors = [{ audio_id: 1, error: "Audio item not found" }];
    await page.getByRole("button", { name: "收藏状态" }).click();
    await page.getByRole("menuitem", { name: "收藏", exact: true }).click();
    dialog = page.getByRole("dialog", { name: "批量收藏？" });
    await dialog.getByRole("button", { name: "设为收藏" }).click();
    await expect(page.getByText(/错误 1 个/)).toBeVisible();

    const organizationBodies = state.mutations
      .filter((mutation) => mutation.path === "/audio-items/batch/organize")
      .map((mutation) => mutation.body);
    expect(organizationBodies).toEqual([
      { audio_ids: [1], media_versions: { 1: "fixture" }, action: "remove_tags", tag_ids: [21] },
      { audio_ids: [1], media_versions: { 1: "fixture" }, action: "add_to_playlist", playlist_id: 11 },
      { audio_ids: [1], media_versions: { 1: "fixture" }, action: "set_favorite", is_favorite: true }
    ]);
  });

  test("clears selection mode when filters change", async ({ page }) => {
    const state = createMockState();
    await mockManagementApi(page, state);
    await page.goto("/");

    await page.getByRole("button", { name: "多选整理" }).click();
    await page.getByRole("checkbox", { name: "选择 测试音频 1" }).check();
    await expect(page.getByText("已选择 1 个")).toBeVisible();

    await page.getByRole("combobox", { name: "按音频处理状态筛选" }).click();
    await page.getByRole("option", { name: "转写 · 已完成" }).click();

    await expect(page.getByRole("button", { name: "多选整理" })).toBeVisible();
    await expect(page.getByRole("checkbox", { name: "选择 测试音频 1" })).toHaveCount(0);
  });

  test("renames and deletes a playlist through confirmed UI actions", async ({
    page
  }) => {
    const state = createMockState();
    await mockManagementApi(page, state);
    await openSettings(page);

    const playlistRow = page
      .locator(".playlist-maintenance-row")
      .filter({ hasText: "晨间播放" });
    await playlistRow.getByRole("button", { name: "重命名" }).click();

    const renameDialog = page.getByRole("dialog", { name: "重命名播放列表" });
    await renameDialog.getByRole("textbox", { name: "播放列表名称" }).fill("通勤精选");
    await renameDialog.getByRole("button", { name: "保存" }).click();

    const renamedRow = page
      .locator(".playlist-maintenance-row")
      .filter({ hasText: "通勤精选" });
    await expect(renamedRow).toBeVisible();
    expect(state.mutations[0]).toEqual({
      method: "PATCH",
      path: "/playlists/11",
      body: { name: "通勤精选" }
    });

    await renamedRow.getByRole("button", { name: "删除" }).click();
    const deleteDialog = page.getByRole("dialog", { name: "删除播放列表？" });
    await expect(deleteDialog).toContainText("不会删除任何音频");
    await deleteDialog.getByRole("button", { name: "删除播放列表" }).click();

    await expect(renamedRow).toHaveCount(0);
    expect(state.mutations[1]).toEqual({
      method: "DELETE",
      path: "/playlists/11",
      body: { expected_revision: "preview" }
    });
  });

  test("creates a playlist from the aligned sidebar section menu", async ({ page }) => {
    const state = createMockState();
    await mockManagementApi(page, state);
    await page.goto("/");

    const countRightEdges = await page.locator(".sidebar-section-count").evaluateAll((counts) =>
      counts.map((count) => count.getBoundingClientRect().right)
    );
    expect(Math.max(...countRightEdges) - Math.min(...countRightEdges)).toBeLessThanOrEqual(1);

    await page.getByRole("button", { name: "创建播放列表" }).click();
    const menu = page.getByRole("dialog", { name: "创建播放列表" });
    await menu.getByRole("textbox", { name: "播放列表名称" }).fill("夜间阅读");
    await menu.getByRole("button", { name: "创建", exact: true }).click();

    await expect(page.getByRole("button", { name: "夜间阅读" })).toBeVisible();
    expect(state.mutations.at(-1)).toEqual({
      method: "POST",
      path: "/playlists",
      body: { name: "夜间阅读" }
    });
  });

  test("maps imported folder filters only after confirming the local path", async ({ page }) => {
    const state = createMockState();
    state.roots.push({
      ...state.roots[0], id: 9, path: "audux-archive://fixture/root/9/podcasts", is_enabled: false
    });
    await mockManagementApi(page, state);
    await openSettings(page);
    const row = page.locator(".root-card").filter({ hasText: "#9" });
    await row.getByRole("combobox").click();
    await page.getByRole("option", { name: "/library/podcasts" }).click();
    const dialog = page.getByRole("dialog", { name: "映射到本地目录" });
    await expect(dialog).toContainText("/library/podcasts");
    expect(state.mutations.some(item => item.path.includes("/map/"))).toBe(false);
    await dialog.getByRole("button", { name: "映射到本地目录" }).click();
    await expect(row).toHaveCount(0);
    expect(state.mutations).toContainEqual({
      method: "POST", path: "/library-roots/9/map/7", body: null
    });
  });

  test("removes a library root without presenting it as audio deletion", async ({
    page
  }) => {
    const state = createMockState();
    await mockManagementApi(page, state);
    await openSettings(page);

    const rootRow = page.locator(".root-card").filter({ hasText: "/library/podcasts" });
    await rootRow.getByRole("button", { name: "移除" }).click();

    const dialog = page.getByRole("dialog", { name: "移除资料库目录？" });
    await expect(dialog).toContainText("音频文件和数据库中的音频");
    await expect(dialog).toContainText("都会保留");
    await dialog.getByRole("button", { name: "移除目录" }).click();

    await expect(rootRow).toHaveCount(0);
    await expect(page.getByText("目录已移除，保留 1 条音频记录")).toBeVisible();
    expect(state.mutations).toContainEqual({
      method: "DELETE",
      path: "/library-roots/7",
      body: null
    });
  });

  test("previews preserved data before safely relinking a missing file", async ({
    page
  }) => {
    const state = createMockState();
    await mockManagementApi(page, state);
    await openSettings(page);
    await page.getByRole("button", { name: "资料库健康" }).click();

    await expect(page.getByText("资料库健康中心")).toBeVisible();
    await expect(page.getByText(/安全原则/)).toHaveCount(0);
    await page.getByRole("button", { name: "查找候选" }).click();
    await expect(page.getByText("/library/podcasts/moved/two.mp3")).toBeVisible();
    await page.getByRole("button", { name: "预览并关联" }).click();

    const dialog = page.getByRole("dialog", { name: "确认安全重新关联" });
    await expect(dialog).toContainText("转写文本（3 段）");
    await expect(dialog).toContainText("2 个标签");
    await expect(dialog).toContainText("将删除 0 个文件、0 条数据库记录");
    await dialog.getByRole("button", { name: "确认重新关联" }).click();

    await expect(page.getByText("当前没有缺失文件。")).toBeVisible();
    expect(state.mutations).toContainEqual({
      method: "POST",
      path: "/library-health/audio/2/relink",
      body: {
        candidate_path: "/library/podcasts/moved/two.mp3",
        expected_audio_updated_at: NOW, expected_candidate_revision: "b".repeat(64),
        expected_file_size: 1024,
        expected_mtime_ns: "1760000000123456789"
      }
    });
  });

  test("keeps transcription unconfigured until an external service is selected", async ({
    page
  }) => {
    const state = createMockState();
    await mockManagementApi(page, state);
    await openSettings(page);
    await page.getByRole("button", { name: "ASR" }).click();

    await expect(page.getByText(/未配置转写服务/)).toBeVisible();
    await expect(page.getByRole("button", { name: /合成音测试连接/ })).toBeDisabled();
    expect(state.mutations).toHaveLength(0);
  });

  test("auto-saves changed settings before leaving the settings page", async ({
    page
  }) => {
    const state = createMockState();
    await mockManagementApi(page, state);
    await page.setViewportSize({ width: 1000, height: 800 });
    await openSettings(page);
    await expect.poll(() => page.locator(".settings-body-layout").evaluate(
      (element) => getComputedStyle(element).gridTemplateColumns.split(" ").length
    )).toBe(1);
    await expect(page.locator(".settings-section-nav")).toHaveCSS("overflow-x", "auto");
    await page.getByRole("button", { name: "LLM", exact: true }).click();
    await page.getByRole("textbox", { name: "模型名称" }).fill("local-model");
    await expect(page.getByText("已自动保存")).toBeVisible();

    const libraryShortcut = page
      .locator(".sidebar-nav")
      .getByRole("button", { name: "资料库", exact: true });
    await libraryShortcut.click();
    await expect(page.locator(".audio-row").first()).toBeVisible();
    expect(state.mutations).toContainEqual({
      method: "PUT",
      path: "/settings/llm",
      body: {
        expected_revision: "before",
        credential: "keep",
        values: {
          "llm.endpoint": "",
          "llm.model_name": "local-model",
          "llm.api_key": "",
          "llm.timeout": "60",
          "llm.max_tokens": "800",
          "llm.temperature": "0.2",
          "llm.allow_remote_endpoint": "false",
          "ai.output_language": "auto"
        }
      }
    });
  });

  test("creates a verified snapshot and schedules a restart-safe restore", async ({
    page
  }) => {
    const state = createMockState();
    await mockManagementApi(page, state);
    await openSettings(page);
    await page.getByRole("button", { name: "维护" }).click();

    await page.getByRole("button", { name: "创建快照" }).click();
    const createDialog = page.getByRole("dialog", { name: "创建数据库快照" });
    await createDialog.getByRole("textbox", { name: "快照名称（可选）" }).fill("恢复演练");
    await createDialog.getByRole("button", { name: "创建快照" }).click();

    const backupRow = page.locator(".backup-row").filter({ hasText: "恢复演练" });
    await expect(backupRow).toContainText("校验通过");
    await backupRow.getByRole("button", { name: "恢复" }).click();

    const restoreDialog = page.getByRole("dialog", { name: "恢复数据库快照？" });
    await expect(restoreDialog).toContainText("不会修改或删除磁盘上的原始音频");
    await expect(restoreDialog).toContainText("自动换回恢复前安全快照");
    await restoreDialog.getByRole("button", { name: "创建安全快照并安排恢复" }).click();

    const restartDialog = page.getByRole("dialog", { name: "需要重启应用" });
    await expect(restartDialog).toContainText("Ctrl+C");
    await restartDialog.getByRole("button", { name: "知道了" }).click();
    await expect(page.getByText("数据库恢复等待重启")).toBeVisible();

    expect(state.mutations).toContainEqual({
      method: "POST",
      path: "/maintenance/database-backups",
      body: { name: "恢复演练" }
    });
    expect(state.mutations).toContainEqual({
      method: "POST",
      path: "/maintenance/database-backups/database.manual-visual.sqlite/restore",
      body: { expected_sha256: "visual-sha256" }
    });
  });

  test("merges a source tag into an existing target tag", async ({ page }) => {
    const state = createMockState();
    await mockManagementApi(page, state);
    await openSettings(page);
    await page.getByRole("button", { name: "维护" }).click();

    const sourceTag = page.locator(".tag").filter({ hasText: "#待整理" });
    await sourceTag.getByRole("button", { name: "合并" }).click();

    const dialog = page.getByRole("dialog", { name: "合并标签" });
    await dialog.getByRole("textbox", { name: "目标标签名称" }).fill("知识");
    await dialog.getByRole("button", { name: "合并" }).click();

    await expect(sourceTag).toHaveCount(0);
    await expect(page.locator(".tag").filter({ hasText: "#知识" })).toBeVisible();
    await expect(
      page.getByText("已将 #待整理 合并到 #知识，影响 4 条音频")
    ).toBeVisible();
    expect(state.mutations).toContainEqual({
      method: "POST",
      path: "/tags/21/merge",
      body: { target_tag_id: 22, expected_source_name: "待整理", expected_target_name: "知识" }
    });
  });

  test("edits transcript segments without clearing the timeline", async ({ page }) => {
    const state = createMockState();
    await mockManagementApi(page, state);
    await page.goto("/");

    await page.getByRole("listitem", { name: "音频：测试音频 1" }).click();
    await page.getByRole("tab", { name: "转写文本" }).click();
    await page.getByRole("button", { name: "编辑分段" }).click();

    const middleDraft = page.getByRole("textbox", { name: "第 2 段文本" });
    await middleDraft.fill("修订后的分段关键词");
    await expect(page.getByText("有未保存修改")).toBeVisible();
    await page.getByRole("button", { name: "保存分段修订" }).click();

    await expect(page.getByText("修订后的分段关键词")).toBeVisible();
    await expect(
      page.getByRole("button", { name: "从 0:02 开始播放" })
    ).toBeVisible();
    await expect(page.getByText("已保存 1 个分段修订")).toBeVisible();
    expect(state.mutations).toContainEqual({
      method: "PATCH",
      path: "/audio-items/1/transcript/segments",
      body: {
        expected_updated_at: NOW,
        segments: [{ id: 41, text: "修订后的分段关键词" }]
      }
    });
  });

  test("confirms before discarding an unsaved segment draft", async ({ page }) => {
    const state = createMockState();
    await mockManagementApi(page, state);
    await page.goto("/");

    await page.getByRole("listitem", { name: "音频：测试音频 1" }).click();
    await page.getByRole("tab", { name: "转写文本" }).click();
    await page.getByRole("button", { name: "编辑分段" }).click();
    await page.getByRole("textbox", { name: "第 2 段文本" }).fill("未保存草稿");
    await page.getByRole("button", { name: "取消" }).click();

    const dialog = page.getByRole("dialog", { name: "放弃未保存修改？" });
    await dialog.getByRole("button", { name: "继续编辑" }).click();
    await expect(page.getByRole("textbox", { name: "第 2 段文本" })).toHaveValue(
      "未保存草稿"
    );

    await page.getByRole("button", { name: "取消" }).click();
    await dialog.getByRole("button", { name: "放弃修改" }).click();
    await expect(page.getByText("原始分段文字")).toBeVisible();
    expect(
      state.mutations.filter(
        (mutation) => mutation.path === "/audio-items/1/transcript/segments"
      )
    ).toHaveLength(0);
  });

  test("keeps the draft visible when a transcript version conflicts", async ({
    page
  }) => {
    const state = createMockState();
    state.transcriptConflictOnce = true;
    await mockManagementApi(page, state);
    await page.goto("/");

    await page.getByRole("listitem", { name: "音频：测试音频 1" }).click();
    await page.getByRole("tab", { name: "转写文本" }).click();
    await page.getByRole("button", { name: "编辑分段" }).click();
    const middleDraft = page.getByRole("textbox", { name: "第 2 段文本" });
    await middleDraft.fill("本地未保存草稿");
    await page.getByRole("button", { name: "保存分段修订" }).click();

    await expect(
      page.getByText("服务器上的转写文本已在你编辑期间更新")
    ).toBeVisible();
    await expect(middleDraft).toHaveValue("本地未保存草稿");
    await page
      .getByRole("button", { name: "放弃草稿并加载最新版本" })
      .click();
    await expect(middleDraft).toHaveValue("服务器较新版本");
  });

  test("requires review after an existing selection changes before submission", async ({ page }) => {
    await mockManagementApi(page, createMockState());
    const revisions: string[] = [];
    const headers = { "Access-Control-Allow-Origin": "*" };
    await page.route("http://127.0.0.1:8765/agent/**", async route => {
      const request = route.request();
      if (request.method() === "OPTIONS") return route.fallback();
      const revision = revisions.length ? "changed" : "original";
      const conversation = {
        id: 7, title: "范围复核", scope: { kind: "selection", audio_ids: [1, 2] },
        scope_label: "已选择 2 条录音", scope_audio_count: 2, scope_revision: revision,
        scope_members: [1, 2].map(audio_id => ({
          audio_id, title: "录音 " + audio_id, media_version: revision
        })),
        created_at: NOW, updated_at: NOW, runs: [], messages: []
      };
      const path = new URL(request.url()).pathname;
      if (path.endsWith("/scope-preview")) {
        return route.fulfill({ headers, json: { scope_label: "整个资料库", scope_audio_count: 2,
          scope_revision: revision, members: [] } });
      }
      if (path.endsWith("/runs")) {
        revisions.push(request.postDataJSON().expected_scope_revision);
        if (revisions.length === 1) {
          return route.fulfill({ status: 409, headers, json: { detail: { code: "agent.scope_changed" } } });
        }
        return route.fulfill({ headers, json: { id: 10, conversation_id: 7, status: "done" } });
      }
      return route.fulfill({ headers, json: path.endsWith("/7") ? conversation : [conversation] });
    });
    await page.goto("/");
    await page.getByRole("button", { name: "有据问答", exact: true }).first().click();
    await expect(page.locator(".agent-toolbar strong")).toHaveText("范围复核");
    const question = page.locator(".agent-question-row textarea");
    const send = page.getByRole("button", { name: "发送", exact: true });
    await question.fill("1");
    await send.click();
    await expect(page.locator(".agent-scope-review")).toContainText("#2 录音 2");
    await expect(send).toBeDisabled();
    await question.press("Enter");
    await expect(question).toHaveValue("1");
    expect(revisions).toEqual(["original"]);
    await page.getByRole("button", { name: "确认最新录音" }).click();
    await send.click();
    await expect(question).toHaveValue("");
    expect(revisions).toEqual(["original", "changed"]);
  });

  test("plays a delayed hit on the requested source before recording its history", async ({ page }) => {
    const state = createMockState();
    state.audioItems[0].last_position_seconds = 118;
    await mockManagementApi(page, state);
    const headers = { "Access-Control-Allow-Origin": "*" };
    const starts: { id: number; position: number }[] = [];
    let release!: () => void;
    const delayed = new Promise<void>(resolve => { release = resolve; });
    const wave = Buffer.alloc(44 + 16000 * 8);
    wave.write("RIFF", 0);
    wave.writeUInt32LE(wave.length - 8, 4);
    wave.write("WAVEfmt ", 8);
    wave.writeUInt32LE(16, 16);
    wave.writeUInt16LE(1, 20);
    wave.writeUInt16LE(1, 22);
    wave.writeUInt32LE(8000, 24);
    wave.writeUInt32LE(16000, 28);
    wave.writeUInt16LE(2, 32);
    wave.writeUInt16LE(16, 34);
    wave.write("data", 36);
    wave.writeUInt32LE(wave.length - 44, 40);
    await page.route("http://127.0.0.1:8765/**", async route => {
      const request = route.request();
      if (request.method() === "OPTIONS") return route.fallback();
      const path = new URL(request.url()).pathname;
      const id = Number(path.split("/")[2]);
      if (path.endsWith("/file")) {
        if (id === 1) await delayed;
        const offset = Number(request.headers().range?.match(/bytes=(\d+)-/)?.[1] ?? 0);
        return route.fulfill({
          status: 206, body: wave.subarray(offset), contentType: "audio/wav",
          headers: { ...headers, "Accept-Ranges": "bytes",
            "Content-Range": `bytes ${offset}-${wave.length - 1}/${wave.length}` }
        });
      }
      if (path.endsWith("/playback-queue/resolve")) {
        const ids: number[] = request.postDataJSON().audio_ids;
        const items = ids.map(id => state.audioItems.find(row => row.id === id));
        return route.fulfill({ headers, json: { items, skipped: [] } });
      }
      if (path.endsWith("/playback-events")) {
        starts.push({ id, position: request.postDataJSON().start_position_seconds });
        return route.fulfill({ json: { id, audio_id: id }, headers });
      }
      if (path.startsWith("/playback-events/") || path.endsWith("/playback-position")) {
        return route.fulfill({ json: { ok: true }, headers });
      }
      return route.fallback();
    });
    await page.goto("/");
    await page.locator(".audio-row-primary").filter({ hasText: "测试音频 2" }).press("Space");
    await expect.poll(() => starts.length).toBe(1);
    const audio = page.locator("audio");
    await audio.evaluate((el: HTMLAudioElement) => el.pause());
    await page.getByRole("searchbox", { name: /搜索标题/ }).fill("1");
    const requested = page.waitForRequest(req => new URL(req.url()).pathname === "/audio-items/1/file");
    await page.getByRole("button", { name: "从 0:02 开始播放 测试音频 1" }).click();
    await requested;
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(audio).toHaveJSProperty("paused", true);
    expect(starts).toEqual([{ id: 2, position: 0 }]);
    release();
    await expect.poll(() => starts.length).toBe(2);
    expect(starts[1].id).toBe(1);
    expect(starts[1].position).toBeCloseTo(2.5, 0);
    await expect(audio).toHaveJSProperty("paused", false);
    expect(await audio.evaluate((el: HTMLAudioElement) => new URL(el.currentSrc).pathname)).toBe("/audio-items/1/file");
    expect(await audio.evaluate((el: HTMLAudioElement) => el.currentTime)).toBeGreaterThanOrEqual(2.5);
  });

  test("shows adjacent transcript context in search results", async ({ page }) => {
    const state = createMockState();
    await mockManagementApi(page, state);
    await page.goto("/");

    await page
      .getByRole("searchbox", { name: "搜索标题、作者、标签、描述或转写文本" })
      .fill("分段文字");

    await expect(page.getByText("开场内容")).toBeVisible();
    await expect(page.getByText("原始分段文字")).toBeVisible();
    await expect(page.getByText("收尾内容")).toBeVisible();
    await expect(
      page.getByRole("button", { name: "从 0:02 开始播放 测试音频 1" })
    ).toBeVisible();
  });

  test("retains a transcript draft when tabs change and a switch is canceled", async ({ page }) => {
    const state = createMockState();
    await mockManagementApi(page, state);
    await page.goto("/");
    await page.getByRole("listitem", { name: "音频：测试音频 1" }).click();
    const tab = page.getByRole("tab", { name: "转写文本" });
    await tab.click();
    await page.getByRole("button", { name: "替换全文" }).click();
    const draft = page.getByRole("textbox", { name: "转写文本全文（高级替换）" });
    await draft.fill(String(123));
    await page.getByRole("tab", { name: /概览/ }).click();
    await page.getByRole("listitem", { name: "音频：测试音频 2" }).click();
    const dialog = page.getByRole("dialog", { name: "放弃未保存的更改？" });
    await dialog.getByRole("button", { name: "继续编辑" }).click();
    await tab.click();
    await expect(draft).toHaveValue(String(123));
  });

  test("confirms segment clearing before saving a full transcript replacement", async ({
    page
  }) => {
    const state = createMockState();
    await mockManagementApi(page, state);
    await page.goto("/");

    await page.getByRole("listitem", { name: "音频：测试音频 1" }).click();
    await page.getByRole("tab", { name: "转写文本" }).click();
    await expect(page.getByText("原始分段文字")).toBeVisible();

    await page.getByRole("button", { name: "替换全文" }).click();
    await page
      .getByRole("textbox", { name: "转写文本全文（高级替换）" })
      .fill("修订后的转写文本全文");
    await page.getByRole("button", { name: "保存全文替换" }).click();

    const dialog = page.getByRole("dialog", { name: "保存转写文本修订？" });
    await expect(dialog).toContainText("会清除这些分段");
    await dialog.getByRole("button", { name: "保存并清除分段" }).click();

    await expect(page.getByText("修订后的转写文本全文")).toBeVisible();
    await expect(page.getByText("原始分段文字")).toHaveCount(0);
    await expect(
      page.getByText("转写文本已保存，并清除 3 个旧分段")
    ).toBeVisible();
    expect(state.mutations).toContainEqual({
      method: "PATCH",
      path: "/audio-items/1/transcript",
      body: {
        full_text: "修订后的转写文本全文",
        expected_updated_at: NOW
      }
    });
  });
});
