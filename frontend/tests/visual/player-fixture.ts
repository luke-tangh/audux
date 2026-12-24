import type { Page, Request, Route } from "@playwright/test";

const NOW = "2026-08-08T00:00:00Z";

export const PLAYER_AUDIO_ITEMS = [
  {
    id: 901,
    media_version: "fixture",
    file_path: "/library/player-one.mp3",
    file_name: "player-one.mp3",
    title_user: "一段很长的访谈标题：关于本地优先音频工作流",
    author_user: "示例作者",
    duration_seconds: 3723,
    transcript_status: "none",
    ai_status: "none",
    play_count: 0,
    last_position_seconds: 97,
    is_favorite: false,
    is_missing: false,
    created_at: NOW,
    updated_at: NOW
  },
  {
    id: 902,
    media_version: "fixture",
    file_path: "/library/player-two.mp3",
    file_name: "player-two.mp3",
    title_user: "第二段音频",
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
] as const;

// Serve seekable mono PCM silence without allocating a full hour of samples.
export async function fulfillRecording(
  route: Route, url: URL, headers: Record<string, string>,
  items: readonly { id: number; media_version: string; duration_seconds: number }[]
) {
  const item = items.find(row => url.pathname === `/audio-items/${row.id}/file`);
  if (!item || url.searchParams.get("media_version") !== item.media_version) {
    await route.fulfill({ status: 409, headers });
    return;
  }
  const rate = 8000;
  const samples = item.duration_seconds * rate;
  const size = 44 + samples;
  const header = Buffer.alloc(44);
  header.write("RIFF");
  header.writeUInt32LE(size - 8, 4);
  header.write("WAVEfmt ", 8);
  header.writeUInt32LE(16, 16);
  header.writeUInt16LE(1, 20);
  header.writeUInt16LE(1, 22);
  header.writeUInt32LE(rate, 24);
  header.writeUInt32LE(rate, 28);
  header.writeUInt16LE(1, 32);
  header.writeUInt16LE(8, 34);
  header.write("data", 36);
  header.writeUInt32LE(samples, 40);

  const range = /^bytes=(\d+)-(\d*)$/.exec(route.request().headers().range ?? "");
  const start = Number(range?.[1] || 0);
  const end = range ? Math.min(Number(range[2] || size - 1), size - 1, start + 262143) : size - 1;
  const body = Buffer.alloc(end - start + 1, 128);
  if (start < header.length) header.copy(body, 0, start);
  await route.fulfill({
    status: range ? 206 : 200,
    contentType: "audio/wav",
    body,
    headers: { ...headers, "Accept-Ranges": "bytes",
      ...(range ? { "Content-Range": `bytes ${start}-${end}/${size}` } : {}) }
  });
}

function parseBody(request: Request): Record<string, unknown> {
  const body = request.postData();
  return body ? JSON.parse(body) as Record<string, unknown> : {};
}

export async function mockPlayerBar(page: Page) {
  await page.addInitScript(({ ids }) => {
    window.localStorage.setItem(
      "audux-playback-session",
      JSON.stringify({
        version: 2,
        media_versions: ids.map(() => "fixture"),
        audio_ids: ids,
        current_audio_id: ids[0]
      })
    );
  }, { ids: PLAYER_AUDIO_ITEMS.map((item) => item.id) });

  await page.route("http://127.0.0.1:8765/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const headers = {
      "Access-Control-Allow-Origin": "*",
      "Access-Control-Allow-Headers":
        "Content-Type, X-Audux-Client, X-Audux-Token",
      "Access-Control-Allow-Methods": "GET, POST, PATCH, DELETE, OPTIONS"
    };

    if (request.method() === "OPTIONS") {
      await route.fulfill({ status: 204, headers });
      return;
    }

    if (url.pathname === "/health") {
      await route.fulfill({ json: { status: "ok" }, headers });
      return;
    }

    if (url.pathname === "/auth/token") {
      await route.fulfill({ json: { token: "player-visual-token" }, headers });
      return;
    }

    if (["/tags", "/playlists", "/saved-views"].includes(url.pathname)) {
      await route.fulfill({ json: [], headers });
      return;
    }

    if (url.pathname === "/library-roots") {
      await route.fulfill({
        json: [{
          id: 1,
          path: "/library",
          is_enabled: true,
          created_at: NOW,
          updated_at: NOW
        }],
        headers
      });
      return;
    }

    if (url.pathname === "/activities") {
      await route.fulfill({
        json: { items: [], active_count: 0, failed_count: 0 },
        headers
      });
      return;
    }

    if (url.pathname === "/settings") {
      await route.fulfill({
        json: [{ key: "ui.activity_center.enabled", value: "true" }],
        headers
      });
      return;
    }

    if (url.pathname === "/audio-items/playback-queue/resolve") {
      const requestedIds = (parseBody(request).audio_ids as number[]) || [];
      const items = requestedIds
        .map((id) => PLAYER_AUDIO_ITEMS.find((item) => item.id === id))
        .filter((item): item is (typeof PLAYER_AUDIO_ITEMS)[number] => Boolean(item));
      await route.fulfill({ json: { items, skipped: [] }, headers });
      return;
    }

    if (url.pathname === "/audio-items") {
      await route.fulfill({
        json: {
          items: PLAYER_AUDIO_ITEMS,
          total: PLAYER_AUDIO_ITEMS.length,
          limit: 120,
          offset: 0,
          has_more: false
        },
        headers
      });
      return;
    }

    if (url.pathname.endsWith("/file")) {
      return fulfillRecording(route, url, headers, PLAYER_AUDIO_ITEMS);
    }

    await route.fulfill({ status: 204, headers });
  });
}
