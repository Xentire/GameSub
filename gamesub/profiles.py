from __future__ import annotations

import logging
import re
import shutil
import time
from pathlib import Path

from .config import project_root

_logger = logging.getLogger("gamesub.profiles")

DEFAULT_PROFILE = "default"
MAX_PROFILE_NAME_LENGTH = 48

_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


def sanitize_profile_name(name: str) -> str:
    """把用户输入的档案名清理成安全的 Windows 文件名（不含路径分隔符/非法字符）。"""
    text = _INVALID_CHARS.sub("_", str(name or "").strip())
    text = text.strip(" .")
    if not text:
        return ""
    if text.upper() in _RESERVED_NAMES:
        text = f"_{text}"
    text = text[:MAX_PROFILE_NAME_LENGTH].rstrip(" .")
    return text


def profiles_dir(root: Path | None = None) -> Path:
    base = Path(root) if root is not None else project_root()
    return base / "profiles"


def legacy_term_cache_path(root: Path | None = None) -> Path:
    base = Path(root) if root is not None else project_root()
    return base / "term_cache.json"


def profile_path(name: str, root: Path | None = None) -> Path:
    safe = sanitize_profile_name(name) or DEFAULT_PROFILE
    return profiles_dir(root) / f"{safe}.json"


def ensure_profile_store(root: Path | None = None) -> None:
    """创建 profiles 目录，并把旧版根目录 term_cache.json 迁移为 default 档案。

    只在 profiles 目录里还没有任何档案、且旧 term_cache.json 存在时迁移；
    迁移成功后旧文件重命名为 term_cache.json.legacy.bak，避免再次误读。
    """
    directory = profiles_dir(root)
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        _logger.warning("创建缓存档案目录失败：%s", directory, exc_info=True)
        return
    default_file = profile_path(DEFAULT_PROFILE, root)
    existing = sorted(directory.glob("*.json"))
    legacy = legacy_term_cache_path(root)
    if not existing and legacy.is_file():
        copied = False
        for _ in range(3):
            try:
                shutil.copy2(legacy, default_file)
                copied = True
                break
            except OSError:
                time.sleep(0.05)
        if copied:
            try:
                backup = legacy.with_name(legacy.name + ".legacy.bak")
                if backup.exists():
                    legacy.unlink()
                else:
                    legacy.replace(backup)
                _logger.info("已把旧 term_cache.json 迁移为缓存档案：%s", default_file)
            except OSError:
                _logger.warning("旧 term_cache.json 迁移后重命名失败", exc_info=True)
        else:
            _logger.warning("迁移旧 term_cache.json 失败，本次不创建空档案：%s", legacy)
        return
    if not existing and not legacy.exists() and not default_file.exists():
        try:
            default_file.write_text("{}\n", encoding="utf-8")
        except OSError:
            _logger.warning("创建默认缓存档案失败：%s", default_file, exc_info=True)


def list_profiles(root: Path | None = None) -> list[str]:
    """列出所有缓存档案名，默认档案排在第一位；至少会确保默认档案存在。"""
    ensure_profile_store(root)
    names = [p.stem for p in profiles_dir(root).glob("*.json") if p.is_file()]
    names = sorted(
        {name for name in names if sanitize_profile_name(name) == name},
        key=lambda name: (name.casefold() != DEFAULT_PROFILE, name.casefold()),
    )
    if DEFAULT_PROFILE not in names:
        names.insert(0, DEFAULT_PROFILE)
        if not profile_path(DEFAULT_PROFILE, root).exists():
            try:
                profile_path(DEFAULT_PROFILE, root).write_text("{}\n", encoding="utf-8")
            except OSError:
                pass
    return names


def create_profile(name: str, root: Path | None = None) -> str:
    """新建一个空缓存档案文件并返回实际档案名（清理后的名称）。"""
    safe = sanitize_profile_name(name)
    if not safe:
        raise ValueError("档案名不能为空，也不能包含 < > : \" / \\ | ? * 等字符。")
    ensure_profile_store(root)
    target = profile_path(safe, root)
    if target.exists():
        raise FileExistsError(f"缓存档案「{safe}」已存在。")
    target.write_text("{}\n", encoding="utf-8")
    return safe


def rename_profile(old: str, new: str, root: Path | None = None) -> str:
    """重命名缓存档案（默认档案不允许重命名）。"""
    old_safe = sanitize_profile_name(old) or DEFAULT_PROFILE
    new_safe = sanitize_profile_name(new)
    if old_safe == DEFAULT_PROFILE:
        raise ValueError("默认档案不能重命名。")
    if not new_safe:
        raise ValueError("新档案名不能为空，也不能包含 < > : \" / \\ | ? * 等字符。")
    if new_safe == old_safe:
        return old_safe
    ensure_profile_store(root)
    source = profile_path(old_safe, root)
    target = profile_path(new_safe, root)
    if not source.exists():
        raise FileNotFoundError(f"缓存档案「{old_safe}」不存在。")
    if target.exists():
        raise FileExistsError(f"缓存档案「{new_safe}」已存在。")
    source.replace(target)
    return new_safe


def delete_profile(name: str, root: Path | None = None) -> None:
    """删除一个缓存档案（默认档案不允许删除）。"""
    safe = sanitize_profile_name(name)
    if not safe or safe == DEFAULT_PROFILE:
        raise ValueError("默认档案不能删除。")
    ensure_profile_store(root)
    target = profile_path(safe, root)
    if target.exists():
        target.unlink()
