"""Build-time fnOS UI patches for the pinned Strata source.

The upstream checkout is restored before this module runs. Every anchor is
checked before the first file is written, so a drifted source cannot leave a
half-patched checkout behind.
"""

from __future__ import annotations

import json
import re
from pathlib import Path


class UIPatchError(RuntimeError):
    """The pinned source no longer matches the fnOS UI patch set."""


_BRIDGE_HELPERS = """\

/** fnOS gateway bridge (shim-injected pick.js): only present under the fnOS app gateway. */
declare global {
  interface Window {
    __FNOS_PICK_DIR__?: (opts?: { title?: string; directory?: boolean; accept?: string[] }) => Promise<string | null>;
  }
}
export const hasFnosPicker = (): boolean =>
  typeof window !== 'undefined' && typeof window.__FNOS_PICK_DIR__ === 'function';
export const fnosPick = (opts: { title?: string; directory?: boolean; accept?: string[] } = {}): Promise<string | null> | undefined =>
  hasFnosPicker() ? window.__FNOS_PICK_DIR__!(opts) : undefined;

/** fnOS gateway: pick a NAS folder. null = cancelled; undefined = no bridge or SDK failure (caller falls back). */
export async function fnosChooseFolder(title = tr('Choose a folder on the NAS')): Promise<string | null | undefined> {
  try {
    const pending = fnosPick({ title });
    return pending === undefined ? undefined : (await pending) ?? null;
  } catch { return undefined; }
}
"""


_FNOS_ATTACH_FOLDER = """\
    // fnOS: 「添加文件夹」→ SDK 目录选择器 → 网关列目录/读文件 → 文本附件进 composer。
    // 桥不可用（直连 8791/LAN）→ 回退原生 webkitdirectory 文件夹选择。
    async function fnosAttachFolder() {
      const P = (window as unknown as { __FNOS_PREFIX__?: string }).__FNOS_PREFIX__ || '';
      let dir: string | null;
      try { dir = (await fnosPick({ title: tr('Choose a folder on the NAS') })) ?? null; }
      catch { folder.current?.click(); return; }
      if (!dir) return;
      try {
        const resp = await fetch(`${P}/__fnos/ls?dir=${encodeURIComponent(dir)}`);
        if (!resp.ok) throw new Error(((await resp.json().catch(() => ({}))) as { error?: string }).error || `HTTP ${resp.status}`);
        const data = await resp.json() as { entries: { name: string; path: string; isDir: boolean; bytes: number }[] };
        const fnosTextTypes = /\\.(?:txt|md|mdx|markdown|rst|csv|tsv|tsx?|jsx?|mjs|cjs|py|json|jsonc|jsonl|css|scss|less|html?|ya?ml|toml|xml|log|sql|sh|bash|ps1|bat|cmd|ini|cfg|conf|env)$/i;
        const picked: File[] = [];
        let total = 0;
        for (const ent of data.entries) {
          if (picked.length >= 64) break;
          if (ent.isDir || !fnosTextTypes.test(ent.name) || ent.bytes > 256 * 1024 || total + ent.bytes > 256 * 1024) continue;
          const fr = await fetch(`${P}/__fnos/read?file=${encodeURIComponent(ent.path)}`);
          if (!fr.ok) continue;
          const buf = await fr.arrayBuffer();
          if (total + buf.byteLength > 256 * 1024) continue;
          total += buf.byteLength;
          picked.push(new File([buf], ent.name, { type: 'text/plain' }));
        }
        if (!picked.length) { onError(tr('No text files found in that folder.')); return; }
        await addFilesLatest.current(picked);
      } catch (e) {
        onError(e instanceof Error ? e.message : String(e));
      }
    }
"""


# The engine-flags page is a grid of long, often unbroken flag names and notes.
# Keep those strings inside the narrow model-settings sheet instead of letting
# their intrinsic width widen the dialog and expose a horizontal scrollbar.
_ENGINE_FLAGS_WRAP_ANCHOR = """\
.native-mcp-disclosure__body > p {
  margin: 0;
  font-size: var(--st-fs-xs);
  line-height: 1.5;
}
"""

