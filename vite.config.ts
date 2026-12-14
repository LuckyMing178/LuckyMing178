import { cloudflare } from "@cloudflare/vite-plugin";
import { defineConfig } from "vite-plus";

// 前端是单文件 web/index.html（由 server.py 直接读取），这里不做任何打包改写：
//  - publicDir 指向 web/，构建时原样复制到产物里，页面字节与本地完全一致
//  - 只额外打包 Worker 入口（src/worker.ts），负责把 /api/* 反代到本机
export default defineConfig({
  plugins: [cloudflare()],
  publicDir: "web",
  build: {
    rollupOptions: {
      input: "src/site-entry.ts",
    },
  },
});
