from __future__ import annotations

import logging
import threading
import time

import cv2
import numpy as np
from PySide6.QtCore import QThread, Signal

from . import windows
from .capture import create_capture
from .config import AppConfig
from .ocr import OcrService
from .subtitle import extract_text_blocks, normalize_text, ocr_boxes
from .translator import TranslationCache, TranslationError, TranslationService

_logger = logging.getLogger("gamesub.pipeline")


class PipelineWorker(QThread):
    """后台流水线：抓帧 → 扫描区域 → 帧差门控 → OCR → 多文本块 → 逐块翻译 → 发出结果。"""

    # payload: {
    #   "items": [{"original", "translated", "source": (x1,y1,x2,y2) 比例, "kind"}],
    #   "obstacles": [(x1,y1,x2,y2) 比例, ...],
    #   "ocr_ms": float, "trans_ms": float, "cached": bool,
    # }
    subtitle_ready = Signal(object)
    subtitle_cleared = Signal()
    status_changed = Signal(str)
    error_occurred = Signal(str)

    def __init__(self, config: AppConfig, cache: TranslationCache | None = None, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self._cache = cache or TranslationCache()
        self._stop_event = threading.Event()
        self._capture = None
        self._ocr: OcrService | None = None
        self._service: TranslationService | None = None
        self._last_error = ""

    def stop(self) -> None:
        self._stop_event.set()

    # ------------------------------------------------------------------ 线程主体
    def run(self) -> None:  # noqa: C901 - 流水线逻辑集中在此，保持可读
        cfg = self.config
        self.status_changed.emit("正在初始化 OCR…")
        try:
            self._ocr = OcrService(min_score=cfg.ocr_min_score, threads=cfg.ocr_threads)
            self._ocr.ensure_loaded()
        except Exception as exc:  # noqa: BLE001
            _logger.exception("OCR 初始化失败")
            self.error_occurred.emit(f"OCR 初始化失败：{exc}")
            return

        self.status_changed.emit("正在加载本地模型…")
        try:
            self._service = TranslationService(cfg, cache=self._cache)
            self._service.warmup()
        except Exception as exc:  # noqa: BLE001
            _logger.exception("模型加载失败")
            self.error_occurred.emit(f"模型加载失败：{exc}")
            return

        try:
            self._capture = create_capture(cfg.window_hwnd, cfg.window_title)
            self._capture.start()
        except Exception as exc:  # noqa: BLE001
            _logger.exception("窗口捕获初始化失败")
            self.error_occurred.emit(f"窗口捕获初始化失败：{exc}")
            return

        self.status_changed.emit("运行中 · 按 F8 开关")
        interval = cfg.interval_ms / 1000.0
        last_ocr = 0.0
        last_seen = 0.0
        last_signature: tuple[str, ...] = ()
        has_emit = False
        prev_small = None
        failures = 0
        failed_until: dict[str, float] = {}
        self._was_foreground = False
        self._last_error = ""

        try:
            while not self._stop_event.is_set():
                loop_started = time.perf_counter()
                if not windows.is_window(cfg.window_hwnd):
                    self.error_occurred.emit("目标窗口已关闭，字幕已停止")
                    break
                if windows.is_minimized(cfg.window_hwnd) or not windows.is_foreground(cfg.window_hwnd):
                    if has_emit or self._was_foreground:
                        last_signature = ()
                        has_emit = False
                        prev_small = None
                        self.subtitle_cleared.emit()
                    self._was_foreground = False
                    time.sleep(0.1)
                    continue
                self._was_foreground = True

                frame = self._capture.grab()
                if frame is None or getattr(frame, "size", 0) == 0:
                    time.sleep(0.03)
                    continue

                frame_h, frame_w = frame.shape[:2]
                if frame_w <= 0 or frame_h <= 0:
                    time.sleep(0.03)
                    continue
                if cfg.scan_mode == "full":
                    top = 0
                    region = frame
                else:
                    top = max(0, int(frame_h * (1.0 - cfg.band_ratio)))
                    region = frame[top:, :]
                if region.size == 0:
                    time.sleep(0.03)
                    continue

                now = time.perf_counter()
                small = cv2.resize(region, (160, 48), interpolation=cv2.INTER_AREA)
                gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
                changed = prev_small is None or float(np.mean(cv2.absdiff(gray, prev_small))) >= 1.5
                prev_small = gray
                if not changed and (now - last_ocr) < max(1.0, interval * 3):
                    time.sleep(0.03)
                    continue

                try:
                    items, ocr_ms = self._ocr.recognize(region)
                except Exception as exc:  # noqa: BLE001
                    _logger.exception("OCR 识别失败")
                    self.error_occurred.emit(f"OCR 识别失败：{exc}")
                    time.sleep(0.5)
                    continue
                last_ocr = time.perf_counter()

                blocks = extract_text_blocks(
                    items,
                    min_score=cfg.ocr_min_score,
                    source_language=cfg.source_language,
                    target_language=cfg.target_language,
                    frame_size=(frame_w, frame_h),
                )

                if blocks:
                    signature = tuple(normalize_text(block.text) for block in blocks)
                    if signature != last_signature or not has_emit:
                        started = time.perf_counter()
                        results: list[tuple[object, str]] = []
                        all_cached = True
                        last_exc: Exception | None = None
                        now_perf = time.perf_counter()
                        for block in blocks:
                            failed_key = normalize_text(block.text)
                            if failed_until.get(failed_key, 0.0) > now_perf:
                                # 该文本刚翻译失败过，短时间内不再重复请求模型，避免每帧卡在噪声/专名上
                                continue
                            try:
                                translated, cached, _single_ms = self._service.translate(block.text)
                            except TranslationError as exc:
                                last_exc = exc
                                failed_until[failed_key] = time.perf_counter() + 15.0
                                _logger.warning("文本块翻译失败，已跳过：%r（%s）", block.text, exc)
                                continue
                            failed_until.pop(failed_key, None)
                            if not cached:
                                all_cached = False
                            results.append((block, translated))
                        trans_ms = (time.perf_counter() - started) * 1000.0

                        if results:
                            failures = 0
                            self._last_error = ""
                            last_signature = signature
                            last_seen = time.perf_counter()
                            has_emit = True

                            def to_ratio(box: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
                                x1, y1, x2, y2 = box
                                return (x1 / frame_w, (top + y1) / frame_h, x2 / frame_w, (top + y2) / frame_h)

                            payload_items = [
                                {
                                    "original": block.text,
                                    "translated": translated,
                                    "source": to_ratio(block.bbox),
                                    "kind": block.kind,
                                }
                                for block, translated in results
                            ]
                            obstacles = [to_ratio(box) for box in ocr_boxes(items)]
                            self.subtitle_ready.emit(
                                {
                                    "items": payload_items,
                                    "obstacles": obstacles,
                                    "ocr_ms": ocr_ms,
                                    "trans_ms": trans_ms,
                                    "cached": all_cached,
                                }
                            )
                        else:
                            failures += 1
                            message = str(last_exc) if last_exc is not None else "翻译失败"
                            if message != self._last_error:
                                self._last_error = message
                                self.error_occurred.emit(message)
                            time.sleep(min(2.0, 0.4 * failures))
                            continue
                    else:
                        # 画面文字没变，沿用上一次结果，只刷新“还在显示”的时间
                        last_seen = time.perf_counter()
                else:
                    if has_emit and (time.perf_counter() - last_seen) >= cfg.clear_after_s:
                        last_signature = ()
                        has_emit = False
                        self.subtitle_cleared.emit()

                elapsed = time.perf_counter() - loop_started
                sleep_for = interval - elapsed
                if sleep_for > 0:
                    time.sleep(sleep_for)
        finally:
            if self._capture is not None:
                try:
                    self._capture.close()
                except Exception:  # noqa: BLE001
                    _logger.exception("关闭窗口捕获失败")
            self.status_changed.emit("已停止")
