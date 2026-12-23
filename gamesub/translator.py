from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
from collections import OrderedDict, deque
from pathlib import Path

import requests

from .config import AppConfig
from .global_cache import GlobalCache, language_scope
from .profiles import DEFAULT_PROFILE, ensure_profile_store, profile_path, sanitize_profile_name
from .providers import (
    api_base_url,
    api_provider_preset,
    missing_api_credentials_hint,
    missing_key_hint,
    provider_preset,
    resolve_api_credentials,
    resolve_api_key,
)
from .subtitle import cjk_ratio, clean_translation, latin_ratio, normalize_text

_logger = logging.getLogger("gamesub.translator")

LANGUAGE_CHOICES: list[tuple[str, str]] = [
    ("en", "英语"),
    ("ja", "日语"),
    ("ko", "韩语"),
    ("zh-CN", "简体中文"),
    ("zh-TW", "繁体中文"),
    ("ru", "俄语"),
    ("fr", "法语"),
    ("de", "德语"),
    ("es", "西班牙语"),
    ("pt", "葡萄牙语"),
    ("auto", "自动检测"),
]
LANGUAGE_NAMES = dict(LANGUAGE_CHOICES)


class TranslationError(RuntimeError):
    pass


def build_system_prompt(
    source_language: str, target_language: str, *, strict: bool = False, simple: bool = False
) -> str:
    target = LANGUAGE_NAMES.get(target_language, target_language)
    source = LANGUAGE_NAMES.get(source_language, source_language)
    if simple:
        if source_language == "auto":
            return f"把下面的文本翻译成{target}，只输出{target}译文，不要输出原文："
        return f"把下面的{source}翻译成{target}，只输出{target}译文，不要输出{source}原文："
    if source_language == "auto":
        base = (
            f"你是专业的游戏字幕翻译。把用户给出的台词翻译成{target}，自然口语化，"
            "只输出译文，不要解释，不要加引号，不要保留原文。"
        )
    else:
        base = (
            f"你是专业的游戏字幕翻译。把用户给出的{source}台词翻译成{target}，自然口语化，"
            "只输出译文，不要解释，不要加引号，不要保留原文。"
        )
    if strict:
        base += f" 注意：必须使用{target}输出，绝对不能照抄{source}原文，不能输出原文或中英混杂。"
    return base


def is_valid_translation(source_text: str, translation: str, target_language: str) -> bool:
    """校验模型输出是否真的翻译成了目标语言，拦截小模型常见的“英译英”/原样照抄。"""
    text = (translation or "").strip()
    if not text:
        return False
    source_norm = normalize_text(source_text)
    if source_norm and normalize_text(text) == source_norm:
        return False
    target = (target_language or "").casefold()
    if target.startswith("zh"):
        has_cjk = any("\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff" for ch in text)
        return has_cjk and cjk_ratio(text) >= 0.25
    if target.startswith("ja"):
        return any(
            "\u3040" <= ch <= "\u30ff" or "\u3400" <= ch <= "\u9fff" for ch in text
        )
    if target.startswith("ko"):
        return any("\uac00" <= ch <= "\ud7af" for ch in text)
    if target.startswith("ru"):
        return any("\u0400" <= ch <= "\u04ff" for ch in text)
    if target.startswith(("en", "fr", "de", "es", "pt")):
        return latin_ratio(text) >= 0.5
    return True


def _attempt_plan(thinking_mode: str) -> tuple[tuple[bool, bool, bool], ...]:
    """返回 (strict, simple, thinking) 尝试序列。

    - off: 始终关闭思考，最多 3 次提示词重试（最快）
    - auto: 先用关闭思考重试，语言校验仍失败时最后再开思考试一次
    - on: 始终开启思考（更准但更慢）
    """
    mode = str(thinking_mode or "off").casefold()
    if mode == "on":
        return ((False, False, True), (True, False, True), (False, True, True))
    if mode == "auto":
        return (
            (False, False, False),
            (True, False, False),
            (False, True, False),
            (False, True, True),
        )
    return ((False, False, False), (True, False, False), (False, True, False))


def _translate_validated(request, config: AppConfig, text: str) -> str:
    """调用模型并校验输出语言；不通过时依次用严格提示词、极简提示词重试。"""
    attempts = _attempt_plan(getattr(config, "thinking_mode", "off"))
    last_cleaned = ""
    for strict, simple, thinking in attempts:
        cleaned = clean_translation(
            request(text, strict=strict, simple=simple, thinking=thinking)
        )
        if cleaned and is_valid_translation(text, cleaned, config.target_language):
            return cleaned
        if cleaned:
            last_cleaned = cleaned
    if not last_cleaned:
        raise TranslationError("模型返回了空译文")
    raise TranslationError(f"模型没有翻译成目标语言（{text!r} → {last_cleaned!r}）")


def _looks_like_qwen35(model: str) -> bool:
    name = model.casefold().replace("_", "-")
    return name.startswith(("qwen3.5", "qwen3-5", "qwen35"))


def _looks_like_openai_reasoning(model: str) -> bool:
    name = model.casefold().replace("_", "-")
    return name.startswith(("o1", "o3", "o4", "gpt-5"))


def _join_endpoint(base_url: str, endpoint: str) -> str:
    base = str(base_url or "").rstrip("/")
    endpoint = "/" + endpoint.lstrip("/")
    if base.endswith(endpoint):
        return base
    return base + endpoint


