"""哈工大场馆算术验证码的纯本地识别器。

公开接口只有 :func:`solve`。识别过程不访问网络、不调用外部 OCR，也不会把
图片或识别结果写入文件。验证码识别本来就允许重试，因此无法可靠分割或匹配
时宁可返回 ``None``，由调用方换一张图片。
"""

from __future__ import annotations

import os
import sys
from collections import deque
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Iterable

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

_CANVAS_SIZE = 32
_MAX_IMAGE_PIXELS = 4_000_000


def _resampling(name: str) -> int:
    """兼容 Pillow 新旧版本的重采样常量。"""

    namespace = getattr(Image, "Resampling", Image)
    return int(getattr(namespace, name))


_LANCZOS = _resampling("LANCZOS")
_BICUBIC = _resampling("BICUBIC")


def _blue_mask(rgb: np.ndarray) -> np.ndarray | None:
    """提取蓝色笔画，并拒绝明显不符合验证码结构的图片。"""

    if rgb.ndim != 3 or rgb.shape[2] < 3:
        return None

    height, width = rgb.shape[:2]
    if width < 80 or height < 40 or width * height > _MAX_IMAGE_PIXELS:
        return None

    values = rgb[:, :, :3].astype(np.int16, copy=False)
    red, green, blue = values[:, :, 0], values[:, :, 1], values[:, :, 2]

    # JPEG 边缘会把纯蓝色稀释成多种颜色。比较蓝通道相对另外两通道的优势，
    # 比固定 RGB 值更能保住抗锯齿边缘，同时不会把灰底和绿色边框算作文字。
    blue_excess = blue - np.maximum(red, green)
    mask = (blue_excess >= 24) & (blue >= 75)

    # 去掉 JPEG 压缩产生的孤立蓝点；粗笔画内部至少会有三个 3x3 邻居。
    padded = np.pad(mask, 1, mode="constant", constant_values=False)
    neighbours = np.zeros(mask.shape, dtype=np.uint8)
    for dy in range(3):
        for dx in range(3):
            neighbours += padded[dy : dy + height, dx : dx + width]
    mask &= neighbours >= 3

    ink = int(mask.sum())
    if ink < max(60, int(width * height * 0.002)):
        return None
    if ink > width * height * 0.45:
        return None

    ys, xs = np.nonzero(mask)
    box_width = int(xs.max() - xs.min() + 1)
    box_height = int(ys.max() - ys.min() + 1)
    if box_width < width * 0.45 or box_height < height * 0.20:
        return None
    return mask


def _runs(indices: np.ndarray, join_gap: int) -> list[tuple[int, int]]:
    if indices.size == 0:
        return []

    result: list[tuple[int, int]] = []
    start = previous = int(indices[0])
    for value in indices[1:]:
        current = int(value)
        if current - previous > join_gap + 1:
            result.append((start, previous))
            start = current
        previous = current
    result.append((start, previous))
    return result


