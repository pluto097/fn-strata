#!/usr/bin/env node
/**
 * Strata for fnOS — 统一网关适配器（gateway shim）
 *
 * fnOS 统一网关把 /app/fn-strata/* 的请求转发到本应用的 Unix Socket
 * （${TRIM_APPDEST}/app.sock），但 Strata 官方 UI 以根路径设计
 * （/assets/*、/api/*、/icons/*）。本适配器做三件事，使官方 UI
 * 零源码修改地运行在网关前缀之下：
 *
 *   1. 剥掉 /app/fn-strata 前缀，把请求反代到 App Host（127.0.0.1:8791）；
 *   2. 对 text/html 响应注入两行运行时配置：
 *        window.__STRATA_HOST__ = '/app/fn-strata'
 *      （官方 UI 的 src/lib/client.ts 原生支持该基址变量），以及一个
 *      fetch/EventSource/URL 前缀补丁，覆盖散落的根绝对路径调用；
 *   3. 其余响应（JS/CSS/图片/SSE/上传）原样流式直通，不缓冲。
 *
 * 零第三方依赖，仅用 Node 内置模块；由随包 Node 运行（cmd/main 启动）。
 *
 * 用法：
 *   node gateway.mjs                          # Unix socket（fnOS 网关）
 *   node gateway.mjs --tcp 18792 --target 127.0.0.1:8791   # 本地冒烟测试
 *
 * 配置（命令行 > 环境变量 > 默认值）：
 *   --socket / GATEWAY_SOCKET   Unix socket 路径（默认 ${TRIM_APPDEST}/app.sock）
 *   --tcp    PORT               改为 TCP 监听（仅本地测试用）
 *   --target HOST:PORT / STRATA_PORT  上游 App Host（默认 127.0.0.1:${STRATA_PORT:-8791}）
 *   --prefix / GATEWAY_PREFIX   网关前缀（默认 /app/fn-strata，与 app/ui/config 一致）
 */
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';

// --------------------------------------------------------------------------
// 配置解析
// --------------------------------------------------------------------------

function parseArgs(argv) {
  const opts = {};
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--tcp') opts.tcp = Number(argv[++i]);
    else if (a === '--socket') opts.socket = argv[++i];
    else if (a === '--target') opts.target = argv[++i];
    else if (a === '--prefix') opts.prefix = argv[++i];
  }
  return opts;
}

const args = parseArgs(process.argv.slice(2));

const PREFIX = String(args.prefix || process.env.GATEWAY_PREFIX || '/app/fn-strata')
  .replace(/\/+$/, '');
if (!/^\/[A-Za-z0-9_\-/.]*$/.test(PREFIX) || PREFIX.includes('//')) {
  console.error(`[strata-gateway] invalid prefix: ${PREFIX}`);
  process.exit(1);
}

let TARGET_HOST = '127.0.0.1';
let TARGET_PORT = Number(process.env.STRATA_PORT || 8791);
if (args.target) {
  const m = /^([^:]+):(\d+)$/.exec(args.target);
  if (!m) {
    console.error(`[strata-gateway] invalid --target: ${args.target}`);
    process.exit(1);
  }
  TARGET_HOST = m[1];
  TARGET_PORT = Number(m[2]);
}

const LOG = process.env.STRATA_SHIM_LOG === '1';
function log(msg) {
  if (LOG) console.error(`[strata-gateway ${new Date().toISOString()}] ${msg}`);
}

// --------------------------------------------------------------------------
// HTML 注入：官方 UI 基址 + 根绝对路径补丁
// --------------------------------------------------------------------------
// 注意：PREFIX 已通过 URL 安全字符校验，可安全内插进脚本字符串。

