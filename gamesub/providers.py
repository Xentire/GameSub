from __future__ import annotations

import os
from dataclasses import dataclass
from urllib.parse import urlparse

_PLACEHOLDER_KEYS = {"", "ollama", "local", "none", "null", "your-api-key", "sk-xxx"}


@dataclass(frozen=True, slots=True)
class ProviderPreset:
    """一个翻译服务提供方的预设信息。"""

    engine: str
    label: str
    kind: str  # ollama | openai | anthropic
    default_base_url: str
    default_model: str
    suggested_models: tuple[str, ...]
    env_vars: tuple[str, ...] = ()
    requires_key: bool = True


PROVIDER_PRESETS: dict[str, ProviderPreset] = {
    "ollama": ProviderPreset(
        engine="ollama",
        label="Ollama 本地模型",
        kind="ollama",
        default_base_url="http://127.0.0.1:11434",
        default_model="qwen2.5:1.5b",
        suggested_models=("qwen2.5:1.5b", "qwen2.5:3b", "qwen3:4b", "qwen3.5:9b"),
        env_vars=(),
        requires_key=False,
    ),
    "deepseek": ProviderPreset(
        engine="deepseek",
        label="DeepSeek API",
        kind="openai",
        default_base_url="https://api.deepseek.com",
        default_model="deepseek-flash",
        suggested_models=("deepseek-flash", "deepseek-v4-pro", "deepseek-chat"),
        env_vars=("DEEPSEEK_API_KEY", "DS_API_KEY"),
        requires_key=True,
    ),
    "qwen": ProviderPreset(
        engine="qwen",
        label="通义千问 Qwen（DashScope）",
        kind="openai",
        default_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        default_model="qwen-turbo",
        suggested_models=("qwen-turbo", "qwen-plus", "qwen-max"),
        env_vars=("DASHSCOPE_API_KEY", "QWEN_API_KEY"),
        requires_key=True,
    ),
    "openai": ProviderPreset(
        engine="openai",
        label="OpenAI / 自定义兼容接口",
        kind="openai",
        default_base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        suggested_models=("gpt-4o-mini", "gpt-4.1-mini", "gpt-5-mini", "gpt-4o"),
        env_vars=("OPENAI_API_KEY",),
        requires_key=True,
    ),
    "claude": ProviderPreset(
        engine="claude",
        label="Anthropic Claude",
        kind="anthropic",
        default_base_url="https://api.anthropic.com/v1",
        default_model="claude-haiku-4-5",
        suggested_models=("claude-haiku-4-5", "claude-sonnet-4-5", "claude-3-5-haiku-latest"),
        env_vars=("ANTHROPIC_API_KEY", "CLAUDE_API_KEY"),
        requires_key=True,
    ),
}

PROVIDER_ORDER: tuple[str, ...] = ("ollama", "deepseek", "qwen", "openai", "claude")


def provider_preset(engine: str) -> ProviderPreset:
    return PROVIDER_PRESETS.get(str(engine or "").casefold(), PROVIDER_PRESETS["ollama"])


def api_base_url(engine: str, configured_base_url: str = "") -> str:
    """返回该引擎实际使用的 Base URL；未填写时用提供方默认地址。"""
    preset = provider_preset(engine)
    value = str(configured_base_url or "").strip()
    return (value or preset.default_base_url).rstrip("/")


def _is_local_url(base_url: str) -> bool:
    try:
        host = (urlparse(base_url).hostname or "").casefold()
    except ValueError:
        return False
    return host in {"localhost", "127.0.0.1", "0.0.0.0", "::1"} or host.startswith("192.168.") or host.startswith("10.")


