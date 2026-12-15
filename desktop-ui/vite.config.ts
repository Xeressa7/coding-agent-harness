import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Electron loads the built files from disk, so paths must be relative.
export default defineConfig({ base: "./", plugins: [react()], build: { outDir: "dist" } });