def _tall_character_runs(
    mask: np.ndarray,
) -> tuple[list[tuple[int, int]], tuple[int, int, int, int]] | None:
    """用字符顶部和底部投影定位两个数字以及末尾问号。

    ``+``、``-``、``=`` 和 ``×`` 主要落在文字中带；数字及问号则跨越
    大部分文字高度。即使水波扭曲让相邻字符在中部相碰，外带投影通常仍能
    将操作数分开，这比直接做整图连通域切分稳定。
    """

    ys, xs = np.nonzero(mask)
    if xs.size == 0:
        return None
    x0, x1 = int(xs.min()), int(xs.max())
    y0, y1 = int(ys.min()), int(ys.max())
    glyph_height = y1 - y0 + 1
    glyph_width = x1 - x0 + 1

    band = max(2, int(round(glyph_height * 0.20)))
    outer = np.concatenate(
        (
            np.arange(y0, min(y1 + 1, y0 + band)),
            np.arange(max(y0, y1 - band + 1), y1 + 1),
        )
    )
    projection = mask[outer, :].sum(axis=0).astype(np.int32)
    smooth_width = max(3, int(round(glyph_height * 0.04)))
    if smooth_width % 2 == 0:
        smooth_width += 1
    smoothed = np.convolve(projection, np.ones(smooth_width, dtype=np.int32), mode="same")
    active_threshold = max(4, int(round(glyph_height * 0.065)))
    active = np.flatnonzero(smoothed >= active_threshold)
    raw_runs = _runs(active, max(2, int(round(glyph_height * 0.06))))

    candidates: list[tuple[int, int]] = []
    for left, right in raw_runs:
        # 投影卷积会把边缘向外扩一两列，限制回文字总边界。
        left, right = max(x0, left), min(x1, right)
        if right < left:
            continue
        local_ys, _ = np.nonzero(mask[:, left : right + 1])
        if local_ys.size == 0:
            continue
        vertical_span = int(local_ys.max() - local_ys.min() + 1)
        if vertical_span < glyph_height * 0.60:
            continue
        if projection[left : right + 1].sum() < glyph_height * 0.18:
            continue
        candidates.append((left, right))

    if len(candidates) < 3:
        return None

    # 加号的竖笔偶尔也会进入外带，因此不能简单取前三段。字符排版固定为
    # “数字 运算符 数字 = ?”，按总体相对位置选择两个操作数和问号。
    def centre(run: tuple[int, int]) -> float:
        return (run[0] + run[1]) / 2

    first_pool = [run for run in candidates if centre(run) <= x0 + glyph_width * 0.30]
    second_pool = [
        run for run in candidates if x0 + glyph_width * 0.32 <= centre(run) <= x0 + glyph_width * 0.69
    ]
    question_pool = [run for run in candidates if centre(run) >= x0 + glyph_width * 0.71]
    if not first_pool or not second_pool or not question_pool:
        return None

    first = min(first_pool, key=centre)
    second = min(second_pool, key=lambda run: abs(centre(run) - (x0 + glyph_width * 0.50)))
    question = max(question_pool, key=centre)
    if not (centre(first) < centre(second) < centre(question)):
        return None
    if centre(second) - centre(first) < glyph_width * 0.22:
        return None
    if centre(question) - centre(second) < glyph_width * 0.20:
        return None
    return [first, second, question], (x0, y0, x1, y1)


def _crop_ink(mask: np.ndarray) -> np.ndarray | None:
    ys, xs = np.nonzero(mask)
    if xs.size == 0:
        return None
    return mask[int(ys.min()) : int(ys.max()) + 1, int(xs.min()) : int(xs.max()) + 1]


def _connected_components(mask: np.ndarray) -> list[tuple[np.ndarray, np.ndarray]]:
    """返回 8 邻域连通域的坐标；验证码很小，显式队列足够且免额外依赖。"""

    height, width = mask.shape
    visited = np.zeros(mask.shape, dtype=bool)
    components: list[tuple[np.ndarray, np.ndarray]] = []
    for seed_y, seed_x in np.argwhere(mask):
        y, x = int(seed_y), int(seed_x)
        if visited[y, x]:
            continue
        visited[y, x] = True
        queue: deque[tuple[int, int]] = deque(((y, x),))
        ys: list[int] = []
        xs: list[int] = []
        while queue:
            current_y, current_x = queue.popleft()
            ys.append(current_y)
            xs.append(current_x)
            for next_y in range(max(0, current_y - 1), min(height, current_y + 2)):
                for next_x in range(max(0, current_x - 1), min(width, current_x + 2)):
                    if mask[next_y, next_x] and not visited[next_y, next_x]:
                        visited[next_y, next_x] = True
                        queue.append((next_y, next_x))
        if len(xs) >= 3:
            components.append((np.asarray(ys, dtype=np.int16), np.asarray(xs, dtype=np.int16)))
    return components


def _has_equals_sign(mask: np.ndarray) -> bool:
    """确认等号槽中存在两条分离的长横笔画。"""

    if mask.ndim != 2 or mask.shape[0] < 8 or mask.shape[1] < 8:
        return False
    row_ink = mask.sum(axis=1)
    strong_rows = np.flatnonzero(row_ink >= max(4, int(round(mask.shape[1] * 0.25))))
    bands = [
        (top, bottom)
        for top, bottom in _runs(strong_rows, join_gap=1)
        if 2 <= bottom - top + 1 <= mask.shape[0] * 0.32
    ]
    if len(bands) < 2:
        return False
    centres = sorted((top + bottom) / 2 for top, bottom in bands)
    return any(lower - upper >= mask.shape[0] * 0.10 for upper, lower in zip(centres, centres[1:]))