_ENGINE_FLAGS_WRAP_CSS = """\

/* fnOS: keep long engine flag and argument text inside the settings sheet. */
.native-engine-editor .native-engine-fields,
.native-engine-editor .native-flags-pane,
.native-engine-editor .native-flags-pane > .native-settings-group,
.native-engine-editor .native-setting-row,
.native-engine-editor .native-setting-row > span,
.native-engine-editor .native-flag-row__head,
.native-engine-editor .native-flag-control,
.native-engine-editor .native-add-row,
.native-engine-editor .native-add-row > * {
  min-width: 0;
  max-width: 100%;
}
.native-engine-editor .native-flags-pane {
  grid-template-columns: minmax(0, 1fr);
}
.native-engine-editor .native-flags-pane :is(h3, p) {
  overflow-wrap: anywhere;
}
.native-engine-editor .native-setting-row > span {
  overflow-wrap: anywhere;
}
.native-engine-editor .native-setting-row strong,
.native-engine-editor .native-flag-code {
  min-width: 0;
  max-width: 100%;
  overflow-wrap: anywhere;
}
.native-engine-editor .native-flag-row__head {
  align-items: flex-start;
}
.native-engine-editor .native-flag-row__head > strong {
  flex: 0 1 auto;
}
.native-engine-editor .native-flag-badge {
  flex: 0 0 auto;
}
.native-engine-editor .native-flag-code {
  display: block;
  width: fit-content;
  white-space: normal;
}
.native-engine-editor .native-flag-control > .st-btn {
  flex: none;
}
.native-engine-editor .native-arg-row {
  flex-wrap: wrap;
  align-items: flex-start;
}
.native-engine-editor .native-arg-flag {
  flex: 0 1 auto;
  min-width: 0;
  max-width: 100%;
  white-space: normal;
  overflow-wrap: anywhere;
}
.native-engine-editor .native-arg-val {
  flex: 1 1 14ch;
  min-width: 0;
  max-width: 100%;
  overflow: visible;
  text-overflow: clip;
  white-space: normal;
  overflow-wrap: anywhere;
}
.native-engine-editor .native-arg-remove {
  flex: none;
}
"""


