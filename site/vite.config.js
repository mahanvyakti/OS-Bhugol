import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const tileProxy = {
  "/OS-Bhugol/__tiles/osm": {
    target: "https://tile.openstreetmap.org",
    changeOrigin: true,
    rewrite: (p) => p.replace(/^\/OS-Bhugol\/__tiles\/osm/, ""),
    headers: { "User-Agent": "OS-Bhugol-MapViewer/1.0 (https://github.com/mahanvyakti/OS-Bhugol)" }
  },
  "/OS-Bhugol/__tiles/sat": {
    target: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile",
    changeOrigin: true,
    rewrite: (p) => p.replace(/^\/OS-Bhugol\/__tiles\/sat/, "")
  },
  "/OS-Bhugol/__tiles/gray-dark-ref": {
    target: "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Reference/MapServer/tile",
    changeOrigin: true,
    rewrite: (p) => p.replace(/^\/OS-Bhugol\/__tiles\/gray-dark-ref/, "")
  },
  "/OS-Bhugol/__tiles/gray-light-ref": {
    target: "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Light_Gray_Reference/MapServer/tile",
    changeOrigin: true,
    rewrite: (p) => p.replace(/^\/OS-Bhugol\/__tiles\/gray-light-ref/, "")
  },
  "/OS-Bhugol/__tiles/gray-dark": {
    target: "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile",
    changeOrigin: true,
    rewrite: (p) => p.replace(/^\/OS-Bhugol\/__tiles\/gray-dark/, "")
  },
  "/OS-Bhugol/__tiles/gray-light": {
    target: "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Light_Gray_Base/MapServer/tile",
    changeOrigin: true,
    rewrite: (p) => p.replace(/^\/OS-Bhugol\/__tiles\/gray-light/, "")
  }
};

export default defineConfig({
  plugins: [react()],
  base: "/OS-Bhugol/",
  server: { proxy: tileProxy },
  preview: { proxy: tileProxy }
});
