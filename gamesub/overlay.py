from __future__ import annotations

from PySide6.QtCore import QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QWidget

from .windows import make_overlay_window

_WINDOW_FLAGS = (
    Qt.WindowType.FramelessWindowHint
    | Qt.WindowType.WindowStaysOnTopHint
    | Qt.WindowType.Tool
    | Qt.WindowType.WindowTransparentForInput
    | Qt.WindowType.WindowDoesNotAcceptFocus
)


def _overlap_area(a: QRect, b: QRect) -> int:
    inter = a.intersected(b)
    if inter.width() <= 0 or inter.height() <= 0:
        return 0
    return inter.width() * inter.height()


def compute_overlay_geometry(
    target: QRect,
    width: int,
    height: int,
    source_rect: QRect | None,
    obstacles: list[QRect] | None = None,
    *,
    mode: str = "bilingual",
    bottom_margin: float = 0.06,
) -> QRect:
    """计算覆盖层位置（逻辑像素）。

    - ``bilingual``：译文显示在 OCR 定位到的原文字幕附近，且不与任何 OCR 文字框
      （原字幕、其他英文文本、HUD 等 ``obstacles``）重叠。优先正上方，其次正下方，
      再逐步远离原字幕，并允许小幅横向平移。
    - ``replace``：译文直接盖在原字幕位置（旧行为）。
    """
    width = max(1, min(int(width), max(1, target.width() - 8)))
    height = max(1, int(height))
    pad = 4
    max_left = target.left() + target.width() - pad - width

    if mode == "replace":
        left = target.left() + (target.width() - width) // 2
        top = target.top() + target.height() - int(target.height() * bottom_margin) - height
        top = max(target.top() + pad, top)
        left = max(target.left() + pad, min(left, max_left))
        return QRect(left, top, width, height)

    obs = [r for r in (obstacles or []) if r is not None and not r.isEmpty()]
    if source_rect is not None and not source_rect.isEmpty() and source_rect not in obs:
        obs.append(source_rect)

    gap = max(6, int(target.height() * 0.012))
    step = max(6, int(target.height() * 0.012))
    has_source = source_rect is not None and not source_rect.isEmpty()
    preferred_x = source_rect.center().x() if has_source else target.center().x()

    # 候选垂直位置：(top, 离原字幕的垂直步数, 区域 0=上方 1=下方 2=兜底)
    candidates: list[tuple[int, int, int]] = []
    if has_source:
        above_base = int(source_rect.top()) - gap - height
        k = 0
        while above_base - k * step >= target.top() + pad and k <= 60:
            candidates.append((above_base - k * step, k, 0))
            k += 1
        below_base = int(source_rect.bottom()) + gap
        k = 0
        while below_base + k * step + height <= target.bottom() - pad and k <= 60:
            candidates.append((below_base + k * step, k, 1))
            k += 1
    else:
        # 还没拿到原文字幕位置时的兜底：按 bottom_margin 再上移约一个字幕行高
        fallback_bottom = (
            target.top()
            + target.height()
            - int(target.height() * bottom_margin)
            - int(target.height() * 0.055)
        )
        fallback_top = max(target.top() + pad, fallback_bottom - height)
        candidates.append((fallback_top, 0, 2))
        k = 1
        while fallback_top - k * step >= target.top() + pad and k <= 60:
            candidates.append((fallback_top - k * step, k, 2))
            k += 1
    if not candidates:
        candidates.append((target.top() + pad, 999, 2))

    # 离原字幕越近越好；同样距离时上方优先于下方
    candidates.sort(key=lambda c: (c[1], c[2]))

    # 水平位置：先居中，再左右小幅平移
    x_step = max(12, int(target.width() * 0.02))
    max_shift = max(0, (target.width() - width) // 2 - pad)
    shifts = [0]
    shift = x_step
    while shift <= max_shift:
        shifts.extend((shift, -shift))
        shift += x_step

    best_rect: QRect | None = None
    best_key: tuple[int, int, int, int] | None = None
    for top, dist, region in candidates:
        for x_shift in shifts:
            left = round(preferred_x - width / 2) + x_shift
            left = max(target.left() + pad, min(left, max_left))
            rect = QRect(left, top, width, height)
            overlap = sum(_overlap_area(rect, obstacle) for obstacle in obs)
            if overlap == 0:
                return rect
            key = (overlap, dist, region, abs(x_shift))
            if best_key is None or key < best_key:
                best_key = key
                best_rect = rect
    if best_rect is not None:
        return best_rect
    left = max(target.left() + pad, min(target.left() + (target.width() - width) // 2, max_left))
    return QRect(left, target.top() + pad, width, height)


class SubtitleOverlay(QWidget):
    """置顶、鼠标穿透、不抢焦点的字幕覆盖层。"""

    def __init__(self) -> None:
        super().__init__(None, _WINDOW_FLAGS)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._text = ""
        self._original = ""
        self._target: QRect | None = None
        self._source_rect: QRect | None = None
        self._obstacles: list[QRect] = []
        self._mode = "bilingual"
        self._font_px = 28
        self._auto_font = True
        self._bg_opacity = 0.78
        self._bottom_margin = 0.06
        self._max_width_ratio = 0.9
        self._padding_x = 18
        self._padding_y = 10
        self._native_ready = False
        self._font_family = "Microsoft YaHei UI"
        self._show_original = False

    # ------------------------------------------------------------------ 公共接口
    def apply_style(
        self,
        *,
        mode: str = "bilingual",
        font_size: int = 0,
        bg_opacity: int = 78,
        bottom_margin: float = 0.06,
        max_width_ratio: float = 0.9,
    ) -> None:
        self._mode = mode if mode in {"bilingual", "replace"} else "bilingual"
        self._auto_font = int(font_size) <= 0
        if not self._auto_font:
            self._font_px = int(font_size)
        self._bg_opacity = max(0, min(100, int(bg_opacity))) / 100.0
        self._bottom_margin = float(bottom_margin)
        self._max_width_ratio = float(max_width_ratio)
        self._relayout()

    def set_target_rect(self, rect: QRect | None) -> None:
        if rect is None:
            self._target = None
            self._source_rect = None
            self._obstacles = []
            self.hide()
            return
        logical = self._to_logical_rect(rect)
        if self._target != logical:
            self._target = logical
            self._relayout()

    def set_source_rect(self, rect: QRect | QRectF | None) -> None:
        """设置 OCR 定位到的原文字幕框（物理屏幕像素），bilingual 模式下译文贴在其附近。"""
        if rect is None:
            logical = None
        else:
            logical = self._to_logical_rect(rect)
        if self._source_rect != logical:
            self._source_rect = logical
            self._relayout()

    def set_obstacles(self, rects: list[QRect | QRectF] | None) -> None:
        """设置需要避开的文字框（物理屏幕像素，含原字幕与画面上的其他文字）。"""
        logical = [self._to_logical_rect(rect) for rect in (rects or []) if rect is not None]
        if logical != self._obstacles:
            self._obstacles = logical
            self._relayout()

    @staticmethod
    def _to_logical_rect(rect: QRect | QRectF) -> QRect:
        """Win32 客户区/屏幕坐标是物理像素，Qt 控件坐标是逻辑像素；高 DPI 下按屏幕缩放换算。"""
        x, y, w, h = float(rect.x()), float(rect.y()), float(rect.width()), float(rect.height())
        raw = QRect(round(x), round(y), max(1, round(w)), max(1, round(h)))
        screen = QGuiApplication.screenAt(raw.center()) or QGuiApplication.primaryScreen()
        if screen is None:
            return raw
        dpr = float(screen.devicePixelRatio()) or 1.0
        if abs(dpr - 1.0) < 1e-6:
            return raw
        return QRect(
            round(x / dpr),
            round(y / dpr),
            max(1, round(w / dpr)),
            max(1, round(h / dpr)),
        )

    @staticmethod
    def _to_logical(rect: QRect) -> QRect:
        return SubtitleOverlay._to_logical_rect(rect)

    def set_subtitle(self, text: str, original: str = "") -> None:
        text = (text or "").strip()
        if not text:
            self.clear_subtitle()
            return
        self._text = text
        self._original = original
        self._relayout()
        if self._target is not None and self._text:
            if not self.isVisible():
                self.show()
            if not self._native_ready:
                self._native_ready = True
                make_overlay_window(int(self.winId()))
            self.raise_()

    def clear_subtitle(self) -> None:
        self._text = ""
        self._original = ""
        self._source_rect = None
        self._obstacles = []
        if self.isVisible():
            self.hide()

    def current_text(self) -> str:
        return self._text

    def current_mode(self) -> str:
        return self._mode

    # ------------------------------------------------------------------ 布局与绘制
    def _current_font(self) -> QFont:
        font = QFont(self._font_family)
        font.setBold(True)
        font.setPixelSize(max(12, int(self._font_px)))
        font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
        return font

    def _relayout(self) -> None:
        if self._target is None or not self._text:
            if self.isVisible():
                self.hide()
            return
        target = self._target
        if self._auto_font:
            self._font_px = max(16, min(52, int(target.height() * 0.043)))
        width = int(target.width() * self._max_width_ratio)
        width = max(280, min(width, 1600))
        font = self._current_font()
        metrics = QFontMetrics(font)
        text_width = max(80, width - self._padding_x * 2)
        flags = int(Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        bounds = metrics.boundingRect(QRect(0, 0, text_width, 10000), flags, self._text)
        height = max(metrics.height(), bounds.height()) + self._padding_y * 2
        height = min(height, int(target.height() * 0.45))
        geo = compute_overlay_geometry(
            target,
            width,
            height,
            self._source_rect,
            self._obstacles,
            mode=self._mode,
            bottom_margin=self._bottom_margin,
        )
        self.setGeometry(geo)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        if not self._text:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        rect = QRectF(self.rect())
        if self._bg_opacity > 0:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, int(255 * self._bg_opacity)))
            painter.drawRoundedRect(rect, 10, 10)

        font = self._current_font()
        painter.setFont(font)
        text_rect = rect.adjusted(self._padding_x, self._padding_y, -self._padding_x, -self._padding_y)
        flags = int(Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)

        # 先画黑色描边，再画白色正文，保证在亮色游戏画面上也清晰
        outline = max(2, int(self._font_px * 0.09))
        painter.setPen(QPen(QColor(0, 0, 0, 235)))
        for dx in (-outline, 0, outline):
            for dy in (-outline, 0, outline):
                if dx == 0 and dy == 0:
                    continue
                painter.drawText(text_rect.translated(dx, dy), flags, self._text)
        painter.setPen(QPen(QColor(255, 255, 255)))
        painter.drawText(text_rect, flags, self._text)
        painter.end()
