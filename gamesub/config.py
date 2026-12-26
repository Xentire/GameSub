from __future__ import annotations

import json
import logging
import sys
from dataclasses import asdict, dataclass, fields
from pathlib import Path

_logger = logging.getLogger("gamesub.config")


def project_root() -> Path:
    """程序数据目录：源码运行时为项目根目录；打包成 exe 后为 exe 所在目录。

    这样 config.json / profiles / global_cache.json / logs 始终放在 exe 旁边（便携），
    不会写进 PyInstaller 的临时解压目录。
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def config_path() -> Path:
    return project_root() / "config.json"


def term_cache_path() -> Path:
    return project_root() / "term_cache.json"


def log_dir() -> Path:
    return project_root() / "logs"


@dataclass
class AppConfig:
    # 目标窗口
    window_hwnd: int = 0
    window_title: str = ""

    # 翻译通道
    channel_mode: str = "ai"  # ai=仅 AI 模型；api=仅机器翻译 API；hybrid=按句长自动路由
    engine: str = "ollama"  # AI 引擎：ollama | deepseek | qwen | openai | claude
    ollama_url: str = "http://127.0.0.1:11434"
    model: str = "qwen2.5:1.5b"
    openai_base_url: str = ""  # 云端 API / 自定义兼容接口的 Base URL；留空使用引擎默认地址
    openai_api_key: str = ""  # 云端 API Key（也可用环境变量，见 providers.py）
    thinking_mode: str = "off"  # off=关闭思考（最快）；auto=校验失败再开；on=始终开启
    # 机器翻译 API（腾讯云 TMT / 百度翻译）
    api_provider: str = "tencent"  # tencent | baidu
    tencent_secret_id: str = ""
    tencent_secret_key: str = ""
    tencent_region: str = "ap-guangzhou"
    baidu_app_id: str = ""
    baidu_api_key: str = ""
    api_qps: float = 5.0  # 机器翻译 API 每秒请求上限（百度标准版 1、个人认证 10；腾讯默认 5）
    # 混合路由：句长 <= hybrid_threshold 走短句通道，否则走另一通道
    hybrid_threshold: int = 24
    hybrid_short_route: str = "api"  # api=短句走翻译 API；ai=短句走 AI
    # 缓存与上下文
    cache_profile: str = "default"  # 缓存档案名（每款游戏一个 profiles/<档案名>.json，独立保存术语/常用句）
    term_cache_enabled: bool = True  # 术语/人名小缓存：常用短词译一次后持久化复用
    term_cache_max_entries: int = 300  # 术语缓存最多保留多少条（LRU 淘汰）
    context_enabled: bool = False  # 仅 AI 通道：把最近几句对话作为上下文交给模型
    context_turns: int = 3  # 上下文保留最近几轮（1~8）
    source_language: str = "en"
    target_language: str = "zh-CN"

    # 本地模型推理参数
    num_ctx: int = 1024
    num_gpu: int = -1  # -1 自动；0 纯 CPU（给游戏腾显存）
    keep_alive: str = "10m"
    timeout_s: float = 90.0

    # 采帧 / OCR
    scan_mode: str = "full"  # full=全屏（字幕/菜单/画面中间文字）；bottom=仅底部字幕区（省 CPU）
    band_ratio: float = 0.32  # bottom 模式下只 OCR 窗口底部这一比例的区域
    interval_ms: int = 280  # 采帧 + OCR 循环间隔
    ocr_min_score: float = 0.5
    clear_after_s: float = 0.25  # 画面文本消失后多久清空覆盖层（秒）；0.25s 内文本恢复则不闪
    similarity: float = 0.86  # 字幕相似度阈值，高于此值视为同一句
    ocr_threads: int = 4

    # 字幕样式
    subtitle_mode: str = "bilingual"  # bilingual=保留原文，中文显示在原字幕上方；replace=中文覆盖原字幕
    font_size: int = 0  # 0 = 按窗口高度自动
    bg_opacity: int = 78  # 0-100
    bottom_margin: float = 0.06  # replace 模式距窗口底部比例 / bilingual 无定位时的兜底
    max_width_ratio: float = 0.9

    # 热键
    hotkey: str = "F8"

    @classmethod
    def load(cls, path: Path | None = None) -> "AppConfig":
        target = path or config_path()
        cfg = cls()
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return cfg
        except (OSError, ValueError):
            _logger.warning("配置文件读取失败，使用默认配置：%s", target, exc_info=True)
            return cfg
        if not isinstance(raw, dict):
            return cfg
        valid = {f.name for f in fields(cls)}
        for key, value in raw.items():
            if key not in valid:
                continue
            current = getattr(cfg, key)
            try:
                if isinstance(current, bool):
                    setattr(cfg, key, bool(value))
                elif isinstance(current, int):
                    setattr(cfg, key, int(value))
                elif isinstance(current, float):
                    setattr(cfg, key, float(value))
                else:
                    setattr(cfg, key, str(value))
            except (TypeError, ValueError):
                _logger.warning("配置项 %s 值非法，忽略：%r", key, value)
        cfg.clamp()
        # 旧版本默认 clear_after_s=2.2 会让译文在原文消失后滞留过久，这里自动迁移为新默认值
        if abs(float(cfg.clear_after_s) - 2.2) < 1e-6:
            cfg.clear_after_s = cls().clear_after_s
        return cfg

    def save(self, path: Path | None = None) -> None:
        target = path or config_path()
        self.clamp()
        try:
            target.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except OSError:
            _logger.exception("写入配置文件失败：%s", target)

    def clamp(self) -> None:
        self.band_ratio = min(0.9, max(0.08, float(self.band_ratio)))
        self.interval_ms = min(2000, max(80, int(self.interval_ms)))
        self.ocr_min_score = min(0.95, max(0.1, float(self.ocr_min_score)))
        self.clear_after_s = min(10.0, max(0.1, float(self.clear_after_s)))
        self.similarity = min(0.99, max(0.5, float(self.similarity)))
        self.font_size = min(96, max(0, int(self.font_size)))
        self.bg_opacity = min(100, max(0, int(self.bg_opacity)))
        self.bottom_margin = min(0.4, max(0.0, float(self.bottom_margin)))
        self.max_width_ratio = min(0.98, max(0.3, float(self.max_width_ratio)))
        self.num_ctx = min(32768, max(256, int(self.num_ctx)))
        self.num_gpu = max(-1, int(self.num_gpu))
        self.timeout_s = min(600.0, max(5.0, float(self.timeout_s)))
        self.ocr_threads = min(32, max(1, int(self.ocr_threads)))
        self.api_qps = min(50.0, max(0.5, float(self.api_qps)))
        self.hybrid_threshold = min(200, max(4, int(self.hybrid_threshold)))
        self.term_cache_max_entries = min(2000, max(20, int(self.term_cache_max_entries)))
        self.cache_profile = str(self.cache_profile or "default").strip() or "default"
        self.context_turns = min(8, max(1, int(self.context_turns)))
        if self.channel_mode not in {"ai", "api", "hybrid"}:
            self.channel_mode = "ai"
        if self.api_provider not in {"tencent", "baidu"}:
            self.api_provider = "tencent"
        if self.hybrid_short_route not in {"api", "ai"}:
            self.hybrid_short_route = "api"
        if self.engine not in {"ollama", "deepseek", "qwen", "openai", "claude"}:
            self.engine = "ollama"
        if self.thinking_mode not in {"off", "auto", "on"}:
            self.thinking_mode = "off"
        if self.subtitle_mode not in {"bilingual", "replace"}:
            self.subtitle_mode = "bilingual"
