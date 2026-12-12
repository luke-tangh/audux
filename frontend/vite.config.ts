import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],

  build: {
    outDir: "dist-lite",
    rolldownOptions: {
      output: {
        codeSplitting: {
          groups: [
            {
              name: "frontend-framework",
              test: /node_modules[\\/](?:i18next|react|react-dom|react-i18next|scheduler|use-sync-external-store)[\\/]/
            }
          ]
        }
      }
    }
  },

  clearScreen: false,

  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true
  }
});