def _models_endpoint(base_url: str) -> str:
    base = str(base_url or "").rstrip("/")
    for suffix in ("/chat/completions", "/messages", "/completions"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
            break
    return base + "/models"


def _response_detail(response, limit: int = 300) -> str:
    text = str(getattr(response, "text", "") or "").strip()
    return text[:limit]


def _raise_http_error(response, label: str, base_url: str, model: str) -> None:
    status = int(getattr(response, "status_code", 0) or 0)
    detail = _response_detail(response)
    if status == 401:
        raise TranslationError(f"{label} API Key 无效或未授权（401）。请检查 API Key。{detail}")
    if status == 403:
        raise TranslationError(f"{label} 拒绝访问（403），请确认账号权限或模型是否可用。{detail}")
    if status == 404:
        raise TranslationError(
            f"{label} 模型或接口不存在（404）：模型 {model}，地址 {base_url}。{detail}"
        )
    if status == 429:
        raise TranslationError(f"{label} 请求过于频繁或额度不足（429），请稍后重试。{detail}")
    if status >= 400:
        raise TranslationError(f"{label} 请求失败（HTTP {status}，模型 {model}）：{detail}")


def _friendly_http_error(exc: Exception, base_url: str, model: str) -> str:
    return f"请求失败（{base_url}，模型 {model}）：{exc}"


_THINKING_KEYS = ("thinking", "reasoning_effort", "enable_thinking", "thinking_budget")
_THINKING_REJECT_HINTS = (
    "thinking",
    "reasoning",
    "unrecognized",
    "unknown",
    "extra",
    "unsupported",
    "not support",
    "invalid_request",
    "invalid parameter",
)


def _has_thinking_fields(payload: dict) -> bool:
    return any(key in payload for key in _THINKING_KEYS)


def _strip_thinking_fields(payload: dict) -> dict:
    return {key: value for key, value in payload.items() if key not in _THINKING_KEYS}


def _looks_like_thinking_rejection(status: int, text: str) -> bool:
    if status not in (400, 422):
        return False
    lowered = str(text or "").casefold()
    return any(hint in lowered for hint in _THINKING_REJECT_HINTS)


_CONTEXT_SYSTEM_HINT = (
    " 以下是最近几句对话上下文，仅用于理解语境、保持人名与语气一致；"
    "只输出当前这一句的译文，不要复述或翻译上下文。"
)


def _is_term_like(text: str) -> bool:
    """判断文本是否适合进入持久化小缓存：人名、菜单项、问候语、常用短句等稳定文本。

    限制长度与词数，避免把整段长对话或动态数字（帧数/分数/计时）写进小缓存。
    """
    raw = " ".join(str(text or "").split())
    if not raw or len(raw) > 80:
        return False
    if any(ch.isdigit() for ch in raw):
        return False
    return len(raw.split()) <= 12


def _is_short_term(text: str) -> bool:
    """短词/人名/问候语/日常短语：首次出现即可进入持久化缓存。"""
    raw = " ".join(str(text or "").split())
    if not raw:
        return False
    return len(raw) <= 32 and len(raw.split()) <= 4


# 较长句子（超过短词阈值）需要至少重复出现这么多次才写入持久化缓存，
# 避免只出现一次的剧情台词/错译被永久缓存。
_PERSIST_MIN_OCCURRENCES = 2


def _term_glossary_hint(provider, text: str) -> str:
    if provider is None:
        return ""
    try:
        matches = provider(text) or []
    except Exception:  # noqa: BLE001
        _logger.debug("术语匹配失败", exc_info=True)
        return ""
    if not matches:
        return ""
    pairs = "；".join(f"{src} → {dst}" for src, dst in matches)
    return f" 术语参考（必须沿用以下译名）：{pairs}。"


def _contains_term(text: str, term: str) -> bool:
    term = str(term or "").strip()
    if not term:
        return False
    if re.search(r"[A-Za-z]", term):
        pattern = r"(?<![A-Za-z])" + re.escape(term) + r"(?![A-Za-z])"
        return re.search(pattern, text, flags=re.IGNORECASE) is not None
    return term in text


# 这些常见菜单/UI 短词虽然也会进入术语缓存，但不应作为句子的译名参考，避免误伤普通句子
_GLOSSARY_STOPWORDS = frozenset(
    {
        "start", "continue", "exit", "quit", "options", "option", "settings", "setting",
        "back", "yes", "ok", "cancel", "save", "load", "auto", "skip", "next", "prev",
        "previous", "play", "resume", "new", "game", "menu", "help", "credits", "close",
        "open", "select", "confirm", "return", "apply", "done", "english", "japanese",
        "volume", "music", "sound", "fullscreen", "window", "retry", "restart", "pause",
        "inventory", "item", "items", "status", "level", "skill", "skills", "quest",
        "quests", "map", "chapter", "episode", "prologue", "epilogue", "tutorial",
        "difficulty", "normal", "easy", "hard", "story", "battle", "fight", "attack",
        "defend", "wait", "move", "talk", "shop", "gold", "none", "on", "off",
        "hello", "hi", "hey", "thanks", "thank", "please", "sorry", "goodbye", "bye",
        "morning", "afternoon", "evening", "night", "welcome", "farewell", "greetings",
        "a", "an", "the", "to", "of", "in", "at", "for", "with", "from", "by", "as",
        "and", "or", "but", "if", "so", "than", "too", "very", "just", "not", "no",
        "is", "are", "was", "were", "be", "been", "being", "am", "do", "does", "did",
        "have", "has", "had", "can", "could", "will", "would", "should", "may", "might",
        "must", "i", "me", "my", "you", "your", "he", "him", "his", "she", "her", "it",
        "its", "we", "us", "our", "they", "them", "their", "this", "that", "these",
        "those", "there", "here", "what", "which", "who", "whom", "whose", "when",
        "where", "why", "how", "all", "any", "some", "more", "most", "up", "down",
        "out", "over", "under", "again", "then", "once", "about", "into", "through",
        "during", "before", "after", "above", "below", "between", "each", "few", "other",
        "such", "own", "same", "only", "both", "until", "while", "because", "though",
        "although", "yet", "still", "also", "even", "ever", "never", "always", "often",
        "sometimes", "now", "well", "oh", "ah", "um", "uh", "hm", "hmm", "yeah", "yep",
        "nope",
    }
)


def _looks_like_glossary_term(src: str) -> bool:
    """把单个人名/专有名词（最多 3 个词）作为译名参考（AI 翻译的任意长度句子都会匹配），避免菜单词/整句误伤。"""
    text = str(src or "").strip()
    norm = normalize_text(text)
    if len(norm) < 3:
        return False
    if re.search(r"[A-Za-z]", text):
        words = text.split()
        if not (1 <= len(words) <= 3):
            return False
        for word in words:
            if not re.fullmatch(r"[A-Za-z][A-Za-z'\-]*", word):
                return False
            if len(word) < 2:
                return False
            if word.casefold() in _GLOSSARY_STOPWORDS:
                return False
        return True
    return True


class TermCache:
    """持久化的术语/人名/常用短句小缓存（同一通道/模型跨重启复用）。

    缓存写入在后台线程完成：翻译结果会先返回并显示到页面，随后后台线程把
    短文本/常用句写入内存缓存与当前缓存档案，不阻塞翻译与渲染；
    完全相同的文本再次出现时直接命中缓存，不再请求翻译 API / LLM。
    缓存按语言对 + 翻译通道/模型隔离，避免弱模型的错译污染更强模型；
    并按游戏分档案保存在 profiles/<档案名>.json（一个游戏一个文件，可随时切换）。
    """

    def __init__(self, path: Path | None = None, max_size: int = 300) -> None:
        if path is None:
            ensure_profile_store()
            path = profile_path(DEFAULT_PROFILE)
        self.path = Path(path)
        self._max_size = min(2000, max(20, int(max_size or 300)))
        self._lock = threading.Lock()
        self._io_lock = threading.Lock()
        # 值格式：(原文, 译文, 是否锁定)；锁定条目不会被 LRU 自动淘汰
        self._data: OrderedDict[tuple[str, str], tuple[str, str, bool]] = OrderedDict()
        # 本次运行内出现次数：长句需重复出现后才进入持久化缓存（不写入磁盘）
        self._seen: dict[tuple[str, str], int] = {}
        self._queue: deque[tuple[str, str, str]] = deque()
        self._queue_cond = threading.Condition()
        self._idle_event = threading.Event()
        self._idle_event.set()
        self._worker: threading.Thread | None = None
        self._closed = False
        self._mtime = 0
        self._load()

    @staticmethod
    def _file_mtime(path: Path) -> int:
        try:
            return path.stat().st_mtime_ns
        except OSError:
            return 0

    def _read_entries(self) -> list[tuple[tuple[str, str], tuple[str, str, bool]]]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError):
            _logger.warning("术语缓存读取失败，忽略：%s", self.path, exc_info=True)
            return []
        if not isinstance(raw, dict):
            return []
        loaded: list[tuple[tuple[str, str], tuple[str, str, bool]]] = []
        for prefix, entries in raw.items():
            if not isinstance(entries, dict):
                continue
            for key, value in entries.items():
                if isinstance(value, dict):
                    src = str(value.get("source") or key)
                    dst = str(value.get("translation") or "")
                    pinned = bool(value.get("pinned"))
                else:
                    src = str(key)
                    dst = str(value or "")
                    pinned = False
                if not key or not dst:
                    continue
                loaded.append(((str(prefix), str(key)), (src, dst, pinned)))
        return loaded

    def _replace_from_entries(
        self, loaded: list[tuple[tuple[str, str], tuple[str, str, bool]]]
    ) -> None:
        """用磁盘条目替换内存数据；超出上限时只淘汰未锁定条目中最早的，锁定条目全部保留。"""
        unpinned_count = sum(1 for _, (_, _, pinned) in loaded if not pinned)
        drop = max(0, unpinned_count - self._max_size)
        self._data.clear()
        for key, value in loaded:
            if not value[2] and drop > 0:
                drop -= 1
                continue
            self._data[key] = value

    def _load(self) -> None:
        self._mtime = self._file_mtime(self.path)
        self._replace_from_entries(self._read_entries())

    def reload_if_changed(self) -> bool:
        """检测当前缓存档案文件是否被外部修改（手动编辑/其他进程），有变化则重新加载。

        返回是否发生重载；调用方应同时清空内存整句 LRU，让新译文立即生效。
        """
        mtime = self._file_mtime(self.path)
        if mtime == self._mtime:
            return False
        # 等后台异步队列落盘，避免旧队列条目覆盖外部修改
        self.flush(2.0)
        mtime_after = self._file_mtime(self.path)
        if mtime_after == self._mtime:
            return False
        loaded = self._read_entries()
        with self._lock:
            self._replace_from_entries(loaded)
            self._seen.clear()
        self._mtime = mtime_after
        return True

    def switch_path(self, path: Path) -> None:
        """切换到另一个缓存档案文件（每个游戏一个档案）。

        先把当前档案的后台写入落盘并等待队列清空，再清空内存数据并加载新档案；
        切换到新路径后所有条目互不影响。
        """
        new_path = Path(path)
        if new_path == self.path:
            self.reload_if_changed()
            return
        self.flush(2.0)
        with self._io_lock:
            self.path = new_path
            loaded = self._read_entries()
            with self._lock:
                self._replace_from_entries(loaded)
                self._seen.clear()
            self._mtime = self._file_mtime(self.path)

    def _evict_locked(self) -> bool:
        """按 LRU 淘汰未锁定条目，使未锁定条目数不超过上限；锁定条目永不自动清理。"""
        unpinned_keys = [key for key, value in self._data.items() if not value[2]]
        overflow = len(unpinned_keys) - self._max_size
        if overflow <= 0:
            return False
        for key in unpinned_keys[:overflow]:
            self._data.pop(key, None)
        return True

    def _build_payload_locked(self) -> dict[str, dict[str, dict[str, object]]]:
        payload: dict[str, dict[str, dict[str, object]]] = {}
        for (prefix, key), (src, dst, pinned) in self._data.items():
            entry: dict[str, object] = {"source": src, "translation": dst}
            if pinned:
                entry["pinned"] = True
            payload.setdefault(prefix, {})[key] = entry
        return payload

    def _write_payload(self, payload: dict[str, dict[str, dict[str, object]]]) -> None:
        tmp = self.path.with_name(self.path.name + ".tmp")
        with self._io_lock:
            try:
                tmp.write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                )
                os.replace(tmp, self.path)
                self._mtime = self._file_mtime(self.path)
            except OSError:
                _logger.warning("术语缓存写入失败：%s", self.path, exc_info=True)

    def _key(self, prefix: str, text: str) -> tuple[str, str]:
        return prefix, normalize_text(text)

    def get(self, prefix: str, text: str) -> str | None:
        key = self._key(prefix, text)
        with self._lock:
            value = self._data.get(key)
            if value is not None:
                self._data.move_to_end(key)
            return value[1] if value is not None else None

    def note_occurrence(self, prefix: str, text: str) -> int:
        """记录本次运行中该文本出现的次数，用于判断是否“经常出现”。"""
        key = self._key(prefix, text)
        if not key[1]:
            return 0
        with self._lock:
            if len(self._seen) > 4000:
                self._seen.clear()
            count = self._seen.get(key, 0) + 1
            self._seen[key] = count
            return count

    def entries(self) -> list[dict[str, object]]:
        """返回当前所有缓存条目的快照（供查看/编辑窗口使用）。"""
        with self._lock:
            return [
                {
                    "prefix": prefix,
                    "key": key,
                    "source": src,
                    "translation": dst,
                    "pinned": pinned,
                }
                for (prefix, key), (src, dst, pinned) in self._data.items()
            ]

    def remove(self, prefix: str, text: str) -> bool:
        """删除单条缓存并立即落盘（显式删除，锁定条目也会删除）。"""
        key = self._key(prefix, text)
        with self._lock:
            existed = self._data.pop(key, None) is not None
            payload = self._build_payload_locked() if existed else None
        if payload is not None:
            self._write_payload(payload)
        return existed

    def set_pinned(self, prefix: str, text: str, pinned: bool) -> bool:
        """设置/取消条目的“锁定”状态：锁定条目不会被 LRU 淘汰，也不会被清空缓存清掉。"""
        key = self._key(prefix, text)
        with self._lock:
            value = self._data.get(key)
            if value is None:
                return False
            pinned = bool(pinned)
            self._data[key] = (value[0], value[1], pinned)
            self._data.move_to_end(key)
            if not pinned:
                self._evict_locked()
            payload = self._build_payload_locked()
        self._write_payload(payload)
        return True

    def set_max_size(self, max_size: int) -> None:
        """调整未锁定条目的最大数量（锁定条目不计入上限）。"""
        new_size = min(2000, max(20, int(max_size or 300)))
        with self._lock:
            if new_size == self._max_size:
                return
            self._max_size = new_size
            self._evict_locked()
            payload = self._build_payload_locked()
        self._write_payload(payload)

    def pinned_count(self) -> int:
        with self._lock:
            return sum(1 for value in self._data.values() if value[2])

    def legacy_count(self) -> int:
        """旧版全局前缀（如 en|zh-CN）下的条目数量：当前模型/通道不会读取它们。"""
        with self._lock:
            return sum(1 for prefix, _key in self._data if is_legacy_term_prefix(prefix))

    def prune_legacy(self, *, keep_pinned: bool = True) -> int:
        """清理旧版全局前缀的缓存条目，释放缓存上限并避免用户改错范围。

        默认保留锁定条目；返回实际清理的条数。
        """
        self.flush(2.0)
        with self._lock:
            keys = [
                key
                for key, value in self._data.items()
                if is_legacy_term_prefix(key[0]) and (not keep_pinned or not value[2])
            ]
            for key in keys:
                self._data.pop(key, None)
            payload = self._build_payload_locked() if keys else None
        if payload is not None:
            self._write_payload(payload)
        return len(keys)

    def put(self, prefix: str, text: str, translation: str) -> None:
        source = " ".join(str(text or "").split())
        target = str(translation or "").strip()
        if not source or not target:
            return
        key = self._key(prefix, source)
        if not key[1]:
            return
        with self._lock:
            existing = self._data.get(key)
            pinned = existing[2] if existing is not None else False
            self._data[key] = (source, target, pinned)
            self._data.move_to_end(key)
            self._evict_locked()
            payload = self._build_payload_locked()
        self._write_payload(payload)

    def put_async(self, prefix: str, text: str, translation: str) -> None:
        """非阻塞入队：由后台线程写入内存缓存和磁盘，不拖慢当前帧显示。"""
        source = " ".join(str(text or "").split())
        target = str(translation or "").strip()
        if not source or not target:
            return
        if not self._key(prefix, source)[1]:
            return
        self._ensure_worker()
        with self._queue_cond:
            if self._closed:
                return
            if len(self._queue) >= 512:
                self._queue.popleft()
            self._queue.append((prefix, source, target))
            self._idle_event.clear()
            self._queue_cond.notify()

    def _ensure_worker(self) -> None:
        with self._queue_cond:
            if self._closed:
                return
            if self._worker is not None and self._worker.is_alive():
                return
            self._worker = threading.Thread(
                target=self._worker_loop, name="gamesub-termcache", daemon=True
            )
            self._worker.start()

    def _worker_loop(self) -> None:
        while True:
            with self._queue_cond:
                while not self._queue and not self._closed:
                    self._queue_cond.wait(0.5)
                if self._closed and not self._queue:
                    self._idle_event.set()
                    return
                batch = list(self._queue)
                self._queue.clear()
            changed = False
            with self._lock:
                for prefix, source, target in batch:
                    key = self._key(prefix, source)
                    if not key[1]:
                        continue
                    existing = self._data.get(key)
                    if existing is not None and existing[2]:
                        # 用户锁定的条目不允许被后台自动翻译覆盖
                        continue
                    self._data[key] = (source, target, False)
                    self._data.move_to_end(key)
                    changed = True
                if changed:
                    self._evict_locked()
                payload = self._build_payload_locked() if changed else None
            if payload is not None:
                self._write_payload(payload)
            with self._queue_cond:
                if not self._queue:
                    self._idle_event.set()

    def flush(self, timeout: float = 2.0) -> bool:
        """等待后台缓存队列写完（测试/退出时用）。"""
        return self._idle_event.wait(timeout)

    def close(self, timeout: float = 2.0) -> None:
        with self._queue_cond:
            self._closed = True
            self._queue_cond.notify_all()
        worker = self._worker
        if worker is not None and worker.is_alive():
            worker.join(timeout)

    def match_terms(self, prefix: str, text: str, limit: int = 12) -> list[tuple[str, str]]:
        """找出当前文本中出现的已缓存术语（用于给 AI 提示译名）。"""
        source_text = str(text or "")
        if not source_text:
            return []
        with self._lock:
            items = list(self._data.items())
        matches: list[tuple[str, str]] = []
        for (entry_prefix, _key), (src, dst, _pinned) in items:
            if entry_prefix != prefix:
                continue
            if not _looks_like_glossary_term(src):
                continue
            if _contains_term(source_text, src):
                matches.append((src, dst))
        matches.sort(key=lambda pair: len(pair[0]), reverse=True)
        return matches[:limit]

    def clear(self, *, keep_pinned: bool = True) -> None:
        """清空缓存；默认保留锁定条目，只有显式 keep_pinned=False 才全部清空。"""
        self.flush(1.0)
        with self._queue_cond:
            self._queue.clear()
            self._idle_event.set()
        with self._lock:
            if keep_pinned:
                for key in [k for k, value in self._data.items() if not value[2]]:
                    self._data.pop(key, None)
            else:
                self._data.clear()
            self._seen.clear()
            payload = self._build_payload_locked()
        self._write_payload(payload)

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)


