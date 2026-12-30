// fnOS 文件选择器桥：window.__FNOS_PICK_DIR__(opts) → Promise<string | null>
// 由 gateway.mjs 注入官方 UI（ADAPTER 之后、WIDGET_TAG 之前）。UI 补丁
// （tools/fpk-build/build.py _patch_ui_for_fnos）把所有「选文件夹」入口接到这里：
//   目录模式（默认）→ sdk.pickUserFile({ directory: true, ... }) → data[0] 为 NAS 绝对路径（/vol1/...）
//   文件模式（directory:false + accept）→ sdk.pickFile（预留，v1 聊天附件走目录模式）
// 语义：选中 → resolve 路径；用户取消/权限拒绝 → resolve null（静默取消）；
// SDK 缺失/桥失败（直连 8791、非 fnOS 容器）→ reject Error('unavailable')，
// 调用方据此回退官方手输路径对话框。与 widget.js chooseDir 同一 SDK 加载模式。
(function () {
  'use strict';
  if (window.__FNOS_PICK_DIR__) return;
  // ADAPTER 先于本脚本执行（内联在前），__FNOS_PREFIX__ 已就绪；独立加载时退回自身 src。
  var P = (window.__FNOS_PREFIX__ || '') + '/__fnos/';
  if (P === '/__fnos/') {
    try {
      var s = document.currentScript;
      if (s && s.src) P = s.src.replace(/pick\.js(\?.*)?$/, '');
    } catch (e) { /* 保持默认 */ }
  }
  var sdkPromise = null;
  function ensureSdk() {
    if (window.TrimApp) return Promise.resolve(window.TrimApp);
    if (sdkPromise) return sdkPromise;
    sdkPromise = new Promise(function (resolve) {
      var s = document.createElement('script');
      s.src = P + 'sdk.js';
      s.onload = function () { resolve(window.TrimApp || null); };
      s.onerror = function () { sdkPromise = null; resolve(null); };
      document.head.appendChild(s);
    });
    return sdkPromise;
  }
  function unavailable() { return Promise.reject(new Error('unavailable')); }
  window.__FNOS_PICK_DIR__ = function (opts) {
    opts = opts || {};
    var directory = opts.directory !== false;
    return ensureSdk().then(function (TrimApp) {
      if (!TrimApp) return unavailable();
      var sdk;
      try { sdk = new TrimApp({ appName: 'com.pluto097.strata' }); }
      catch (e) { return unavailable(); }
      // @trimjs/web-app 0.7.0 的 web pickUserFile 只接受至多一个 sidebarGroup 且必须是
      // ['myFiles']（传多个直接 code=1）；不传走选择器默认，兼容性最好。
      var req = directory
        ? { directory: true }
        : { accept: opts.accept || ['.*'] };
      if (opts.title) req.title = opts.title;
      var p;
      try { p = directory ? sdk.pickUserFile(req) : sdk.pickFile(req); }
      catch (e) { return unavailable(); }
      if (!p || typeof p.then !== 'function') return unavailable();
      return p.then(function (resp) {
        // SDK 把业务成功/取消/失败都包成 {code,msg,data}：0=成功（data 为路径数组），
        // -1=Cancelled，其余=真实错误（不能当取消，否则静默卡死、也不回退）。
        if (resp && typeof resp.code === 'number' && resp.code !== 0) {
          if (resp.code === -1 || /^cancel/i.test(String(resp.msg || ''))) return null;
          return unavailable();
        }
        var list = Array.isArray(resp) ? resp : (resp && resp.data);
        var item = Array.isArray(list) ? list[0] : (list && typeof list === 'object' ? list.path : list);
        return typeof item === 'string' && item ? item : null;
      }).catch(function (e) {
        // SDK 取消（Error('cancel')）→ 静默取消；其余桥错误 → 回退手输。
        if (e && String(e.message || e) === 'cancel') return null;
        return unavailable();
      });
    });
  };
})();
