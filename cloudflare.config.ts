import { bindings, defineConfig } from "cf/config";
import * as entrypoint from "./src/worker.ts" with { type: "cf-worker" };

// Worker 只做两件事：
//  1. 托管 web/ 构建出来的静态页面（Cloudflare 边缘直接返回，不再经过本机）
//  2. 把 /api/* 反向代理到本机的 OpenCode 服务（经由 cloudflared 隧道）
//
// 上游地址每次启动隧道都会变，部署时用环境变量传入：
//   $env:OCW_UPSTREAM = "https://xxxx.trycloudflare.com"; cf deploy
export default defineConfig({
  worker: {
    name: "flat-frog-e78f",
    compatibilityDate: "2026-12-08",
    entrypoint,
    env: {
      OCW_UPSTREAM: bindings.text(process.env.OCW_UPSTREAM ?? ""),
    },
  },
});
