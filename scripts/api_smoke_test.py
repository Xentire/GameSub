"""在线 API 自测脚本：验证各厂商 API Key、Base URL、模型与思考开关是否可用。

Key 只从环境变量读取，不会写入配置文件：
    $env:DEEPSEEK_API_KEY="sk-..."      # DeepSeek
    $env:DASHSCOPE_API_KEY="sk-..."     # 通义千问
    $env:OPENAI_API_KEY="sk-..."        # OpenAI / 自定义兼容接口
    $env:ANTHROPIC_API_KEY="sk-ant-..." # Anthropic Claude
    $env:TENCENTCLOUD_SECRET_ID="..."   # 腾讯云 TMT
    $env:TENCENTCLOUD_SECRET_KEY="..."
    $env:BAIDU_TRANSLATE_APP_ID="..."   # 百度翻译开放平台
    $env:BAIDU_TRANSLATE_KEY="..."

用法（在 GameSub 根目录）：
    .venv\\Scripts\\python.exe scripts\\api_smoke_test.py --engine deepseek
    .venv\\Scripts\\python.exe scripts\\api_smoke_test.py --engine deepseek --thinking on
    .venv\\Scripts\\python.exe scripts\\api_smoke_test.py --engine deepseek --compare-thinking
    .venv\\Scripts\\python.exe scripts\\api_smoke_test.py --engine qwen --model qwen-turbo
    .venv\\Scripts\\python.exe scripts\\api_smoke_test.py --engine claude --model claude-haiku-4-5
    .venv\\Scripts\\python.exe scripts\\api_smoke_test.py --engine openai --base-url https://api.openai.com/v1
    .venv\\Scripts\\python.exe scripts\\api_smoke_test.py --channel api --api-provider tencent
    .venv\\Scripts\\python.exe scripts\\api_smoke_test.py --channel api --api-provider baidu --qps 1
    .venv\\Scripts\\python.exe scripts\\api_smoke_test.py --channel hybrid --engine deepseek --api-provider tencent
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gamesub.config import AppConfig  # noqa: E402
from gamesub.providers import (  # noqa: E402
    api_base_url,
    api_provider_preset,
    provider_preset,
    resolve_api_credentials,
    resolve_api_key,
)
from gamesub.translator import TranslationError, create_translator, is_valid_translation  # noqa: E402

SAMPLE_LINES = [
    "Start",
    "Hold the line! Reinforcements are on the way.",
    "The thick fog was crowded with blurry figures.",
    "Quest updated: reach the northern tower before dawn.",
    "G-Geez! This is important, Nobunaga!",
]


def has_cjk(text: str) -> bool:
    return any("\u3400" <= ch <= "\u9fff" for ch in (text or ""))


def key_source(engine: str, configured: str, base_url: str) -> str:
    key = resolve_api_key(engine, configured, base_url)
    if not key:
        return "未找到"
    if configured and configured.strip() and configured.strip().casefold() not in {"ollama", "local"}:
        return "配置/参数"
    preset = provider_preset(engine)
    for env_name in (*preset.env_vars, "GAMESUB_API_KEY"):
        if os.environ.get(env_name, "").strip():
            return f"环境变量 {env_name}"
    return "本地占位值"


def api_cred_source(provider: str) -> str:
    preset = api_provider_preset(provider)
    app_id, secret = resolve_api_credentials(provider, "", "")
    if not app_id or not secret:
        missing = []
        if not app_id:
            missing.append(preset.id_label)
        if not secret:
            missing.append(preset.key_label)
        return f"缺少 {' / '.join(missing)}"
    for env_name in preset.env_vars_id:
        if os.environ.get(env_name, "").strip():
            return f"环境变量 {env_name} / {preset.env_vars_key[0]}"
    return "环境变量"


def run_engine(
    engine: str,
    model: str,
    base_url: str,
    thinking: str,
    lines: list[str],
    *,
    show_models: bool = True,
    channel: str = "ai",
    api_provider: str = "tencent",
    api_qps: float = 5.0,
) -> bool:
    preset = provider_preset(engine)
    cfg = AppConfig(
        channel_mode=channel,
        engine=engine,
        model=model or preset.default_model,
        openai_base_url=base_url or preset.default_base_url,
        openai_api_key="",
        thinking_mode=thinking,
        api_provider=api_provider,
        api_qps=api_qps,
        timeout_s=90.0,
    )
    actual_base = api_base_url(engine, cfg.openai_base_url)
    if channel == "api":
        api_preset = api_provider_preset(api_provider)
        print(f"\n=== {api_preset.label}（机器翻译 API 通道） ===")
        print(f"服务商={api_preset.label}  QPS={api_qps:g}  凭证={api_cred_source(api_provider)}")
        print(f"额度提示：{api_preset.free_hint}")
    else:
        title = "混合通道（按句长自动路由）" if channel == "hybrid" else preset.label
        print(f"\n=== {title} ===")
        print(
            f"模型={cfg.model}  Base URL={actual_base}  思考模式={thinking}  "
            f"Key来源={key_source(engine, cfg.openai_api_key, actual_base)}"
        )
        if channel == "hybrid":
            api_preset = api_provider_preset(api_provider)
            print(
                f"翻译 API={api_preset.label}  QPS={api_qps:g}  "
                f"凭证={api_cred_source(api_provider)}  路由={cfg.hybrid_short_route} 阈值={cfg.hybrid_threshold}"
            )

    translator = create_translator(cfg)

    if show_models and channel != "api":
        try:
            models = translator.list_models()
            if models:
                print(f"可用模型（{len(models)}）：{'、'.join(models[:12])}{' …' if len(models) > 12 else ''}")
            else:
                print("可用模型：未获取到（部分兼容接口不提供 /models）")
        except Exception as exc:  # noqa: BLE001
            print(f"可用模型：获取失败（{exc}）")

    ok = True
    print(f"{'-' * 96}")
    print(f"{'#':>2}  {'原文':<48} {'译文':<28} {'耗时':>8}  结果")
    print(f"{'-' * 96}")
    for index, line in enumerate(lines, start=1):
        started = time.perf_counter()
        try:
            translated = translator.translate(line)
            elapsed = (time.perf_counter() - started) * 1000.0
            valid = is_valid_translation(line, translated, cfg.target_language) and has_cjk(translated)
            status = "PASS" if valid else "FAIL(译文语言异常)"
            ok = ok and valid
            print(f"{index:>2}  {line[:46]:<48} {translated[:26]:<28} {elapsed:>6.0f}ms  {status}")
        except TranslationError as exc:
            elapsed = (time.perf_counter() - started) * 1000.0
            ok = False
            print(f"{index:>2}  {line[:46]:<48} {'':<28} {elapsed:>6.0f}ms  FAIL({exc})")
    return ok


def main() -> int:
    parser = argparse.ArgumentParser(description="GameSub 在线 API 自测")
    parser.add_argument(
        "--engine",
        choices=["ollama", "deepseek", "qwen", "openai", "claude"],
        default="deepseek",
        help="翻译引擎（默认 deepseek）",
    )
    parser.add_argument("--model", default="", help="模型名（留空用该引擎默认模型）")
    parser.add_argument("--base-url", default="", help="覆盖 Base URL（自定义兼容接口/代理）")
    parser.add_argument(
        "--thinking",
        choices=["off", "auto", "on"],
        default="off",
        help="深度思考模式：off=关闭（默认最快），auto=校验失败再开，on=始终开启",
    )
    parser.add_argument("--compare-thinking", action="store_true", help="同一批句子分别测 off 与 on 的延迟")
    parser.add_argument("--no-models", action="store_true", help="跳过 /models 列表检查")
    parser.add_argument(
        "--channel",
        choices=["ai", "api", "hybrid"],
        default="ai",
        help="翻译通道：ai=仅 AI 模型，api=仅机器翻译 API，hybrid=按句长自动路由",
    )
    parser.add_argument(
        "--api-provider",
        choices=["tencent", "baidu"],
        default="tencent",
        help="机器翻译服务商（api / hybrid 通道使用）",
    )
    parser.add_argument("--qps", type=float, default=5.0, help="机器翻译 API 每秒请求上限（默认 5）")
    args = parser.parse_args()

    preset = provider_preset(args.engine)
    model = args.model or preset.default_model
    base_url = args.base_url or preset.default_base_url
    use_ai = args.channel in {"ai", "hybrid"}
    use_api = args.channel in {"api", "hybrid"}

    if use_ai and args.engine != "ollama":
        if not resolve_api_key(args.engine, "", base_url):
            env_hint = " / ".join(preset.env_vars) or "GAMESUB_API_KEY"
            print(f"[FAIL] 未找到 {preset.label} 的 API Key，请先设置环境变量：{env_hint}")
            return 1
    if use_api:
        api_preset = api_provider_preset(args.api_provider)
        app_id, secret = resolve_api_credentials(args.api_provider, "", "")
        if not app_id or not secret:
            print(
                f"[FAIL] 未找到 {api_preset.label} 的凭证，请先设置环境变量："
                f"{' / '.join(api_preset.env_vars_id)} 与 {' / '.join(api_preset.env_vars_key)}"
            )
            return 1

    ok = True
    if args.compare_thinking and use_ai:
        # 对比用前 2 句即可，避免思考模式请求过慢/花费过多
        ok = (
            run_engine(
                args.engine,
                model,
                base_url,
                "off",
                SAMPLE_LINES[:2],
                show_models=False,
                channel=args.channel,
                api_provider=args.api_provider,
                api_qps=args.qps,
            )
            and ok
        )
        ok = (
            run_engine(
                args.engine,
                model,
                base_url,
                "on",
                SAMPLE_LINES[:2],
                show_models=False,
                channel=args.channel,
                api_provider=args.api_provider,
                api_qps=args.qps,
            )
            and ok
        )
    else:
        ok = run_engine(
            args.engine,
            model,
            base_url,
            args.thinking,
            SAMPLE_LINES,
            show_models=not args.no_models,
            channel=args.channel,
            api_provider=args.api_provider,
            api_qps=args.qps,
        )

    print(f"\n=== 总结：{'全部通过' if ok else '存在失败项'} ===")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
