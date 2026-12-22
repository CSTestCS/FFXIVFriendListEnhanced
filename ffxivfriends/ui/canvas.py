"""Zoomable image view with rectangle selections (chat area, portrait crop, friend list)."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QGraphicsPixmapItem, QGraphicsRectItem, QGraphicsScene, QGraphicsView

COLORS = {
    "chat": QColor(80, 160, 255),
    "portrait": QColor(255, 200, 60),
    "friends": QColor(90, 220, 120),
}


class ImageCanvas(QGraphicsView):
    regionChanged = Signal(str)  # region kind

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.NoDrag)
        self.setBackgroundBrush(QColor(30, 30, 34))
        self._pix_item: QGraphicsPixmapItem | None = None
        self._rects: dict[str, QGraphicsRectItem] = {}
        self.mode = "chat"
        self._start: QPointF | None = None
        self.portrait_square = True

    # -------------------------------------------------------------- image
    def set_image(self, pixmap: QPixmap):
        self.scene().clear()
        self._rects.clear()
        self._pix_item = self.scene().addPixmap(pixmap)
        self.scene().setSceneRect(QRectF(pixmap.rect()))
        self.fit()

    def fit(self):
        if self._pix_item:
            self.fitInView(self._pix_item, Qt.KeepAspectRatio)

    def image_size(self) -> tuple[int, int]:
        if not self._pix_item:
            return 0, 0
        p = self._pix_item.pixmap()
        return p.width(), p.height()

    # ------------------------------------------------------------ regions
    def region(self, kind: str) -> QRectF | None:
        r = self._rects.get(kind)
        return r.rect() if r else None

    def set_region(self, kind: str, rect: QRectF | None):
        if kind in self._rects:
            self.scene().removeItem(self._rects.pop(kind))
        if rect is None or rect.width() < 3 or rect.height() < 3:
            self.regionChanged.emit(kind)
            return
        col = COLORS.get(kind, QColor("white"))
        pen = QPen(col, 2)
        pen.setCosmetic(True)
        fill = QColor(col)
        fill.setAlpha(40)
        item = self.scene().addRect(rect, pen, QBrush(fill))
        item.setZValue(10)
        self._rects[kind] = item
        self.regionChanged.emit(kind)

    def region_fraction(self, kind: str) -> list[float] | None:
        r = self.region(kind)
        w, h = self.image_size()
        if not r or not w:
            return None
        return [r.x() / w, r.y() / h, r.width() / w, r.height() / h]

    def set_region_fraction(self, kind: str, frac):
        w, h = self.image_size()
        if not frac or not w:
            return
        x, y, fw, fh = frac
        self.set_region(kind, QRectF(x * w, y * h, fw * w, fh * h))

    def crop(self, kind: str) -> QPixmap | None:
        r = self.region(kind)
        if not r or not self._pix_item:
            return None
        return self._pix_item.pixmap().copy(r.toAlignedRect())

    # -------------------------------------------------------------- mouse
    def _clamp(self, p: QPointF) -> QPointF:
        w, h = self.image_size()
        return QPointF(min(max(p.x(), 0), w), min(max(p.y(), 0), h))

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self._pix_item:
            self._start = self._clamp(self.mapToScene(e.position().toPoint()))
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._start is not None:
            end = self._clamp(self.mapToScene(e.position().toPoint()))
            rect = QRectF(self._start, end).normalized()
            if self.mode == "portrait" and self.portrait_square:
                side = max(rect.width(), rect.height())
                sx = 1 if end.x() >= self._start.x() else -1
                sy = 1 if end.y() >= self._start.y() else -1
                rect = QRectF(self._start, self._start + QPointF(sx * side, sy * side)).normalized()
                rect = rect.intersected(self.scene().sceneRect())
            self.set_region(self.mode, rect)
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self._start is not None:
            self._start = None
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def wheelEvent(self, e):
        f = 1.15 if e.angleDelta().y() > 0 else 1 / 1.15
        self.scale(f, f)

    def resizeEvent(self, e):
        super().resizeEvent(e)
