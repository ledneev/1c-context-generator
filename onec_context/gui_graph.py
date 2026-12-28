"""A bounded, local diagram of the exact blocks which fit into the packet."""

from collections import defaultdict
from html import escape

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QGraphicsItem,
    QGraphicsPathItem,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QVBoxLayout,
    QWidget,
)

from .context_pack import Block, Packet
from .gui_style import BLUE, GREEN, MUTED, Choice, button, label

_WIDTH, _HEIGHT = 207, 72


class Diagram(QWidget):
    jump = Signal(int)

    def __init__(self) -> None:
        super().__init__()
        self.blocks: tuple[Block, ...] = ()
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 8, 0, 0)
        box.setSpacing(6)
        tools = QHBoxLayout()
        self.caption = label("", "muted", wrap=True)
        tools.addWidget(self.caption, 1)
        for text, description, factor in (
            ("−", "Уменьшить граф", 0.8),
            ("+", "Увеличить граф", 1.25),
            ("Вписать", "Вписать весь граф", 0.0),
        ):
            btn = button(text, "zoom")
            btn.setAccessibleName(description)
            btn.clicked.connect(lambda checked=False, f=factor: self.zoom(f))
            tools.addWidget(btn)
        box.addLayout(tools)
        self.scene = QGraphicsScene(self)
        self.view = QGraphicsView(self.scene)
        self.view.setAccessibleName("Связи блоков. Выберите блок в списке под графом.")
        self.view.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.view.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.view.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.view.setMinimumSize(140, 200)
        box.addWidget(self.view, 1)
        row = QHBoxLayout()
        self.list = Choice()
        self.list.setAccessibleName("Блоки и глубина связей")
        self.list.currentIndexChanged.connect(self._select)
        self.scene.selectionChanged.connect(self._from_scene)
        self.code = button("К коду", symbol="file")
        self.code.clicked.connect(lambda: self.jump.emit(self.list.currentIndex() + 1))
        row.addWidget(self.list, 1)
        row.addWidget(self.code)
        box.addLayout(row)
        self.info = label("", "muted", wrap=True)
        box.addWidget(self.info)
        self.items: dict[int, QGraphicsPathItem] = {}
        self.links: list[tuple[int, int, QGraphicsPathItem]] = []
        self.refit = QTimer(self)
        self.refit.setSingleShot(True)
        self.refit.timeout.connect(self.initial_scale)

    def zoom(self, factor: float) -> None:
        if not factor:
            self.view.fitInView(self.scene.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)
        elif 0.001 < self.view.transform().m11() * factor < 4:
            self.view.scale(factor, factor)

    def _from_scene(self) -> None:
        selected = self.scene.selectedItems()
        if selected and self.blocks:
            self.list.setCurrentIndex(int(selected[0].data(0)) - 1)

    def _select(self, row: int) -> None:
        if row < 0 or row >= len(self.blocks):
            return
        block = self.blocks[row]
        item = self.items[block.number]
        if not item.isSelected():
            self.scene.clearSelection()
            item.setSelected(True)
            self.view.ensureVisible(item)
        for a, b, edge in self.links:
            edge.setVisible(block.number in (a, b))
        source = f"Из №{block.parent} · {block.via}" if block.parent else "Точка входа"
        self.info.setText(f"{source}   ·   стр. {block.first}–{block.end}")

    def clear(self) -> None:
        self.blocks = ()
        self.items.clear()
        self.links.clear()
        self.list.clear()
        self.scene.clear()
        self.view.resetTransform()
        self.refit.stop()
        self.caption.clear()
        self.info.clear()

    def draw(self, packet: Packet) -> None:
        self.clear()
        children: dict[int, list[int]] = defaultdict(list)
        for block in packet.blocks:
            children[block.parent].append(block.number)
        points: dict[int, QPointF] = {}
        cursor = 0

        def place(i: int, column: int) -> float:
            nonlocal cursor
            branch = [place(child, column + 1) for child in children[i]]
            if branch:
                y = (branch[0] + branch[-1]) / 2
            else:
                y = cursor * (_HEIGHT + 14)
                cursor += 1
            points[i] = QPointF(column * (_WIDTH + 34), y)
            return y

        place(1, 0)
        self.caption.setText(f"Блоки · {len(packet.blocks)}      Связи · {len(packet.edges)}")
        for a, b, _ in packet.edges:
            primary = packet.blocks[b - 1].parent == a
            self._edge(a, b, points[a], points[b], primary)
        for block in packet.blocks:
            self._node(block, points[block.number])
            self.list.addItem(f"№{block.number}  ·  {block.label}  ·  глубина {block.depth}")
        self.blocks = packet.blocks
        self.scene.setSceneRect(self.scene.itemsBoundingRect().adjusted(-12, -12, 12, 12))
        self._select(0)
        self.refit.start(0)

    def initial_scale(self) -> None:
        if not self.blocks:
            return
        self.zoom(0)
        zoom = self.view.transform().m11()
        if not 0.55 <= zoom <= 1.14:
            self.view.resetTransform()
            if zoom < 0.55:
                self.view.scale(0.88, 0.88)
            self.view.ensureVisible(self.items[self.list.currentIndex() + 1])

    def _edge(self, a: int, b: int, start: QPointF, end: QPointF, primary: bool) -> None:
        path = QPainterPath()
        left = start + QPointF(_WIDTH, _HEIGHT / 2)
        right = end + QPointF(0, _HEIGHT / 2)
        path.moveTo(left)
        if primary:
            path.cubicTo(left + QPointF(18, 0), right - QPointF(18, 0), right)
        else:
            # Show only alternate routes incident to the selected block.
            mid = min(start.y(), end.y()) - 9
            path.cubicTo(left + QPointF(30, 0), QPointF(left.x() + 18, mid), QPointF(left.x(), mid))
            path.lineTo(right.x(), mid)
            path.cubicTo(QPointF(right.x() - 18, mid), right - QPointF(28, 0), right)
        path.moveTo(right - QPointF(5, 3))
        path.lineTo(right)
        path.lineTo(right - QPointF(5, -3))
        pen = QPen(QColor("#8297be" if primary else BLUE), 1.6)
        if not primary:
            pen.setStyle(Qt.PenStyle.DashLine)
        edge = self.scene.addPath(path, pen)
        edge.setZValue(-1)
        if not primary:
            self.links.append((a, b, edge))
            edge.hide()

    def _node(self, block: Block, point: QPointF) -> None:
        layer, _, name = block.label.partition(" · ")
        owner, _, method = name.rpartition(" · ")
        color = GREEN if block.kind == "object" else "#8651ad" if layer == "Расширение" else BLUE
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, _WIDTH, _HEIGHT), 9, 9)
        box = self.scene.addPath(path, QPen(QColor(color), 1.4), QBrush(QColor("white")))
        box.setPos(point)
        box.setData(0, block.number)
        box.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        box.setCursor(Qt.CursorShape.PointingHandCursor)
        box.setToolTip("<qt>" + escape(block.label) + "<br>" + escape(block.via) + "</qt>")
        self.items[block.number] = box
        short = ("XML · " if block.kind == "object" else "") + layer
        for line, text, ink, size, weight in (
            (6, f"№{block.number}   {short}   ·   ур. {block.depth}", color, 12, True),
            (24, method if block.kind == "method" else name.split(" · ")[0], "#17243b", 14, True),
            (46, owner if block.kind == "method" else block.via, MUTED, 11, False),
        ):
            font = QFont("Segoe UI")
            font.setPixelSize(size)
            font.setBold(weight)
            clipped = QFontMetricsF(font).elidedText(text, Qt.TextElideMode.ElideRight, _WIDTH - 20)
            child = self.scene.addSimpleText(clipped, font)
            child.setParentItem(box)
            child.setPos(10, line)
            child.setBrush(QColor(ink))
            child.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
