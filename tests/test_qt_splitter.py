import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtTest import QTest

from harmonic_drive_qt.control_pane import ControlPane
from harmonic_drive_qt.main_window import MainWindow
from harmonic_drive_qt.qt_compat import QApplication, QLabel, QSplitter, Qt, QWidget
from harmonic_drive_qt.styles import app_stylesheet
from harmonic_drive_qt.widgets import LocallyPaintedSplitter


def _app():
    return QApplication.instance() or QApplication([])


def test_splitter_hover_does_not_repaint_adjacent_content():
    app = _app()

    class PaintCounter(QWidget):
        def __init__(self):
            super().__init__()
            self.paint_count = 0

        def paintEvent(self, event):  # noqa: N802 - Qt override
            self.paint_count += 1
            super().paintEvent(event)

    old_stylesheet = app.styleSheet()
    app.setStyleSheet(app_stylesheet())
    splitter = LocallyPaintedSplitter(Qt.Orientation.Horizontal)
    content = PaintCounter()
    splitter.addWidget(content)
    splitter.addWidget(QWidget())
    splitter.setHandleWidth(8)
    splitter.resize(1200, 400)
    splitter.show()
    try:
        for _ in range(3):
            app.processEvents()
        content.paint_count = 0
        handle = splitter.handle(1)
        for _ in range(5):
            QTest.mouseMove(handle, handle.rect().center(), delay=0)
            app.processEvents()
            QTest.mouseMove(content, content.rect().center(), delay=0)
            app.processEvents()

        assert content.paint_count == 0
        assert "QSplitter::handle:horizontal:hover" not in app.styleSheet()
        assert "QSplitter::handle:vertical:hover" not in app.styleSheet()
    finally:
        splitter.close()
        app.setStyleSheet(old_stylesheet)


def test_machine_control_compact_spacing_and_default_split(qtbot, tmp_path):
    app = _app()
    old_stylesheet = app.styleSheet()
    config = tmp_path / "config.ini"
    config.write_text("[app]\nshow_height_offset_controls = False\n")
    app.setStyleSheet(app_stylesheet())
    splitter = QSplitter(Qt.Orientation.Horizontal)
    qtbot.addWidget(splitter)
    try:
        pane = ControlPane(Mock(config_file=str(config)))
        pane.position_timer.stop()
        pane.progress_timer.stop()
        pane.jog_timer.stop()
        right = QWidget()
        right.setMinimumWidth(420)
        splitter.setHandleWidth(8)
        splitter.addWidget(pane)
        splitter.addWidget(right)
        splitter.resize(2 * pane.unclipped_width() + 80, 700)
        splitter.show()
        window = SimpleNamespace(splitter=splitter, control_pane=pane, right_stack=right)
        MainWindow.set_default_splitter_sizes(window)
        app.processEvents()

        rows = [pane._jog_buttons[index:index + 14] for index in (0, 14, 28)]
        phi, radius, height = rows
        assert len(pane._jog_buttons) == 42
        geometry = [(button.x(), button.width()) for button in phi]
        assert all([(button.x(), button.width()) for button in row] == geometry for row in rows)
        assert all(second.x() - first.geometry().right() - 1 == 3
                   for bank in (phi[:7], phi[7:]) for first, second in zip(bank, bank[1:]))
        assert radius[1].y() - phi[1].geometry().bottom() - 1 == 3
        assert height[1].y() - radius[1].geometry().bottom() - 1 == 3
        assert height[0].text() == "DWN"
        for direction in (row[end] for row in rows for end in (0, -1)):
            assert direction.width() >= direction.fontMetrics().horizontalAdvance(direction.text()) + 6

        move = next(label for label in pane.findChildren(QLabel) if label.text() == "M\nO\nV\nE")
        wcs = next(label for label in pane.findChildren(QLabel) if label.text() == "W\nC\nS")
        assert move.width() == wcs.width()
        for label in (move, wcs):
            margins = label.parentWidget().layout().contentsMargins()
            assert (margins.left(), margins.right()) == (6, 6)
            text_area = label.contentsRect()
            assert label.x() + text_area.left() - label.parentWidget().contentsRect().left() == (
                label.width() - text_area.right() - 1 - 2
            )
            divider = label.grab().toImage()
            edge = divider.width() - 1
            assert all(divider.pixelColor(edge, y).name() == "#1f2937"
                       for y in (0, divider.height() // 2, divider.height() - 1))
        assert phi[0].x() - move.geometry().right() - 1 == 4
        motion = move.parentWidget()
        assert motion.contentsRect().right() - phi[-1].geometry().right() == 6
        assert motion.width() == wcs.parentWidget().width()
        left_width, right_width = splitter.sizes()
        assert abs(left_width - right_width) <= 1
        assert pane._control_scroll.frameWidth() == 0
        assert pane._control_scroll.viewport().width() >= pane._control_scroll.widget().minimumSizeHint().width()
    finally:
        splitter.close()
        app.setStyleSheet(old_stylesheet)
