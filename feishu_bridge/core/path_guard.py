"""外发文件路径白名单（改进方案 rev3，A1）。

``send_file.py`` / ``send_image.py`` / ``drive.py upload`` 在发/传
本地文件之前调 ``ensure_sendable(path)``，被拒绝时抛错、调用方
以非 0 退出，不降级成文本提示（被拒绝是策略问题，不该悄悄绕过）。

规则：
- 先 ``os.path.realpath`` 再判断，防符号链接绕过。
- 必须位于允许根目录内：``./outgoing/``、``DOWNLOAD_DIR``、系统
  临时目录；``.env`` 的 ``SEND_ALLOWED_ROOTS``（逗号分隔）可追加。
- 无论在哪个目录，一律拒绝：``.env*``、``messages.db*``、
  ``wss_status.json``、``*.pem``、``*.key``、``id_rsa*``、路径含
  ``.ssh`` 或 ``.git`` 的文件。
- ``st_nlink > 1``（硬链接）一律拒绝，防止把敏感文件硬链进白名单目录。

用法（供脚本 import，不改 CLI 行为）::

    from feishu_bridge.core.path_guard import ensure_sendable
    try:
        real = ensure_sendable(path)
    except (ValueError, FileNotFoundError) as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
"""
import os
import tempfile

try:
    from dotenv import load_dotenv

    load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env"))
except ImportError:
    pass

# 一律拒绝的文件名规则（与目录无关）。
_DENIED_NAMES = ("wss_status.json",)
_DENIED_PREFIXES = (".env", "messages.db", "id_rsa")
_DENIED_SUFFIXES = (".pem", ".key")
_DENIED_COMPONENTS = (".ssh", ".git")


def _bridge_dir() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _resolve(p: str) -> str:
    p = (p or "").strip()
    if not p:
        return ""
    if not os.path.isabs(p):
        p = os.path.join(_bridge_dir(), p)
    return os.path.realpath(p)


def allowed_roots() -> list:
    """允许的发送根目录（realpath 后的绝对路径）。"""
    roots = [_resolve("outgoing")]
    roots.append(_resolve(os.environ.get("DOWNLOAD_DIR", "./downloads")))
    roots.append(os.path.realpath(tempfile.gettempdir()))
    for item in (os.environ.get("SEND_ALLOWED_ROOTS") or "").split(","):
        item = item.strip()
        if item:
            roots.append(_resolve(item))
    # 去重保序。
    seen, out = set(), []
    for r in roots:
        if r and r not in seen:
            seen.add(r)
            out.append(r)
    return out


def _deny_reason(realpath: str) -> str:
    name = os.path.basename(realpath)
    parts = realpath.split(os.sep)
    if name in _DENIED_NAMES:
        return f"文件名 {name!r} 在拒绝列表里"
    if any(name.startswith(p) for p in _DENIED_PREFIXES):
        return f"文件名 {name!r} 在拒绝列表里"
    if any(name.endswith(s) for s in _DENIED_SUFFIXES):
        return f"文件名 {name!r} 在拒绝列表里"
    for comp in _DENIED_COMPONENTS:
        if comp in parts:
            return f"路径含 {comp!r} 目录"
    return ""


def ensure_sendable(path: str) -> str:
    """校验待外发路径，返回 realpath；不合规则抛错。

    顺序：拒绝规则（realpath 后）→ 存在性 → 硬链接 → 允许根目录。
    """
    real = os.path.realpath(path or "")
    reason = _deny_reason(real)
    if reason:
        raise ValueError(
            f"路径不在允许范围：{path}（{reason}）；"
            f"允许的目录：{', '.join(allowed_roots())}")
    try:
        st = os.stat(real)
    except FileNotFoundError:
        raise FileNotFoundError(f"file not found: {path}")
    import stat as _stat
    if _stat.S_ISREG(st.st_mode) and st.st_nlink > 1:
        raise ValueError(
            f"路径不在允许范围：{path}（硬链接，st_nlink={st.st_nlink}）；"
            f"允许的目录：{', '.join(allowed_roots())}")
    roots = allowed_roots()
    if not any(real == r or real.startswith(r + os.sep) for r in roots):
        raise ValueError(
            f"路径不在允许范围：{path}；"
            f"允许的目录：{', '.join(roots)}")
    return real


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("用法: path_guard.py <文件路径>", file=sys.stderr)
        sys.exit(2)
    try:
        print(f"sendable: {ensure_sendable(sys.argv[1])}")
    except (ValueError, FileNotFoundError) as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
