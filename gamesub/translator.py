from __future__ import annotations

import logging
import re
import threading
import time
from collections import OrderedDict

import requests

from .config import AppConfig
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


def _translate_validated(request, config: AppConfig, text: str) -> str:
    """调用模型并校验输出语言；不通过时依次用严格提示词、极简提示词重试。"""
    attempts = ((False, False), (True, False), (False, True))
    last_cleaned = ""
    for strict, simple in attempts:
        cleaned = clean_translation(request(text, strict=strict, simple=simple))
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


def _friendly_http_error(exc: Exception, base_url: str, model: str) -> str:
    return f"本地模型请求失败（{base_url}，模型 {model}）：{exc}"


class OllamaTranslator:
    """通过 Ollama 原生 /api/chat 接口调用本地模型。

    原生接口支持 think=false、num_ctx、num_gpu、keep_alive 等参数，
    比 OpenAI 兼容层更适合小显存场景。
    """

    def __init__(self, config: AppConfig, session: requests.Session | None = None) -> None:
        self.config = config
        self.base_url = config.ollama_url.rstrip("/")
        self.session = session or requests.Session()
        self._supports_think: bool | None = None

    def _payload(self, text: str, *, strict: bool = False, simple: bool = False) -> dict:
        options: dict = {
            "temperature": 0,
            "num_ctx": int(self.config.num_ctx),
            "num_predict": 256,
        }
        if self.config.num_gpu >= 0:
            options["num_gpu"] = int(self.config.num_gpu)
        payload: dict = {
            "model": self.config.model,
            "stream": False,
            "keep_alive": self.config.keep_alive,
            "options": options,
            "messages": [
                {
                    "role": "system",
                    "content": build_system_prompt(
                        self.config.source_language,
                        self.config.target_language,
                        strict=strict,
                        simple=simple,
                    ),
                },
                {"role": "user", "content": text},
            ],
        }
        if self._supports_think is not False:
            payload["think"] = False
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

    def _request(self, text: str, *, strict: bool = False, simple: bool = False) -> str:
        data = self._post_chat(self._payload(text, strict=strict, simple=simple))
        return str(data.get("message", {}).get("content", ""))

    def translate(self, text: str) -> str:
        return _translate_validated(self._request, self.config, text)

    def warmup(self) -> None:
        # 预热只负责把模型加载进显存/内存，不校验输出语言
        self._request("Hello.", strict=False)

    def list_models(self) -> list[str]:
        try:
            response = self.session.get(f"{self.base_url}/api/tags", timeout=4)
            response.raise_for_status()
            models = response.json().get("models", [])
        except (requests.RequestException, ValueError):
            return []
        return sorted({str(item.get("name", "")).strip() for item in models if item.get("name")}, key=str.casefold)


class OpenAICompatTranslator:
    """OpenAI 兼容接口（Ollama /v1、LM Studio、llama.cpp server、vLLM 等）。"""

    def __init__(self, config: AppConfig, session: requests.Session | None = None) -> None:
        self.config = config
        self.base_url = config.openai_base_url.rstrip("/")
        self.session = session or requests.Session()

    def _payload(self, text: str, *, strict: bool = False, simple: bool = False) -> dict:
        payload: dict = {
            "model": self.config.model,
            "temperature": 0,
            "messages": [
                {
                    "role": "system",
                    "content": build_system_prompt(
                        self.config.source_language,
                        self.config.target_language,
                        strict=strict,
                        simple=simple,
                    ),
                },
                {"role": "user", "content": text},
            ],
        }
        if _looks_like_qwen35(self.config.model):
            payload["reasoning_effort"] = "none"
        return payload

    def _request(self, text: str, *, strict: bool = False, simple: bool = False) -> str:
        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.config.openai_api_key or 'local'}",
            "Content-Type": "application/json",
        }
        try:
            response = self.session.post(
                url,
                headers=headers,
                json=self._payload(text, strict=strict, simple=simple),
                timeout=(3, self.config.timeout_s),
            )
            response.raise_for_status()
            data = response.json()
            content = data["choices"][0]["message"]["content"]
        except (requests.RequestException, ValueError, KeyError, IndexError, TypeError) as exc:
            raise TranslationError(_friendly_http_error(exc, self.base_url, self.config.model)) from exc
        return str(content or "")

    def translate(self, text: str) -> str:
        return _translate_validated(self._request, self.config, text)

    def warmup(self) -> None:
        self._request("Hello.", strict=False)

    def list_models(self) -> list[str]:
        try:
            response = self.session.get(f"{self.base_url}/models", timeout=4)
            response.raise_for_status()
            data = response.json().get("data", [])
        except (requests.RequestException, ValueError):
            return []
        return sorted({str(item.get("id", "")).strip() for item in data if item.get("id")}, key=str.casefold)


def create_translator(config: AppConfig):
    if config.engine == "openai":
        return OpenAICompatTranslator(config)
    return OllamaTranslator(config)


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


class TranslationService:
    """翻译器 + 缓存的统一入口。"""

    def __init__(self, config: AppConfig, cache: TranslationCache | None = None) -> None:
        self.config = config
        self.translator = create_translator(config)
        self.cache = cache or TranslationCache()

    @property
    def cache_prefix(self) -> str:
        return f"{self.config.engine}|{self.config.model}|{self.config.source_language}|{self.config.target_language}"

    def translate(self, text: str) -> tuple[str, bool, float]:
        """返回 (译文, 是否命中缓存, 耗时毫秒)。"""
        started = time.perf_counter()
        cached = self.cache.get(self.cache_prefix, text)
        if cached is not None:
            return cached, True, (time.perf_counter() - started) * 1000.0
        translation = self.translator.translate(text)
        self.cache.put(self.cache_prefix, text, translation)
        return translation, False, (time.perf_counter() - started) * 1000.0

    def warmup(self) -> None:
        self.translator.warmup()

    def list_models(self) -> list[str]:
        return self.translator.list_models()
