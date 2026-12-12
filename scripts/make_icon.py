"""Draw the small Shortformatic trim-frame application icon, without font dependencies."""
from pathlib import Path
import struct

from PySide6.QtCore import QBuffer, QIODevice, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen

ASSETS = Path(__file__).resolve().parents[1] / "assets"


def render(size: int) -> QImage:
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(size / 256, size / 256)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#14201c"))
    painter.drawRoundedRect(QRectF(4, 4, 248, 248), 54, 54)
    painter.setBrush(QColor("#71e3ae"))
    painter.drawRoundedRect(QRectF(38, 64, 180, 128), 22, 22)
    painter.setBrush(QColor("#20392e"))
    painter.drawRoundedRect(QRectF(61, 76, 134, 104), 10, 10)
    painter.setPen(QPen(QColor("#d6ffeb"), 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.drawLine(49, 112, 49, 144)
    painter.drawLine(207, 112, 207, 144)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#b5f7d7"))
    play = QPainterPath()
    play.moveTo(112, 103)
    play.lineTo(151, 128)
    play.lineTo(112, 153)
    play.closeSubpath()
    painter.drawPath(play)
    painter.end()
    return image


def main() -> None:
    ASSETS.mkdir(exist_ok=True)
    render(256).save(str(ASSETS / "shortformatic.png"))
    images = []
    for size in (16, 24, 32, 48, 64, 128, 256):
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        render(size).save(buffer, "PNG")
        images.append((size, bytes(buffer.data())))
    offset = 6 + len(images) * 16
    directory = bytearray(struct.pack("<HHH", 0, 1, len(images)))
    payload = bytearray()
    for size, data in images:
        directory.extend(struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset))
        payload.extend(data)
        offset += len(data)
    (ASSETS / "shortformatic.ico").write_bytes(directory + payload)


if __name__ == "__main__":
    main()