def resolve_api_key(engine: str, configured_key: str = "", base_url: str = "") -> str:
    """解析 API Key：界面/配置里的值优先，其次读取对应环境变量。

    对本地 OpenAI 兼容服务（如 Ollama /v1、LM Studio）允许空 Key，返回占位值 local。
    """
    preset = provider_preset(engine)
    key = str(configured_key or "").strip()
    if key and key.casefold() not in _PLACEHOLDER_KEYS:
        return key
    for env_name in (*preset.env_vars, "GAMESUB_API_KEY"):
        value = os.environ.get(env_name, "").strip()
        if value:
            return value
    if not preset.requires_key:
        return "local"
    if preset.engine == "openai" and _is_local_url(api_base_url(engine, base_url)):
        return "local"
    return ""


def missing_key_hint(engine: str) -> str:
    preset = provider_preset(engine)
    env_hint = " 或设置环境变量 " + " / ".join(preset.env_vars) if preset.env_vars else ""
    return f"未配置 {preset.label} 的 API Key：请在界面填写{env_hint}。"


# ---------------------------------------------------------------------- 机器翻译 API（腾讯云 TMT / 百度翻译）
@dataclass(frozen=True, slots=True)
class ApiProviderPreset:
    """机器翻译 API 服务商预设（不是 LLM，按字符计费、延迟稳定）。"""

    provider: str
    label: str
    id_label: str
    key_label: str
    env_vars_id: tuple[str, ...]
    env_vars_key: tuple[str, ...]
    free_hint: str


API_PROVIDER_PRESETS: dict[str, ApiProviderPreset] = {
    "tencent": ApiProviderPreset(
        provider="tencent",
        label="腾讯云机器翻译 TMT",
        id_label="SecretId",
        key_label="SecretKey",
        env_vars_id=("TENCENTCLOUD_SECRET_ID", "TENCENT_SECRET_ID"),
        env_vars_key=("TENCENTCLOUD_SECRET_KEY", "TENCENT_SECRET_KEY"),
        free_hint="每月 500 万字符免费 · 默认 5 QPS · 单次 < 6000 字符",
    ),
    "baidu": ApiProviderPreset(
        provider="baidu",
        label="百度翻译开放平台",
        id_label="AppID",
        key_label="密钥",
        env_vars_id=("BAIDU_TRANSLATE_APP_ID", "BAIDU_APP_ID"),
        env_vars_key=("BAIDU_TRANSLATE_KEY", "BAIDU_TRANSLATE_SECRET_KEY"),
        free_hint="未认证 5 万字符/月(QPS 1) · 个人认证 100 万字符/月(QPS 10) · 单次 1000/6000 字符",
    ),
}

API_PROVIDER_ORDER: tuple[str, ...] = ("tencent", "baidu")


def api_provider_preset(provider: str) -> ApiProviderPreset:
    return API_PROVIDER_PRESETS.get(str(provider or "").casefold(), API_PROVIDER_PRESETS["tencent"])


def resolve_api_credentials(provider: str, configured_id: str = "", configured_key: str = "") -> tuple[str, str]:
    """解析机器翻译 API 凭证：界面/配置优先，其次环境变量。返回 (id, key)。"""
    preset = api_provider_preset(provider)
    app_id = str(configured_id or "").strip()
    secret = str(configured_key or "").strip()
    if app_id.casefold() in _PLACEHOLDER_KEYS:
        app_id = ""
    if secret.casefold() in _PLACEHOLDER_KEYS:
        secret = ""
    if not app_id:
        for env_name in preset.env_vars_id:
            value = os.environ.get(env_name, "").strip()
            if value:
                app_id = value
                break
    if not secret:
        for env_name in preset.env_vars_key:
            value = os.environ.get(env_name, "").strip()
            if value:
                secret = value
                break
    return app_id, secret


def missing_api_credentials_hint(provider: str) -> str:
    preset = api_provider_preset(provider)
    return (
        f"未配置 {preset.label} 的凭证：请在界面填写 {preset.id_label} 和 {preset.key_label}，"
        f"或设置环境变量 {' / '.join(preset.env_vars_id)} 与 {' / '.join(preset.env_vars_key)}。"
    )