class _ContextSupport:
    """AI 翻译器共用的上下文历史与术语提示。"""

    def _init_context(self) -> None:
        self.glossary_provider = None
        self._history: list[tuple[str, str]] = []

    def _context_enabled(self) -> bool:
        return bool(getattr(self.config, "context_enabled", False))

    def _context_limit(self) -> int:
        return min(8, max(1, int(getattr(self.config, "context_turns", 3) or 3)))

    def _system_prompt(self, text: str, *, strict: bool, simple: bool) -> str:
        prompt = build_system_prompt(
            self.config.source_language,
            self.config.target_language,
            strict=strict,
            simple=simple,
        )
        prompt += _term_glossary_hint(getattr(self, "glossary_provider", None), text)
        if self._context_enabled():
            prompt += _CONTEXT_SYSTEM_HINT
        return prompt

    def _history_messages(self) -> list[dict[str, str]]:
        if not self._context_enabled():
            return []
        messages: list[dict[str, str]] = []
        for src, dst in self._history:
            messages.append({"role": "user", "content": src})
            messages.append({"role": "assistant", "content": dst})
        return messages

    def _remember(self, text: str, translation: str) -> None:
        if not self._context_enabled():
            return
        self._history.append((text, translation))
        limit = self._context_limit()
        while len(self._history) > limit or sum(len(a) + len(b) for a, b in self._history) > 600:
            if len(self._history) <= 1:
                break
            self._history.pop(0)


