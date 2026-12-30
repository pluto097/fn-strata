#!/usr/bin/env node
/**
 * Strata for fnOS — 统一网关适配器（gateway shim）
 *
 * fnOS 统一网关把 /app/com.pluto097.strata/* 的请求转发到本应用的 Unix Socket
 * （${TRIM_APPDEST}/app.sock），但 Strata 官方 UI 以根路径设计
 * （/assets/*、/api/*、/icons/*）。本适配器做三件事，使官方 UI
 * 零源码修改地运行在网关前缀之下：
 *
 *   1. 剥掉 /app/com.pluto097.strata 前缀，把请求反代到 App Host（127.0.0.1:8791）；
 *   2. 对 text/html 响应注入两行运行时配置：
 *        window.__STRATA_HOST__ = '/app/com.pluto097.strata'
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
 *   --prefix / GATEWAY_PREFIX   网关前缀（默认 /app/com.pluto097.strata，与 app/ui/config 一致）
 */
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';
import { spawn } from 'node:child_process';
import os from 'node:os';
import crypto from 'node:crypto';
import { Writable, Readable } from 'node:stream';
import { pipeline } from 'node:stream/promises';
import { fileURLToPath } from 'node:url';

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

const PREFIX = String(args.prefix || process.env.GATEWAY_PREFIX || '/app/com.pluto097.strata')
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
  `<script>window.__FNOS_PREFIX__="${PREFIX}";window.__STRATA_HOST__="${PREFIX}";(function(){` +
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
  // 官方 UI 的 needsToken() 只认根路径 /api/，网关前缀下（/app/com.pluto097.strata/api/）永不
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
  `})();</script>`;

// fnOS 应用内面板脚本（「更多」菜单条目：应用更新 + 存储迁移）。仅网关注入；
// 8791 端口入口不经过 shim，自然没有（widget.js 缺失时脚本 404，无副作用）。
const WIDGET_TAG = `<script src="${PREFIX}/__fnos/widget.js" defer></script>`;

// fnOS 文件选择器桥（pick.js 定义 window.__FNOS_PICK_DIR__）。非 defer：ADAPTER
// 之后立即执行，先于 module bundle；UI 只在用户点击时调用，时序安全。
const PICK_TAG = `<script src="${PREFIX}/__fnos/pick.js"></script>`;

