import { existsSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { brotliCompressSync, constants as zlibConstants, gzipSync } from "node:zlib";
import path from "node:path";
import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";

// 开发代理默认指向本机隧道（.local-artifacts/devserver/ssh_tunnel.py 把 127.0.0.1:7894
// 映射到服务器上的隔离 dev 后端）；可用 ANIPLAYER_BACKEND 环境变量覆盖。
const backend = process.env.ANIPLAYER_BACKEND || "http://127.0.0.1:7894";

// 构建后为 assets/ 下带内容哈希的静态资源 生成 brotli/gzip 预压缩副本，
// 后端按 Accept-Encoding 直接回源文件，跳过每请求的即时压缩。
function precompressAssets(): Plugin {
  return {
    name: "aniplayer-precompress-assets",
    apply: "build",
    closeBundle() {
      const dir = path.resolve(process.cwd(), "../frontend-dist/assets");
      let entries: string[];
      try {
        entries = readdirSync(dir);
      } catch {
        return;
      }
      for (const name of entries) {
        if (!/\.(js|css|json|svg|wasm)$/.test(name)) continue;
        const full = path.join(dir, name);
        const data = readFileSync(full);
        if (data.length < 1024) continue;
        const codecBinary = name.endsWith(".wasm");
        writeFileSync(`${full}.br`, brotliCompressSync(data, { params: { [zlibConstants.BROTLI_PARAM_QUALITY]: codecBinary ? 5 : 11 } }));
        writeFileSync(`${full}.gz`, gzipSync(data, { level: codecBinary ? 6 : 9 }));
      }
    },
  };
}

// Check only known assets. Never enumerate a user's font uploads in a public build.
const fontAssets = [
  "Deng.ttf", "msyh.ttc", "ui/ChildFunSans.ttf", "ui/Xiaolai-Regular.ttf", "ui/Yozai-Regular.ttf",
  ...["dengxian", "yahei", "childfun", "xiaolai", "yozai"].map((id) => `ui/previews/${id}.woff2`),
].filter((name) => existsSync(path.resolve(process.cwd(), "../static/fonts", name)))
  .map((name) => `/static/fonts/${name}`);

export default defineConfig({
  plugins: [react(), precompressAssets()],
  define: { __ANIPLAYER_FONT_ASSETS__: JSON.stringify(fontAssets) },
  build: {
    outDir: "../frontend-dist",
    emptyOutDir: true,
    // VULN-008: maps are a recon gift when served publicly; opt in explicitly.
    sourcemap: process.env.VITE_SOURCEMAPS === "1",
    manifest: true,
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes("hls.light")) return "player-lite";
          if (id.includes("hls.js")) return "player";
          if (id.includes("@tanstack/react-query")) return "query";
          if (id.includes("react") || id.includes("scheduler")) return "react";
          return undefined;
        },
      },
    },
  },
  server: {
    proxy: {
      "/api": backend,
      "/health": backend,
      "/static": backend,
    },
  },
});