class OllamaTranslator(_ContextSupport):
    """通过 Ollama 原生 /api/chat 接口调用本地模型。

    原生接口支持 think=false、num_ctx、num_gpu、keep_alive 等参数，
    比 OpenAI 兼容层更适合小显存场景。
    """

    def __init__(self, config: AppConfig, session: requests.Session | None = None) -> None:
        self.config = config
        self.base_url = config.ollama_url.rstrip("/")
        self.session = session or requests.Session()
        self._supports_think: bool | None = None
        self._init_context()

    def _payload(
        self, text: str, *, strict: bool = False, simple: bool = False, thinking: bool = False
    ) -> dict:
        options: dict = {
            "temperature": 0,
            "num_ctx": int(self.config.num_ctx),
            "num_predict": 256,
        }
        if self.config.num_gpu >= 0:
            options["num_gpu"] = int(self.config.num_gpu)
        messages = [
            {
                "role": "system",
                "content": self._system_prompt(text, strict=strict, simple=simple),
            },
            *self._history_messages(),
            {"role": "user", "content": text},
        ]
        payload: dict = {
            "model": self.config.model,
            "stream": False,
            "keep_alive": self.config.keep_alive,
            "options": options,
            "messages": messages,
        }
        if self._supports_think is not False:
            payload["think"] = bool(thinking)
        return payload

    def _post_chat(self, payload: dict) -> dict:
        url = f"{self.base_url}/api/chat"
        try:
            response = self.session.post(url, json=payload, timeout=(3, self.config.timeout_s))
        except requests.RequestException as exc:
            raise TranslationError(
                f"无法连接 Ollama（{self.base_url}）。请确认 Ollama 已启动，或检查模型设置。\n{exc}"
            ) from exc
        if response.status_code == 400 and "think" in response.text.casefold():
            # 部分模型不支持 think 参数，去掉后重试一次
            self._supports_think = False
            payload = {key: value for key, value in payload.items() if key != "think"}
            try:
                response = self.session.post(url, json=payload, timeout=(3, self.config.timeout_s))
            except requests.RequestException as exc:
                raise TranslationError(f"无法连接 Ollama（{self.base_url}）：{exc}") from exc
        if response.status_code == 404:
            raise TranslationError(
                f"模型 {self.config.model} 不存在。请先执行：ollama pull {self.config.model}"
            )
        try:
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError) as exc:
            raise TranslationError(_friendly_http_error(exc, self.base_url, self.config.model)) from exc

    def _request(
        self, text: str, *, strict: bool = False, simple: bool = False, thinking: bool = False
    ) -> str:
        data = self._post_chat(self._payload(text, strict=strict, simple=simple, thinking=thinking))
        return str(data.get("message", {}).get("content", ""))

    def translate(self, text: str) -> str:
        result = _translate_validated(self._request, self.config, text)
        self._remember(text, result)
        return result

    def warmup(self) -> None:
        # 预热只负责把模型加载进显存/内存，不校验输出语言
        self._request("Hello.", strict=False, thinking=False)

    def list_models(self) -> list[str]:
        try:
            response = self.session.get(f"{self.base_url}/api/tags", timeout=4)
            response.raise_for_status()
            models = response.json().get("models", [])
        except (requests.RequestException, ValueError):
            return []
        return sorted({str(item.get("name", "")).strip() for item in models if item.get("name")}, key=str.casefold)


def _extract_openai_content(data: dict) -> str:
    message = data["choices"][0]["message"]
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                if part.get("type") in (None, "text", "output_text"):
                    parts.append(str(part.get("text") or ""))
        return "".join(parts)
    return str(content or "")


