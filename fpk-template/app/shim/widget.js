/* Strata for fnOS — 应用内面板（右下角悬浮按钮）
 *
 * 由 gateway shim 注入官方 UI（gateway.mjs 的 ADAPTER/WIDGET_TAG），仅网关入口
 * （/app/fn-strata）可见；8791 端口入口没有。功能：
 *   - 应用更新：检查 GitHub Releases feed → 下载 fpk（进度条）→ sha256 校验 →
 *     appcenter-cli 一键安装（sudoers 免密），否则给手动安装说明。
 *   - 存储位置：查看/修改存储根、数据、工作区、模型目录（fnOS SDK 目录选择器，
 *     不可用时退化为手工输入绝对路径）；换存储根后一键迁移旧数据并重启。
 *
 * 服务端路由见 gateway.mjs 的 __fnos 一节。零依赖：fetch + DOM。
 */
(function () {
  'use strict';
  if (window.__FNOS_WIDGET_LOADED__) return;
  window.__FNOS_WIDGET_LOADED__ = true;

  var P = (window.__FNOS_PREFIX__ || '/app/fn-strata') + '/__fnos/';

  function api(path, opts) {
    return fetch(P + path, opts).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok && !j.error) j.error = 'HTTP ' + r.status;
        return j;
      });
    });
  }
  function post(path, body) {
    return api(path, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(body || {}),
    });
  }

  // --- DOM 小工具 ---
  function el(tag, attrs, children) {
    var n = document.createElement(tag);
    if (attrs) for (var k in attrs) {
      if (k === 'class') n.className = attrs[k];
      else if (k === 'text') n.textContent = attrs[k];
      else if (k === 'html') n.innerHTML = attrs[k];
      else n.setAttribute(k, attrs[k]);
    }
    (children || []).forEach(function (c) { if (c) n.appendChild(c); });
    return n;
  }
  function btn(label, cls, onclick) {
    var b = el('button', { class: 'fw-b' + (cls ? ' ' + cls : ''), text: label });
    b.addEventListener('click', onclick);
    return b;
  }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); }
  function fmtBytes(n) {
    if (typeof n !== 'number' || !isFinite(n)) return '?';
    if (n >= 1073741824) return (n / 1073741824).toFixed(2) + ' GB';
    if (n >= 1048576) return (n / 1048576).toFixed(1) + ' MB';
    if (n >= 1024) return (n / 1024).toFixed(0) + ' KB';
    return n + ' B';
  }

  // --- 样式 ---
  var CSS = [
    '#fw-btn{position:fixed;right:18px;bottom:18px;z-index:2147483000;width:44px;height:44px;',
    'border-radius:50%;border:1px solid #3a3d44;background:#23262b;color:#8ab4f8;',
    'font:600 14px/1 system-ui,sans-serif;cursor:pointer;box-shadow:0 2px 10px rgba(0,0,0,.45)}',
    '#fw-btn:hover{background:#2b2f36}',
    '#fw-panel{position:fixed;right:18px;bottom:70px;z-index:2147483000;width:360px;',
    'max-height:min(72vh,640px);overflow:auto;background:#23262b;color:#e8eaed;',
    'border:1px solid #3a3d44;border-radius:12px;box-shadow:0 8px 30px rgba(0,0,0,.5);',
    'font:13px/1.55 system-ui,sans-serif;padding:14px;display:none}',
    '#fw-panel h3{margin:0 0 8px;font-size:13px;color:#9aa0a6;font-weight:600}',
    '#fw-panel .fw-sec{margin-bottom:16px}',
    '#fw-panel .fw-row{display:flex;justify-content:space-between;gap:8px;margin:3px 0}',
    '#fw-panel .fw-row b{font-weight:500;word-break:break-all;text-align:right}',
    '#fw-panel .fw-row span{color:#9aa0a6;flex-shrink:0}',
    '#fw-panel .fw-b{background:#2d3340;border:1px solid #444b5a;color:#dfe3ea;',
    'border-radius:8px;padding:6px 10px;cursor:pointer;font:12px system-ui,sans-serif}',
    '#fw-panel .fw-b:hover{background:#343b4a}',
    '#fw-panel .fw-b.primary{background:#1a73e8;border-color:#1a73e8;color:#fff}',
    '#fw-panel .fw-b.primary:hover{background:#1765cc}',
    '#fw-panel .fw-b:disabled{opacity:.5;cursor:default}',
    '#fw-panel .fw-grid{display:grid;grid-template-columns:1fr 1fr;gap:6px;margin:8px 0}',
    '#fw-panel pre.fw-cl{background:#1b1d21;border:1px solid #33353a;border-radius:8px;',
    'padding:8px;max-height:140px;overflow:auto;white-space:pre-wrap;word-break:break-all;',
    'font:11px/1.5 ui-monospace,monospace;color:#c8ccd2;margin:6px 0}',
    '#fw-panel .fw-bar{height:6px;background:#1b1d21;border-radius:3px;overflow:hidden;margin:6px 0}',
    '#fw-panel .fw-fill{height:100%;background:#1a73e8;width:0%;transition:width .3s}',
    '#fw-panel .fw-msg{margin:6px 0;color:#fdd663;word-break:break-all}',
    '#fw-panel .fw-msg.ok{color:#81c995}',
    '#fw-panel .fw-msg.err{color:#f28b82}',
    '#fw-panel a{color:#8ab4f8}',
    '#fw-panel .fw-close{position:absolute;top:8px;right:10px;background:none;border:none;',
    'color:#9aa0a6;font-size:16px;cursor:pointer}',
  ].join('');
  var st = document.createElement('style');
  st.textContent = CSS;
  document.head.appendChild(st);

  var btnEl = el('button', { id: 'fw-btn', text: 'fn', title: 'fnOS：应用更新 / 存储' });
  var panel = el('div', { id: 'fw-panel' });
  panel.appendChild(el('button', { class: 'fw-close', text: '×' }));
  panel.querySelector('.fw-close').addEventListener('click', function () {
    panel.style.display = 'none';
  });

  // ================= 应用更新 =================
  var upSec = el('div', { class: 'fw-sec' });
  upSec.appendChild(el('h3', { text: '应用更新' }));
  var upRows = el('div', {});
  var upCl = el('pre', { class: 'fw-cl', style: 'display:none' });
  var upProg = el('div', { style: 'display:none' });
  var upBar = el('div', { class: 'fw-bar' });
  var upFill = el('div', { class: 'fw-fill' });
  upBar.appendChild(upFill);
  upProg.appendChild(upBar);
  var upPct = el('div', { style: 'color:#9aa0a6;font-size:11px' });
  upProg.appendChild(upPct);
  var upActions = el('div', { class: 'fw-grid' });
  var upMsg = el('div', { class: 'fw-msg' });
  upSec.appendChild(upRows);
  upSec.appendChild(upCl);
  upSec.appendChild(upProg);
  upSec.appendChild(upActions);
  upSec.appendChild(upMsg);
  panel.appendChild(upSec);

  var upPoll = null;
  function setMsg(node, text, cls) {
    node.textContent = text || '';
    node.className = 'fw-msg' + (cls ? ' ' + cls : '');
  }
  function row(label, value) {
    return el('div', { class: 'fw-row' }, [el('span', { text: label }), el('b', { text: value })]);
  }

  function loadUpdate(force) {
    clear(upRows); clear(upActions);
    setMsg(upMsg, force ? '检查中…' : '');
    api('update' + (force ? '?force=1' : '')).then(function (d) {
      clear(upRows);
      upRows.appendChild(row('当前版本', d.current || '未知'));
      if (d.latest) upRows.appendChild(row('最新版本', d.latest));
      if (d.strata_version) upRows.appendChild(row('Strata 版本', d.strata_version));
      if (d.cached) upRows.appendChild(row('（feed 缓存）', '6 小时内'));
      if (d.changelog) {
        upCl.textContent = '更新内容：\n' + d.changelog;
        upCl.style.display = '';
      } else upCl.style.display = 'none';
      clear(upActions);
      if (d.feedError && !d.latest) {
        setMsg(upMsg, '检查更新失败：' + d.feedError + '（可重试，或确认 NAS 能访问 github.com）', 'err');
        upActions.appendChild(btn('重试', '', function () { loadUpdate(true); }));
        return;
      }
      if (!d.latest) { setMsg(upMsg, 'feed 里没有版本信息', 'err'); return; }
      if (d.hasUpdate) {
        setMsg(upMsg, '发现新版本 ' + d.latest + (d.current ? '（当前 ' + d.current + '）' : ''));
        upActions.appendChild(btn('下载更新', 'primary', function () { startDownload(d); }));
        upActions.appendChild(btn('强制刷新', '', function () { loadUpdate(true); }));
      } else {
        setMsg(upMsg, d.current === d.latest ? '已是最新版本' : '当前版本不低于最新版', 'ok');
        upActions.appendChild(btn('强制刷新', '', function () { loadUpdate(true); }));
      }
      // 已有下载完成/进行中的包：直接给安装入口
      var u = d.update || readUpdateStateCache();
      if (u && u.status === 'done') offerInstall(u);
    }).catch(function (e) {
      setMsg(upMsg, '请求失败：' + e.message, 'err');
    });
  }
  var _lastUpdateState = null;
  function readUpdateStateCache() { return _lastUpdateState; }

  function startDownload(info) {
    clear(upActions);
    upProg.style.display = '';
    setMsg(upMsg, '开始下载…');
    post('update/download', {
      url: info.url, sha256: info.sha256, filename: info.filename, version: info.latest,
    }).then(function (r) {
      if (r.error) { setMsg(upMsg, '下载启动失败：' + r.error, 'err'); return; }
      pollDownload();
    }).catch(function (e) { setMsg(upMsg, '下载启动失败：' + e.message, 'err'); });
  }

  function pollDownload() {
    if (upPoll) clearInterval(upPoll);
    upPoll = setInterval(function () {
      api('update/status').then(function (s) {
        _lastUpdateState = s;
        if (s.status === 'downloading') {
          setMsg(upMsg, '下载中… ' + fmtBytes(s.received) +
            (s.total ? ' / ' + fmtBytes(s.total) : ''));
          var pct = s.total ? Math.min(100, Math.round(s.received * 100 / s.total)) : 0;
          upFill.style.width = pct + '%';
          upPct.textContent = s.total ? pct + '%' : fmtBytes(s.received);
        } else if (s.status === 'done') {
          clearInterval(upPoll); upPoll = null;
          upFill.style.width = '100%';
          upPct.textContent = s.sha256ok === false ? 'sha256 校验不通过！' : '下载完成，校验通过';
          offerInstall(s);
        } else if (s.status === 'error') {
          clearInterval(upPoll); upPoll = null;
          setMsg(upMsg, '下载失败：' + (s.error || '未知错误'), 'err');
          upActions.appendChild(btn('重试下载', '', function () { loadUpdate(true); }));
        }
      }).catch(function () { /* 轮询瞬断忽略 */ });
    }, 1200);
  }

  function offerInstall(s) {
    clear(upActions);
    upActions.appendChild(btn('安装更新', 'primary', function () {
      if (!confirm('现在安装 ' + (s.filename || '新版本') + '？\n应用会短暂重启，下载的安装包不会被删除。')) return;
      post('update/install', {}).then(function (r) {
        if (r.error) { setMsg(upMsg, '安装失败：' + r.error, 'err'); return; }
        if (r.status === 'installing') {
          setMsg(upMsg, '安装中…应用会短暂重启，稍后刷新页面即可看到新版本。', 'ok');
        } else {
          setMsg(upMsg, '需要手动安装：', '');
          var pre = el('pre', { class: 'fw-cl' });
          pre.textContent = (r.instructions || []).join('\n') +
            (r.url ? '\n\n下载地址：' + r.url : '');
          upActions.appendChild(pre);
        }
      }).catch(function (e) { setMsg(upMsg, '安装请求失败：' + e.message, 'err'); });
    }));
    upActions.appendChild(btn('重新下载', '', function () {
      post('update/download', { url: s.url, sha256: s.sha256, filename: s.filename }).then(function () {
        pollDownload();
      });
    }));
  }

  // ================= 存储位置 =================
  var stSec = el('div', { class: 'fw-sec' });
  stSec.appendChild(el('h3', { text: '存储位置' }));
  var stRows = el('div', {});
  var stGrid = el('div', { class: 'fw-grid' });
  var stMig = el('div', {});
  var stMsg = el('div', { class: 'fw-msg' });
  stSec.appendChild(stRows);
  stSec.appendChild(stGrid);
  stSec.appendChild(stMig);
  stSec.appendChild(stMsg);
  panel.appendChild(stSec);

  var storageData = null;
  var pendingStorageDir = null; // 面板里刚选的存储根（迁移目标）

  function loadStorage() {
    api('storage').then(function (d) {
      storageData = d;
      clear(stRows);
      stRows.appendChild(row('存储根', d.storageRoot));
      stRows.appendChild(row('数据目录', d.dataDir));
      stRows.appendChild(row('工作区', d.workspace));
      stRows.appendChild(row('模型目录', d.modelsDir));
      if (d.hostModelsDir && d.hostModelsDir !== d.modelsDir) {
        stRows.appendChild(row('模型目录（host 生效）', d.hostModelsDir));
      }
      clear(stGrid);
      stGrid.appendChild(btn('存储根…', '', function () { pickDir('storageDir', '存储根'); }));
      stGrid.appendChild(btn('数据目录…', '', function () { pickDir('dataDir', '数据目录'); }));
      stGrid.appendChild(btn('工作区…', '', function () { pickDir('workspaceDir', '工作区'); }));
      stGrid.appendChild(btn('模型目录…', '', function () { pickDir('modelsDir', '模型目录'); }));
      var restartBtn = btn('保存并重启', '', function () {
        if (!confirm('保存当前设置并重启 Strata？')) return;
        post('storage', { restart: true }).then(function (r) {
          if (r.error) { setMsg(stMsg, '重启失败：' + r.error, 'err'); return; }
          if (r.restart === 'started') setMsg(stMsg, '已发出重启指令，应用马上重启…', 'ok');
          else setMsg(stMsg, '已保存，但免密 sudo 未配置：请在 fnOS 应用中心手动重启 Strata。', '');
        });
      });
      stGrid.appendChild(restartBtn);
      renderMigrate();
    }).catch(function (e) { setMsg(stMsg, '读取存储信息失败：' + e.message, 'err'); });
  }

  function renderMigrate() {
    clear(stMig);
    var m = storageData && storageData.migrate;
    if (m && m.status === 'running') {
      stMig.appendChild(el('div', {
        class: 'fw-msg',
        text: '迁移中…' + (m.phase ? '（' + m.phase + '）' : '') +
          (m.copiedBytes ? ' 已复制 ' + fmtBytes(m.copiedBytes) : ''),
      }));
      setTimeout(loadStorage, 2000);
      return;
    }
    if (m && (m.status === 'done' || m.status === 'error')) {
      var lines = ['迁移' + (m.status === 'done' ? '完成' : '出错') + '：' + m.from + ' → ' + m.to];
      if (m.moved && m.moved.length) lines.push('已迁移：' + m.moved.join('、'));
      if (m.skipped && m.skipped.length) lines.push('跳过：' + m.skipped.join('；'));
      if (m.errors && m.errors.length) lines.push('错误：' + m.errors.join('；'));
      stMig.appendChild(el('pre', { class: 'fw-cl', text: lines.join('\n') }));
      if (m.status === 'done') {
        stMig.appendChild(btn('重启使新目录生效', 'primary', function () {
          post('storage', { restart: true }).then(function (r) {
            if (r.restart === 'started') setMsg(stMsg, '已发出重启指令…', 'ok');
            else setMsg(stMsg, '请在 fnOS 应用中心手动重启 Strata。', '');
          });
        }));
      }
      return;
    }
    if (pendingStorageDir && storageData &&
        pendingStorageDir !== storageData.storageRoot) {
      stMig.appendChild(el('div', {
        class: 'fw-msg',
        text: '存储根将改为 ' + pendingStorageDir + '（重启后生效）。旧数据还在原处：',
      }));
      stMig.appendChild(btn('迁移现有数据到新存储根', 'primary', function () {
        if (!confirm('把旧存储根（' + storageData.storageRoot + '）下的 strata-data、workspace、models 搬到 ' +
          pendingStorageDir + '？\n跨盘复制会占用与数据等量的临时空间，完成后自动删除旧文件。')) return;
        post('storage/migrate', { to: pendingStorageDir }).then(function (r) {
          if (r.error) { setMsg(stMsg, '迁移启动失败：' + r.error, 'err'); return; }
          setMsg(stMsg, '迁移已开始，进度显示在下方…', 'ok');
          setTimeout(loadStorage, 1000);
        });
      }));
    }
  }

  // --- 目录选择：fnOS SDK（@trimjs/web-app）优先，失败退化为手工路径 ---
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

  function pickDir(key, label) {
    setMsg(stMsg, '打开目录选择器…');
    ensureSdk().then(function (TrimApp) {
      if (!TrimApp) {
        manualPick(key, label);
        return;
      }
      var sdk;
      try { sdk = new TrimApp({ appName: 'fn-strata' }); }
      catch (e) { manualPick(key, label); return; }
      var p;
      try {
        p = sdk.pickUserFile({ directory: true, sidebarGroup: ['myFiles', 'storage', 'external'] });
      } catch (e) { manualPick(key, label); return; }
      if (!p || typeof p.then !== 'function') { manualPick(key, label); return; }
      p.then(function (resp) {
        var dir = resp && resp.data && resp.data[0];
        if (!dir) { setMsg(stMsg, '未选择目录'); return; }
        saveDir(key, dir, label);
      }).catch(function (e) {
        setMsg(stMsg, '选择器失败（' + (e && e.message ? e.message : e) + '），改为手工输入：', '');
        manualPick(key, label);
      });
    });
  }

  function manualPick(key, label) {
    var cur = storageData && ({
      storageDir: storageData.storageRoot, dataDir: storageData.dataDir,
      workspaceDir: storageData.workspace, modelsDir: storageData.modelsDir,
    })[key];
    var v = prompt('输入' + label + '的绝对路径（NAS 本机路径，须存在且可被 Strata 写入）：', cur || '');
    if (!v || !v.trim()) { setMsg(stMsg, '已取消'); return; }
    saveDir(key, v.trim(), label);
  }

  function saveDir(key, dir, label) {
    var body = {};
    body[key] = dir;
    if (key === 'storageDir') pendingStorageDir = dir;
    post('storage', body).then(function (r) {
      if (r.error) { setMsg(stMsg, '保存失败：' + r.error, 'err'); return; }
      var extra = '';
      if (r.hostApi && r.hostApi.attempted) {
        extra = r.hostApi.status === 200
          ? '（host 已切换模型目录并重新加载）'
          : '（host 切换模型目录失败：' + (r.hostApi.error || r.hostApi.status) + '，重启后按环境变量生效）';
      }
      setMsg(stMsg, label + '已保存：' + dir + extra + '。重启或迁移后生效。', 'ok');
      loadStorage();
    }).catch(function (e) { setMsg(stMsg, '保存失败：' + e.message, 'err'); });
  }

  // --- 开关 ---
  document.body.appendChild(btnEl);
  document.body.appendChild(panel);

  btnEl.addEventListener('click', function () {
    var showing = panel.style.display === 'block';
    if (showing) { panel.style.display = 'none'; return; }
    panel.style.display = 'block';
    loadUpdate(false);
    loadStorage();
  });
})();