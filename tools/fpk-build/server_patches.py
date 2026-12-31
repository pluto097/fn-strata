"""Build-time fnOS patches for the pinned Strata host server.

The upstream checkout is restored before this module runs. All anchors are
validated before a file is written, so source drift cannot leave a partial
patch behind.
"""

from __future__ import annotations

from pathlib import Path


class ServerPatchError(RuntimeError):
    """The pinned host no longer matches the fnOS server patch set."""


TEXT_PATCHES: list[tuple[str, str, str, str]] = [
    (
        "serving: keep the server's own API address on loopback",
        "serving.mjs",
        """\
export function baseUrl() {
  const host = isLocal() ? '127.0.0.1' : localIp();
  return `http://${host}:${port}/v1`;
}
""",
        """\
export function baseUrl() {
  const host = isLocal() ? '127.0.0.1' : localIp();
  return `http://${host}:${port}/v1`;
}

/** The address used from this server itself. A wildcard listener accepts loopback even when its LAN address is advertised. */
export function localBaseUrl() {
  const host = isLocal() || ['0.0.0.0', '::', '[::]'].includes(bindHost) ? '127.0.0.1' : localIp();
  return `http://${host}:${port}/v1`;
}
""",
    ),
    (
        "serving: publish the loopback address as localUrl",
        "serving.mjs",
        "    localUrl: baseUrl(),\n",
        "    localUrl: localBaseUrl(),\n",
    ),
]


def apply_fnos_server_patches(work: Path) -> int:
    """Validate and apply all fnOS host-server edits to a pristine checkout."""
    server = work / "server"
    if not (server / "serving.mjs").exists():
        raise ServerPatchError("host source layout changed: server/serving.mjs missing")

    problems: list[str] = []
    texts: dict[Path, str] = {}
    for label, rel, old, _new in TEXT_PATCHES:
        path = server / rel
        if not path.exists():
            problems.append(f"{label}: target server/{rel} is missing")
            continue
        text = path.read_text(encoding="utf-8")
        count = text.count(old)
        if count == 0:
            problems.append(f"{label}: anchor missing in server/{rel} (upstream drift?)")
        elif count != 1:
            problems.append(f"{label}: anchor appears {count} times in server/{rel}, expected once")
        texts[path] = text

    if problems:
        raise ServerPatchError(
            f"fnOS server patches: {len(problems)} problem(s) in the pinned Strata source; nothing was written:\n  - "
            + "\n  - ".join(problems)
        )

    replaced: dict[Path, str] = {}
    for _label, _rel, old, new in TEXT_PATCHES:
        path = server / _rel
        current = replaced.get(path, texts[path])
        replaced[path] = current.replace(old, new, 1)
    for path, text in replaced.items():
        path.write_bytes(text.encode("utf-8"))
    return len(TEXT_PATCHES)
