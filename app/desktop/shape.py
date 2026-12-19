"""只计算鼠标命中范围；不得作为画面裁剪区域。"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QBitmap, QImage, QRegion


def silhouette(pixels: bytes, pixel_width: int, pixel_height: int, width: int, height: int, *, alpha_only: bool = False) -> QRegion:
    channels, fmt = (1, QImage.Format.Format_Alpha8) if alpha_only else (4, QImage.Format.Format_RGBA8888)
    image = QImage(pixels, pixel_width, pixel_height, pixel_width * channels, fmt)
    image = image.mirrored(False, True).scaled(width, height, Qt.AspectRatioMode.IgnoreAspectRatio,
                                             Qt.TransformationMode.FastTransformation)
    if alpha_only:
        # Qt 的 createAlphaMask 对 Alpha8 不提取透明度，先在逻辑尺寸转换。
        image = image.convertToFormat(QImage.Format.Format_ARGB32)
    region = QRegion(QBitmap.fromImage(image.createAlphaMask(Qt.ImageConversionFlag.ThresholdAlphaDither)))
    # 两像素余量保住抗锯齿边缘和细发丝；动态轮廓在下一个采样周期更新。
    return region.united(region.translated(-2, 0)).united(region.translated(2, 0)).united(
        region.translated(0, -2)).united(region.translated(0, 2))
