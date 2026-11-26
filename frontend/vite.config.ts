import vinext from "vinext";
import { defineConfig } from "vite";
import { sites } from "./build/sites-vite-plugin";

export default defineConfig({
  server: {
    host: "0.0.0.0",
    port: 3000,
  },

  plugins: [
    vinext(),
    sites(),
  ],
});