class OpenAICompatTranslator(_ContextSupport):
    """OpenAI 兼容接口：OpenAI、DeepSeek、通义千问 DashScope、Ollama /v1、LM Studio 等。"""

    def __init__(self, config: AppConfig, session: requests.Session | None = None) -> None:
        self.config = config
        engine = str(config.engine or "openai").casefold()
        if engine not in {"openai", "deepseek", "qwen"}:
            engine = "openai"
        self.provider = engine
        self.preset = provider_preset(engine)
        self.base_url = api_base_url(engine, config.openai_base_url)
        self.session = session or requests.Session()
        self._init_context()

    def _headers(self) -> dict[str, str]:
        key = resolve_api_key(self.provider, self.config.openai_api_key, self.base_url)
        if not key:
            raise TranslationError(missing_key_hint(self.provider))
        return {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        }

    def _payload(
        self, text: str, *, strict: bool = False, simple: bool = False, thinking: bool = False
    ) -> dict:
        payload: dict = {
            "model": self.config.model,
            "temperature": 0,
            "messages": [
                {
                    "role": "system",
                    "content": self._system_prompt(text, strict=strict, simple=simple),
                },
                *self._history_messages(),
                {"role": "user", "content": text},
            ],
        }
        if self.provider == "deepseek":
            # DeepSeek V4/chat：thinking.type=disabled 可关闭深度思考，显著提速
            payload["max_tokens"] = 1536 if thinking else 256
            payload["thinking"] = {"type": "enabled" if thinking else "disabled"}
        elif self.provider == "qwen":
            # DashScope 兼容接口：Qwen3 等混合推理模型通过 enable_thinking 控制
            payload["max_tokens"] = 1536 if thinking else 256
            payload["enable_thinking"] = bool(thinking)
        elif _looks_like_openai_reasoning(self.config.model):
            # OpenAI 推理模型（o 系列 / GPT-5）：关闭时用 low 尽量少思考
            payload.pop("temperature", None)
            payload["reasoning_effort"] = "medium" if thinking else "low"
        elif _looks_like_qwen35(self.config.model):
            # 本地 OpenAI 兼容接口上的 qwen3.5* 支持 reasoning_effort=none 关闭思考
            payload["reasoning_effort"] = "low" if thinking else "none"
        return payload

    def _post_chat(self, payload: dict, headers: dict[str, str]):
        url = _join_endpoint(self.base_url, "/chat/completions")
        try:
            response = self.session.post(
                url, headers=headers, json=payload, timeout=(5, self.config.timeout_s)
            )
        except requests.RequestException as exc:
            raise TranslationError(
                f"无法连接 {self.preset.label}（{self.base_url}）：{exc}"
            ) from exc
        if _has_thinking_fields(payload) and _looks_like_thinking_rejection(
            response.status_code, getattr(response, "text", "")
        ):
            # 某些模型/兼容网关不认识思考控制参数：去掉后重试一次
            retry_payload = _strip_thinking_fields(payload)
            try:
                response = self.session.post(
                    url, headers=headers, json=retry_payload, timeout=(5, self.config.timeout_s)
                )
            except requests.RequestException as exc:
                raise TranslationError(
                    f"无法连接 {self.preset.label}（{self.base_url}）：{exc}"
                ) from exc
        if response.status_code >= 400:
            _raise_http_error(response, self.preset.label, self.base_url, self.config.model)
        try:
            return response.json()
        except ValueError as exc:
            raise TranslationError(
                f"{self.preset.label} 返回了无法解析的内容（{self.base_url}）：{_response_detail(response)}"
            ) from exc

    def _request(
        self, text: str, *, strict: bool = False, simple: bool = False, thinking: bool = False
    ) -> str:
        headers = self._headers()
        payload = self._payload(text, strict=strict, simple=simple, thinking=thinking)
        data = self._post_chat(payload, headers)
        try:
            return _extract_openai_content(data)
        except (KeyError, IndexError, TypeError) as exc:
            raise TranslationError(
                f"{self.preset.label} 返回格式异常：{str(data)[:300]}"
            ) from exc

    def translate(self, text: str) -> str:
        result = _translate_validated(self._request, self.config, text)
        self._remember(text, result)
        return result

    def warmup(self) -> None:
        self._request("Hello.", strict=False, thinking=False)

    def list_models(self) -> list[str]:
        try:
            headers = self._headers()
        except TranslationError:
            return []
        url = _models_endpoint(self.base_url)
        try:
            response = self.session.get(url, headers=headers, timeout=8)
            response.raise_for_status()
            data = response.json().get("data", [])
        except (requests.RequestException, ValueError, AttributeError):
            return []
        return sorted({str(item.get("id", "")).strip() for item in data if item.get("id")}, key=str.casefold)


class ClaudeTranslator(_ContextSupport):
    """Anthropic Claude Messages API（/v1/messages）。"""

    def __init__(self, config: AppConfig, session: requests.Session | None = None) -> None:
        self.config = config
        self.preset = provider_preset("claude")
        self.base_url = api_base_url("claude", config.openai_base_url)
        self.session = session or requests.Session()
        self._init_context()

    def _headers(self) -> dict[str, str]:
        key = resolve_api_key("claude", self.config.openai_api_key, self.base_url)
        if not key:
            raise TranslationError(missing_key_hint("claude"))
        return {
            "x-api-key": key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }

    def _payload(
        self, text: str, *, strict: bool = False, simple: bool = False, thinking: bool = False
    ) -> dict:
        payload: dict = {
            "model": self.config.model,
            "max_tokens": 2048 if thinking else 256,
            "system": self._system_prompt(text, strict=strict, simple=simple),
            "messages": [
                *self._history_messages(),
                {"role": "user", "content": text},
            ],
        }
        if thinking:
            payload["thinking"] = {"type": "enabled", "budget_tokens": 1024}
        else:
            payload["temperature"] = 0
            payload["thinking"] = {"type": "disabled"}
        return payload

    def _post_messages(self, payload: dict, headers: dict[str, str]):
        url = _join_endpoint(self.base_url, "/messages")
        try:
            response = self.session.post(
                url, headers=headers, json=payload, timeout=(5, self.config.timeout_s)
            )
        except requests.RequestException as exc:
            raise TranslationError(
                f"无法连接 {self.preset.label}（{self.base_url}）：{exc}"
            ) from exc
        if _has_thinking_fields(payload) and _looks_like_thinking_rejection(
            response.status_code, getattr(response, "text", "")
        ):
            retry_payload = _strip_thinking_fields(payload)
            if "temperature" not in retry_payload:
                retry_payload["temperature"] = 0
            try:
                response = self.session.post(
                    url, headers=headers, json=retry_payload, timeout=(5, self.config.timeout_s)
                )
            except requests.RequestException as exc:
                raise TranslationError(
                    f"无法连接 {self.preset.label}（{self.base_url}）：{exc}"
                ) from exc
        if response.status_code >= 400:
            _raise_http_error(response, self.preset.label, self.base_url, self.config.model)
        try:
            return response.json()
        except ValueError as exc:
            raise TranslationError(
                f"{self.preset.label} 返回了无法解析的内容（{self.base_url}）：{_response_detail(response)}"
            ) from exc

    def _request(
        self, text: str, *, strict: bool = False, simple: bool = False, thinking: bool = False
    ) -> str:
        headers = self._headers()
        payload = self._payload(text, strict=strict, simple=simple, thinking=thinking)
        data = self._post_messages(payload, headers)
        content = data.get("content", [])
        if isinstance(content, str):
            return content
        parts: list[str] = []
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    parts.append(str(block.get("text") or ""))
        return "".join(parts)

    def translate(self, text: str) -> str:
        result = _translate_validated(self._request, self.config, text)
        self._remember(text, result)
        return result

    def warmup(self) -> None:
        self._request("Hello.", strict=False, thinking=False)

    def list_models(self) -> list[str]:
        try:
            headers = self._headers()
        except TranslationError:
            return []
        url = _models_endpoint(self.base_url)
        try:
            response = self.session.get(url, headers=headers, timeout=8)
            response.raise_for_status()
            data = response.json().get("data", [])
        except (requests.RequestException, ValueError, AttributeError):
            return []
        return sorted({str(item.get("id", "")).strip() for item in data if item.get("id")}, key=str.casefold)


