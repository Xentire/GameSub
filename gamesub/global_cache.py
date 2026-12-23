from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path

from .config import project_root
from .subtitle import normalize_text

_logger = logging.getLogger("gamesub.global_cache")

GLOBAL_CACHE_FILENAME = "global_cache.json"


def global_cache_path(root: Path | None = None) -> Path:
    base = Path(root) if root is not None else project_root()
    return base / GLOBAL_CACHE_FILENAME


def language_scope(source_language: str, target_language: str) -> str:
    """全局缓存的桶键：只按语言对区分，不绑定游戏档案、模型或通道。"""
    return f"{source_language or 'en'}|{target_language or 'zh-CN'}"


class GlobalCache:
    """用户手工维护的全局术语/常用句缓存（所有游戏档案共用）。

    程序对它**只读**：翻译查询、自动学习、LRU 淘汰、清空缓存、切换档案等自动流程
    都不会写入本文件；只有用户通过界面「全局词条」窗口点击「保存修改」，或手动编辑
    global_cache.json，才会改变它的内容。外部修改由 ``reload_if_changed()`` 检测重载。

    文件格式（按语言对分桶，值为归一化键 -> {source, translation}）::

        {
          "en|zh-CN": {
            "rance": {"source": "Rance", "translation": "兰斯"}
          }
        }
    """

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else global_cache_path()
        self._lock = threading.Lock()
        self._io_lock = threading.Lock()
        # scope -> {normalized_key: (source, translation)}
        self._data: dict[str, dict[str, tuple[str, str]]] = {}
        self._mtime = 0
        self._load()

    # ------------------------------------------------------------------ 读取 / 重载
    def _file_mtime(self) -> int:
        try:
            return self.path.stat().st_mtime_ns
        except OSError:
            return 0

    def _read_entries(self) -> dict[str, dict[str, tuple[str, str]]]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            _logger.warning("全局缓存读取失败，忽略：%s", self.path, exc_info=True)
            return {}
        if not isinstance(raw, dict):
            return {}
        data: dict[str, dict[str, tuple[str, str]]] = {}
        for scope, entries in raw.items():
            if not isinstance(entries, dict):
                continue
            bucket: dict[str, tuple[str, str]] = {}
            for key, value in entries.items():
                if isinstance(value, dict):
                    source = str(value.get("source") or key).strip()
                    translation = str(value.get("translation") or "").strip()
                else:
                    source = str(key).strip()
                    translation = str(value or "").strip()
                if not source or not translation:
                    continue
                bucket[normalize_text(source)] = (source, translation)
            if bucket:
                data[str(scope)] = bucket
        return data

    def _load(self) -> None:
        with self._io_lock:
            self._mtime = self._file_mtime()
            loaded = self._read_entries()
        with self._lock:
            self._data = loaded

    def reload_if_changed(self) -> bool:
        """检测 global_cache.json 是否被外部修改（手动编辑），有变化则重新加载。

        返回是否发生重载；调用方应清空内存整句 LRU，让新词条立即生效。
        """
        with self._io_lock:
            mtime = self._file_mtime()
            if mtime == self._mtime:
                return False
            loaded = self._read_entries()
            self._mtime = mtime
        with self._lock:
            self._data = loaded
        return True

    def get(self, scope: str, text: str) -> str | None:
        key = normalize_text(text)
        if not key:
            return None
        with self._lock:
            entry = self._data.get(str(scope), {}).get(key)
        return entry[1] if entry is not None else None

    def entries(self, scope: str | None = None) -> list[dict[str, str]]:
        with self._lock:
            scopes = [str(scope)] if scope is not None else list(self._data)
            items: list[dict[str, str]] = []
            for sc in scopes:
                for key, (source, translation) in self._data.get(sc, {}).items():
                    items.append(
                        {
                            "scope": sc,
                            "key": key,
                            "source": source,
                            "translation": translation,
                        }
                    )
        return items

    def scope_entries(self, scope: str) -> list[tuple[str, str]]:
        """当前语言对下的全部 (原文, 译文)，供 AI 术语参考合并。"""
        with self._lock:
            return list(self._data.get(str(scope), {}).values())

    def count(self) -> int:
        with self._lock:
            return sum(len(bucket) for bucket in self._data.values())

    def count_scope(self, scope: str) -> int:
        with self._lock:
            return len(self._data.get(str(scope), {}))

    # ------------------------------------------------------------------ 仅限用户手动保存
    def save_scope(self, scope: str, pairs: list[tuple[str, str]]) -> int:
        """人工编辑保存：用给定列表整体替换某个语言对下的词条，并原子写入文件。

        只应由界面的「全局词条」窗口/「升级为全局」按钮或测试显式调用；
        翻译流程、自动学习、LRU、清空缓存等不会调用本方法。
        """
        bucket: dict[str, tuple[str, str]] = {}
        for source, translation in pairs:
            src = " ".join(str(source or "").split())
            dst = " ".join(str(translation or "").split())
            if not src or not dst:
                continue
            bucket[normalize_text(src)] = (src, dst)
        scope_key = str(scope)
        with self._io_lock:
            with self._lock:
                if bucket:
                    self._data[scope_key] = bucket
                else:
                    self._data.pop(scope_key, None)
                payload: dict[str, dict[str, dict[str, str]]] = {}
                for sc, entries in self._data.items():
                    payload[sc] = {
                        key: {"source": source, "translation": translation}
                        for key, (source, translation) in entries.items()
                    }
            tmp = self.path.with_name(self.path.name + ".tmp")
            try:
                tmp.write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                os.replace(tmp, self.path)
                self._mtime = self._file_mtime()
            except OSError:
                _logger.warning("全局缓存写入失败：%s", self.path, exc_info=True)
        return len(bucket)
