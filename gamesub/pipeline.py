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
from .subtitle import extract_subtitle_with_box, is_same_subtitle, ocr_boxes
from .translator import TranslationCache, TranslationError, TranslationService

_logger = logging.getLogger("gamesub.pipeline")


class PipelineWorker(QThread):
    """后台流水线：抓帧 → 裁剪字幕区 → 帧差门控 → OCR → 去重 → 翻译。"""

    subtitle_ready = Signal(str, str, float, float, bool, object)  # 原文, 译文, OCR ms, 翻译 ms, 是否缓存, 原文字幕框比例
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
        last_text = ""
        last_emit = ""
        prev_small = None
        failures = 0
        self._was_foreground = False

        try:
            while not self._stop_event.is_set():
                loop_started = time.perf_counter()
                if not windows.is_window(cfg.window_hwnd):
                    self.error_occurred.emit("目标窗口已关闭，字幕已停止")
                    break
                if windows.is_minimized(cfg.window_hwnd) or not windows.is_foreground(cfg.window_hwnd):
                    if last_text or self._was_foreground:
                        last_text = ""
                        last_emit = ""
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

                height = frame.shape[0]
                top = max(0, int(height * (1.0 - cfg.band_ratio)))
                band = frame[top:, :]
                if band.size == 0:
                    time.sleep(0.03)
                    continue

                now = time.perf_counter()
                small = cv2.resize(band, (160, 48), interpolation=cv2.INTER_AREA)
                gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
                changed = prev_small is None or float(np.mean(cv2.absdiff(gray, prev_small))) >= 1.5
                prev_small = gray
                if not changed and (now - last_ocr) < max(1.0, interval * 3):
                    time.sleep(0.03)
                    continue

                try:
                    items, ocr_ms = self._ocr.recognize(band)
                except Exception as exc:  # noqa: BLE001
                    _logger.exception("OCR 识别失败")
                    self.error_occurred.emit(f"OCR 识别失败：{exc}")
                    time.sleep(0.5)
                    continue
                last_ocr = time.perf_counter()
                text, bbox = extract_subtitle_with_box(
                    items,
                    min_score=cfg.ocr_min_score,
                    source_language=cfg.source_language,
                    target_language=cfg.target_language,
                )

                if text:
                    last_seen = time.perf_counter()
                    if not last_text or not is_same_subtitle(text, last_text, cfg.similarity):
                        last_text = text
                        try:
                            translated, cached, trans_ms = self._service.translate(text)
                        except TranslationError as exc:
                            failures += 1
                            self.error_occurred.emit(str(exc))
                            time.sleep(min(3.0, 0.5 * failures))
                            continue
                        failures = 0
                        last_emit = translated
                        frame_h, frame_w = frame.shape[:2]
                        if frame_w > 0 and frame_h > 0:
                            # 归一化为相对整帧的比例，UI 按客户区大小还原
                            if bbox is not None:
                                subtitle_ratio = (
                                    bbox[0] / frame_w,
                                    (top + bbox[1]) / frame_h,
                                    bbox[2] / frame_w,
                                    (top + bbox[3]) / frame_h,
                                )
                            else:
                                subtitle_ratio = None
                            # 画面底部识别到的所有文字框（含被过滤的数字/中文等），双语模式下覆盖层要避开它们
                            obstacle_ratios = [
                                (x1 / frame_w, (top + y1) / frame_h, x2 / frame_w, (top + y2) / frame_h)
                                for x1, y1, x2, y2 in ocr_boxes(items)
                            ]
                        else:
                            subtitle_ratio = None
                            obstacle_ratios = []
                        layout = {"subtitle": subtitle_ratio, "obstacles": obstacle_ratios}
                        self.subtitle_ready.emit(text, translated, ocr_ms, trans_ms, cached, layout)
                    elif not last_emit:
                        # 同一句但上次翻译失败：重新尝试
                        last_text = ""
                else:
                    if last_text and (time.perf_counter() - last_seen) >= cfg.clear_after_s:
                        last_text = ""
                        last_emit = ""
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