def _select_digit_component(mask: np.ndarray) -> np.ndarray | None:
    """从较宽字符槽中保留纵向跨度最大的数字笔画。"""

    components = _connected_components(mask)
    if not components:
        return None
    selected = max(
        components,
        key=lambda item: (int(item[0].max() - item[0].min()), item[0].size),
    )
    ys, xs = selected
    if ys.max() - ys.min() + 1 < mask.shape[0] * 0.52:
        return None
    result = np.zeros(mask.shape, dtype=bool)
    result[ys, xs] = True
    return result


def _select_operator_component(mask: np.ndarray, expected_x: float) -> np.ndarray | None:
    """按中心位置选运算符，并排除两侧数字侵入槽位的高笔画。"""

    components = []
    for ys, xs in _connected_components(mask):
        width = int(xs.max() - xs.min() + 1)
        if ys.size < 8 or width < 2:
            continue
        centre = float(xs.mean())
        # 中心距离优先，面积作为轻微加分。这样窄的星号不会被右侧数字残片抢走。
        score = abs(centre - expected_x) - min(ys.size, 500) / 500
        components.append((score, ys, xs))
    if not components:
        return None
    _, ys, xs = min(components, key=lambda item: item[0])
    result = np.zeros(mask.shape, dtype=bool)
    result[ys, xs] = True
    return result


def _normalise_digit(mask: np.ndarray) -> np.ndarray | None:
    cropped = _crop_ink(mask)
    if cropped is None:
        return None
    height, width = cropped.shape
    if height < 3 or width < 2:
        return None

    target_height = 28
    target_width = max(2, min(30, int(round(width / height * target_height))))
    image = Image.fromarray(cropped.astype(np.uint8) * 255)
    resized = np.asarray(image.resize((target_width, target_height), _LANCZOS), dtype=np.float32) / 255.0
    canvas = np.zeros((_CANVAS_SIZE, _CANVAS_SIZE), dtype=np.float32)
    left = (_CANVAS_SIZE - target_width) // 2
    canvas[2:30, left : left + target_width] = resized
    return canvas


def _normalise_operator(mask: np.ndarray) -> np.ndarray | None:
    cropped = _crop_ink(mask)
    if cropped is None:
        return None
    height, width = cropped.shape
    if height < 2 or width < 3:
        return None

    scale = min(28 / height, 28 / width)
    target_height = max(2, int(round(height * scale)))
    target_width = max(3, int(round(width * scale)))
    image = Image.fromarray(cropped.astype(np.uint8) * 255)
    resized = np.asarray(image.resize((target_width, target_height), _LANCZOS), dtype=np.float32) / 255.0
    canvas = np.zeros((_CANVAS_SIZE, _CANVAS_SIZE), dtype=np.float32)
    top = (_CANVAS_SIZE - target_height) // 2
    left = (_CANVAS_SIZE - target_width) // 2
    canvas[top : top + target_height, left : left + target_width] = resized
    return canvas


def _feature(canvas: np.ndarray) -> np.ndarray:
    """低分辨率轮廓、模糊轮廓和横纵投影组成轻量形状特征。"""

    image = Image.fromarray(np.clip(canvas * 255, 0, 255).astype(np.uint8))
    blurred = np.asarray(image.filter(ImageFilter.GaussianBlur(1.2)), dtype=np.float32)
    blurred /= 255.0
    return np.concatenate(
        (
            canvas[::2, ::2].reshape(-1),
            blurred[::2, ::2].reshape(-1),
            canvas.sum(axis=0) / _CANVAS_SIZE,
            canvas.sum(axis=1) / _CANVAS_SIZE,
        )
    ).astype(np.float32, copy=False)