# (label, path under src/, exact upstream text, replacement)
TEXT_PATCHES: list[tuple[str, str, str, str]] = [
    (
        "folder-pick: translated picker titles",
        "lib/folder-pick.ts",
        "import { ApiError, api } from './client';\n",
        "import { ApiError, api } from './client';\nimport { tr } from './i18n';\n",
    ),
    # v0.2.49 upstream hook: postWithFolderFallback gained a `browse` parameter and
    # now opens with `let message = '';`. Keep the upstream signature untouched and
    # insert the fnOS branch ahead of it, so cancel stays final and the whole
    # upstream flow (chooser, path entry, its own Browse button) remains as fallback.
    (
        "folder-pick: fnOS picker before the upstream chooser",
        "lib/folder-pick.ts",
        """\
export async function postWithFolderFallback<T>(url: string, signal?: AbortSignal, browse?: FolderPrompt['browse']): Promise<T | { cancelled: true }> {
  let message = '';
""",
        """\
export async function postWithFolderFallback<T>(url: string, signal?: AbortSignal, browse?: FolderPrompt['browse']): Promise<T | { cancelled: true }> {
  if (hasFnosPicker()) {
    let picked: string | null | undefined;
    try { picked = await fnosPick({ title: tr('Choose a folder on the NAS') }); }
    catch { picked = undefined; }
    // fnOS: pick in this browser and give the host an absolute NAS path.
    // Cancel is final; an unavailable/failed bridge falls through to Strata's own flow.
    if (signal?.aborted || picked === null) return { cancelled: true };
    if (picked) return await api.post<T>(url, { path: picked }, signal);
  }
  let message = '';
""",
    ),
    (
        "folder-pick: bridge declarations and helpers",
        "lib/folder-pick.ts",
        """\
export function pageIsOnThisComputer(hostname: string): boolean {
  return /^(localhost|127(\\.\\d{1,3}){3}|\\[?::1\\]?)$/i.test(hostname);
}
""",
        """\
export function pageIsOnThisComputer(hostname: string): boolean {
  return /^(localhost|127(\\.\\d{1,3}){3}|\\[?::1\\]?)$/i.test(hostname);
}
"""
        + _BRIDGE_HELPERS,
    ),
    (
        "Skills: allow the fnOS bridge from a remote page",
        "screens/Skills.tsx",
        "import { pageIsOnThisComputer, postWithFolderFallback } from '../lib/folder-pick';",
        "import { hasFnosPicker, pageIsOnThisComputer, postWithFolderFallback } from '../lib/folder-pick';",
    ),
    (
        "Skills: show Choose folder when the bridge is present",
        "screens/Skills.tsx",
        "  const local = pageIsOnThisComputer(window.location.hostname);",
        "  const local = hasFnosPicker() || pageIsOnThisComputer(window.location.hostname);",
    ),
    (
        "model import: import the fnOS picker",
        "components/ModelImportCheck.tsx",
        "import { tr } from '../lib/i18n';\n",
        "import { tr } from '../lib/i18n';\nimport { fnosPick, hasFnosPicker } from '../lib/folder-pick';\n",
    ),
    (
        "model import: choose before scanning",
        "components/ModelImportCheck.tsx",
        """\
            if (generation.current === id) setError(e instanceof Error ? e.message : String(e));
        } finally {
            if (generation.current === id) setPending(null);
        }
    }
    useEffect(() => {
""",
        """\
            if (generation.current === id) setError(e instanceof Error ? e.message : String(e));
        } finally {
            if (generation.current === id) setPending(null);
        }
    }
    async function choose() {
        if (busy) return;
        if (!hasFnosPicker()) { await check(''); return; }
        let picked: string | null | undefined;
        try { picked = await fnosPick({ title: tr('Choose a folder on the NAS') }); }
        catch { picked = undefined; }
        if (picked === null) return;
        await check(picked ?? '');
    }
    useEffect(() => {
""",
    ),
    (
        "model import: expose choose beside the shared picker",
        "components/ModelImportCheck.tsx",
        "copied: job?.state === 'done' ? copied : '', reject, generation, busy, picker, reason:",
        "copied: job?.state === 'done' ? copied : '', reject, generation, busy, choose, picker, reason:",
    ),
    (
        "model import: wire Choose folder to the bridge",
        "components/ModelImportCheck.tsx",
        """\
                <Btn icon="folder" disabled={disabled} onClick={() => void check('')}>{tr('Choose folder')}</Btn>
""",
        """\
                <Btn icon="folder" disabled={disabled} onClick={() => void choose()}>{tr(hasFnosPicker() ? 'Browse NAS' : 'Choose folder')}</Btn>
""",
    ),
    (
        "models folder: import the fnOS chooser",
        "components/ModelsFolderDialog.tsx",
        "import { tr, localeTag } from '../lib/i18n';",
        "import { tr, localeTag } from '../lib/i18n';\nimport { fnosChooseFolder } from '../lib/folder-pick';",
    ),
    (
        "models folder: pick the NAS folder before planning",
        "components/ModelsFolderDialog.tsx",
        """\
    async function pick(path = '') {
        if (blocked || pending || moving) return;
        setPending(true);
""",
        """\
    async function pick(path = '') {
        if (blocked || pending || moving) return;
        if (!path) {
            const picked = await fnosChooseFolder(tr('Choose a folder on the NAS'));
            if (picked === null) return;
            if (picked) path = picked;
        }
        setPending(true);
""",
    ),
    (
        "storage form: import the fnOS chooser",
        "components/SettingsStorage.tsx",
        "import { tr } from '../lib/i18n';",
        "import { tr } from '../lib/i18n';\nimport { fnosChooseFolder, hasFnosPicker } from '../lib/folder-pick';",
    ),
    (
        "storage form: add a bridge-only Browse button",
        "components/SettingsStorage.tsx",
        """\
            <div className="row"><Btn variant="primary" type="submit" disabled={pending || !!blocked || !directory.trim()}>
""",
        """\
            <div className="row">{hasFnosPicker() ? <Btn type="button" disabled={pending || !!blocked} onClick={() => { void fnosChooseFolder(tr('Choose a folder on the NAS')).then(picked => { if (picked) { setDirectory(picked); setError(''); } }); }}>{tr('Browse NAS')}</Btn> : null}<Btn variant="primary" type="submit" disabled={pending || !!blocked || !directory.trim()}>
""",
    ),
    (
        "local model import: import the fnOS chooser",
        "components/LocalModelImport.tsx",
        "import { tr } from '../lib/i18n';\n",
        "import { tr } from '../lib/i18n';\nimport { fnosChooseFolder } from '../lib/folder-pick';\n",
    ),
    (
        "local model import: add a bridge-only NAS button",
        "components/LocalModelImport.tsx",
        '<Btn type="submit" disabled={pending || !path.trim()}>{tr("Go")}</Btn></form>',
        """<Btn type="button" disabled={pending} onClick={() => { void fnosChooseFolder(tr('Choose a folder on the NAS')).then(picked => { if (picked) { setPath(picked); void browse(picked); } }); }}>{tr('Browse NAS')}</Btn><Btn type="submit" disabled={pending || !path.trim()}>{tr("Go")}</Btn></form>""",
    ),
    (
        "composer: import the fnOS picker",
        "components/ComposerControls.tsx",
        "import { busyDropKind } from '../lib/busy-drop';",
        "import { busyDropKind } from '../lib/busy-drop';\nimport { fnosPick, hasFnosPicker } from '../lib/folder-pick';",
    ),
    (
        "composer: attach NAS text files through the gateway",
        "components/ComposerControls.tsx",
        "    addFilesLatest.current = files => addFiles(files);",
        "    addFilesLatest.current = files => addFiles(files);\n" + _FNOS_ATTACH_FOLDER.rstrip("\n"),
    ),
    (
        "composer: route Add folder through the bridge",
        "components/ComposerControls.tsx",
        "onClick={() => { setMenu(false); folder.current?.click(); }}",
        "onClick={() => { setMenu(false); if (hasFnosPicker()) void fnosAttachFolder(); else folder.current?.click(); }}",
    ),
    (
        "HTTP compatibility: import the UUID fallback before app startup",
        "main.tsx",
        "import { installHostToken } from './lib/host-token';\n",
        "import { installHostToken } from './lib/host-token';\nimport { installFnOsUuidFallback } from './lib/fnos-uuid';\n",
    ),
    (
        "HTTP compatibility: install the UUID fallback before requests",
        "main.tsx",
        "installHostToken();   // #7130: before any request, the page's changes carry the host's launch secret\n",
        "installFnOsUuidFallback();   // fnOS: the LAN page is HTTP, where crypto.randomUUID is not exposed\ninstallHostToken();   // #7130: before any request, the page's changes carry the host's launch secret\n",
    ),
    (
        "monitor: open the pop-out inside the fnOS gateway",
        "screens/Monitor.tsx",
        """\
              onClick={() => {
                void api.post<{ opened?: boolean }>('/api/shell/monitor-window', {})
                  .then((r) => { if (!r?.opened) window.open('/?monitorWindow=1', 'strata-monitor', 'width=560,height=680'); })
                  .catch(() => { window.open('/?monitorWindow=1', 'strata-monitor', 'width=560,height=680'); });
              }}
""",
        """\
              onClick={() => {
                // fnOS has no desktop shell and the gateway adds an app prefix.
                // Open synchronously so browsers keep the click's popup permission.
                const prefix = (window as unknown as { __FNOS_PREFIX__?: string }).__FNOS_PREFIX__;
                if (prefix) {
                  window.open(`${prefix}/?monitorWindow=1`, 'strata-monitor', 'width=560,height=680');
                  return;
                }
                void api.post<{ opened?: boolean }>('/api/shell/monitor-window', {})
                  .then((r) => { if (!r?.opened) window.open('/?monitorWindow=1', 'strata-monitor', 'width=560,height=680'); })
                  .catch(() => { window.open('/?monitorWindow=1', 'strata-monitor', 'width=560,height=680'); });
              }}
""",
    ),
    (
        "engine flags: wrap long text inside the settings sheet",
        "styles/native-engine-editor.css",
        _ENGINE_FLAGS_WRAP_ANCHOR,
        _ENGINE_FLAGS_WRAP_ANCHOR + _ENGINE_FLAGS_WRAP_CSS,
    ),
]


