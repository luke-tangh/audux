import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import { LocaleProvider } from "../../i18n/LocaleProvider";
import UpdatesSettingsTab from "./UpdatesSettingsTab";

vi.mock("../../runtime", () => ({ BROWSER_LITE_MODE: false }));

it("provides manual downloads without calling Lite endpoints on the Vite dev server", () => {
  render(<LocaleProvider><UpdatesSettingsTab /></LocaleProvider>);
  expect(screen.getByRole("link", { name: /官方下载页|official downloads/ }))
    .toHaveAttribute("href", "https://github.com/luke-tangh/audux/releases/latest");
  expect(screen.getByText(/SHA256SUMS/)).toBeInTheDocument();
  expect(screen.getByText(/Ctrl\+C/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /检查更新|Check for updates/ })).toBeNull();
});
