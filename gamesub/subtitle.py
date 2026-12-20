from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any, Iterable, Sequence

_THINK_RE = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
_SPACE_RE = re.compile(r"\s+")
_NON_WORD_RE = re.compile(r"[\W_]+", re.UNICODE)
_QUOTE_PAIRS = {
    '"': '"',
    "'": "'",
    "“": "”",
    "‘": "’",
    "「": "」",
    "『": "』",
}
_LEADING_LABEL_RE = re.compile(r"^(?:译文|翻译|字幕|Translation|Chinese|English)\s*[:：]\s*", re.IGNORECASE)


@dataclass(slots=True)
class OcrItem:
    """一条 OCR 结果。box 为 4 个点的多边形（左上、右上、右下、左下）。"""

    box: tuple[tuple[float, float], ...]
    text: str
    score: float

    @classmethod
    def from_raw(cls, raw: Any) -> "OcrItem | None":
        """兼容 RapidOCR / onnxocr 的 ``[box, text, score]`` 输出。"""
        try:
            box, text, score = raw[0], raw[1], float(raw[2])
            points = tuple((float(point[0]), float(point[1])) for point in box)
            if len(points) < 2:
                return None
            return cls(box=points, text=str(text), score=score)
        except (TypeError, ValueError, IndexError):
            return None


@dataclass(slots=True)
class _Line:
    text: str
    score: float
    x1: float
    y1: float
    x2: float
    y2: float

    @property
    def cy(self) -> float:
        return (self.y1 + self.y2) / 2.0

    @property
    def height(self) -> float:
        return max(1.0, self.y2 - self.y1)


def _rect(box: Sequence[Sequence[float]]) -> tuple[float, float, float, float]:
    xs = [float(point[0]) for point in box]
    ys = [float(point[1]) for point in box]
    return min(xs), min(ys), max(xs), max(ys)


def _letters(text: str) -> list[str]:
    return [ch for ch in text if ch.isalpha()]


def cjk_ratio(text: str) -> float:
    letters = _letters(text)
    if not letters:
        return 0.0
    cjk = sum(1 for ch in letters if "\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff")
    return cjk / len(letters)


def latin_ratio(text: str) -> float:
    letters = _letters(text)
    if not letters:
        return 0.0
    latin = sum(1 for ch in letters if "a" <= ch.casefold() <= "z")
    return latin / len(letters)


def clean_ocr_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", str(text))
    text = "".join(ch for ch in text if ch == "\n" or ch == "\t" or ord(ch) >= 0x20)
    return _SPACE_RE.sub(" ", text).strip()


def should_keep_text(
    text: str,
    score: float,
    *,
    min_score: float = 0.5,
    source_language: str = "en",
    target_language: str = "zh-CN",
) -> bool:
    """过滤 OCR 噪声，并跳过已经是目标语言的文本。"""
    if score < min_score:
        return False
    if not text:
        return False
    letters = _letters(text)
    if len(letters) < 2:
        return False
    if all(ch.isdigit() for ch in text if not ch.isspace() and ch not in ".,:%+-"):
        return False

    source_is_zh = source_language.startswith("zh")
    target_is_zh = target_language.startswith("zh")
    if target_is_zh and not source_is_zh and cjk_ratio(text) >= 0.45:
        # 字幕本身就是中文，不需要再翻译
        return False
    if source_language == "en" and latin_ratio(text) < 0.5:
        # 英文源下过滤掉误识别出来的日文/俄文等噪声
        return False
    if source_language == "ja" and cjk_ratio(text) < 0.15 and latin_ratio(text) < 0.5:
        return False
    return True


def _collect_lines(
    items: Iterable[OcrItem],
    *,
    min_score: float,
    source_language: str,
    target_language: str,
) -> list[_Line]:
    lines: list[_Line] = []
    for item in items:
        text = clean_ocr_text(item.text)
        if not should_keep_text(
            text,
            item.score,
            min_score=min_score,
            source_language=source_language,
            target_language=target_language,
        ):
            continue
        x1, y1, x2, y2 = _rect(item.box)
        lines.append(_Line(text=text, score=item.score, x1=x1, y1=y1, x2=x2, y2=y2))
    return lines


