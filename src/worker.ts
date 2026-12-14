/**
 * Cloudflare Worker：
 *  - 静态页面由 Cloudflare 静态资源托管（命中资源时不会进入这里的代码）
 *  - 其余请求进入本 Worker，其中 /api/* 反向代理到本机 OpenCode 服务
 *
 * 上游（OCW_UPSTREAM）是 cloudflared 隧道地址，形如 https://xxx.trycloudflare.com。
 * 隧道重启后地址会变，需要重新部署一次（见 deploy/publish-worker.ps1）。
 */

type AssetsBinding = { fetch: (request: Request) => Promise<Response> };

type Env = {
  ASSETS: AssetsBinding;
  OCW_UPSTREAM?: string;
};

/** 不能原样透传的逐跳头 + 由 Cloudflare 侧决定的头 */
const DROP_REQUEST_HEADERS = new Set([
  "host",
  "connection",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "te",
  "trailer",
  "transfer-encoding",
  "upgrade",
  "cf-connecting-ip",
  "cf-ipcountry",
  "cf-ray",
  "cf-visitor",
  "cf-ew-via",
  "cdn-loop",
  "x-forwarded-for",
  "x-forwarded-proto",
  "x-real-ip",
]);

/** 响应侧需要丢掉的头：body 已被运行时解压，长度/编码交给 Cloudflare 重新决定 */
const DROP_RESPONSE_HEADERS = new Set([
  "content-encoding",
  "content-length",
  "transfer-encoding",
  "connection",
  "keep-alive",
]);

function json(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "content-type": "application/json; charset=utf-8",
      "cache-control": "no-store",
    },
  });
}

export default {
  async fetch(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    const url = new URL(request.url);
    const upstream = (env.OCW_UPSTREAM || "").trim().replace(/\/+$/, "");

    // 自检接口：不经过本机，用来确认 Worker 是否配好了上游
    if (url.pathname === "/__ocw") {
      let host = "";
      try {
        host = upstream ? new URL(upstream).host : "";
      } catch {
        host = "";
      }
      return json({ worker: "flat-frog-e78f", configured: !!upstream, upstreamHost: host });
    }

    // 非接口请求：交给静态资源（页面、图标、字体）
    if (!url.pathname.startsWith("/api/")) {
      const res = await env.ASSETS.fetch(request);
      if (res.status !== 404) return res;
      return json({ error: "Not Found", path: url.pathname }, 404);
    }

    if (!upstream) {
      return json(
        {
          error:
            "未配置本机服务地址：请先启动隧道，再用 deploy/publish-worker.ps1 重新部署 Worker。",
        },
        503,
      );
    }

    const headers = new Headers();
    for (const [key, value] of request.headers) {
      if (!DROP_REQUEST_HEADERS.has(key.toLowerCase())) headers.set(key, value);
    }
    headers.set("x-forwarded-host", url.host);
    headers.set("x-forwarded-proto", url.protocol.replace(":", ""));

    const init: RequestInit & { duplex?: "half" } = {
      method: request.method,
      headers,
      redirect: "manual",
    };
    if (request.method !== "GET" && request.method !== "HEAD" && request.body) {
      init.body = request.body;
      init.duplex = "half";
    }

    let res: Response;
    try {
      res = await fetch(upstream + url.pathname + url.search, init);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      return json(
        {
          error:
            "无法连接本机服务（隧道可能已断开或电脑已关机）：" + msg,
        },
        502,
      );
    }

    const outHeaders = new Headers();
    for (const [key, value] of res.headers) {
      if (!DROP_RESPONSE_HEADERS.has(key.toLowerCase())) outHeaders.append(key, value);
    }
    outHeaders.set("x-ocw-proxy", "worker");

    return new Response(res.body, {
      status: res.status,
      statusText: res.statusText,
      headers: outHeaders,
    });
  },
} satisfies ExportedHandler<Env>;