def _existing_font_paths() -> list[str]:
    """返回少量常见本机字体；不扫描目录，也不下载字体。"""

    prefix = Path(sys.prefix)
    candidates = [
        # 当前 macOS 环境以及常见 macOS 安装。
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Rounded Bold.ttf",
        "/System/Library/Fonts/Supplemental/Verdana.ttf",
        "/System/Library/Fonts/Supplemental/Verdana Bold.ttf",
        "/System/Library/Fonts/Supplemental/Trebuchet MS.ttf",
        "/System/Library/Fonts/Supplemental/Trebuchet MS Bold.ttf",
        "/System/Library/Fonts/Supplemental/Comic Sans MS.ttf",
        "/System/Library/Fonts/Supplemental/Courier New.ttf",
        "/System/Library/Fonts/Supplemental/Courier New Bold.ttf",
        "/System/Library/Fonts/Supplemental/Times New Roman.ttf",
        "/System/Library/Fonts/Supplemental/Times New Roman Bold.ttf",
        *(
            str(Path(os.getenv("WINDIR", "C:/Windows")) / "Fonts" / name)
            for name in (
                "arial.ttf",
                "arialbd.ttf",
                "verdana.ttf",
                "verdanab.ttf",
                "cour.ttf",
                "times.ttf",
            )
            if os.name == "nt"
        ),
        # Linux/conda 兜底。
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        str(prefix / "share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        str(prefix / "share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ]
    result: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        path = str(Path(candidate))
        if path not in seen and Path(path).is_file():
            seen.add(path)
            result.append(path)
    return result


def _render_character(
    character: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    angle: int,
    shear: float,
) -> np.ndarray | None:
    canvas_size = 160
    image = Image.new("L", (canvas_size, canvas_size), 0)
    draw = ImageDraw.Draw(image)
    box = draw.textbbox((0, 0), character, font=font)
    if box[2] <= box[0] or box[3] <= box[1]:
        return None
    x = canvas_size / 2 - (box[0] + box[2]) / 2
    y = canvas_size / 2 - (box[1] + box[3]) / 2
    draw.text((x, y), character, font=font, fill=255)

    affine_namespace = getattr(Image, "Transform", Image)
    affine = getattr(affine_namespace, "AFFINE")
    image = image.transform(
        image.size,
        affine,
        (1, shear, -shear * canvas_size / 2, 0, 1, 0),
        resample=_BICUBIC,
    )
    if angle:
        image = image.rotate(angle, resample=_BICUBIC, expand=False)
    return np.asarray(image, dtype=np.float32) / 255.0


def _fonts() -> Iterable[ImageFont.FreeTypeFont | ImageFont.ImageFont]:
    paths = _existing_font_paths()
    yielded = False
    if paths:
        for path in paths:
            try:
                yield ImageFont.truetype(path, 100)
                yielded = True
            except (OSError, ValueError):
                continue
    if yielded:
        return

    # 很老或极简系统没有上述字体时仍保持函数可用。位图默认字体准确率会低，
    # 但比在运行期联网下载模型更符合凭证与隐私边界。
    try:
        yield ImageFont.load_default(size=100)
    except TypeError:
        yield ImageFont.load_default()


@lru_cache(maxsize=1)
def _digit_templates() -> tuple[np.ndarray, np.ndarray]:
    features: list[np.ndarray] = []
    labels: list[int] = []
    for font in _fonts():
        for digit in range(10):
            for angle in (-10, 0, 10):
                for shear in (-0.10, 0.0, 0.10):
                    rendered = _render_character(str(digit), font, angle, shear)
                    if rendered is None:
                        continue
                    normalised = _normalise_digit(rendered > 0.08)
                    if normalised is not None:
                        features.append(_feature(normalised))
                        labels.append(digit)
    if not features:
        return (
            np.empty((0, 0), dtype=np.float32),
            np.empty((0,), dtype=np.int8),
        )
    return np.stack(features), np.asarray(labels, dtype=np.int8)


@lru_cache(maxsize=1)
def _operator_templates() -> tuple[np.ndarray, np.ndarray]:
    features: list[np.ndarray] = []
    labels: list[str] = []
    variants = {
        "+": ("+",),
        "-": ("-", "−", "–"),
        "*": ("*", "×", "x", "X"),
    }
    for font in _fonts():
        for label, characters in variants.items():
            for character in characters:
                for angle in (-10, 0, 10):
                    for shear in (-0.10, 0.0, 0.10):
                        rendered = _render_character(character, font, angle, shear)
                        if rendered is None:
                            continue
                        normalised = _normalise_operator(rendered > 0.08)
                        if normalised is not None:
                            features.append(_feature(normalised))
                            labels.append(label)
    if not features:
        return (
            np.empty((0, 0), dtype=np.float32),
            np.empty((0,), dtype="<U1"),
        )
    return np.stack(features), np.asarray(labels, dtype="<U1")


def _nearest_label(
    feature: np.ndarray,
    templates: np.ndarray,
    labels: np.ndarray,
    *,
    max_distance: float,
    min_margin: float,
) -> int | str | None:
    if templates.size == 0 or templates.shape[1] != feature.size:
        return None
    distances = np.mean(np.square(templates - feature), axis=1)
    scores: list[tuple[float, int | str]] = []
    for label in np.unique(labels):
        score = float(distances[labels == label].min())
        value: int | str
        value = int(label) if np.issubdtype(labels.dtype, np.integer) else str(label)
        scores.append((score, value))
    scores.sort(key=lambda item: item[0])
    if not scores or scores[0][0] > max_distance:
        return None
    if len(scores) > 1 and scores[1][0] - scores[0][0] < min_margin:
        return None
    return scores[0][1]


def _recognise_digit(mask: np.ndarray) -> int | None:
    normalised = _normalise_digit(mask)
    if normalised is None:
        return None
    templates, labels = _digit_templates()
    value = _nearest_label(
        _feature(normalised),
        templates,
        labels,
        max_distance=0.14,
        min_margin=0.0025,
    )
    return value if isinstance(value, int) else None


def _recognise_operator(mask: np.ndarray) -> str | None:
    cropped = _crop_ink(mask)
    if cropped is None:
        return None
    height, width = cropped.shape

    # 横杠经水波扭曲后仍明显比自身高度宽；先走这个强特征，避免把弯曲的
    # 减号误判为乘号模板。
    if width >= height * 1.65:
        return "-"

    normalised = _normalise_operator(cropped)
    if normalised is None:
        return None
    templates, labels = _operator_templates()
    value = _nearest_label(
        _feature(normalised),
        templates,
        labels,
        max_distance=0.18,
        min_margin=0.002,
    )
    return value if isinstance(value, str) else None


def solve(jpeg_bytes: bytes | bytearray | memoryview) -> int | None:
    """识别单个算术验证码并返回答案，失败时返回 ``None``。

    支持 ``+``、``-``、``×``/``*`` 三种运算。计算使用显式分支，不执行
    图片识别出的任意文本。
    """

    if not isinstance(jpeg_bytes, (bytes, bytearray, memoryview)) or not jpeg_bytes:
        return None

    try:
        with Image.open(BytesIO(bytes(jpeg_bytes))) as source:
            width, height = source.size
            if width < 80 or height < 40 or width * height > _MAX_IMAGE_PIXELS:
                return None
            source.load()
            rgb = np.asarray(source.convert("RGB"))

        mask = _blue_mask(rgb)
        if mask is None:
            return None
        segmented = _tall_character_runs(mask)
        if segmented is None:
            return None
        _, (x0, y0, x1, y1) = segmented
        expression_width = x1 - x0 + 1

        equals_left = max(x0, x0 + int(round(expression_width * 0.62)))
        equals_right = min(x1, x0 + int(round(expression_width * 0.80)))
        if equals_right <= equals_left or not _has_equals_sign(
            mask[y0 : y1 + 1, equals_left : equals_right + 1]
        ):
            return None

        # 字形宽度差异会让外带投影只覆盖“4”的右竖线，或让星号和后一个
        # 数字投影重叠。因此用固定表达式槽位做宽裁剪，再以连通域挑出目标。
        first_left = x0
        first_right = min(x1, x0 + int(round(expression_width * 0.26)))
        second_left = max(x0, x0 + int(round(expression_width * 0.33)))
        second_right = min(x1, x0 + int(round(expression_width * 0.65)))
        operator_left = max(x0, x0 + int(round(expression_width * 0.16)))
        operator_right = min(x1, x0 + int(round(expression_width * 0.43)))
        if first_right <= first_left or second_right <= second_left:
            return None

        first_mask = _select_digit_component(mask[y0 : y1 + 1, first_left : first_right + 1])
        second_mask = _select_digit_component(mask[y0 : y1 + 1, second_left : second_right + 1])
        operator_slot = mask[y0 : y1 + 1, operator_left : operator_right + 1]
        expected_operator_x = expression_width * 0.29 - (operator_left - x0)
        operator_mask = _select_operator_component(operator_slot, expected_operator_x)
        if first_mask is None or second_mask is None or operator_mask is None:
            return None

        left_value = _recognise_digit(first_mask)
        right_value = _recognise_digit(second_mask)
        operator = _recognise_operator(operator_mask)
        if left_value is None or right_value is None or operator is None:
            return None

        if operator == "+":
            return left_value + right_value
        if operator == "-":
            return left_value - right_value
        if operator == "*":
            return left_value * right_value
        return None
    except (OSError, ValueError, TypeError, MemoryError, Image.DecompressionBombError):
        return None


__all__ = ["solve"]