def extract_subtitle_with_box(
    items: Iterable[OcrItem],
    *,
    min_score: float = 0.5,
    source_language: str = "en",
    target_language: str = "zh-CN",
) -> tuple[str, tuple[float, float, float, float] | None]:
    """把 OCR 结果整理成一条字幕文本，并返回字幕在输入图像中的外接框 (x1, y1, x2, y2)。

    - 过滤低置信度、纯数字/符号、已是目标语言的文本
    - 同一水平行的碎片按 x 合并；多行按 y 从上到下拼接
    - 重复文本去重
    """
    lines = _collect_lines(
        items,
        min_score=min_score,
        source_language=source_language,
        target_language=target_language,
    )
    if not lines:
        return "", None

    lines.sort(key=lambda line: (line.cy, line.x1))
    groups: list[list[_Line]] = []
    for line in lines:
        for group in groups:
            ref = group[-1]
            overlap = min(line.y2, ref.y2) - max(line.y1, ref.y1)
            if overlap >= 0.45 * min(line.height, ref.height) or abs(line.cy - ref.cy) <= 0.5 * max(
                line.height, ref.height
            ):
                group.append(line)
                break
        else:
            groups.append([line])

    rows: list[tuple[str, tuple[float, float, float, float]]] = []
    for group in groups:
        group.sort(key=lambda line: line.x1)
        parts = [group[0].text]
        for previous, current in zip(group, group[1:]):
            gap = current.x1 - previous.x2
            height = max(previous.height, current.height)
            separator = " " if gap > 0.25 * height else ""
            if cjk_ratio(previous.text[-1:] + current.text[:1]) > 0.5:
                separator = ""
            parts.append(separator + current.text)
        text = clean_ocr_text("".join(parts))
        if not text:
            continue
        bbox = (
            min(line.x1 for line in group),
            min(line.y1 for line in group),
            max(line.x2 for line in group),
            max(line.y2 for line in group),
        )
        rows.append((text, bbox))

    rows.sort(key=lambda row: row[1][1])
    # 相邻行间距近的视为同一段（如双行字幕）；间距远的是画面上其他文字（HUD/提示），单独成块
    blocks: list[list[tuple[str, tuple[float, float, float, float]]]] = []
    for row in rows:
        if blocks:
            prev = blocks[-1][-1][1]
            gap = row[1][1] - prev[3]
            line_height = max(prev[3] - prev[1], row[1][3] - row[1][1], 1.0)
            if gap <= 1.5 * line_height:
                blocks[-1].append(row)
                continue
        blocks.append([row])

    candidates: list[tuple[str, tuple[float, float, float, float]]] = []
    for block in blocks:
        seen: set[str] = set()
        ordered: list[str] = []
        for text, _ in block:
            key = text.casefold()
            if key in seen:
                continue
            seen.add(key)
            ordered.append(text)
        if not ordered:
            continue
        bbox = (
            min(b[0] for _, b in block),
            min(b[1] for _, b in block),
            max(b[2] for _, b in block),
            max(b[3] for _, b in block),
        )
        candidates.append((clean_ocr_text(" ".join(ordered)), bbox))

    if not candidates:
        return "", None
    # 字幕通常在画面底部：取最靠下的一块（同高时取更宽的）
    text, bbox = max(candidates, key=lambda c: (c[1][3], c[1][2] - c[1][0]))
    return text, bbox


def ocr_boxes(items: Iterable[OcrItem]) -> list[tuple[float, float, float, float]]:
    """返回所有 OCR 文本框 (x1, y1, x2, y2)，用于覆盖层避让画面上的其他文字。"""
    boxes: list[tuple[float, float, float, float]] = []
    for item in items:
        try:
            boxes.append(_rect(item.box))
        except (TypeError, ValueError):
            continue
    return boxes


def extract_subtitle(
    items: Iterable[OcrItem],
    *,
    min_score: float = 0.5,
    source_language: str = "en",
    target_language: str = "zh-CN",
) -> str:
    """把 OCR 结果整理成一条字幕文本（只要文本，不要位置）。"""
    text, _ = extract_subtitle_with_box(
        items,
        min_score=min_score,
        source_language=source_language,
        target_language=target_language,
    )
    return text


def normalize_text(text: str) -> str:
    """用于比较的归一化：小写、去空白和标点。"""
    return _NON_WORD_RE.sub("", str(text).casefold())


def similarity(left: str, right: str) -> float:
    a = normalize_text(left)
    b = normalize_text(right)
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


def is_same_subtitle(left: str, right: str, threshold: float = 0.86) -> bool:
    return similarity(left, right) >= threshold


def clean_translation(text: str) -> str:
    """清理模型输出：去思考块、去「译文：」前缀、去成对引号、去空行。"""
    text = _THINK_RE.sub("", str(text or "")).strip()
    if not text:
        return ""
    text = _LEADING_LABEL_RE.sub("", text).strip()
    if len(text) >= 2:
        closing = _QUOTE_PAIRS.get(text[0])
        if closing and text.endswith(closing):
            inner = text[1:-1].strip()
            # 只有当整句被同一对引号包住时才去掉，避免误伤「他说“你好”。」这类句子
            if closing not in inner[:1] and text[0] not in inner:
                text = inner
    lines = [_SPACE_RE.sub(" ", line).strip() for line in text.splitlines()]
    lines = [line for line in lines if line]
    return "\n".join(lines).strip()