const ADAPTER =
  `<script>window.__STRATA_HOST__="${PREFIX}";(function(){` +
  `var P="${PREFIX}";` +
  `function fixPath(p){if(p.slice(0,5)==="/api/"||p.slice(0,7)==="/icons/"||p.slice(0,8)==="/assets/")return P+p;return p;}` +
  `function fixUrl(u){if(typeof u!=="string")return u;` +
  `if(u.charAt(0)==="/")return fixPath(u);` +
  `try{var x=new URL(u,location.href);if(x.origin===location.origin){var p=fixPath(x.pathname);if(p!==x.pathname){x.pathname=p;return x.toString();}}}catch(e){}` +
  `return u;}` +
  `function strataToken(){var m=document.querySelector('meta[name="strata-token"]');return m?(m.getAttribute("content")||""):"";}` +
  `var of=window.fetch;if(of){window.fetch=function(i,init){` +
  `if(typeof i==="string")i=fixUrl(i);` +
  `else if(typeof URL==="function"&&i instanceof URL)i=fixUrl(i.href);` +
  // 官方 UI 的 needsToken() 只认根路径 /api/，网关前缀下（/app/fn-strata/api/）永不
  // 匹配、不会加 x-strata-token，导致一切变更请求 403 bad-token。这里按前缀补上。
  `var m=String((init&&init.method)||(i&&typeof i.method==="string"?i.method:"GET")).toUpperCase();` +
  `if(m!=="GET"&&m!=="HEAD"&&m!=="OPTIONS"){` +
  `var tok=strataToken();` +
  `if(tok){try{` +
  `var src=typeof i==="string"?i:((i instanceof URL)?i.href:((i&&typeof i.url==="string")?i.url:""));` +
  `var u=new URL(src,location.href);` +
  `if(u.origin===location.origin&&(u.pathname===P+"/api"||u.pathname.indexOf(P+"/api/")===0)){` +
  `var ni=Object.assign({},init);` +
  `var h=new Headers(ni.headers||(i&&i.headers));` +
  `h.set("x-strata-token",tok);ni.headers=h;init=ni;` +
  `}}catch(e){}}}` +
  `return of.call(this,i,init);};}` +
  `var oe=window.EventSource;if(oe){window.EventSource=function(u,init){return new oe(fixUrl(typeof u==="string"?u:String(u)),init);};}` +
  // 「飞牛应用设置」按钮：按需 import 官方 fnOS JS SDK（dist/vendor/trim-web-app.js，
  // @trimjs/web-app）调 openAppSetting() 打开 fnOS 的应用设置页（模型目录 / 授权目录）。
  `var stBtn=function(){if(document.getElementById("strata-fnos-settings"))return;` +
  `var b=document.createElement("button");b.id="strata-fnos-settings";b.type="button";b.textContent="飞牛应用设置";` +
  `b.title="在 fnOS 应用设置中设置模型目录、授权目录";` +
  `b.style.cssText="position:fixed;right:12px;bottom:12px;z-index:2147483000;padding:6px 12px;border-radius:999px;border:1px solid rgba(127,127,127,.5);background:rgba(22,26,29,.85);color:#eef1f3;font-size:12px;line-height:1.4;cursor:pointer;opacity:.85";` +
  `b.onmouseenter=function(){b.style.opacity="1";};b.onmouseleave=function(){b.style.opacity=".85";};` +
  `b.onclick=function(){b.disabled=true;b.textContent="正在打开…";` +
  `import("./vendor/trim-web-app.js").then(function(m){return new m.TrimApp().openAppSetting();})` +
  `.then(function(){b.disabled=false;b.textContent="飞牛应用设置";})` +
  `.catch(function(e){b.disabled=false;b.textContent="飞牛应用设置";alert("无法打开 fnOS 应用设置："+(e&&e.message||e));});};` +
  `document.body.appendChild(b);};` +
  `if(document.readyState==="loading")document.addEventListener("DOMContentLoaded",stBtn);else stBtn();` +
  `})();</script>`;

function injectAdapter(html) {
  const i = html.lastIndexOf('</head>');
  if (i >= 0) return html.slice(0, i) + ADAPTER + html.slice(i);
  const j = html.indexOf('<body');
  if (j >= 0) return html.slice(0, j) + ADAPTER + html.slice(j);
  return ADAPTER + html;
}

