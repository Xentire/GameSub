from __future__ import annotations

import logging
import time

import cv2
import numpy as np

from .subtitle import OcrItem

_logger = logging.getLogger("gamesub.ocr")


class OcrService:
    """RapidOCR（PP-OCR ONNX）封装，仅 CPU 推理，内存占用小。"""

    def __init__(self, min_score: float = 0.5, threads: int = 4) -> None:
        self.min_score = float(min_score)
        self.threads = int(threads)
        self._engine = None

    def ensure_loaded(self) -> None:
        if self._engine is not None:
            return
        from rapidocr_onnxruntime import RapidOCR

        # 默认 limit_type=min 会把 1280x231 的字幕条短边放大到 736（宽 ~4000px），
        # 单帧要 1~2 秒；改成按最长边限制后约 100ms。
        try:
            self._engine = RapidOCR(
                det_limit_type="max",
                det_limit_side_len=960,
                use_cls=False,  # 游戏文本基本是水平排列，跳过方向分类可省 10~20% 耗时
                intra_op_num_threads=self.threads,
                inter_op_num_threads=1,
            )
        except TypeError:
            try:
                self._engine = RapidOCR(intra_op_num_threads=self.threads)
            except TypeError:
                self._engine = RapidOCR()
        # 提前跑一张小图，把 ONNX 推理和检测/识别模型预热掉，
        # 否则第一帧真实画面要额外多花 1~3 秒。
        try:
            warmup = np.full((96, 320, 3), 18, dtype=np.uint8)
            cv2.putText(warmup, "Warmup", (16, 60), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (240, 240, 240), 2, cv2.LINE_AA)
            self._engine(warmup)
        except Exception:  # noqa: BLE001
            _logger.debug("RapidOCR 预热失败（忽略）", exc_info=True)
        _logger.info("RapidOCR 初始化完成（threads=%s）", self.threads)

    def recognize(self, image_bgr) -> tuple[list[OcrItem], float]:
        self.ensure_loaded()
        started = time.perf_counter()
        result, _elapse = self._engine(image_bgr)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        items: list[OcrItem] = []
        if result:
            for raw in result:
                item = OcrItem.from_raw(raw)
                if item is not None and item.score >= self.min_score:
                    items.append(item)
        return items, elapsed_ms