function injectAdapter(html) {
  const i = html.lastIndexOf('</head>');
  if (i >= 0) return html.slice(0, i) + ADAPTER + PICK_TAG + WIDGET_TAG + html.slice(i);
  const j = html.indexOf('<body');
  if (j >= 0) return html.slice(0, j) + ADAPTER + PICK_TAG + WIDGET_TAG + html.slice(j);
  return ADAPTER + PICK_TAG + WIDGET_TAG + html;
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
// fnOS 面板：/app/com.pluto097.strata/__fnos/* —— 应用内更新 + 存储迁移
// --------------------------------------------------------------------------
// 路由（除 widget.js/sdk.js 外全部 JSON）：
//   GET  /__fnos/update            检查新 fpk（本仓库 Release feed，6 小时缓存）
//   POST /__fnos/update/download   下载新 fpk 到所选下载目录（异步，202）
//   GET  /__fnos/update/status     下载进度 / sha256 校验结果
//   POST /__fnos/update/install    legacy：v8 新面板不再调用，仅旧 widget 升级过渡
//   POST /__fnos/update/source     设置/重置自定义更新源（镜像站，默认 github.com）
//   POST /__fnos/update/download-dir 更新安装包下载目录（首次下载时选，存储位置里可改）
//   GET  /__fnos/storage           当前存储目录 + host 生效模型目录 + 迁移进度
//   POST /__fnos/storage           写存储键到 strata.env（可选：切换 host 模型目录 / 重启）
//   POST /__fnos/storage/migrate   旧存储根迁移到新根（异步，202）
//   GET  /__fnos/widget.js         面板脚本（ADAPTER 注入官方 UI）
//   GET  /__fnos/sdk.js            @trimjs/web-app（build.py 内置；目录选择器授权）
//   GET  /__fnos/pick.js           文件选择器桥（window.__FNOS_PICK_DIR__，UI 选夹入口）
//   GET  /__fnos/ls?dir=<绝对路径> 列 NAS 目录（聊天「添加文件夹」附件）
//   GET  /__fnos/read?file=<绝对路径> 读 NAS 单个文件（聊天附件，原始字节）
//
// 更新源（fpk 更新 feed）默认 github.com；可在应用内「更新源」改（写
// $TRIM_PKGETC/update-source.json），部署级可用 STRATA_FNOS_UPDATE_FEED 覆盖。
// 注意别用 STRATA_UPDATE_FEED：上游 host 的 Control 运行时把它当官方
// Control/引擎 feed 的 --feed（control-runtime.mjs），会互相污染。

const SHIM_DIR = path.dirname(fileURLToPath(import.meta.url));
const WIDGET_FILE = path.join(SHIM_DIR, 'widget.js');
const PICK_FILE = path.join(SHIM_DIR, 'pick.js');
const SDK_FILE = path.join(SHIM_DIR, 'vendor', 'trim-sdk.js');

const PKGTMP = process.env.TRIM_PKGTMP || path.join(os.tmpdir(), 'com-pluto097-strata-fnos');
const PKGVAR = process.env.TRIM_PKGVAR || PKGTMP;
const PKGETC = process.env.TRIM_PKGETC || path.join(os.tmpdir(), 'com-pluto097-strata-fnos-etc');
const UPDATE_CACHE_FILE = path.join(PKGTMP, 'update-cache.json');
const UPDATE_STATE_FILE = path.join(PKGTMP, 'update-state.json');
const MIGRATE_STATE_FILE = path.join(PKGTMP, 'migrate-state.json');
const UPDATE_LOG = path.join(PKGVAR, 'update.log');
const UPDATE_CONF_FILE = path.join(PKGETC, 'update.conf');
const ENV_FILE = path.join(PKGETC, 'strata.env');
const UPDATE_SOURCE_FILE = path.join(PKGETC, 'update-source.json');
const UPDATE_DOWNLOAD_FILE = path.join(PKGETC, 'update-download.json');
const FEED_ENV = 'STRATA_FNOS_UPDATE_FEED';
const DEFAULT_UPDATE_BASE = 'https://github.com';
const DEFAULT_FEED_URL = `${DEFAULT_UPDATE_BASE}/pluto097/fn-strata/releases/latest/download/fn-strata-update.json`;
const FEED_TTL_MS = 6 * 60 * 60 * 1000;

function json(res, code, obj) {
  const body = JSON.stringify(obj);
  res.writeHead(code, {
    'content-type': 'application/json; charset=utf-8',
    'content-length': Buffer.byteLength(body),
    'cache-control': 'no-store',
  });
  res.end(body);
}

function readJsonFile(p, fallback) {
  try { return JSON.parse(fs.readFileSync(p, 'utf8')); } catch { return fallback; }
}

function writeJsonFile(p, obj) {
  try {
    fs.mkdirSync(path.dirname(p), { recursive: true });
    const tmp = p + '.tmp';
    fs.writeFileSync(tmp, JSON.stringify(obj));
    fs.renameSync(tmp, p);
  } catch (e) { log(`writeJsonFile ${p}: ${e.message}`); }
}

// install_callback/upgrade_callback 写入：appcenter-cli 路径 + sudoers 是否就绪。
function readUpdateConf() {
  const out = { APPCENTER_CLI: '', SUDOERS_OK: '0' };
  try {
    for (const line of fs.readFileSync(UPDATE_CONF_FILE, 'utf8').split('\n')) {
      const m = /^([A-Z_]+)=(.*)$/.exec(line.trim());
      if (m) out[m[1]] = m[2];
    }
  } catch { /* 未写入（旧安装升级上来 / 回调失败）：按手动模式处理 */ }
  return out;
}

// --- 更新源（fpk 更新 feed）-----------------------------------------------
// 有效源：UI 保存的 update-source.json → STRATA_FNOS_UPDATE_FEED → 默认 GitHub。
function cleanSourceValue(v) {
  return String(v == null ? '' : v).trim();
}

function readUpdateSourceSetting() {
  let fileVal = '';
  try {
    const j = JSON.parse(fs.readFileSync(UPDATE_SOURCE_FILE, 'utf8'));
    if (j && typeof j.source === 'string') fileVal = cleanSourceValue(j.source);
  } catch { /* 无文件或损坏：回退 env/默认 */ }
  if (fileVal) return { value: fileVal, kind: 'custom' };
  const envVal = cleanSourceValue(process.env[FEED_ENV] || '');
  if (envVal) return { value: envVal, kind: 'env' };
  return { value: '', kind: 'default' };
}

function describeUpdateSource(value) {
  const v = cleanSourceValue(value);
  if (!v) {
    return { value: '', kind: 'default', isBase: true, base: DEFAULT_UPDATE_BASE,
      feedUrl: DEFAULT_FEED_URL };
  }
  let withScheme = v;
  if (!/^[a-z][a-z0-9+.-]*:\/\//i.test(withScheme)) withScheme = 'https://' + withScheme;
  let u;
  try { u = new URL(withScheme); } catch { throw new Error('更新源不是合法的 URL'); }
  if (u.protocol !== 'https:' && u.protocol !== 'http:') throw new Error('更新源只支持 http/https');
  const norm = withScheme.replace(/\/+$/, '');
  if (/\.json$/i.test(u.pathname)) {
    // 完整 feed 地址：原样使用，下载地址也由 feed 自己给出
    return { value: norm, kind: 'custom', isBase: false, base: '', feedUrl: norm };
  }
  // 镜像站/base：按 GitHub 同构路径拼 feed（也支持 https://proxy/https://github.com 前缀式）
  return { value: norm, kind: 'custom', isBase: true, base: norm,
    feedUrl: `${norm}/pluto097/fn-strata/releases/latest/download/fn-strata-update.json` };
}

function currentUpdateSource() {
  const setting = readUpdateSourceSetting();
  try {
    const src = describeUpdateSource(setting.value);
    src.kind = setting.kind;
    return src;
  } catch {
    // 配置损坏/环境变量非法：回到默认 GitHub，避免整个更新面板 500
    const src = describeUpdateSource('');
    src.invalid = setting.value;
    return src;
  }
}

// feed 里的 url（GitHub 直链）→ 镜像 base 下的同构 URL；完整 feed 源不改写。
function mirrorDownloadUrl(url, src) {
  if (typeof url !== 'string' || !url) return url;
  src = src || currentUpdateSource();
  let u;
  try { u = new URL(url, src.feedUrl); } catch { return url; }
  if (src.isBase && /^(www\.)?github\.com$/i.test(u.hostname)) {
    return src.base.replace(/\/+$/, '') + u.pathname + u.search + u.hash;
  }
  return u.toString();
}

// --- 更新安装包下载目录（首次下载时选择；可在「存储位置」里改）---
function readDownloadDir() {
  try {
    const j = JSON.parse(fs.readFileSync(UPDATE_DOWNLOAD_FILE, 'utf8'));
    const d = j && typeof j.dir === 'string' ? j.dir.trim() : '';
    return d && path.isAbsolute(d) ? d : '';
  } catch { return ''; }
}

function writeDownloadDir(dir) {
  fs.mkdirSync(PKGETC, { recursive: true });
  const tmp = UPDATE_DOWNLOAD_FILE + '.tmp';
  fs.writeFileSync(tmp, JSON.stringify({ dir }, null, 2) + '\n', 'utf8');
  fs.renameSync(tmp, UPDATE_DOWNLOAD_FILE);
}

// 「前往 Releases」按钮的地址：base 型镜像走同构路径，其余回 GitHub。
function releasesUrlFor(src) {
  const s = src || currentUpdateSource();
  if (s.isBase && s.base && s.base !== DEFAULT_UPDATE_BASE) {
    return `${s.base.replace(/\/+$/, '')}/pluto097/fn-strata/releases`;
  }
  return 'https://github.com/pluto097/fn-strata/releases';
}

function readBody(req, limit = 64 * 1024) {
  return new Promise((resolve, reject) => {
    let size = 0;
    const chunks = [];
    req.on('data', (c) => {
      size += c.length;
      if (size > limit) { reject(new Error('body too large')); req.destroy(); return; }
      chunks.push(c);
    });
    req.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')));
    req.on('error', reject);
  });
}

// semver 比较："0.2.35-4" vs "0.2.35"（无 -rev 视为 0）。>0 表示 a 更新。
function versionCmp(a, b) {
  const parse = (v) => {
    const m = /^(\d+)\.(\d+)\.(\d+)(?:-(\d+))?$/.exec(String(v || '').trim());
    return m ? { maj: +m[1], min: +m[2], pat: +m[3], rev: m[4] ? +m[4] : 0 } : null;
  };
  const pa = parse(a), pb = parse(b);
  if (!pa || !pb) return 0;
  for (const k of ['maj', 'min', 'pat', 'rev']) {
    if (pa[k] !== pb[k]) return pa[k] > pb[k] ? 1 : -1;
  }
  return 0;
}

async function fetchFeed(force) {
  const src = currentUpdateSource();
  const cache = readJsonFile(UPDATE_CACHE_FILE, null);
  const fresh = cache && cache.data && cache.feedUrl === src.feedUrl
    && (Date.now() - (cache.fetchedAt || 0)) < FEED_TTL_MS;
  if (!force && fresh) return { data: cache.data, cached: true, source: src };
  const resp = await fetch(src.feedUrl, {
    redirect: 'follow',
    headers: { accept: 'application/json', 'user-agent': 'fn-strata-fnos-gateway' },
    signal: AbortSignal.timeout(10_000),
  });
  if (!resp.ok) throw new Error(`feed HTTP ${resp.status}`);
  const data = await resp.json();
  if (!data || !data.fpk_version) throw new Error('feed missing fpk_version');
  writeJsonFile(UPDATE_CACHE_FILE, { fetchedAt: Date.now(), feedUrl: src.feedUrl, data });
  return { data, cached: false, source: src };
}

// host 每次启动随机 token：从它自己服务的 HTML 里抓（与页面 meta 同源同值）。
let _tokenCache = { at: 0, token: '' };
async function hostToken() {
  if (_tokenCache.token && Date.now() - _tokenCache.at < 60_000) return _tokenCache.token;
  const resp = await fetch(`http://${TARGET_HOST}:${TARGET_PORT}/`, { signal: AbortSignal.timeout(5_000) });
  const html = await resp.text();
  const m = /name="strata-token"\s+content="([0-9a-f]{64})"/.exec(html);
  _tokenCache = { at: Date.now(), token: m ? m[1] : '' };
  return _tokenCache.token;
}

function hostHeaders(token) {
  const h = { Origin: `http://${TARGET_HOST}:${TARGET_PORT}` };
  if (token) h['x-strata-token'] = token;
  return h;
}

// host 当前生效的模型目录（state.modelsDir 优先于 STRATA_MODELS_DIR 环境变量）。
async function hostModelsDir() {
  try {
    const token = await hostToken();
    if (!token) return null;
    const resp = await fetch(`http://${TARGET_HOST}:${TARGET_PORT}/api/native`,
      { headers: hostHeaders(token), signal: AbortSignal.timeout(5_000) });
    if (!resp.ok) return null;
    const data = await resp.json();
    return data.downloadDirectory ?? data.modelsDir ?? null;
  } catch { return null; }
}

// sudo -n appcenter-cli ...（detached，输出追加 $TRIM_PKGVAR/update.log）。
// sudoers 未就绪时返回 null，调用方退化为手动模式。
function appcenterSpawn(args) {
  const conf = readUpdateConf();
  if (conf.SUDOERS_OK !== '1' || !conf.APPCENTER_CLI) return null;
  try {
    fs.mkdirSync(PKGVAR, { recursive: true });
    const fd = fs.openSync(UPDATE_LOG, 'a');
    const child = spawn('sudo', ['-n', conf.APPCENTER_CLI, ...args], {
      detached: true, stdio: ['ignore', fd, fd],
    });
    child.on('error', (e) => log(`appcenter spawn: ${e.message}`));
    child.unref();
    return conf.APPCENTER_CLI;
  } catch (e) { log(`appcenter spawn: ${e.message}`); return null; }
}

// strata.env 行级写入：已有键替换、新键追加，保留注释与其他键；LF、原子 rename。
function envWrite(keys) {
  fs.mkdirSync(PKGETC, { recursive: true });
  let lines = [];
  try { lines = fs.readFileSync(ENV_FILE, 'utf8').split('\n'); } catch { /* 首次创建 */ }
  if (lines.length && lines[lines.length - 1] === '') lines.pop();
  for (const [key, value] of Object.entries(keys)) {
    const line = `${key}=${value}`;
    const re = new RegExp(`^\\s*${key}=`);
    const idx = lines.findIndex((l) => re.test(l));
    if (idx >= 0) lines[idx] = line;
    else lines.push(line);
  }
  const tmp = ENV_FILE + '.tmp';
  fs.writeFileSync(tmp, lines.join('\n') + '\n', 'utf8');
  fs.renameSync(tmp, ENV_FILE);
}

function checkDir(p, label) {
  if (!p || typeof p !== 'string' || !path.isAbsolute(p)) {
    throw new Error(`${label}: 必须是绝对路径`);
  }
  fs.mkdirSync(p, { recursive: true });
  fs.accessSync(p, fs.constants.W_OK);
  return p;
}

function defaultStorageRoot() {
  const share = (process.env.TRIM_DATA_SHARE_PATHS || '').split(':')[0];
  if (share && fs.existsSync(share)) return share;
  return process.env.TRIM_PKGVAR || '/tmp';
}

// --- 下载（异步执行；调用方立即 202，前端轮询 update/status）---
let downloadRunning = false;
async function startDownload(info) {
  downloadRunning = true;
  const { url, sha256, filename, version } = info;
  const downloadDir = info.dir || readDownloadDir();
  if (!downloadDir) {
    downloadRunning = false;
    throw new Error('尚未选择下载目录');
  }
  // feed 的 filename 只当文件名用（basename），防路径穿越
  const finalPath = path.join(downloadDir,
    path.basename(filename || `com.pluto097.strata-${version || 'update'}.fpk`));
  const state = {
    status: 'downloading', url, filename: path.basename(finalPath),
    dir: downloadDir, path: finalPath, sha256: sha256 || null, sha256ok: null,
    received: 0, total: 0, startedAt: Date.now(),
  };
  writeJsonFile(UPDATE_STATE_FILE, state);
  const hash = crypto.createHash('sha256');
  let lastTick = 0;
  try {
    fs.mkdirSync(downloadDir, { recursive: true });
    const resp = await fetch(url, { redirect: 'follow' });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    state.total = Number(resp.headers.get('content-length') || 0);
    const tmp = finalPath + '.part';
    const ws = fs.createWriteStream(tmp);
    class Sink extends Writable {
      _write(chunk, enc, cb) {
        hash.update(chunk);
        state.received += chunk.length;
        if (Date.now() - lastTick > 500) {
          lastTick = Date.now();
          writeJsonFile(UPDATE_STATE_FILE, state);
        }
        if (ws.write(chunk)) cb();
        else ws.once('drain', cb);
      }
      _final(cb) { ws.end(cb); }
    }
    await pipeline(Readable.fromWeb(resp.body), new Sink());
    await new Promise((resolve, reject) =>
      ws.on('close', resolve).on('error', reject));
    const digest = hash.digest('hex');
    state.sha256ok = !sha256 || digest.toLowerCase() === String(sha256).toLowerCase();
    fs.renameSync(tmp, finalPath);
    state.path = finalPath;
    state.status = 'done';
    state.finishedAt = Date.now();
  } catch (e) {
    state.status = 'error';
    state.error = String((e && e.message) || e);
  }
  writeJsonFile(UPDATE_STATE_FILE, state);
  downloadRunning = false;
  return state;
}

// --- 迁移（异步执行；进度写 migrate-state.json，GET storage 一并返回）---
let migrateRunning = false;
async function walkStats(p) {
  let files = 0, bytes = 0;
  async function walk(dir) {
    const ents = await fs.promises.readdir(dir, { withFileTypes: true });
    for (const e of ents) {
      const full = path.join(dir, e.name);
      if (e.isDirectory()) await walk(full);
      else if (e.isFile()) { files++; bytes += (await fs.promises.stat(full)).size; }
    }
  }
  await walk(p);
  return { files, bytes };
}

async function copyTree(src, dst, state) {
  await fs.promises.mkdir(dst, { recursive: true });
  const ents = await fs.promises.readdir(src, { withFileTypes: true });
  for (const e of ents) {
    const s = path.join(src, e.name), d = path.join(dst, e.name);
    if (e.isDirectory()) await copyTree(s, d, state);
    else if (e.isFile()) {
      await fs.promises.copyFile(s, d);
      state.copiedBytes += (await fs.promises.stat(s)).size;
      writeJsonFile(MIGRATE_STATE_FILE, state);
    } else if (e.isSymbolicLink()) {
      const t = await fs.promises.readlink(s);
      await fs.promises.symlink(t, d).catch(() => {});
    }
  }
}

async function startMigrate(to) {
  migrateRunning = true;
  const oldRoot = process.env.STRATA_STORAGE_ROOT || defaultStorageRoot();
  const state = {
    status: 'running', from: oldRoot, to,
    moved: [], skipped: [], errors: [], copiedBytes: 0, startedAt: Date.now(),
  };
  writeJsonFile(MIGRATE_STATE_FILE, state);
  try {
    if (path.resolve(to) === path.resolve(oldRoot)) {
      throw new Error('新旧存储根相同，无需迁移');
    }
    fs.mkdirSync(to, { recursive: true });
    for (const sub of ['strata-data', 'workspace', 'models']) {
      const src = path.join(oldRoot, sub);
      const dst = path.join(to, sub);
      state.phase = sub;
      writeJsonFile(MIGRATE_STATE_FILE, state);
      if (!fs.existsSync(src)) { state.skipped.push(`${sub}（不存在）`); continue; }
      if (fs.existsSync(dst)) {
        const dStats = await walkStats(dst);
        if (dStats.files > 0) {
          state.skipped.push(`${sub}（目标已有数据，未覆盖）`);
          continue;
        }
      }
      try {
        try {
          fs.renameSync(src, dst); // 同设备：瞬时
        } catch (e) {
          if (e.code !== 'EXDEV') throw e;
          await copyTree(src, dst, state); // 跨设备：复制 + 校验 + 删源
          const a = await walkStats(src), b = await walkStats(dst);
          if (a.files !== b.files || a.bytes !== b.bytes) {
            throw new Error(`复制校验失败 src=${a.files}个/${a.bytes}B dst=${b.files}个/${b.bytes}B`);
          }
          fs.rmSync(src, { recursive: true, force: true });
        }
        state.moved.push(sub);
      } catch (e) {
        state.errors.push(`${sub}: ${String((e && e.message) || e)}`);
      }
      writeJsonFile(MIGRATE_STATE_FILE, state);
    }
    state.status = 'done';
    state.finishedAt = Date.now();
  } catch (e) {
    state.status = 'error';
    state.error = String((e && e.message) || e);
  }
  writeJsonFile(MIGRATE_STATE_FILE, state);
  migrateRunning = false;
  return state;
}

// 网关只转发前缀下请求；本地 TCP 调试模式允许无前缀直达（与反代行为一致）。
function fnosSubpath(pathname) {
  const base = PREFIX + '/__fnos';
  if (pathname === base || pathname.startsWith(base + '/')) return pathname.slice(PREFIX.length);
  if (pathname === '/__fnos' || pathname.startsWith('/__fnos/')) return pathname;
  return null;
}

async function handleFnos(req, res, sub, params) {
  const route = `${req.method} ${sub.replace(/\/+$/, '') || '/'}`;

  if (route === 'GET /__fnos/update') {
    let feed = null, feedError = null, cached = false;
    let src = currentUpdateSource();
    try {
      const r = await fetchFeed(params.get('force') === '1');
      feed = r.data;
      cached = r.cached;
      src = r.source || src;
    } catch (e) { feedError = String((e && e.message) || e); }
    const current = process.env.TRIM_APPVER || null;
    const out = {
      current, feedUrl: src.feedUrl, defaultFeedUrl: DEFAULT_FEED_URL,
      source: { value: src.value, kind: src.kind, feedUrl: src.feedUrl }, cached,
      downloadDir: readDownloadDir(), releasesUrl: releasesUrlFor(src),
    };
    if (feed) {
      out.latest = feed.fpk_version;
      out.strata_version = feed.strata_version || null;
      out.changelog = feed.changelog || '';
      out.url = mirrorDownloadUrl(feed.url, src) || null;
      out.sha256 = feed.sha256 || null;
      out.filename = feed.filename || null;
      out.published_at = feed.published_at || null;
      out.hasUpdate = current ? versionCmp(feed.fpk_version, current) > 0 : false;
    }
    out.update = readJsonFile(UPDATE_STATE_FILE, null);
    if (feedError) out.feedError = feedError;
    return json(res, 200, out);
  }

  // 保存/重置自定义更新源（镜像站）。空 source = 恢复默认（github.com）。
  if (route === 'POST /__fnos/update/source') {
    let body = {};
    try { body = JSON.parse((await readBody(req)) || '{}'); }
    catch { return json(res, 400, { error: 'bad json body' }); }
    const raw = cleanSourceValue(body.source);
    try {
      if (raw) {
        const d = describeUpdateSource(raw);
        fs.mkdirSync(PKGETC, { recursive: true });
        const tmp = UPDATE_SOURCE_FILE + '.tmp';
        fs.writeFileSync(tmp, JSON.stringify({ source: d.value }, null, 2) + '\n', 'utf8');
        fs.renameSync(tmp, UPDATE_SOURCE_FILE);
      } else {
        try { fs.rmSync(UPDATE_SOURCE_FILE, { force: true }); } catch { /* 无文件 */ }
      }
    } catch (e) {
      return json(res, 400, { error: String((e && e.message) || e) });
    }
    try { fs.rmSync(UPDATE_CACHE_FILE, { force: true }); } catch { /* 无缓存 */ }
    const src = currentUpdateSource();
    return json(res, 200, {
      ok: true,
      source: { value: src.value, kind: src.kind, feedUrl: src.feedUrl },
      feedUrl: src.feedUrl,
    });
  }

  // 更新安装包下载目录（首次下载时由面板提示选择；可在「存储位置」改）。
  // 空 dir = 清空设置（回到「未设置」）。
  if (route === 'POST /__fnos/update/download-dir') {
    let body = {};
    try { body = JSON.parse((await readBody(req)) || '{}'); }
    catch { return json(res, 400, { error: 'bad json body' }); }
    const raw = typeof body.dir === 'string' ? body.dir.trim() : '';
    try {
      if (raw) {
        const dir = checkDir(raw, 'downloadDir');
        writeDownloadDir(dir);
        return json(res, 200, { ok: true, downloadDir: dir });
      }
      try { fs.rmSync(UPDATE_DOWNLOAD_FILE, { force: true }); } catch { /* 无文件 */ }
      return json(res, 200, { ok: true, downloadDir: '' });
    } catch (e) {
      return json(res, 400, { error: String((e && e.message) || e) });
    }
  }

  if (route === 'POST /__fnos/update/download') {
    if (downloadRunning) return json(res, 409, { error: '已有下载在进行中' });
    let info = {};
    try { info = JSON.parse((await readBody(req)) || '{}'); }
    catch { return json(res, 400, { error: 'bad json body' }); }
    const downloadDir = readDownloadDir();
    if (!downloadDir) {
      return json(res, 409, {
        error: '尚未选择下载目录（首次下载请先选择）', code: 'no_download_dir',
      });
    }
    const src = currentUpdateSource();
    if (!info.url) {
      try {
        const feed = (await fetchFeed(false)).data;
        info = {
          url: feed.url, sha256: feed.sha256, filename: feed.filename,
          version: feed.fpk_version, ...info,
        };
      } catch (e) {
        return json(res, 502, {
          error: '更新 feed 不可用：' + String((e && e.message) || e),
        });
      }
    }
    if (!info.url) return json(res, 400, { error: '没有下载地址（feed 缺 url？）' });
    info.url = mirrorDownloadUrl(info.url, src);
    startDownload(info).catch(() => {});
    return json(res, 202, { status: 'downloading', url: info.url });
  }

  if (route === 'GET /__fnos/update/status') {
    return json(res, 200, readJsonFile(UPDATE_STATE_FILE, { status: 'idle' }));
  }

  if (route === 'POST /__fnos/update/install') {
    const st = readJsonFile(UPDATE_STATE_FILE, null);
    if (!st || st.status !== 'done' || !st.path || !fs.existsSync(st.path)) {
      return json(res, 409, { error: '还没有下载完成的安装包，请先点「下载更新」' });
    }
    if (st.sha256ok === false) {
      return json(res, 409, { error: 'sha256 校验不通过，拒绝安装' });
    }
    const conf = readUpdateConf();
    if (conf.SUDOERS_OK === '1' && conf.APPCENTER_CLI) {
      const cli = appcenterSpawn(['install-fpk', st.path]);
      if (cli) return json(res, 200, { status: 'installing', log: UPDATE_LOG });
    }
    return json(res, 200, {
      status: 'manual',
      url: st.url || null,
      filename: st.filename,
      path: st.path,
      instructions: [
        '免密 sudo 未配置（appcenter-cli 缺失或 sudoers 写入失败），请手动安装：',
        '方式一（SSH，root）：',
        `  ${conf.APPCENTER_CLI || 'appcenter-cli'} install-fpk ${st.path}`,
        '方式二：fnOS 应用中心 → 手动安装 → 选择上面的文件。',
      ],
    });
  }

  if (route === 'GET /__fnos/storage') {
    const conf = readUpdateConf();
    return json(res, 200, {
      storageRoot: process.env.STRATA_STORAGE_ROOT || defaultStorageRoot(),
      dataDir: process.env.XDG_DATA_HOME || null,
      workspace: process.env.STRATA_WORKSPACE || null,
      modelsDir: process.env.STRATA_MODELS_DIR || null,
      hostModelsDir: await hostModelsDir(),
      sdkAvailable: fs.existsSync(SDK_FILE),
      downloadDir: readDownloadDir(),
      appcenter: { cli: conf.APPCENTER_CLI || null, sudoers: conf.SUDOERS_OK === '1' },
      migrate: readJsonFile(MIGRATE_STATE_FILE, null),
      update: readJsonFile(UPDATE_STATE_FILE, null),
    });
  }

  if (route === 'POST /__fnos/storage') {
    let body = {};
    try { body = JSON.parse((await readBody(req)) || '{}'); }
    catch { return json(res, 400, { error: 'bad json body' }); }
    const keys = {};
    const hostApi = { attempted: false };
    try {
      if (body.storageDir) keys.STRATA_STORAGE_DIR = checkDir(body.storageDir, 'storageDir');
      if (body.dataDir) keys.STRATA_DATA_DIR = checkDir(body.dataDir, 'dataDir');
      if (body.workspaceDir) keys.STRATA_WORKSPACE = checkDir(body.workspaceDir, 'workspaceDir');
      if (body.modelsDir) keys.STRATA_MODELS_DIR = checkDir(body.modelsDir, 'modelsDir');
      const hasKeys = Object.keys(keys).length > 0;
      // 只重启（选完目录后点「保存并重启」）时 body 只有 restart、没有新目录可写：
      // 必须允许过去，否则会误报「没有要写入的目录」。
      if (!hasKeys && !body.restart) return json(res, 400, { error: '没有要写入的目录' });
      if (hasKeys) {
        envWrite(keys);
        // 模型目录：同步调用 host 官方接口（state.modelsDir 优先于环境变量），
        // 否则冷启动后 host 仍按旧目录加载模型，界面看起来"没生效"。
        if (keys.STRATA_MODELS_DIR) {
          hostApi.attempted = true;
          try {
            const token = await hostToken();
            if (!token) {
              hostApi.error = 'host token 不可用（host 未启动？）';
            } else {
              const resp = await fetch(
                `http://${TARGET_HOST}:${TARGET_PORT}/api/storage/models-directory`, {
                  method: 'POST',
                  headers: { ...hostHeaders(token), 'content-type': 'application/json' },
                  body: JSON.stringify({ directory: keys.STRATA_MODELS_DIR, unload: true }),
                  signal: AbortSignal.timeout(30_000),
                });
              hostApi.status = resp.status;
              if (!resp.ok) hostApi.error = (await resp.text()).slice(0, 200);
            }
          } catch (e) { hostApi.error = String((e && e.message) || e); }
        }
      }
      let restart = 'none';
      if (body.restart) {
        const conf = readUpdateConf();
        if (conf.SUDOERS_OK === '1' && conf.APPCENTER_CLI) {
          try {
            fs.mkdirSync(PKGVAR, { recursive: true });
            const fd = fs.openSync(UPDATE_LOG, 'a');
            const child = spawn('sh', ['-c',
              `sleep 1; sudo -n ${conf.APPCENTER_CLI} stop com.pluto097.strata; sleep 3; ` +
              `sudo -n ${conf.APPCENTER_CLI} start com.pluto097.strata`],
              { detached: true, stdio: ['ignore', fd, fd] });
            child.on('error', () => {});
            child.unref();
            restart = 'started';
          } catch { /* 落入下方 manual */ }
        }
      }
      return json(res, 200, { ok: true, wrote: keys, hostApi, restart });
    } catch (e) {
      return json(res, 400, { error: String((e && e.message) || e) });
    }
  }

  if (route === 'POST /__fnos/storage/migrate') {
    if (migrateRunning) return json(res, 409, { error: '已有迁移在进行中' });
    let body = {};
    try { body = JSON.parse((await readBody(req)) || '{}'); }
    catch { return json(res, 400, { error: 'bad json body' }); }
    const to = body.to || process.env.STRATA_STORAGE_DIR || null;
    if (!to) return json(res, 400, { error: '缺少 to（新存储根绝对路径）' });
    try { checkDir(to, 'to'); }
    catch (e) { return json(res, 400, { error: e.message }); }
    startMigrate(to).catch(() => {});
    return json(res, 202, { status: 'started', to });
  }

  if (route === 'GET /__fnos/storage/migrate/status' || route === 'GET /__fnos/migrate/status') {
    return json(res, 200, readJsonFile(MIGRATE_STATE_FILE, { status: 'idle' }));
  }

  if (route === 'GET /__fnos/widget.js') {
    try {
      const body = fs.readFileSync(WIDGET_FILE);
      res.writeHead(200, {
        'content-type': 'text/javascript; charset=utf-8',
        'content-length': body.length,
        'cache-control': 'no-store',
      });
      return res.end(body);
    } catch { return json(res, 404, { error: 'widget.js missing' }); }
  }

  if (route === 'GET /__fnos/sdk.js') {
    let src;
    try { src = fs.readFileSync(SDK_FILE, 'utf8'); }
    catch { return json(res, 404, { error: 'trim sdk not vendored（构建时未内置 npm 包）' }); }
    // CJS 包 → 经典脚本：套 module/exports 壳，把默认导出挂到 window.TrimApp。
    const body = '(function(){var module={exports:{}},exports=module.exports;\n' +
      src + '\n;var __trim=(module.exports&&(module.exports.default||module.exports.TrimApp))' +
      '||module.exports;if(window&&__trim)window.TrimApp=__trim;})();';
    res.writeHead(200, {
      'content-type': 'text/javascript; charset=utf-8',
      'content-length': Buffer.byteLength(body),
      'cache-control': 'no-store',
    });
    return res.end(body);
  }

  if (route === 'GET /__fnos/pick.js') {
    try {
      const body = fs.readFileSync(PICK_FILE);
      res.writeHead(200, {
        'content-type': 'text/javascript; charset=utf-8',
        'content-length': body.length,
        'cache-control': 'no-store',
      });
      return res.end(body);
    } catch { return json(res, 404, { error: 'pick.js missing' }); }
  }

  // NAS 目录列表（聊天「添加文件夹」）：lstat 不追符号链接；上限 1000 条，
  // 与 host /api/local-models/browse 同口径。相对路径 400，不存在/非目录 404。
  // absPath：NAS 上是 /vol1/...，smoke（Windows）上是 C:/...，都算绝对。
  const absPath = (p) => p.startsWith('/') || /^[A-Za-z]:[\\/]/.test(p);
  if (route === 'GET /__fnos/ls') {
    const sp = new URL(req.url, 'http://s').searchParams;
    const dir = (sp.get('dir') || '').trim();
    if (!dir || !absPath(dir)) return json(res, 400, { error: 'dir 必须是绝对路径' });
    let dh;
    try { dh = fs.opendirSync(dir); }
    catch (e) { return json(res, 404, { error: `无法打开目录：${e.message}` }); }
    const entries = [];
    let truncated = false;
    try {
      for (let ent; (ent = dh.readSync()) !== null;) {
        if (entries.length >= 1000) { truncated = true; break; }
        const full = path.join(dir, ent.name);
        let st;
        try { st = fs.lstatSync(full); } catch { continue; }
        entries.push({ name: ent.name, path: full, isDir: st.isDirectory(), bytes: st.size });
      }
    } finally { dh.closeSync(); }
    const parent = dir === '/' ? null : path.dirname(dir.replace(/\/+$/, ''));
    return json(res, 200, { dir, parent, entries, truncated });
  }

  // NAS 单文件（聊天附件）：原始字节、不缓存；>8MB → 413（composer 客户端
  // 还有 64 个/256KB 上限）。相对路径 400，不存在/非普通文件 404。
  if (route === 'GET /__fnos/read') {
    const sp = new URL(req.url, 'http://s').searchParams;
    const file = (sp.get('file') || '').trim();
    if (!file || !absPath(file)) return json(res, 400, { error: 'file 必须是绝对路径' });
    let st;
    try { st = fs.lstatSync(file); } catch { return json(res, 404, { error: '文件不存在' }); }
    if (!st.isFile()) return json(res, 404, { error: '不是普通文件' });
    if (st.size > 8 * 1024 * 1024) return json(res, 413, { error: '文件大于 8 MB' });
    let body;
    try { body = fs.readFileSync(file); } catch { return json(res, 404, { error: '文件不存在' }); }
    res.writeHead(200, {
      'content-type': 'application/octet-stream',
      'content-length': body.length,
      'cache-control': 'no-store',
    });
    return res.end(body);
  }

  return json(res, 404, { error: `unknown __fnos route: ${req.method} ${sub}` });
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
    // fnOS 面板路由：先于前缀 302 与反代拦截（见上方 __fnos 一节）。
    const fnosSub = fnosSubpath(pathname);
    if (fnosSub !== null) {
      const sp = new URLSearchParams(search);
      handleFnos(req, res, fnosSub, sp).catch((e) => {
        if (!res.headersSent) json(res, 500, { error: String((e && e.message) || e) });
      });
      return;
    }
    // fnOS 桌面入口 url 不带尾斜杠（/app/com.pluto097.strata）。UI 以 --base=./ 构建，
    // 相对资源（./assets/*）在 /app/com.pluto097.strata（无斜杠）下会以 /app/ 为基准解析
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
