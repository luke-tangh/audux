import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import { api } from "./api";
import { DialogProvider } from "./components/dialog/UnifiedDialog";
import StartupScreen from "./components/StartupScreen";
import { initializeLitePreferences } from "./preferences";
import { BROWSER_LITE_MODE } from "./runtime";
import { ThemeProvider } from "./theme";
import { LocaleProvider } from "./i18n/LocaleProvider";
import i18n, { resolveLanguage, storedLanguagePreference } from "./i18n";
import "./styles/index.css";

const root = ReactDOM.createRoot(document.getElementById("root")!);

async function start() {
  if (BROWSER_LITE_MODE) {
    root.render(<StartupScreen state="starting" onRetry={start} />);
    try {
      // Load before mounting effects that persist the initial player and sidebar state.
      initializeLitePreferences(await api.litePreferences(), api.saveLitePreferences);
      await i18n.changeLanguage(resolveLanguage(storedLanguagePreference()));
    } catch (error) {
      root.render(<StartupScreen state="error" error={String(error)} onRetry={start} />);
      return;
    }
  }

  root.render(
    <React.StrictMode>
      <LocaleProvider>
        <ThemeProvider>
          <DialogProvider>
            <App />
          </DialogProvider>
        </ThemeProvider>
      </LocaleProvider>
    </React.StrictMode>
  );
}

void start();
