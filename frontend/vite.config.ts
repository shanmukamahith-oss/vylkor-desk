import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwind from "@tailwindcss/vite";

const worklet = readFileSync(new URL("./public/vylkor-audio.js", import.meta.url));
const workletVersion = createHash("sha256").update(worklet).digest("hex").slice(0, 16);

export default defineConfig({
  define: { __VYLKOR_WORKLET_URL__: JSON.stringify("/vylkor-audio.js?v=" + workletVersion) },
  plugins: [react(), tailwind()],
  server: {
    proxy: {
      "/api": "http://127.0.0.1:8080",
      "/ws": { target: "ws://127.0.0.1:8080", ws: true },
    },
  },
});