function decompress(buf, encoding) {
  const enc = String(encoding || '').toLowerCase();
  if (!enc) return buf;
  if (enc === 'gzip' || enc === 'x-gzip') return zlib.gunzipSync(buf);
  if (enc === 'deflate') return zlib.inflateSync(buf);
  if (enc === 'br') return zlib.brotliDecompressSync(buf);
  return null; // 未知编码：放弃注入，原样直通
}

// --------------------------------------------------------------------------
// 反向代理
// --------------------------------------------------------------------------

const HOP_HEADERS = new Set([
  'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization',
  'te', 'trailer', 'transfer-encoding', 'upgrade',
]);

const upstreamAgent = new http.Agent({ keepAlive: true, keepAliveMsecs: 30_000 });

function stripPrefix(pathname) {
  if (pathname === PREFIX) return '/';
  if (pathname.startsWith(PREFIX + '/')) return pathname.slice(PREFIX.length) || '/';
  return null;
}

const server = http.createServer((req, res) => {
  try {
    const q = req.url.indexOf('?');
    const pathname = q === -1 ? req.url : req.url.slice(0, q);
    const search = q === -1 ? '' : req.url.slice(q);
    // fnOS 桌面入口 url 不带尾斜杠（/app/fn-strata）。UI 以 --base=./ 构建，
    // 相对资源（./assets/*）在 /app/fn-strata（无斜杠）下会以 /app/ 为基准解析
    // → 前缀外 404 → 黑屏。精确匹配前缀时 302 到带斜杠的目录形式。
    if (pathname === PREFIX) {
      res.writeHead(302, { location: PREFIX + '/' + search });
      res.end();
      return;
    }
    const stripped = stripPrefix(pathname);
    // 网关只会转发前缀下的请求；本地 TCP 模式下允许无前缀直达（便于调试）。
    const targetPath = stripped === null ? req.url : stripped + search;

    const headers = { ...req.headers };
    for (const h of HOP_HEADERS) delete headers[h];
    // 不带 Origin 的请求（导航/资源加载）剥掉 sec-fetch-site：fnOS 桌面与网关
    // 可能不同源/不同端口，浏览器会发 cross-site/same-site，使 host 的
    // mayHaveToken() 返回 false、不注入 token meta（UI 于是读不到 x-strata-token，
    // 一切 /api 变更 403）。剥掉后 mayHaveToken 必为 true。带 Origin 的 API 变更
    // 请求保留全部头——CSRF 防护（bad-origin/bad-site）不变，token 由 ADAPTER 补。
    if (req.headers.origin === undefined) delete headers['sec-fetch-site'];
    // Host 头策略：带 Origin 的请求（UI 的 API 调用）用 Origin 的 authority 作为
    // Host，确保 App Host 的同源校验（origin == host）通过；导航请求保持原 Host。
    if (req.headers.origin) {
      try { headers.host = new URL(req.headers.origin).host; } catch { /* 保留原值 */ }
    }

    const upstream = http.request(
      {
        host: TARGET_HOST,
        port: TARGET_PORT,
        path: targetPath,
        method: req.method,
        headers,
        agent: upstreamAgent,
      },
      (ures) => {
        const isHtml = String(ures.headers['content-type'] || '').includes('text/html');
        if (!isHtml) {
          // 流式直通：SSE（/api/events）、聊天流、下载、上传全部不缓冲。
          const outHeaders = { ...ures.headers };
          for (const h of HOP_HEADERS) delete outHeaders[h];
          res.writeHead(ures.statusCode, outHeaders);
          if (req.method === 'HEAD') { res.end(); return; }
          ures.pipe(res);
          return;
        }
        // HTML：整体缓冲（index.html 很小），解压注入后再发出。
        const chunks = [];
        ures.on('data', (c) => chunks.push(c));
        ures.on('end', () => {
          const raw = Buffer.concat(chunks);
          const sendOriginal = () => {
            const outHeaders = { ...ures.headers };
            for (const h of HOP_HEADERS) delete outHeaders[h];
            res.writeHead(ures.statusCode, outHeaders);
            res.end(req.method === 'HEAD' ? undefined : raw);
          };
          let body;
          try {
            body = decompress(raw, ures.headers['content-encoding']);
          } catch (e) {
            log(`decompress failed: ${e.message}`);
            sendOriginal();
            return;
          }
          if (body === null) { sendOriginal(); return; } // 未知 content-encoding
          let html;
          try {
            html = injectAdapter(body.toString('utf8'));
          } catch (e) {
            log(`inject failed: ${e.message}`);
            sendOriginal();
            return;
          }
          const out = Buffer.from(html, 'utf8');
          const outHeaders = { ...ures.headers };
          for (const h of HOP_HEADERS) delete outHeaders[h];
          delete outHeaders['content-encoding'];
          delete outHeaders['content-length'];
          outHeaders['content-length'] = String(out.length);
          res.writeHead(ures.statusCode, outHeaders);
          res.end(req.method === 'HEAD' ? undefined : out);
        });
        ures.on('error', (e) => {
          log(`upstream response error: ${e.message}`);
          res.destroy();
        });
      },
    );

    upstream.on('error', (e) => {
      log(`upstream error: ${e.message}`);
      if (!res.headersSent) {
        res.writeHead(502, { 'content-type': 'application/json; charset=utf-8' });
      }
      res.end(JSON.stringify({ error: `strata-gateway: App Host 不可用（${e.message}）` }));
    });
    // 客户端断开：立即终止上游请求（避免泄漏连接/半开 SSE）。
    res.on('close', () => upstream.destroy());
    if (req.method === 'HEAD') upstream.end();
    else req.pipe(upstream);
  } catch (e) {
    log(`handler error: ${e.stack || e}`);
    if (!res.headersSent) res.writeHead(500, { 'content-type': 'text/plain' });
    res.end('strata-gateway internal error');
  }
});