_LOCALE_STRINGS = [
    ("Browse NAS", "浏览 NAS"),
    ("Choose a folder on the NAS", "选择 NAS 上的文件夹"),
    ("No text files found in that folder.", "该文件夹里没有找到文本文件。"),
]


_FNOS_UUID_MODULE = """\
/**
 * fnOS compatibility: browsers only expose crypto.randomUUID() in a secure
 * context. The NAS UI is served over plain HTTP on the LAN, where
 * crypto.getRandomValues() is still available.
 *
 * Install an RFC 4122 version 4 UUID fallback before the app starts. Native
 * implementations are never replaced, and browsers without getRandomValues
 * keep their existing behavior.
 */
type RandomUuid = () => `${string}-${string}-${string}-${string}-${string}`;

export function installFnOsUuidFallback(): void {
  const c = globalThis.crypto as (Crypto & { randomUUID?: RandomUuid }) | undefined;
  if (!c || typeof c.randomUUID === 'function' || typeof c.getRandomValues !== 'function') return;

  const randomUUID: RandomUuid = () => {
    const bytes = new Uint8Array(16);
    c.getRandomValues(bytes);
    bytes[6] = (bytes[6] & 0x0f) | 0x40; // version 4
    bytes[8] = (bytes[8] & 0x3f) | 0x80; // RFC 4122 variant
    const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}` as ReturnType<RandomUuid>;
  };

  Object.defineProperty(c, 'randomUUID', {
    value: randomUUID,
    configurable: true,
    writable: true,
  });
}
"""


