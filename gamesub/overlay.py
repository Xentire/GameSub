from __future__ import annotations

from PySide6.QtCore import QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from .windows import make_overlay_window

_WINDOW_FLAGS = (
    Qt.WindowType.FramelessWindowHint
    | Qt.WindowType.WindowStaysOnTopHint
    | Qt.WindowType.Tool
    | Qt.WindowType.WindowTransparentForInput
    | Qt.WindowType.WindowDoesNotAcceptFocus
)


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
        font_size: int = 0,
        bg_opacity: int = 78,
        bottom_margin: float = 0.06,
        max_width_ratio: float = 0.9,
    ) -> None:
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
            self.hide()
            return
        logical = self._to_logical(rect)
        if self._target != logical:
            self._target = logical
            self._relayout()

    @staticmethod
    def _to_logical(rect: QRect) -> QRect:
        """Win32 客户区是物理像素，Qt 控件坐标是逻辑像素；高 DPI 下按屏幕缩放换算。"""
        screen = QGuiApplication.screenAt(rect.center()) or QGuiApplication.primaryScreen()
        if screen is None:
            return QRect(rect)
        dpr = float(screen.devicePixelRatio()) or 1.0
        if abs(dpr - 1.0) < 1e-6:
            return QRect(rect)
        return QRect(
            round(rect.x() / dpr),
            round(rect.y() / dpr),
            max(1, round(rect.width() / dpr)),
            max(1, round(rect.height() / dpr)),
        )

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
        if self.isVisible():
            self.hide()

    def current_text(self) -> str:
        return self._text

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
        left = target.left() + (target.width() - width) // 2
        top = target.top() + target.height() - int(target.height() * self._bottom_margin) - height
        top = max(target.top(), top)
        self.setGeometry(left, top, width, height)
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
