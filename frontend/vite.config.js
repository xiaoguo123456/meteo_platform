import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
export default defineConfig({
    plugins: [react()],
    css: {
        postcss: {},
    },
    server: {
        port: 5173,
        proxy: {
            "/api": "http://localhost:8000",
            "/spot-price": "http://localhost:8000",
            "/spot-rules": "http://localhost:8000",
            "/vpp-storage": "http://localhost:8000",
            "/trading-briefing": "http://localhost:8000",
            "/sitemap.xml": "http://localhost:8000",
        },
    },
});