# ---------------------------------------------------------------------- 机器翻译 API（腾讯云 TMT / 百度翻译）
_TENCENT_LANG = {
    "en": "en",
    "auto": "auto",
    "zh-CN": "zh",
    "zh-TW": "zh-TW",
    "ja": "ja",
    "ko": "ko",
    "ru": "ru",
    "fr": "fr",
    "de": "de",
    "es": "es",
    "pt": "pt",
}
_BAIDU_LANG = {
    "en": "en",
    "auto": "auto",
    "zh-CN": "zh",
    "zh-TW": "cht",
    "ja": "jp",
    "ko": "kor",
    "ru": "ru",
    "fr": "fra",
    "de": "de",
    "es": "spa",
    "pt": "pt",
}
_BAIDU_ERROR_HINTS = {
    "52001": "请求超时，请重试",
    "52002": "系统错误，请重试",
    "52003": "未授权用户：请检查 AppID 是否正确、是否已开通通用文本翻译",
    "54000": "必填参数为空",
    "54001": "签名错误：请检查 AppID 与密钥是否匹配",
    "54003": "访问频率受限（QPS 超限）：可调低 api_qps 或升级百度翻译版本",
    "54004": "账户余额不足",
    "54005": "长 query 请求频繁或文本过长",
    "58000": "客户端 IP 非法：请检查百度翻译开放平台的 IP 白名单设置",
    "58001": "译文语言方向不支持",
    "58002": "服务当前已关闭",
    "90107": "认证未通过或未生效",
}


def _map_language(mapping: dict[str, str], code: str, label: str) -> str:
    value = mapping.get(str(code or "").strip())
    if value is None:
        raise TranslationError(f"{label} 不支持语言代码：{code}")
    return value


class _RateLimiter:
    """按最小请求间隔限流，避免触发机器翻译 API 的 QPS 限制。"""

    def __init__(self, qps: float) -> None:
        self._interval = 1.0 / max(0.5, float(qps or 1.0))
        self._lock = threading.Lock()
        self._next_at = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            delay = max(0.0, self._next_at - now)
            self._next_at = max(now, self._next_at) + self._interval
        if delay > 0:
            time.sleep(delay)


def _translate_api_validated(request, config: AppConfig, text: str) -> str:
    """机器翻译 API 只请求一次：输出未通过语言校验时直接报错（同参数重试无意义）。"""
    cleaned = clean_translation(request(text))
    if not cleaned:
        raise TranslationError("翻译 API 返回了空译文")
    if not is_valid_translation(text, cleaned, config.target_language):
        raise TranslationError(f"翻译 API 输出未通过目标语言校验（{text!r} → {cleaned!r}）")
    return cleaned


