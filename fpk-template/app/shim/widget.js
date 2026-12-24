/* Strata for fnOS — 应用内面板（并入官方侧栏「更多」菜单的对话框）
 *
 * 由 gateway shim 注入官方 UI（gateway.mjs 的 ADAPTER/WIDGET_TAG），仅网关入口
 * （/app/fn-strata）可见；8791 端口入口没有。功能：
 *   - 应用更新：检查本仓库 GitHub Release feed → 下载安装包（进度条 + sha256 校验）；
 *     不再应用内安装——下载完显示文件位置，去 fnOS 应用中心手动安装。首次下载
 *     提示选保存目录（之后沿用，可在「存储位置」改）；另有「前往 Releases」按钮。
 *     可在面板里改「更新源」（镜像站，默认 github.com）。
 *   - 存储位置：查看/修改存储根、数据、工作区、模型目录（fnOS SDK 目录选择器，
 *     不可用时退化为手工输入绝对路径）；换存储根后一键迁移旧数据并重启。
 *   - 原应用的「设置 → 关于 → 更新」区块与侧栏更新按钮被隐藏（应用更新只走这里）；
 *     入口挂在官方「更多」菜单，不再有右下角悬浮球。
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
    var b = el('button', { type: 'button', class: 'fw-b' + (cls ? ' ' + cls : ''), text: label });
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
    '.fnos-legacy-hidden{display:none!important}',
    '#fw-overlay{position:fixed;inset:0;z-index:2147483000;background:rgba(0,0,0,.45);',
    'display:none;align-items:center;justify-content:center;padding:16px}',
    '#fw-overlay.open{display:flex}',
    '#fw-panel{position:relative;width:min(440px,100%);max-height:min(82vh,760px);overflow:auto;',
    'background:#23262b;color:#e8eaed;border:1px solid #3a3d44;border-radius:12px;',
    'box-shadow:0 8px 30px rgba(0,0,0,.5);font:13px/1.55 system-ui,sans-serif;padding:16px}',
    '#fw-panel h3{margin:0 0 8px;font-size:13px;color:#9aa0a6;font-weight:600}',
    '#fw-panel .fw-sec{margin-bottom:4px}',
    '#fw-panel .fw-row{display:flex;justify-content:space-between;gap:8px;margin:3px 0}',
    '#fw-panel .fw-row b{font-weight:500;word-break:break-all;text-align:right}',
    '#fw-panel .fw-row span{color:#9aa0a6;flex-shrink:0}',
    '#fw-panel .fw-hint{color:#9aa0a6;font-size:11px;margin:4px 0}',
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
    '#fw-panel .fw-msg{margin:6px 0;color:#fdd663;word-break:break-all;white-space:pre-wrap}',
    '#fw-panel .fw-msg.ok{color:#81c995}',
    '#fw-panel .fw-msg.err{color:#f28b82}',
    '#fw-panel a{color:#8ab4f8}',
    '#fw-panel .fw-close{position:absolute;top:8px;right:10px;background:none;border:none;',
    'color:#9aa0a6;font-size:16px;cursor:pointer}',
    '#fw-panel .fw-src{margin:8px 0 0;padding-top:8px;border-top:1px solid #33353a}',
    '#fw-panel .fw-src input{width:100%;box-sizing:border-box;background:#1b1d21;',
    'border:1px solid #444b5a;color:#e8eaed;border-radius:8px;padding:6px 8px;',
    'font:12px ui-monospace,monospace;margin:2px 0 6px}',
    '#fw-panel .fw-src .fw-grid{grid-template-columns:1fr 1fr 1fr}',
    '.fw-menu-sep{height:1px;margin:6px 4px;background:var(--st-line,rgba(128,128,128,.25))}',
  ].join('');
  var st = document.createElement('style');
  st.id = 'fw-style';
  st.textContent = CSS;
  document.head.appendChild(st);

  // ================= 屏蔽原应用更新 UI + 「更多」菜单注入 =================
  // 官方「设置 → 关于 → 更新」整块：含 .settings-versions（Strata/Engine 版本行 +
  // 检查更新按钮）、自动检查开关、Installed engines/Diagnostics。只加 class，不改源码。
  function hideLegacyUpdates() {
    var secs = document.querySelectorAll('section.settings-section');
    for (var i = 0; i < secs.length; i++) {
      if (secs[i].querySelector('.settings-versions')) secs[i].classList.add('fnos-legacy-hidden');
    }
    var btns = document.querySelectorAll('.nav-update-btn');
    for (var j = 0; j < btns.length; j++) btns[j].classList.add('fnos-legacy-hidden');
    // 设置搜索的匹配 field 里也可能出现「自动检查更新」开关：label 与开关 aria-label 同源
    var fields = document.querySelectorAll('.field');
    for (var k = 0; k < fields.length; k++) {
      var lbl = fields[k].querySelector('.field__label');
      var sw = fields[k].querySelector('[role="switch"][aria-label]');
      if (!lbl || !sw) continue;
      var t = (lbl.textContent || '').trim();
      if (t && t === sw.getAttribute('aria-label') &&
          /update|更新|aktualis|mise|actualiz|обнов|atualiz|업데이트|עדכון|アプデ/i.test(t)) {
        fields[k].classList.add('fnos-legacy-hidden');
      }
    }
  }

  function menuIcon(inner) {
    var s = document.createElement('span');
    s.setAttribute('aria-hidden', 'true');
    s.style.display = 'inline-flex';
    s.innerHTML = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
      'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">' + inner + '</svg>';
    return s;
  }

  function addMoreMenuItems(menu, moreBtn) {
    var sep = el('div', { class: 'fw-menu-sep', role: 'separator' });
    var itemUpdate = el('button', {
      type: 'button', role: 'menuitem', class: 'menu__item', 'data-fnos-menu-item': 'update',
    });
    itemUpdate.appendChild(menuIcon(
      '<path d="M21 12a9 9 0 0 1-15.5 6.4"/><path d="M3 12a9 9 0 0 1 15.5-6.4"/>' +
      '<path d="M21 3v6h-6"/><path d="M3 21v-6h6"/>'));
    itemUpdate.appendChild(el('span', { text: '检查应用更新…' }));
    itemUpdate.addEventListener('click', function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      try { moreBtn.click(); } catch (e) { /* ignore */ }
      openPanel('update');
    });

    var itemStorage = el('button', {
      type: 'button', role: 'menuitem', class: 'menu__item', 'data-fnos-menu-item': 'storage',
    });
    itemStorage.appendChild(menuIcon(
      '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 12h18"/>' +
      '<path d="M7 16h.01"/><path d="M11 16h.01"/>'));
    itemStorage.appendChild(el('span', { text: '存储位置…' }));
    itemStorage.addEventListener('click', function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      try { moreBtn.click(); } catch (e) { /* ignore */ }
      openPanel('storage');
    });

    menu.appendChild(sep);
    menu.appendChild(itemUpdate);
    menu.appendChild(itemStorage);
  }

  // 「更多」菜单是 FloatingMenu 的 portal（body > div.menu[role=menu]）；它的
  // aria-label 与触发按钮的 aria-label 相同（tr("More")）。其他菜单不会命中。
  function injectMenuItems() {
    var moreBtn = document.querySelector('.nav__more[aria-haspopup="menu"]');
    if (!moreBtn || moreBtn.getAttribute('aria-expanded') !== 'true') return;
    var label = moreBtn.getAttribute('aria-label') || moreBtn.getAttribute('title') || '';
    if (!label) return;
    var menus = document.querySelectorAll('.menu[role="menu"]');
    for (var i = 0; i < menus.length; i++) {
      var m = menus[i];
      if (m.querySelector('[data-fnos-menu-item]')) continue;
      if (m.getAttribute('aria-label') !== label) continue;
      addMoreMenuItems(m, moreBtn);
    }
  }

  var domWorkScheduled = false;
  function scheduleDomWork() {
    if (domWorkScheduled) return;
    domWorkScheduled = true;
    setTimeout(function () { domWorkScheduled = false; hideLegacyUpdates(); injectMenuItems(); }, 0);
  }

  // 旧版缓存里可能有「Update available」结果：清掉（原更新检查已被网关屏蔽）。
  try { localStorage.removeItem('strata.update-check.v1'); } catch (e) { /* ignore */ }

  // ================= 对话框外壳 =================
  var overlay = el('div', { id: 'fw-overlay' });
  var panel = el('div', {
    id: 'fw-panel', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'fnOS 应用面板',
  });
  overlay.appendChild(panel);
  document.body.appendChild(overlay);

  var closeBtn = el('button', { type: 'button', class: 'fw-close', text: '×', 'aria-label': '关闭' });
  closeBtn.addEventListener('click', function () { closePanel(); });
  panel.appendChild(closeBtn);
  overlay.addEventListener('click', function (ev) { if (ev.target === overlay) closePanel(); });
  document.addEventListener('keydown', function (ev) {
    if (ev.key === 'Escape' && overlay.classList.contains('open')) closePanel();
  });

  var upSec = el('div', { class: 'fw-sec', 'data-sec': 'update' });
  var stSec = el('div', { class: 'fw-sec', 'data-sec': 'storage' });
  panel.appendChild(upSec);
  panel.appendChild(stSec);

  function openPanel(view) {
    overlay.classList.add('open');
    panel.setAttribute('data-view', view);
    upSec.style.display = view === 'update' ? '' : 'none';
    stSec.style.display = view === 'storage' ? '' : 'none';
    if (view === 'update') loadUpdate(false);
    else loadStorage();
  }
  function closePanel() {
    overlay.classList.remove('open');
    if (upPoll) { clearInterval(upPoll); upPoll = null; }
  }

  // ================= 应用更新 =================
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

  // --- 更新源（镜像站，默认 github.com）---
  var srcInfo = null;
  var srcRow = el('div', { class: 'fw-row' });
  srcRow.appendChild(el('span', { text: '更新源' }));
  var srcValueEl = el('b', { text: 'https://github.com（默认）' });
  srcRow.appendChild(srcValueEl);
  var srcToggle = btn('更改更新源…', '', function () {
    var open = srcBox.style.display === 'block';
    srcBox.style.display = open ? 'none' : 'block';
    if (!open) srcInput.value = (srcInfo && srcInfo.value) || '';
  });
  var srcBox = el('div', { class: 'fw-src', style: 'display:none' });
  var srcInput = document.createElement('input');
  srcInput.type = 'text';
  srcInput.setAttribute('aria-label', '更新源地址');
  srcInput.placeholder = 'https://github.com 或镜像站地址，或完整 feed URL（.json）';
  var srcHint = el('div', {
    class: 'fw-hint',
    text: '镜像站填 base 地址（与 github.com 同构路径），或完整 feed URL（以 .json 结尾）。默认 https://github.com',
  });
  var srcMsg = el('div', { class: 'fw-msg' });
  var srcBtns = el('div', { class: 'fw-grid' });
  srcBtns.appendChild(btn('保存', 'primary', function () { saveSource(srcInput.value); }));
  srcBtns.appendChild(btn('恢复默认', '', function () { saveSource(''); }));
  srcBtns.appendChild(btn('取消', '', function () { srcBox.style.display = 'none'; }));
  srcBox.appendChild(srcInput);
  srcBox.appendChild(srcHint);
  srcBox.appendChild(srcBtns);
  srcBox.appendChild(srcMsg);
  upSec.appendChild(srcRow);
  upSec.appendChild(srcToggle);
  upSec.appendChild(srcBox);

  var upPoll = null;
  var updateSeq = 0; // 只认最后一次 loadUpdate 的响应（改更新源/重试时旧请求可能晚到）
  var releasesUrl = 'https://github.com/pluto097/fn-strata/releases';
  var updateDirEl = null;
  function openReleases() {
    try { window.open(releasesUrl, '_blank', 'noopener,noreferrer'); } catch (e) { /* ignore */ }
  }
  function releasesButton() { return btn('前往 Releases', '', openReleases); }
  function setMsg(node, text, cls) {
    node.textContent = text || '';
    node.className = 'fw-msg' + (cls ? ' ' + cls : '');
  }
  function row(label, value) {
    return el('div', { class: 'fw-row' }, [el('span', { text: label }), el('b', { text: value })]);
  }
  function sourceLabel(s) {
    if (!s || s.kind === 'default' || !s.value) return 'https://github.com（默认）';
    return s.value + (s.kind === 'env' ? '（strata.env）' : '');
  }

  function saveSource(value) {
    var v = String(value == null ? '' : value).trim();
    setMsg(srcMsg, '保存中…');
    post('update/source', { source: v }).then(function (r) {
      if (r.error) { setMsg(srcMsg, '保存失败：' + r.error, 'err'); return; }
      if (r.source) {
        srcInfo = r.source;
        srcValueEl.textContent = sourceLabel(r.source);
      }
      srcBox.style.display = 'none';
      setMsg(srcMsg, '已保存更新源并清除缓存。', 'ok');
      loadUpdate(true);
    }).catch(function (e) { setMsg(srcMsg, '保存失败：' + e.message, 'err'); });
  }

  function loadUpdate(force) {
    var seq = ++updateSeq;
    clear(upRows); clear(upActions);
    setMsg(upMsg, force ? '检查中…' : '');
    api('update' + (force ? '?force=1' : '')).then(function (d) {
      if (seq !== updateSeq) return;
      clear(upRows);
      upRows.appendChild(row('当前版本', d.current || '未知'));
      if (d.latest) upRows.appendChild(row('最新版本', d.latest));
      if (d.strata_version) upRows.appendChild(row('Strata 版本', d.strata_version));
      if (d.cached) upRows.appendChild(row('（feed 缓存）', '6 小时内'));
      if (d.source) {
        srcInfo = d.source;
        srcValueEl.textContent = sourceLabel(d.source);
      }
      if (d.releasesUrl) releasesUrl = d.releasesUrl;
      var ddVal = el('b', { text: d.downloadDir || '未设置（首次下载时选择）' });
      updateDirEl = ddVal;
      upRows.appendChild(el('div', { class: 'fw-row' },
        [el('span', { text: '下载目录' }), ddVal]));
      if (d.changelog) {
        upCl.textContent = '更新内容：\n' + d.changelog;
        upCl.style.display = '';
      } else upCl.style.display = 'none';
      clear(upActions);
      function recheck() { loadUpdate(true); }
      if (d.feedError && !d.latest) {
        setMsg(upMsg, '检查更新失败：' + d.feedError + '（可重试，或在下方「更新源」填镜像站链接）', 'err');
        upActions.appendChild(btn('检查更新', '', recheck));
        upActions.appendChild(releasesButton());
        return;
      }
      if (!d.latest) {
        setMsg(upMsg, 'feed 里没有版本信息', 'err');
        upActions.appendChild(btn('检查更新', '', recheck));
        upActions.appendChild(releasesButton());
        return;
      }
      if (d.hasUpdate) {
        setMsg(upMsg, '发现新版本 ' + d.latest + (d.current ? '（当前 ' + d.current + '）' : ''));
        upActions.appendChild(btn('下载安装包', 'primary', function () { beginDownload(d); }));
        upActions.appendChild(btn('检查更新', '', recheck));
        upActions.appendChild(releasesButton());
      } else {
        setMsg(upMsg, d.current === d.latest ? '已是最新版本' : '当前版本不低于最新版', 'ok');
        upActions.appendChild(btn('检查更新', '', recheck));
        upActions.appendChild(releasesButton());
      }
      // 已有下载完成/进行中的包
      var u = d.update || readUpdateStateCache();
      if (u && u.status === 'done') showDownloaded(u);
      else if (u && u.status === 'downloading') { upProg.style.display = ''; pollDownload(); }
    }).catch(function (e) {
      if (seq !== updateSeq) return;
      setMsg(upMsg, '请求失败：' + e.message, 'err');
    });
  }
  var _lastUpdateState = null;
  function readUpdateStateCache() { return _lastUpdateState; }

  // 下载安装包前必须有下载目录；没有就提示选（首次下载），选完保存并立刻下载。
  function ensureDownloadDir(d, onDone) {
    chooseDir('安装包保存目录', d.downloadDir || '', function (dir) {
      post('update/download-dir', { dir: dir }).then(function (r) {
        if (r.error) { setMsg(upMsg, '保存下载目录失败：' + r.error, 'err'); return; }
        d.downloadDir = r.downloadDir || dir;
        if (updateDirEl) updateDirEl.textContent = d.downloadDir;
        setMsg(upMsg, '下载目录已保存：' + d.downloadDir, 'ok');
        onDone();
      }).catch(function (e) { setMsg(upMsg, '保存下载目录失败：' + e.message, 'err'); });
    }, function () { setMsg(upMsg, '已取消选择下载目录', ''); });
  }

  function beginDownload(d) {
    if (d.downloadDir) { startDownload(d); return; }
    setMsg(upMsg, '首次下载，请选择安装包保存目录…');
    ensureDownloadDir(d, function () { startDownload(d); });
  }

  function startDownload(info) {
    clear(upActions);
    upProg.style.display = '';
    setMsg(upMsg, '开始下载…');
    post('update/download', {
      url: info.url, sha256: info.sha256, filename: info.filename, version: info.latest,
    }).then(function (r) {
      if (r.error) {
        if (r.code === 'no_download_dir') {
          setMsg(upMsg, '请选择安装包保存目录…');
          info.downloadDir = '';
          ensureDownloadDir(info, function () { startDownload(info); });
          return;
        }
        setMsg(upMsg, '下载启动失败：' + r.error, 'err');
        return;
      }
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
          showDownloaded(s);
        } else if (s.status === 'error') {
          clearInterval(upPoll); upPoll = null;
          setMsg(upMsg, '下载失败：' + (s.error || '未知错误'), 'err');
          upActions.appendChild(btn('重试下载', '', function () { loadUpdate(true); }));
        }
      }).catch(function () { /* 轮询瞬断忽略 */ });
    }, 1200);
  }

  // 下载完成：不再有「安装更新」——显示文件位置 + 手动安装指引。
  function showDownloaded(s) {
    clear(upActions);
    upProg.style.display = '';
    upFill.style.width = '100%';
    upPct.textContent = s.sha256ok === false ? 'sha256 校验不通过！' : '下载完成，校验通过';
    setMsg(upMsg,
      '已下载安装包：' + (s.filename || '') + '\n保存位置：' + (s.path || '') + '\n' +
      '请在 fnOS 应用中心 → 手动安装 → 选择该文件。',
      s.sha256ok === false ? 'err' : 'ok');
    upActions.appendChild(btn('重新下载', '', function () {
      post('update/download', { url: s.url, sha256: s.sha256, filename: s.filename }).then(function (r) {
        if (r.error) { setMsg(upMsg, '下载启动失败：' + r.error, 'err'); return; }
        pollDownload();
      });
    }));
    upActions.appendChild(btn('检查更新', '', function () { loadUpdate(true); }));
    upActions.appendChild(releasesButton());
  }

  // ================= 存储位置 =================
  stSec.appendChild(el('h3', { text: '存储位置' }));
  var stRows = el('div', {});
  var stGrid = el('div', { class: 'fw-grid' });
  var stMig = el('div', {});
  var stMsg = el('div', { class: 'fw-msg' });
  stSec.appendChild(stRows);
  stSec.appendChild(stGrid);
  stSec.appendChild(stMig);
  stSec.appendChild(stMsg);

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
      stRows.appendChild(row('更新包下载目录', d.downloadDir || '未设置（首次下载时选择）'));
      clear(stGrid);
      stGrid.appendChild(btn('存储根…', '', function () { pickDir('storageDir', '存储根'); }));
      stGrid.appendChild(btn('数据目录…', '', function () { pickDir('dataDir', '数据目录'); }));
      stGrid.appendChild(btn('工作区…', '', function () { pickDir('workspaceDir', '工作区'); }));
      stGrid.appendChild(btn('模型目录…', '', function () { pickDir('modelsDir', '模型目录'); }));
      stGrid.appendChild(btn('下载目录…', '', function () { pickDownloadDir(); }));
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

  // 通用目录选择：fnOS SDK（@trimjs/web-app）优先，失败退化为手工输入。
  // 成功 → onDir(绝对路径)；取消 → onCancel()。
  function chooseDir(label, current, onDir, onCancel) {
    function manual() {
      var v = prompt('输入' + label + '的绝对路径（NAS 本机路径，须存在且可被 Strata 写入）：', current || '');
      if (!v || !v.trim()) { if (onCancel) onCancel(); return; }
      onDir(v.trim());
    }
    ensureSdk().then(function (TrimApp) {
      if (!TrimApp) { manual(); return; }
      var sdk;
      try { sdk = new TrimApp({ appName: 'fn-strata' }); }
      catch (e) { manual(); return; }
      var p;
      try {
        p = sdk.pickUserFile({ directory: true, sidebarGroup: ['myFiles', 'storage', 'external'] });
      } catch (e) { manual(); return; }
      if (!p || typeof p.then !== 'function') { manual(); return; }
      p.then(function (resp) {
        var dir = resp && resp.data && resp.data[0];
        if (!dir) { if (onCancel) onCancel(); return; }
        onDir(dir);
      }).catch(function () { manual(); });
    });
  }

  function pickDir(key, label) {
    setMsg(stMsg, '打开目录选择器…');
    var cur = storageData && ({
      storageDir: storageData.storageRoot, dataDir: storageData.dataDir,
      workspaceDir: storageData.workspace, modelsDir: storageData.modelsDir,
    })[key];
    chooseDir(label, cur || '', function (dir) { saveDir(key, dir, label); },
      function () { setMsg(stMsg, '已取消'); });
  }

  // 「存储位置」里改更新安装包的下载目录（与首次下载时选的是同一设置）。
  function pickDownloadDir() {
    setMsg(stMsg, '打开目录选择器…');
    chooseDir('更新包下载目录', (storageData && storageData.downloadDir) || '', function (dir) {
      post('update/download-dir', { dir: dir }).then(function (r) {
        if (r.error) { setMsg(stMsg, '保存下载目录失败：' + r.error, 'err'); return; }
        if (storageData) storageData.downloadDir = r.downloadDir;
        setMsg(stMsg, '更新包下载目录已保存：' + r.downloadDir, 'ok');
        loadStorage();
      }).catch(function (e) { setMsg(stMsg, '保存下载目录失败：' + e.message, 'err'); });
    }, function () { setMsg(stMsg, '已取消'); });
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

  // --- 启动：DOM 观察（隐藏原更新 UI / 注入「更多」菜单项）---
  function startDomWork() {
    hideLegacyUpdates();
    injectMenuItems();
    var mo = new MutationObserver(scheduleDomWork);
    mo.observe(document.body, { childList: true, subtree: true });
  }
  if (document.body) startDomWork();
  else document.addEventListener('DOMContentLoaded', startDomWork);
})();