# Files added to the upstream checkout. They must not already exist, so an
# upstream change cannot be silently overwritten by this compatibility code.
ADDED_FILES: dict[str, str] = {
    "lib/fnos-uuid.ts": _FNOS_UUID_MODULE,
}


def remove_fnos_added_files(work: Path) -> None:
    """Remove files a previous patch run added; git reset does not remove them."""
    for rel in ADDED_FILES:
        (work / "src" / rel).unlink(missing_ok=True)


def _ensure_locale_strings(src: Path) -> None:
    loc = src / "locales"
    en_path, zh_path = loc / "ui-en.json", loc / "ui-zh.json"
    en = json.loads(en_path.read_text(encoding="utf-8"))
    zh = json.loads(zh_path.read_text(encoding="utf-8"))
    en_by_val = {v: k for k, v in en.items()}
    zh_by_val = {v: k for k, v in zh.items()}
    mx = max((int(k[2:]) for k in en if re.fullmatch(r"ui\d+", k)), default=0)
    changed = False
    for v_en, v_zh in _LOCALE_STRINGS:
        kid = en_by_val.get(v_en)
        if kid is None:
            mx += 1
            kid = f"ui{mx}"
            en_by_val[v_en] = kid
            changed = True
        en[kid] = v_en
        zkid = zh_by_val.get(v_zh, kid)
        if zkid not in zh:
            zh[zkid] = v_zh
            changed = True
    if changed:
        for path, obj in ((en_path, en), (zh_path, zh)):
            path.write_bytes((json.dumps(obj, indent=1, ensure_ascii=False) + "\n").encode("utf-8"))


def apply_fnos_ui_patches(work: Path) -> int:
    """Validate and apply all fnOS UI edits to a pristine Strata checkout."""
    src = work / "src"
    if not (src / "lib" / "folder-pick.ts").exists():
        raise UIPatchError("UI source layout changed: src/lib/folder-pick.ts missing")

    problems: list[str] = []
    texts: dict[Path, str] = {}
    for label, rel, old, _new in TEXT_PATCHES:
        path = src / rel
        if not path.exists():
            problems.append(f"{label}: target src/{rel} is missing")
            continue
        text = path.read_text(encoding="utf-8")
        count = text.count(old)
        if count == 0:
            problems.append(f"{label}: anchor missing in src/{rel} (upstream drift?)")
        elif count != 1:
            problems.append(f"{label}: anchor appears {count} times in src/{rel}, expected once")
        texts[path] = text

    for rel in ADDED_FILES:
        path = src / rel
        if path.exists():
            problems.append(f"fnOS added file: src/{rel} already exists upstream")
        elif not path.parent.is_dir():
            problems.append(f"fnOS added file: parent of src/{rel} is missing")

    loc = src / "locales"
    for name in ("ui-en.json", "ui-zh.json"):
        path = loc / name
        if not path.exists():
            problems.append(f"fnOS UI strings: locale src/locales/{name} is missing")
        else:
            try:
                json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                problems.append(f"fnOS UI strings: invalid src/locales/{name}: {exc}")

    if problems:
        raise UIPatchError(
            f"fnOS UI patches: {len(problems)} problem(s) in the pinned Strata source; nothing was written:\n  - "
            + "\n  - ".join(problems)
        )

    # Validation is complete; apply all text edits and only then the locale additions.
    replaced: dict[Path, str] = {}
    for _label, _rel, old, new in TEXT_PATCHES:
        path = src / _rel
        current = replaced.get(path, texts[path])
        replaced[path] = current.replace(old, new, 1)
    for path, text in replaced.items():
        path.write_bytes(text.encode("utf-8"))
    for rel, text in ADDED_FILES.items():
        (src / rel).write_bytes(text.encode("utf-8"))
    _ensure_locale_strings(src)
    return len(TEXT_PATCHES) + len(ADDED_FILES)
