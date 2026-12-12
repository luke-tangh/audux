import { expect, test } from "./test-fixtures";

const MOCK_AUDIO_ITEMS = [
  {
    id: 1,
    file_path: "/library/one.mp3",
    file_name: "one.mp3",
    title_user: "测试音频 1",
    duration_seconds: 120,
    transcript_status: "none",
    ai_status: "none",
    play_count: 0,
    last_position_seconds: 0,
    is_favorite: false,
    is_missing: false,
    created_at: "2026-07-30T00:00:00Z",
    updated_at: "2026-07-30T00:00:00Z"
  },
  {
    id: 2,
    file_path: "/library/two.mp3",
    file_name: "two.mp3",
    title_user: "测试音频 2",
    duration_seconds: 180,
    transcript_status: "none",
    ai_status: "none",
    play_count: 0,
    last_position_seconds: 0,
    is_favorite: false,
    is_missing: false,
    created_at: "2026-07-30T00:00:00Z",
    updated_at: "2026-07-30T00:00:00Z"
  }
];

async function mockLibraryApi(
  page: import("@playwright/test").Page,
  { hasLibraryRoot = true }: { hasLibraryRoot?: boolean } = {}
) {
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
      await route.fulfill({ json: { token: "visual-test-token" }, headers });
      return;
    }

    if (url.pathname === "/asr/external-preprocessing") {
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

    if (url.pathname === "/settings" || url.pathname === "/scan-tasks") {
      await route.fulfill({ json: [], headers });
      return;
    }

    if (url.pathname === "/asr/whisper-component") {
      await route.fulfill({
        json: {
          status: "not_installed",
          available: false,
          source: null,
          app_version: "0.8.0-beta.1",
          target: "test-target",
          downloaded_bytes: 0,
          total_bytes: null,
          error_message: null
        },
        headers
      });
      return;
    }

    if (url.pathname === "/maintenance/database-backups") {
      await route.fulfill({ json: [], headers });
      return;
    }

    if (url.pathname === "/maintenance/database-restore") {
      await route.fulfill({ json: { pending: null, last_result: null }, headers });
      return;
    }

    if (url.pathname === "/logs/app") {
      await route.fulfill({ json: { file: "app.log", content: "" }, headers });
      return;
    }

    if (["/tags", "/playlists", "/saved-views"].includes(url.pathname)) {
      await route.fulfill({ json: [], headers });
      return;
    }

    if (url.pathname === "/library-roots") {
      await route.fulfill({
        json: hasLibraryRoot ? [{
          id: 1,
          path: "/library",
          is_enabled: true,
          created_at: "2026-07-30T00:00:00Z",
          updated_at: "2026-07-30T00:00:00Z"
        }] : [],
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

    if (url.pathname === "/audio-items") {
      await route.fulfill({
        json: {
          items: MOCK_AUDIO_ITEMS,
          total: MOCK_AUDIO_ITEMS.length,
          limit: 120,
          offset: 0,
          has_more: false
        },
        headers
      });
      return;
    }

    if (url.pathname.endsWith("/play-count")) {
      await route.fulfill({ json: { ok: true }, headers });
      return;
    }

    if (url.pathname.endsWith("/ai-suggestions")) {
      await route.fulfill({
        json: { task_id: null, tags: [] },
        headers
      });
      return;
    }

    if (url.pathname.endsWith("/file")) {
      await route.fulfill({
        status: 200,
        contentType: "audio/wav",
        body: Buffer.from(
          "UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA=",
          "base64"
        ),
        headers
      });
      return;
    }

    const audioDetailMatch = url.pathname.match(/^\/audio-items\/(\d+)$/);

    if (audioDetailMatch) {
      const item = MOCK_AUDIO_ITEMS.find(
        (audioItem) => audioItem.id === Number(audioDetailMatch[1])
      );

      await route.fulfill({
        json: { audio: item, tags: [] },
        headers
      });
      return;
    }

    await route.fulfill({ status: 204, headers });
  });
}

test.describe("MD3 accessibility behavior", () => {
  test("keeps keyboard focus inside onboarding and makes the workspace inert", async ({
    page
  }) => {
    await mockLibraryApi(page, { hasLibraryRoot: false });
    await page.goto("/");

    const dialog = page.getByRole("dialog", {
      name: /选择一个音频文件夹|Choose an audio folder/
    });
    await expect(dialog).toBeVisible();
    const folder = page.getByRole("textbox", { name: /音频文件夹|Audio folder/ });
    await expect(folder).toBeFocused();
    await expect(folder).toHaveAttribute("placeholder", /粘贴|Paste/);
    await expect(dialog.getByRole("button", { name: /选择文件夹|Choose folder/ })).toHaveCount(0);
    await expect(page.locator(".main-shell")).toHaveAttribute("inert", "");

    await folder.press("Shift+Tab");
    await expect(page.getByRole("button", { name: /稍后再说|Not now/ })).toBeFocused();
    await page.keyboard.press("Tab");
    await expect(folder).toBeFocused();

    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
    await expect(page.locator(".main-shell")).not.toHaveAttribute("inert", "");
  });

  test("keeps collapsed sidebar navigation accessible by name", async ({ page }) => {
    await mockLibraryApi(page);
    await page.goto("/");

    await page.getByRole("button", { name: "收起侧栏" }).click();

    for (const name of ["资料库", "收藏", "统计", "有据问答", "整理工作台", "设置中心"]) {
      await expect(page.getByRole("button", { name, exact: true })).toBeVisible();
    }
  });

  test("bootstraps and persists the selected UI language", async ({ page }) => {
    await mockLibraryApi(page);
    await page.addInitScript(() => {
      if (!window.localStorage.getItem("audux-language")) {
        window.localStorage.setItem("audux-language", "en");
      }
    });

    await page.goto("/");
    await expect(page.locator("html")).toHaveAttribute("lang", "en");
    await expect(page.getByRole("button", { name: "Settings" })).toBeVisible();

    await page.getByRole("button", { name: "Settings" }).click();
    const language = page.getByRole("combobox", { name: "Language" });
    await language.click();
    await page.getByRole("option", { name: "简体中文" }).click();

    await expect(page.locator("html")).toHaveAttribute("lang", "zh-CN");
    await expect(page.getByRole("heading", { name: "设置中心" })).toBeVisible();
    await expect.poll(() => page.evaluate(() =>
      window.localStorage.getItem("audux-language")
    )).toBe("zh-CN");

    await page.reload();
    await expect(page.locator("html")).toHaveAttribute("lang", "zh-CN");
    await expect(page.getByRole("button", { name: "设置中心" })).toBeVisible();
  });

  test("applies the stored theme during bootstrap", async ({ page }) => {
    await mockLibraryApi(page);
    await page.addInitScript(() => {
      window.localStorage.setItem("audux-theme", "light");
    });

    await page.goto("/");

    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    await expect(page.locator("html")).toHaveAttribute("data-theme-mode", "light");
  });

  test("keeps light-theme text and selected controls visibly distinct", async ({
    page
  }) => {
    await mockLibraryApi(page);
    await page.addInitScript(() => {
      window.localStorage.setItem("audux-theme", "light");
    });
    await page.goto("/");

    const selectedRow = page.locator(".audio-row").nth(1);
    await selectedRow.getByRole("button", { name: "查看音频详情：测试音频 2" }).click();
    await expect(selectedRow).toHaveClass(/selected/);
    await expect(selectedRow).toHaveCSS("background-color", "rgb(229, 220, 243)");
    await expect(selectedRow).toHaveCSS("border-left-color", "rgb(116, 88, 168)");
    await expect
      .poll(() => selectedRow.evaluate((element) => getComputedStyle(element).boxShadow))
      .toContain("rgb(103, 80, 164)");

    const lightTextTokens = await selectedRow.evaluate(() => {
      const rootStyle = getComputedStyle(document.documentElement);

      return {
        mutedText: rootStyle.getPropertyValue("--app-color-text-muted").trim(),
        faintText: rootStyle.getPropertyValue("--app-color-text-faint").trim()
      };
    });

    expect(lightTextTokens).toEqual({
      mutedText: "#625a67",
      faintText: "#6d6671"
    });

    await page.getByRole("button", { name: "设置中心" }).click();
    const activeSettingsSection = page.locator(".settings-nav-group > button.active");
    await expect(activeSettingsSection).toBeVisible();
    await expect(activeSettingsSection).toHaveCSS(
      "background-color",
      "rgb(229, 220, 243)"
    );

    const themeSelect = page.getByRole("combobox", { name: "主题" });
    await themeSelect.click();
    const selectedTheme = page.getByRole("option", { name: "浅色" });
    await expect(selectedTheme).toHaveCSS(
      "background-color",
      "rgb(229, 220, 243)"
    );
    const selectedThemeShadow = await selectedTheme.evaluate(
      (element) => getComputedStyle(element).boxShadow
    );
    expect(selectedThemeShadow).toContain("rgb(103, 80, 164)");

    await selectedTheme.click();
    await page.getByRole("button", { name: "LLM", exact: true }).click();
    const ollamaPreset = page.getByRole("button", { name: /Ollama/ });
    await ollamaPreset.click();
    await expect(ollamaPreset).toHaveAttribute("aria-pressed", "true");
    await expect(ollamaPreset).toHaveCSS(
      "background-color",
      "rgb(229, 220, 243)"
    );
    await expect(ollamaPreset).toHaveCSS(
      "border-color",
      "rgb(116, 88, 168)"
    );
    await expect
      .poll(() => ollamaPreset.evaluate((element) => getComputedStyle(element).boxShadow))
      .toContain("rgb(103, 80, 164)");
  });

  test("aligns the AI output language control with LLM text fields", async ({ page }) => {
    await mockLibraryApi(page);
    await page.goto("/");
    await page.getByRole("button", { name: "设置中心" }).click();
    await page.getByRole("button", { name: "LLM" }).click();

    const endpointBox = await page
      .getByRole("textbox", { name: "Endpoint", exact: true })
      .boundingBox();
    const outputLanguageBox = await page
      .getByRole("combobox", { name: /^AI 内容输出语言/ })
      .boundingBox();

    expect(endpointBox).not.toBeNull();
    expect(outputLanguageBox).not.toBeNull();
    expect(Math.abs(endpointBox!.y - outputLanguageBox!.y)).toBeLessThanOrEqual(1);
    expect(Math.abs(endpointBox!.height - outputLanguageBox!.height)).toBeLessThanOrEqual(1);
  });

  test("reduces motion when requested", async ({ page }) => {
    await mockLibraryApi(page);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.goto("/");

    const motion = await page.locator(".settings-nav").evaluate((element) => {
      const style = window.getComputedStyle(element);
      const durationInSeconds = style.transitionDuration
        .split(",")
        .map((value) => {
          const duration = Number.parseFloat(value);
          return value.trim().endsWith("ms") ? duration / 1000 : duration;
        });

      return Math.max(...durationInSeconds);
    });

    expect(motion).toBeLessThanOrEqual(0.001);
  });

  test("closes an open playback-speed control when tabbing away", async ({ page }) => {
    await mockLibraryApi(page);
    await page.goto("/");
    await page.getByRole("button", { name: "播放 测试音频 1" }).click();

    const playbackRate = page.getByRole("button", { name: "打开播放速度控制" });
    await playbackRate.click();

    const speedDialog = page.getByRole("dialog", { name: "播放速度" });
    await expect(speedDialog).toBeVisible();
    await page.getByRole("radio", { name: "2x" }).focus();
    await page.getByRole("radio", { name: "2x" }).press("Tab");
    await expect(speedDialog).toBeHidden();
  });

  test("labels playback controls and supports reversible muting", async ({
    page
  }) => {
    await mockLibraryApi(page);
    await page.goto("/");
    await page.getByRole("button", { name: "播放 测试音频 1" }).click();

    await expect(
      page.getByRole("group", { name: "播放器控制" })
    ).toBeVisible();
    await expect(
      page.getByRole("slider", { name: "播放进度" })
    ).toHaveAttribute(
      "aria-valuetext",
      /已播放 \d+:\d{2}，总时长 \d+:\d{2}/
    );

    await page.getByRole("button", { name: "打开音量控制" }).click();
    const volume = page.getByRole("slider", { name: "音量" });
    await expect(volume).toHaveValue("1");
    await page.getByRole("button", { name: "静音" }).click();
    await expect(volume).toHaveValue("0");
    await page.getByRole("button", { name: "取消静音" }).click();
    await expect(volume).toHaveValue("1");
  });

  test("manages focus while opening and closing the playback queue", async ({
    page
  }) => {
    await mockLibraryApi(page);
    await page.goto("/");

    await page.getByRole("button", { name: "播放 测试音频 1" }).click();

    const openQueue = page.getByRole("button", { name: "打开播放队列" });
    await openQueue.click();

    const currentQueueItem = page.locator(
      '#player-queue-popover [aria-current="true"]'
    );
    await expect(currentQueueItem).toBeFocused();

    await currentQueueItem.press("Escape");

    const restoredTrigger = page.getByRole("button", { name: "打开播放队列" });
    await expect(restoredTrigger).toBeFocused();
    await expect(page.getByRole("dialog", { name: "播放队列" })).toBeHidden();

    await restoredTrigger.click();
    await expect(currentQueueItem).toBeFocused();

    const firstQueueControl = page.getByRole("button", {
      name: "清空播放队列"
    });
    await firstQueueControl.focus();
    await firstQueueControl.press("Shift+Tab");

    await expect(page.getByRole("dialog", { name: "播放队列" })).toBeHidden();
    await expect(page.getByRole("button", { name: "打开播放队列" })).toBeFocused();

    await page.getByRole("button", { name: "打开播放队列" }).click();

    const lastQueueControl = page
      .getByRole("button", { name: /从队列移除/ })
      .last();
    await lastQueueControl.focus();
    await lastQueueControl.press("Tab");

    await expect(page.getByRole("dialog", { name: "播放队列" })).toBeHidden();
  });

  test("reorders the playback queue without changing the playing item", async ({
    page
  }) => {
    await mockLibraryApi(page);
    await page.goto("/");

    await page.getByRole("button", { name: "播放 测试音频 1" }).click();
    await page.getByRole("button", { name: "打开播放队列" }).click();

    const queueTitles = page.locator("#player-queue-popover .queue-title");
    await expect(queueTitles).toHaveText(["测试音频 1", "测试音频 2"]);
    const currentQueueItem = page.locator(
      '#player-queue-popover .queue-row-main[aria-current="true"]'
    );
    const playingTitle = await currentQueueItem.locator(".queue-title").innerText();

    const firstHandle = page.getByRole("button", {
      name: "调整 测试音频 1 的队列顺序"
    });
    await firstHandle.focus();
    await firstHandle.press("ArrowDown");

    await expect(queueTitles).toHaveText(["测试音频 2", "测试音频 1"]);
    await expect(currentQueueItem).toContainText(playingTitle);

    const movedHandle = page.getByRole("button", {
      name: "调整 测试音频 1 的队列顺序"
    });
    const firstRow = page.locator("#player-queue-popover .queue-row").first();
    const dataTransfer = await page.evaluateHandle(() => new DataTransfer());

    await movedHandle.dispatchEvent("dragstart", { dataTransfer });
    await firstRow.dispatchEvent("dragover", { dataTransfer });
    await firstRow.dispatchEvent("drop", { dataTransfer });
    await movedHandle.dispatchEvent("dragend", { dataTransfer });

    await expect(queueTitles).toHaveText(["测试音频 1", "测试音频 2"]);
  });
});