// 大文件上传（引擎导入等）与长连接不应受默认 300s 请求超时限制。
server.requestTimeout = 0;
server.headersTimeout = 65_000;

// --------------------------------------------------------------------------
// 监听与退出
// --------------------------------------------------------------------------

function listen() {
  if (args.tcp) {
    server.listen(args.tcp, '127.0.0.1', () => {
      log(`listening tcp://127.0.0.1:${args.tcp} prefix=${PREFIX} -> ${TARGET_HOST}:${TARGET_PORT}`);
    });
    return;
  }
  const sockPath = args.socket
    || process.env.GATEWAY_SOCKET
    || path.join(process.env.TRIM_APPDEST || '/tmp', 'app.sock');
  try { fs.unlinkSync(sockPath); } catch { /* 不存在 */ }
  server.listen(sockPath, () => {
    try { fs.chmodSync(sockPath, 0o666); } catch (e) { log(`chmod failed: ${e.message}`); }
    log(`listening unix:${sockPath} prefix=${PREFIX} -> ${TARGET_HOST}:${TARGET_PORT}`);
  });
}

let shuttingDown = false;
function shutdown(code) {
  if (shuttingDown) return;
  shuttingDown = true;
  server.close(() => process.exit(code));
  if (!args.tcp) {
    try { fs.unlinkSync(args.socket || process.env.GATEWAY_SOCKET || path.join(process.env.TRIM_APPDEST || '/tmp', 'app.sock')); } catch { /* ignore */ }
  }
  // 兜底：2s 内未退则强制结束。
  setTimeout(() => process.exit(code), 2000).unref();
}
process.on('SIGTERM', () => shutdown(0));
process.on('SIGINT', () => shutdown(0));
// 单个坏请求不应拖垮代理。
process.on('uncaughtException', (e) => log(`uncaught: ${e.stack || e}`));

listen();