def _tencent_authorization(
    secret_id: str,
    secret_key: str,
    *,
    host: str,
    service: str,
    action: str,
    payload: bytes,
    timestamp: int,
) -> str:
    """腾讯云 API 3.0 TC3-HMAC-SHA256 签名。"""
    date = time.strftime("%Y-%m-%d", time.gmtime(timestamp))
    content_type = "application/json; charset=utf-8"
    canonical_headers = (
        f"content-type:{content_type}\n"
        f"host:{host}\n"
        f"x-tc-action:{action.lower()}\n"
    )
    signed_headers = "content-type;host;x-tc-action"
    hashed_payload = hashlib.sha256(payload).hexdigest()
    canonical_request = f"POST\n/\n{canonical_headers}\n{signed_headers}\n{hashed_payload}"
    credential_scope = f"{date}/{service}/tc3_request"
    string_to_sign = (
        f"TC3-HMAC-SHA256\n{timestamp}\n{credential_scope}\n"
        f"{hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()}"
    )

    def _hmac(key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

    secret_date = _hmac(("TC3" + secret_key).encode("utf-8"), date)
    secret_service = _hmac(secret_date, service)
    secret_signing = _hmac(secret_service, "tc3_request")
    signature = hmac.new(secret_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    return (
        f"TC3-HMAC-SHA256 Credential={secret_id}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )


class TencentTranslator:
    """腾讯云机器翻译 TMT（TextTranslate，API 3.0，TC3-HMAC-SHA256 签名）。

    不走 SDK 依赖，直接用 requests + 标准库签名；单次请求 < 6000 字符，默认 5 QPS。
    """

    HOST = "tmt.tencentcloudapi.com"
    ENDPOINT = "https://tmt.tencentcloudapi.com"
    SERVICE = "tmt"
    VERSION = "2018-03-21"
    ACTION = "TextTranslate"

    def __init__(self, config: AppConfig, session: requests.Session | None = None) -> None:
        self.config = config
        self.preset = api_provider_preset("tencent")
        self.session = session or requests.Session()
        self.region = str(getattr(config, "tencent_region", "") or "ap-guangzhou").strip() or "ap-guangzhou"
        self._limiter = _RateLimiter(getattr(config, "api_qps", 5.0))

    def _credentials(self) -> tuple[str, str]:
        secret_id, secret_key = resolve_api_credentials(
            "tencent",
            getattr(self.config, "tencent_secret_id", ""),
            getattr(self.config, "tencent_secret_key", ""),
        )
        if not secret_id or not secret_key:
            raise TranslationError(missing_api_credentials_hint("tencent"))
        return secret_id, secret_key

    def _request(self, text: str, *, strict: bool = False, simple: bool = False, thinking: bool = False) -> str:
        secret_id, secret_key = self._credentials()
        payload_obj = {
            "SourceText": text,
            "Source": _map_language(_TENCENT_LANG, self.config.source_language, "腾讯云翻译"),
            "Target": _map_language(_TENCENT_LANG, self.config.target_language, "腾讯云翻译"),
            "ProjectId": 0,
        }
        payload = json.dumps(payload_obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        timestamp = int(time.time())
        headers = {
            "Authorization": _tencent_authorization(
                secret_id,
                secret_key,
                host=self.HOST,
                service=self.SERVICE,
                action=self.ACTION,
                payload=payload,
                timestamp=timestamp,
            ),
            "Content-Type": "application/json; charset=utf-8",
            "Host": self.HOST,
            "X-TC-Action": self.ACTION,
            "X-TC-Timestamp": str(timestamp),
            "X-TC-Version": self.VERSION,
            "X-TC-Region": self.region,
        }
        self._limiter.wait()
        try:
            response = self.session.post(
                self.ENDPOINT, headers=headers, data=payload, timeout=(5, self.config.timeout_s)
            )
        except requests.RequestException as exc:
            raise TranslationError(f"无法连接 {self.preset.label}（{self.ENDPOINT}）：{exc}") from exc
        try:
            data = response.json()
        except ValueError as exc:
            raise TranslationError(
                f"{self.preset.label} 返回了无法解析的内容（HTTP {response.status_code}）：{_response_detail(response)}"
            ) from exc
        resp = data.get("Response") if isinstance(data, dict) else None
        if not isinstance(resp, dict):
            raise TranslationError(f"{self.preset.label} 返回格式异常：{str(data)[:300]}")
        error = resp.get("Error")
        if isinstance(error, dict):
            code = str(error.get("Code") or "")
            message = str(error.get("Message") or "")
            raise TranslationError(self._friendly_error(code, message))
        if response.status_code >= 400:
            raise TranslationError(
                f"{self.preset.label} 请求失败（HTTP {response.status_code}）：{_response_detail(response)}"
            )
        return str(resp.get("TargetText") or "")

    def _friendly_error(self, code: str, message: str) -> str:
        lowered = code.casefold()
        if "signature" in lowered or "secretid" in lowered or "authfailure" in lowered:
            return f"腾讯云翻译认证失败（{code}）：请检查 SecretId / SecretKey 是否正确。{message}"
        if "requestlimitexceeded" in lowered:
            return f"腾讯云翻译请求过于频繁（{code}）：可调低 api_qps。{message}"
        if "nofreeamount" in lowered or "insufficient" in lowered or "arrears" in lowered:
            return f"腾讯云翻译免费额度已用完或账户欠费（{code}）：{message}"
        if "texttoolong" in lowered or "length" in lowered:
            return f"腾讯云翻译文本过长（{code}）：{message}"
        return f"腾讯云翻译失败（{code}）：{message}"

    def translate(self, text: str) -> str:
        return _translate_api_validated(self._request, self.config, text)

    def warmup(self) -> None:
        return

    def list_models(self) -> list[str]:
        return []


class BaiduTranslator:
    """百度翻译开放平台 通用文本翻译 API（MD5 签名）。"""

    ENDPOINT = "https://fanyi-api.baidu.com/api/trans/vip/translate"

    def __init__(self, config: AppConfig, session: requests.Session | None = None) -> None:
        self.config = config
        self.preset = api_provider_preset("baidu")
        self.session = session or requests.Session()
        self._limiter = _RateLimiter(getattr(config, "api_qps", 5.0))

    def _credentials(self) -> tuple[str, str]:
        app_id, secret = resolve_api_credentials(
            "baidu",
            getattr(self.config, "baidu_app_id", ""),
            getattr(self.config, "baidu_api_key", ""),
        )
        if not app_id or not secret:
            raise TranslationError(missing_api_credentials_hint("baidu"))
        return app_id, secret

    def _request(self, text: str, *, strict: bool = False, simple: bool = False, thinking: bool = False) -> str:
        app_id, secret = self._credentials()
        source = _map_language(_BAIDU_LANG, self.config.source_language, "百度翻译")
        target = _map_language(_BAIDU_LANG, self.config.target_language, "百度翻译")
        salt = str(int(time.time() * 1000))
        sign = hashlib.md5((app_id + text + salt + secret).encode("utf-8")).hexdigest()
        form = {"q": text, "from": source, "to": target, "appid": app_id, "salt": salt, "sign": sign}
        self._limiter.wait()
        try:
            response = self.session.post(self.ENDPOINT, data=form, timeout=(5, self.config.timeout_s))
        except requests.RequestException as exc:
            raise TranslationError(f"无法连接 {self.preset.label}（{self.ENDPOINT}）：{exc}") from exc
        try:
            data = response.json()
        except ValueError as exc:
            raise TranslationError(
                f"{self.preset.label} 返回了无法解析的内容（HTTP {response.status_code}）：{_response_detail(response)}"
            ) from exc
        if not isinstance(data, dict):
            raise TranslationError(f"{self.preset.label} 返回格式异常：{str(data)[:300]}")
        error_code = str(data.get("error_code") or "")
        if error_code and error_code != "0":
            hint = _BAIDU_ERROR_HINTS.get(error_code, str(data.get("error_msg") or ""))
            raise TranslationError(f"百度翻译失败（{error_code}）：{hint}")
        if response.status_code >= 400:
            raise TranslationError(
                f"{self.preset.label} 请求失败（HTTP {response.status_code}）：{_response_detail(response)}"
            )
        results = data.get("trans_result") or []
        parts = [str(item.get("dst") or "") for item in results if isinstance(item, dict)]
        return "\n".join(parts)

    def translate(self, text: str) -> str:
        return _translate_api_validated(self._request, self.config, text)

    def warmup(self) -> None:
        return

    def list_models(self) -> list[str]:
        return []


class HybridTranslator:
    """混合路由：按句长在机器翻译 API 与 AI 模型之间选择，主通道失败时自动回退到另一通道。"""

    def __init__(
        self,
        config: AppConfig,
        session: requests.Session | None = None,
        *,
        ai_translator=None,
        api_translator=None,
    ) -> None:
        self.config = config
        self.ai = ai_translator if ai_translator is not None else create_ai_translator(config, session=session)
        self.api = api_translator if api_translator is not None else create_api_translator(config, session=session)

    def _prefer_api(self, text: str) -> bool:
        threshold = int(getattr(self.config, "hybrid_threshold", 24) or 24)
        short_route = str(getattr(self.config, "hybrid_short_route", "api") or "api").casefold()
        is_short = len(text.strip()) <= threshold
        return is_short if short_route != "ai" else not is_short

    def translate(self, text: str) -> str:
        if self._prefer_api(text):
            primary, secondary = self.api, self.ai
            primary_label, secondary_label = "翻译 API", "AI 模型"
        else:
            primary, secondary = self.ai, self.api
            primary_label, secondary_label = "AI 模型", "翻译 API"
        try:
            return primary.translate(text)
        except TranslationError as primary_exc:
            try:
                return secondary.translate(text)
            except TranslationError as secondary_exc:
                raise TranslationError(
                    f"{primary_label} 失败（{primary_exc}）；回退 {secondary_label} 也失败（{secondary_exc}）"
                ) from secondary_exc

    def warmup(self) -> None:
        # 纯 API 通道不需要预热；混合模式只预热 AI，失败也不阻塞（翻译时还能回退到 API）
        try:
            self.ai.warmup()
        except Exception:  # noqa: BLE001
            _logger.warning("混合模式 AI 预热失败，将继续使用翻译 API 并在需要时回退", exc_info=True)

    def list_models(self) -> list[str]:
        return self.ai.list_models()


def create_ai_translator(config: AppConfig, session: requests.Session | None = None):
    engine = str(config.engine or "ollama").casefold()
    if engine == "claude":
        return ClaudeTranslator(config, session=session)
    if engine in {"openai", "deepseek", "qwen"}:
        return OpenAICompatTranslator(config, session=session)
    return OllamaTranslator(config, session=session)


def create_api_translator(config: AppConfig, session: requests.Session | None = None):
    provider = str(getattr(config, "api_provider", "tencent") or "tencent").casefold()
    if provider == "baidu":
        return BaiduTranslator(config, session=session)
    return TencentTranslator(config, session=session)


def create_translator(config: AppConfig, session: requests.Session | None = None):
    channel = str(getattr(config, "channel_mode", "ai") or "ai").casefold()
    if channel == "api":
        return create_api_translator(config, session=session)
    if channel == "hybrid":
        return HybridTranslator(config, session=session)
    return create_ai_translator(config, session=session)


class TranslationCache:
    """按归一化文本缓存译文，避免同一句字幕反复推理。"""

    def __init__(self, max_size: int = 512) -> None:
        self._max_size = max_size
        self._data: OrderedDict[tuple[str, str], str] = OrderedDict()
        self._lock = threading.Lock()

    def _key(self, prefix: str, text: str) -> tuple[str, str]:
        return prefix, normalize_text(text)

    def get(self, prefix: str, text: str) -> str | None:
        key = self._key(prefix, text)
        with self._lock:
            value = self._data.get(key)
            if value is not None:
                self._data.move_to_end(key)
            return value

    def put(self, prefix: str, text: str, translation: str) -> None:
        key = self._key(prefix, text)
        with self._lock:
            self._data[key] = translation
            self._data.move_to_end(key)
            while len(self._data) > self._max_size:
                self._data.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


def translator_scope(config: AppConfig) -> str:
    """当前翻译通道/引擎/模型的身份，用于隔离持久化缓存。"""
    engine = str(config.engine or "ollama")
    base = config.ollama_url if engine == "ollama" else config.openai_base_url
    channel = str(getattr(config, "channel_mode", "ai") or "ai")
    api_provider = str(getattr(config, "api_provider", "tencent") or "tencent")
    model = str(config.model or "")
    return f"{channel}|{engine}|{base}|{model}|{api_provider}"


def term_cache_prefix(config: AppConfig) -> str:
    """常用句/术语缓存前缀：语言对 + 通道/模型，避免弱模型错译污染强模型。"""
    return f"{config.source_language}|{config.target_language}|{translator_scope(config)}"


def is_legacy_term_prefix(prefix: str) -> bool:
    """判断是否为旧版全局前缀（仅语言对，如 en|zh-CN）。

    旧版本把所有模型的译文混存在全局前缀下；新版本按「语言对|通道|引擎|地址|模型|API」
    隔离查询，旧前缀条目当前配置不会再读取，只占缓存上限，需提示用户清理或迁移。
    """
    parts = str(prefix or "").split("|")
    return len(parts) < 3


class TranslationService:
    """翻译器 + 缓存（整句 LRU + 持久化常用短句/术语小缓存）的统一入口。"""

    def __init__(
        self,
        config: AppConfig,
        cache: TranslationCache | None = None,
        term_cache: TermCache | None = None,
        global_cache: GlobalCache | None = None,
    ) -> None:
        self.config = config
        self.translator = create_translator(config)
        self.cache = cache or TranslationCache()
        self.term_cache = term_cache
        if self.term_cache is None and getattr(config, "term_cache_enabled", True):
            ensure_profile_store()
            profile = sanitize_profile_name(getattr(config, "cache_profile", "") or "") or DEFAULT_PROFILE
            self.term_cache = TermCache(
                path=profile_path(profile),
                max_size=getattr(config, "term_cache_max_entries", 300),
            )
        # 用户手工维护的全局缓存：程序只读，不自动写入、不参与 LRU/清空
        self.global_cache = global_cache if global_cache is not None else GlobalCache()
        self._attach_glossary()

    @property
    def cache_prefix(self) -> str:
        engine = str(self.config.engine or "ollama")
        base = self.config.ollama_url if engine == "ollama" else self.config.openai_base_url
        channel = str(getattr(self.config, "channel_mode", "ai") or "ai")
        api_provider = str(getattr(self.config, "api_provider", "tencent") or "tencent")
        return (
            f"{channel}|{engine}|{base}|{self.config.model}|{self.config.thinking_mode}|"
            f"{api_provider}|{getattr(self.config, 'tencent_region', '')}|"
            f"{getattr(self.config, 'hybrid_short_route', 'api')}|{getattr(self.config, 'hybrid_threshold', 24)}|"
            f"{self.config.source_language}|{self.config.target_language}"
        )

    @property
    def _translator_scope(self) -> str:
        return translator_scope(self.config)

    @property
    def term_prefix(self) -> str:
        """常用句/术语缓存按语言对 + 通道/模型隔离，避免弱模型错译污染强模型。"""
        return term_cache_prefix(self.config)

    def _term_cache_active(self) -> bool:
        return self.term_cache is not None and bool(getattr(self.config, "term_cache_enabled", True))

    @property
    def global_scope(self) -> str:
        """全局缓存桶键：只按语言对区分，跨游戏档案/模型/通道共用。"""
        return language_scope(self.config.source_language, self.config.target_language)

    def _glossary_for(self, text: str) -> list[tuple[str, str]]:
        """合并全局词条与当前档案术语（全局优先），供 AI 提示词保持译名一致。"""
        global_matches: list[tuple[str, str]] = []
        if self.global_cache is not None:
            global_matches = [
                (src, dst)
                for src, dst in self.global_cache.scope_entries(self.global_scope)
                if _looks_like_glossary_term(src) and _contains_term(text, src)
            ]
        local_matches = (
            self.term_cache.match_terms(self.term_prefix, text)
            if self._term_cache_active()
            else []
        )
        seen: set[str] = set()
        merged: list[tuple[str, str]] = []
        for matches in (global_matches, local_matches):
            for src, dst in sorted(matches, key=lambda pair: len(pair[0]), reverse=True):
                norm = normalize_text(src)
                if not norm or norm in seen:
                    continue
                seen.add(norm)
                merged.append((src, dst))
                if len(merged) >= 12:
                    return merged
        return merged

    def _attach_glossary(self) -> None:
        target = self.translator.ai if isinstance(self.translator, HybridTranslator) else self.translator
        if hasattr(target, "glossary_provider"):
            target.glossary_provider = self._glossary_for

    def _remember_context(self, text: str, translation: str) -> None:
        target = self.translator.ai if isinstance(self.translator, HybridTranslator) else self.translator
        remember = getattr(target, "_remember", None)
        if callable(remember):
            try:
                remember(text, translation)
            except Exception:  # noqa: BLE001
                _logger.debug("更新上下文历史失败", exc_info=True)

    def _record_occurrence(self, text: str, translation: str) -> None:
        """按出现频率决定是否写入持久化常用句缓存。

        - 短词/人名/问候语/日常短语（≤4 词且 ≤32 字符）：首次出现即可写入；
        - 较长句子：同一运行内至少出现 2 次才写入，避免只出现一次的剧情台词被缓存；
        - 写缓存始终在后台异步进行，不阻塞当前译文显示。
        """
        if not self._term_cache_active() or not _is_term_like(text) or len(translation) > 120:
            return
        # 全局缓存已有完全相同词条：全局优先，不把全局译文回写进当前游戏档案
        if (
            self.global_cache is not None
            and self.global_cache.get(self.global_scope, text) is not None
        ):
            return
        if self.term_cache.get(self.term_prefix, text) is not None:
            return
        count = self.term_cache.note_occurrence(self.term_prefix, text)
        if _is_short_term(text) or count >= _PERSIST_MIN_OCCURRENCES:
            self.term_cache.put_async(self.term_prefix, text, translation)

    def note_cached_hit(self, text: str, translation: str) -> None:
        """流水线整句缓存命中时调用：累计出现次数，重复出现的长句才晋升到持久化缓存。"""
        self._record_occurrence(text, translation)

    def translate(self, text: str) -> tuple[str, bool, float]:
        """返回 (译文, 是否命中缓存, 耗时毫秒)。"""
        started = time.perf_counter()
        prefix = self.cache_prefix
        cached = self.cache.get(prefix, text)
        if cached is not None:
            self._remember_context(text, cached)
            self._record_occurrence(text, cached)
            return cached, True, (time.perf_counter() - started) * 1000.0
        # 用户手工维护的全局词条优先于当前游戏档案；命中只进内存整句 LRU，不写局部/全局文件
        if self.global_cache is not None:
            global_cached = self.global_cache.get(self.global_scope, text)
            if global_cached is not None:
                self.cache.put(prefix, text, global_cached)
                self._remember_context(text, global_cached)
                return global_cached, True, (time.perf_counter() - started) * 1000.0
        if self._term_cache_active():
            term_cached = self.term_cache.get(self.term_prefix, text)
            if term_cached is not None:
                self.cache.put(prefix, text, term_cached)
                self._remember_context(text, term_cached)
                return term_cached, True, (time.perf_counter() - started) * 1000.0
        translation = self.translator.translate(text)
        self.cache.put(prefix, text, translation)
        self._record_occurrence(text, translation)
        return translation, False, (time.perf_counter() - started) * 1000.0

    def warmup(self) -> None:
        self.translator.warmup()

    def list_models(self) -> list[str]:
        return self.translator.list_models()
