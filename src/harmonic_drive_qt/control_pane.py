"""Native machine control pane."""

from __future__ import annotations

import configparser
import math
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path

from . import project
from .config_support import _parse_bool, _strip_inline_comment

from .backend import BackendManager, Worker, format_duration, format_measurement_error
from .icons import ui_icon
from .styles import danger_button, primary_button, warning_button
from nfs.datatypes import GrblMachineState
from nfs.motion_simulation import simulate_motion

from .qt_compat import (
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStyle,
    QThreadPool,
    QTimer,
    QVBoxLayout,
    QWidget,
    Qt,
    Signal,
    QSize,
)


def _decimal_float(value) -> float:
    return float(str(value).strip().replace(",", "."))


def _config_bool(config_file: str, section: str, key: str, fallback: bool) -> bool:
    parser = configparser.ConfigParser(inline_comment_prefixes=("#", ";"))
    parser.read(config_file)
    raw = parser.get(section, key, fallback=str(fallback))
    return _parse_bool(_strip_inline_comment(raw))


MACHINE_PANEL_SIDE_PADDING = 6


class ControlPane(QWidget):
    progress_event = Signal(dict)
    detector_event = Signal(object)
    measurement_saved = Signal()
    project_folder_changed = Signal(str)

    def __init__(
        self,
        backend: BackendManager,
        require_session_folder: Callable[[], bool] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.backend = backend
        self.require_session_folder = require_session_folder or (lambda: True)
        self.pool = QThreadPool.globalInstance()
        self.sine_running = False
        self.home_ok = False
        self.grid_readout_points: list[dict[str, float]] = []
        self._recapture_readout_points = None
        self._jog_buttons: list[QPushButton] = []
        self._control_buttons: list[QPushButton] = []
        self._jog_in_progress = False
        self._jog_done = True
        self._jog_error: str | None = None
        self._jog_thread: threading.Thread | None = None
        self._last_error_notified: str | None = None
        self._homing_glow_phase: float = 0.0
        self._homing_glow_timer: QTimer | None = None
        self.progress_event.connect(self._apply_progress_event)
        self._detector_dialog = None
        self.detector_event.connect(self._show_detector_event)
        self._build_ui()

        self.position_timer = QTimer(self)
        self.position_timer.setInterval(250)
        self.position_timer.timeout.connect(self.refresh_position)
        self.position_timer.start()

        self.progress_timer = QTimer(self)
        self.progress_timer.setInterval(200)
        self.progress_timer.timeout.connect(self.refresh_progress)
        self.progress_timer.start()

        self.jog_timer = QTimer(self)
        self.jog_timer.setInterval(100)
        self.jog_timer.timeout.connect(self._check_jog_finished)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self.setStyleSheet("background-color: #ffffff;")
        scroll = QScrollArea()
        self._control_scroll = scroll
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setMinimumWidth(0)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 12, 0)
        layout.setSpacing(14)
        scroll.setWidget(content)
        root.addWidget(scroll)

        position_frames = [self._build_position_group("WCS")]
        if _config_bool(self.backend.config_file, "app", "show_machine_coordinate_system", False):
            position_frames.append(self._build_position_group("MCS", machine=True))
        else:
            self.mcs_labels = {}
        for frame in position_frames:
            layout.addWidget(frame, 0, Qt.AlignmentFlag.AlignLeft)
        motion_frame = self._build_motion_group()
        layout.addWidget(motion_frame, 0, Qt.AlignmentFlag.AlignLeft)
        motion_frame.ensurePolished()
        motion_frame.setFixedSize(motion_frame.sizeHint())
        for frame in position_frames:
            frame.setFixedWidth(motion_frame.width())

        # Disable all scanner-dependent buttons until the scanner is loaded
        self._set_jog_buttons_enabled(False)
        self._set_control_buttons_enabled(False)
        if _config_bool(self.backend.config_file, "app", "show_height_offset_controls", True):
            layout.addWidget(self._build_height_offset_group())
        layout.addWidget(self._build_measurement_group())
        layout.addStretch(1)

    def unclipped_width(self) -> int:
        scroll = self._control_scroll
        content_width = scroll.widget().minimumSizeHint().width()
        scrollbar_width = scroll.verticalScrollBar().sizeHint().width()
        return content_width + scrollbar_width + 2 * scroll.frameWidth()

    @staticmethod
    def _panel_label(title: str, color: str) -> QLabel:
        label = QLabel("\n".join(title))
        left_padding = 2
        right_padding = left_padding + MACHINE_PANEL_SIDE_PADDING
        divider_width = 2
        label.setStyleSheet(
            f"background: #000000; color: {color}; font-weight: 900; font-size: 11px; border: none;"
            f" padding-left: {left_padding}px; padding-right: {right_padding}px;"
            f" border-radius: 0; border-right: {divider_width}px solid #1f2937;"
        )
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.ensurePolished()
        width = max(label.fontMetrics().horizontalAdvance(letter) for letter in "DROMVECS")
        label.setFixedWidth(width + left_padding + right_padding + divider_width)
        return label

    def _build_position_group(self, title: str, machine: bool = False) -> QFrame:
        frame = QFrame()
        frame.setObjectName("DroFrame")
        frame.setStyleSheet("QFrame#DroFrame { background-color: #000000; border-radius: 6px; border: 2px solid #1f2937; }")
        frame.setMinimumHeight(72)
        frame.setMaximumHeight(86)
        grid = QGridLayout(frame)
        grid.setContentsMargins(MACHINE_PANEL_SIDE_PADDING, 10, MACHINE_PANEL_SIDE_PADDING, 10)
        grid.setHorizontalSpacing(0)
        grid.setVerticalSpacing(0)
        
        color = "#ff8c00" if machine else "#7eff00"
        grid.addWidget(self._panel_label(title, color), 0, 0, 2, 1)

        labels = {}
        columns = [("PHI DEG", "T"), ("RADIUS MM", "R"), ("HEIGHT MM", "Z"), ("STATUS MODE", "STATE")]
        
        for col, (display_name, axis) in enumerate(columns):
            header = QLabel(display_name)
            border = "border-right: 2px solid #1f2937;" if col < len(columns) - 1 else ""
            header.setStyleSheet(
                f"background: #000000; color: #f8fafc; font-weight: 800; font-size: 9px; "
                f"border: none; {border}"
            )
            header.setAlignment(Qt.AlignmentFlag.AlignCenter)
            grid.addWidget(header, 0, col + 1)
            
            label = QLabel("--")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setStyleSheet(
                f"background: #000000; color: {color}; font-size: 31px; "
                f"font-family: Consolas, monospace; font-weight: bold; border: none; {border} padding: 0px;"
            )
            grid.addWidget(label, 1, col + 1)
            labels[axis] = label
            grid.setColumnStretch(col + 1, 1)
            
        if machine:
            self.mcs_labels = labels
        else:
            self.wcs_labels = labels
        return frame

    def _build_motion_group(self) -> QFrame:
        frame = QFrame()
        frame.setStyleSheet("background-color: #000000; border-radius: 6px; border: 2px solid #1f2937;")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(MACHINE_PANEL_SIDE_PADDING, 10, MACHINE_PANEL_SIDE_PADDING, 10)
        layout.setSpacing(10)

        # M O V E label
        main_h = QHBoxLayout()
        main_h.setSpacing(4)
        main_h.addWidget(self._panel_label("MOVE", "#2f67b7"))

        jog_layout = QVBoxLayout()
        jog_layout.setSpacing(3)
        jog_rows = []
        for axis, left, right, unit, left_method, right_method in [
            ("PHI", "CW", "CCW", "deg", "rotate_cw", "rotate_ccw"),
            ("RADIUS", "IN", "OUT", "mm", "move_in", "move_out"),
            ("HEIGHT", "DWN", "UP", "mm", "move_down", "move_up"),
        ]:
            row = self._jog_row(axis, left, right, unit, left_method, right_method)
            jog_layout.addLayout(row)
            jog_rows.append(row)

        for column in (
            [row.itemAt(0).widget() for row in jog_rows],
            [row.itemAt(row.count() - 1).widget() for row in jog_rows],
        ):
            width = max(button.fontMetrics().horizontalAdvance(button.text()) for button in column) + 6
            for button in column:
                button.setStyleSheet(button.styleSheet().replace(
                    "min-width: 0px;", f"min-width: {width}px; max-width: {width}px;"
                ))
                button.setFixedSize(width, 34)
        
        main_h.addLayout(jog_layout)
        layout.addLayout(main_h)

        commands = QHBoxLayout()
        commands.setSpacing(8)
        command_width = 118
        
        home = QPushButton("HOME")
        self.home_button = home
        self._set_home_button_state(False)
        home.setIcon(ui_icon("home"))
        home.setIconSize(QSize(20, 20))
        home.setFixedSize(command_width, 46)
        home.clicked.connect(lambda: self._run_command("home"))
        commands.addWidget(home)
        self._control_buttons.append(home)

        zero = QPushButton("ZERO")
        primary_button(zero)
        zero.setIcon(ui_icon("target"))
        zero.setIconSize(QSize(20, 20))
        zero.setFixedSize(command_width, 46)
        zero.clicked.connect(lambda: self._run_command("set_as_zero"))
        commands.addWidget(zero)
        self._control_buttons.append(zero)

        stop = QPushButton("STOP")
        danger_button(stop)
        stop.setIcon(ui_icon("stop"))
        stop.setIconSize(QSize(20, 20))
        stop.setFixedSize(command_width, 46)
        stop.clicked.connect(lambda: self._run_command("softreset"))
        commands.addWidget(stop)
        self._control_buttons.append(stop)

        layout.addLayout(commands)

        return frame

    def _jog_row(self, axis: str, left: str, right: str, unit: str, left_method: str, right_method: str) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(3)
        
        def button_style(value: int) -> str:
            palette = {
                120: ("#255296", "#36609e", "#ffffff"),
                60: ("#3d74bb", "#4c7fc0", "#ffffff"),
                20: ("#4d86cd", "#5b8fd1", "#ffffff"),
                10: ("#5f9add", "#6ca2e0", "#ffffff"),
                5: ("#82b9f0", "#8cbff1", "#08111f"),
                1: ("#a6d1fd", "#add5fd", "#08111f"),
            }
            background, hover, text = palette.get(value, ("#3e6f9e", "#34618b", "#ffffff"))
            return (
                "QPushButton { "
                f"background: {background}; color: {text}; "
                "font-weight: 900; border-radius: 3px; padding: 7px 4px; border: 1px solid #020617; }"
                f"QPushButton:hover {{ background: {hover}; color: #ffffff; }}"
            )

        left_btn = QPushButton(left, self)
        direction_style = "QPushButton { background: transparent; color: white; font-weight: bold; border: none; min-width: 0px; padding: 0px; }"
        left_btn.setStyleSheet(direction_style)
        row.addWidget(left_btn)
        left_btn.clicked.connect(lambda _checked=False, m=left_method, v=120: self._run_jog(m, v)) # Just an example default
        self._jog_buttons.append(left_btn)

        for value in (120, 60, 20, 10, 5, 1):
            button = QPushButton(str(value))
            button.setStyleSheet(button_style(value))
            button.setFixedSize(48, 34)
            button.clicked.connect(lambda _checked=False, m=left_method, v=value: self._run_jog(m, v))
            row.addWidget(button)
            self._jog_buttons.append(button)
            
        axis_label = QLabel(f"{axis}\n{unit.upper()}")
        axis_label.setStyleSheet("color: white; font-weight: 900; font-size: 10px; border: none;")
        axis_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        axis_label.setFixedWidth(50)
        row.addWidget(axis_label)
        
        for value in (1, 5, 10, 20, 60, 120):
            button = QPushButton(str(value))
            button.setStyleSheet(button_style(value))
            button.setFixedSize(48, 34)
            button.clicked.connect(lambda _checked=False, m=right_method, v=value: self._run_jog(m, v))
            row.addWidget(button)
            self._jog_buttons.append(button)

        right_btn = QPushButton(right, self)
        right_btn.setStyleSheet(direction_style)
        row.addWidget(right_btn)
        right_btn.clicked.connect(lambda _checked=False, m=right_method, v=120: self._run_jog(m, v))
        self._jog_buttons.append(right_btn)

        left_btn.ensurePolished()
        right_btn.ensurePolished()
        return row

    def _build_height_offset_group(self) -> QGroupBox:
        group = QGroupBox("Height Offset")
        row = QHBoxLayout(group)
        self.height_offset = QDoubleSpinBox()
        self.height_offset.setRange(-2000, 2000)
        self.height_offset.setDecimals(2)
        self.height_offset.setSuffix(" mm")
        self.height_offset.setValue(0.0)
        apply = QPushButton("Set Height Offset")
        apply.clicked.connect(
            lambda: self._run_backend(
                self.backend.set_speaker_center_above_stool,
                self.height_offset.value(),
            )
        )
        row.addWidget(QLabel("Speaker center above stool"))
        row.addWidget(self.height_offset)
        row.addWidget(apply)
        return group

    def _build_audio_group(self) -> QGroupBox:
        group = QGroupBox("Audio")
        grid = QGridLayout(group)
        self.sine_freq = QDoubleSpinBox()
        self.sine_freq.setRange(10, 40000)
        self.sine_freq.setValue(1000)
        self.sine_freq.setSuffix(" Hz")
        self.sine_level = QDoubleSpinBox()
        self.sine_level.setRange(-120, 0)
        self.sine_level.setValue(-20)
        self.sine_level.setSuffix(" dBFS")
        self.sine_duration = QDoubleSpinBox()
        self.sine_duration.setRange(0.1, 3600)
        self.sine_duration.setValue(5)
        self.sine_duration.setSuffix(" s")
        self.sine_button = QPushButton("Play Sine")
        self.sine_button.clicked.connect(self.toggle_sine)
        test_button = QPushButton("Test Sweep")
        test_button.clicked.connect(self.test_sweep)

        grid.addWidget(QLabel("Frequency"), 0, 0)
        grid.addWidget(self.sine_freq, 0, 1)
        grid.addWidget(QLabel("Level"), 1, 0)
        grid.addWidget(self.sine_level, 1, 1)
        grid.addWidget(QLabel("Duration"), 2, 0)
        grid.addWidget(self.sine_duration, 2, 1)
        grid.addWidget(self.sine_button, 3, 0)
        grid.addWidget(test_button, 3, 1)
        return group

    def _build_measurement_group(self) -> QGroupBox:
        group = QGroupBox("Measurements")
        layout = QVBoxLayout(group)
        layout.setSpacing(12)

        single_row = QHBoxLayout()
        single = QPushButton("TAKE SINGLE MEASUREMENT")
        primary_button(single)
        single.setMinimumHeight(36)
        single.setFixedWidth(260)
        single.clicked.connect(self.take_single_measurement)
        single_row.addWidget(single)
        single_row.addStretch(1)
        layout.addLayout(single_row)

        buttons = QHBoxLayout()
        buttons.setSpacing(16)
        self.measurement_start = QPushButton("START MEASUREMENTS")
        primary_button(self.measurement_start)
        self.measurement_start.setIcon(ui_icon("play"))
        self.measurement_start.setIconSize(QSize(18, 18))
        self.measurement_start.setMinimumHeight(36)
        self.measurement_start.setFixedWidth(260)
        self.measurement_start.clicked.connect(self.toggle_measurement_set)
        
        self.measurement_stop = QPushButton("STOP MEASUREMENTS")
        danger_button(self.measurement_stop)
        self.measurement_stop.setIcon(ui_icon("stop"))
        self.measurement_stop.setIconSize(QSize(18, 18))
        self.measurement_stop.setMinimumHeight(36)
        self.measurement_stop.setFixedWidth(260)
        self.measurement_stop.clicked.connect(self.backend.stop_measurement_set)
        buttons.addWidget(self.measurement_start)
        buttons.addWidget(self.measurement_stop)
        buttons.addStretch(1)
        layout.addLayout(buttons)

        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setFixedWidth(536)
        self.progress.setFixedHeight(28)
        self.progress.setTextVisible(True)
        self.progress.setFormat("Ready - waiting for measurement points")
        self.progress.setStyleSheet(
            "QProgressBar { border: 1px solid #bfdbfe; border-radius: 4px; background: #eff6ff; "
            "color: #0f172a; font-weight: 800; text-align: center; }"
            "QProgressBar::chunk { background: #3978bd; border-radius: 3px; }"
        )
        layout.addWidget(self.progress)
        self.coord_readout = QLabel("No grid coordinates loaded")
        self.coord_readout.setFixedWidth(536)
        self.coord_readout.setTextFormat(Qt.TextFormat.RichText)
        self.coord_readout.setStyleSheet(
            "font-family: Consolas, monospace; color: #334155; border: 1px solid #cbd5e1; "
            "border-radius: 4px; background: #f8fafc; padding: 7px 9px; font-size: 13px;"
        )
        layout.addWidget(self.coord_readout)
        return group

    def _set_home_button_state(self, homed: bool, homing: bool = False) -> None:
        if homing:
            self._start_homing_glow()
        else:
            self._stop_homing_glow()
            color = "#22c55e" if homed else "#f4c542"
            hover = "#16a34a" if homed else "#e5b834"
            style = (
                f"QPushButton {{ background: {color}; border: 1px solid {color}; "
                "border-radius: 4px; color: #ffffff; font-weight: 800; padding: 7px 11px; }"
                f"QPushButton:hover {{ background: {hover}; border-color: {hover}; }}"
            )
            self.home_button.setStyleSheet(style)

    def _start_homing_glow(self) -> None:
        if self._homing_glow_timer is not None:
            return
        self._homing_glow_phase = 0.0
        self._homing_glow_timer = QTimer(self)
        self._homing_glow_timer.setInterval(50)
        self._homing_glow_timer.timeout.connect(self._tick_homing_glow)
        self._homing_glow_timer.start()

    def _stop_homing_glow(self) -> None:
        if self._homing_glow_timer is not None:
            self._homing_glow_timer.stop()
            self._homing_glow_timer.deleteLater()
            self._homing_glow_timer = None

    def _tick_homing_glow(self) -> None:
        self._homing_glow_phase += 0.2
        pulse = (math.sin(self._homing_glow_phase) + 1.0) / 2.0
        # Calm pulse: deep green to bright lime-green
        base_r, base_g, base_b = 22, 163, 74        # vibrant green
        glow_r, glow_g, glow_b = 187, 247, 135      # bright lime-green
        r = int(base_r + (glow_r - base_r) * pulse)
        g = int(base_g + (glow_g - base_g) * pulse)
        b = int(base_b + (glow_b - base_b) * pulse)
        border_width = 2 + int(pulse * 4)           # 2px to 6px border
        color = f"#{r:02x}{g:02x}{b:02x}"
        shadow_color = f"#{max(0,r-60):02x}{max(0,g-60):02x}{max(0,b-60):02x}"
        style = (
            f"QPushButton {{ background: {color}; "
            f"border: {border_width}px solid {shadow_color}; "
            "border-radius: 6px; color: #ffffff; font-weight: 800; padding: 7px 11px; "
            f"outline: 2px solid {color}; outline-offset: -{border_width + 2}px; }}"
        )
        self.home_button.setStyleSheet(style)

    def _ensure_session_folder(self) -> bool:
        return bool(self.require_session_folder())

    def take_single_measurement(self) -> None:
        if not self._ensure_session_folder():
            return
        from nfs.dataset import locked_project
        if not locked_project(project.get_project_dir()):
            self._save_measurement_project_snapshot()
        self._run_measurement_backend(self.backend.take_single_measurement)

    def test_sweep(self) -> None:
        worker = Worker(self.backend.test_sweep)
        worker.signals.failed.connect(lambda message: QMessageBox.warning(self, "Test Sweep", message))
        worker.signals.finished.connect(self.measurement_saved.emit)
        self.pool.start(worker)

    def _run_backend(self, func, *args) -> None:
        worker = Worker(func, *args)
        worker.signals.failed.connect(lambda message: QMessageBox.warning(self, "Backend Error", message))
        self.pool.start(worker)

    def _run_measurement_backend(self, func, *args) -> None:
        worker = Worker(func, *args)
        worker.signals.failed.connect(lambda message: QMessageBox.warning(self, "Backend Error", message))
        worker.signals.finished.connect(self.measurement_saved.emit)
        self.pool.start(worker)

    def _run_command(self, method: str) -> None:
        if method == "set_as_zero":
            self._run_backend(self.backend.set_as_zero)
        elif method == "home":
            blocking_method = self._rehome_blocking
            worker = Worker(blocking_method)
            worker.signals.failed.connect(self._home_failed)
            self.pool.start(worker)
        else:
            self._run_backend(self.backend.scanner_command, method)

    def _home_failed(self, message: str) -> None:
        QMessageBox.warning(self, "Backend Error", message)

    def _rehome_blocking(self) -> None:
        self.backend.scanner_command("softreset")
        time.sleep(1)
        self.backend.scanner_command("clear_alarm")
        time.sleep(1)
        self.backend.scanner_command("home")

    def _run_jog(self, method: str, value: float) -> None:
        if self._jog_in_progress or not self.backend.is_scanner_loaded():
            return
        self._jog_in_progress = True
        self._jog_done = False
        self._jog_error = None
        self._set_jog_buttons_enabled(False)

        def jog_blocking() -> None:
            try:
                self.backend.jog(method, value)
            except Exception as exc:
                self._jog_error = str(exc)
            finally:
                self._jog_done = True

        self._jog_thread = threading.Thread(target=jog_blocking, daemon=True, name="qt-jog")
        self._jog_thread.start()
        self.jog_timer.start()

    def _check_jog_finished(self) -> None:
        if not self._jog_done:
            return
        self.jog_timer.stop()
        self._jog_thread = None
        self._jog_in_progress = False
        self._set_jog_buttons_enabled(self.backend.is_scanner_loaded())
        message, self._jog_error = self._jog_error, None
        if message:
            QMessageBox.warning(self, "Backend Error", message)

    def _set_jog_buttons_enabled(self, enabled: bool) -> None:
        for btn in self._jog_buttons:
            btn.setEnabled(enabled)

    def _set_control_buttons_enabled(self, enabled: bool) -> None:
        for btn in self._control_buttons:
            btn.setEnabled(enabled)

    def toggle_sine(self) -> None:
        if self.sine_running:
            self.backend.stop_sine()
            self.sine_running = False
            self.sine_button.setText("Play Sine")
            return
        self.sine_running = True
        self.sine_button.setText("Stop Sine")
        self._run_backend(
            self.backend.play_sine,
            self.sine_freq.value(),
            self.sine_level.value(),
            self.sine_duration.value(),
        )

    def toggle_measurement_set(self) -> None:
        if self.backend.is_measurement_set_paused():
            self.backend.resume_measurement_set()
        elif self.backend.is_measurement_set_running():
            self.backend.pause_measurement_set()
        else:
            if not self._ensure_session_folder():
                return
            if not self._loaded_grid_file_exists(project.get_project_dir()):
                QMessageBox.warning(self, "Measurement Set", "No grid file loaded. Please generate one first.")
                return
            # Check DUT Properties is fully configured before allowing measurement
            from .config_support import validate_dut_volume
            missing = validate_dut_volume(self.backend.config_file)
            if missing:
                fields_text = "\n".join(f"  - {name}" for name in missing)
                QMessageBox.warning(
                    self,
                    "Incomplete DUT Properties",
                    (
                        "The DUT Properties (no-fly zone) is not fully configured. "
                        "Please fill in all missing fields before starting a measurement:\n\n"
                        f"{fields_text}\n\n"
                        "Go to the Grid Generation & Planning tab to set the values."
                    ),
                )
                return
            # Pre-measurement check: simulate motion to detect unsafe points
            if not self._check_unsafe_points_before_measurement():
                return
            overwrite = False
            from nfs.dataset import locked_project
            existing = locked_project(project.get_project_dir())
            if existing or self._measurement_outputs_exist(project.get_project_dir()):
                prompt = QMessageBox(self)
                prompt.setWindowTitle("Existing measurement dataset")
                prompt.setText("Overwrite the existing measurement dataset, including measurement review and post-processing results?")
                replace = prompt.addButton("Overwrite", QMessageBox.ButtonRole.DestructiveRole)
                duplicate = prompt.addButton("Create new project", QMessageBox.ButtonRole.ActionRole)
                cancel = prompt.addButton(QMessageBox.StandardButton.Cancel)
                prompt.setDefaultButton(cancel)
                prompt.exec()
                if prompt.clickedButton() == duplicate:
                    from .qt_compat import QFileDialog
                    destination = QFileDialog.getExistingDirectory(self, "Choose an empty project folder")
                    if not destination:
                        return
                    if any(Path(destination).iterdir()):
                        QMessageBox.warning(self, "Create new project", "Choose an empty folder for the new project.")
                        return
                    project.save_project_to(destination, project.get_project_name(), self.backend.config_file)
                    self.backend.set_project_dir(Path(destination))
                    self.project_folder_changed.emit(destination)
                elif prompt.clickedButton() == replace:
                    overwrite = True
                    self._clear_measurement_outputs(project.get_project_dir())
                else:
                    return
            title = project.get_project_name() or project.DEFAULT_PROJECT_NAME
            self._save_measurement_project_snapshot(begin_capture=True, overwrite=overwrite)
            self.refresh_grid_readout()
            self._last_error_notified = None
            self.backend.start_measurement_set(
                project.sanitize_project_name(title),
                lambda event: self.progress_event.emit(event),
                overwrite=overwrite,
                detector_callback=self.detector_event.emit,
            )
        self.refresh_progress()

    def _check_unsafe_points_before_measurement(self) -> bool:
        """Run motion simulation to check for unsafe points and paths before starting measurement.
        
        Returns True if the user chooses to proceed (or no unsafe points found),
        False if the user cancels.
        """
        try:
            simulation = simulate_motion(self.backend.config_file)
        except Exception:
            # If simulation fails, allow the measurement to proceed
            # The motion manager will still check at runtime
            return True
        
        unsafe = simulation.unsafe_points
        unsafe_paths = simulation.unsafe_path_samples
        if not unsafe and not unsafe_paths:
            return True
        
        parts = []
        if unsafe:
            count = len(unsafe)
            noun = "point" if count == 1 else "points"
            if simulation.aborted:
                parts.append(
                    f"{count} measurement {noun} lie inside the no-fly zone. "
                    f"With the current settings the scan will ABORT before any motion "
                    f"to avoid a collision."
                )
            else:
                parts.append(
                    f"{count} measurement {noun} lie inside the no-fly zone. "
                    f"With the current settings {'this' if count == 1 else 'these'} "
                    f"{noun} will be SKIPPED during the scan."
                )
        if unsafe_paths:
            # Deduplicate by rounding to avoid reporting the same sample multiple times
            unique_paths = self._deduplicate_path_samples(unsafe_paths)
            path_count = len(unique_paths)
            parts.append(
                f"Additionally, {path_count} sampled path positions cross the no-fly zone "
                f"(motion paths between safe measurement points pass through the keep-out area)."
            )
        parts.append("Review the no-fly zone settings and the measurement grid.")
        message = " ".join(parts) + "\n\nDo you want to cancel or continue anyway?"
        
        title = "Unsafe measurement points" if not unsafe_paths else "Unsafe motion paths detected"
        msg_box = QMessageBox(
            QMessageBox.Icon.Question,
            title,
            message,
            QMessageBox.StandardButton.Cancel,
            self,
        )
        continue_btn = msg_box.addButton("Continue", QMessageBox.ButtonRole.ActionRole)
        msg_box.exec()
        
        return msg_box.clickedButton() == continue_btn

    @staticmethod
    def _deduplicate_path_samples(samples):
        """Remove consecutive duplicate path samples (rounded to 0.1mm / 0.1°)."""
        if not samples:
            return []
        unique = [samples[0]]
        for s in samples[1:]:
            key = (round(s.r(), 1), round(s.t(), 1), round(s.z(), 1))
            prev = unique[-1]
            prev_key = (round(prev.r(), 1), round(prev.t(), 1), round(prev.z(), 1))
            if key != prev_key:
                unique.append(s)
        return unique

    def _save_measurement_project_snapshot(self, **options) -> None:
        title = project.get_project_name() or project.DEFAULT_PROJECT_NAME
        project.set_project_name(title)
        project.apply_system_calibration_to_project(self.backend.config_file)
        saved_dir = project.save_project_to(project.get_project_dir(), title, self.backend.config_file, **options)
        self.backend.set_project_dir(saved_dir)

    def _load_grid_readout_points(self) -> None:
        if self._recapture_readout_points is not None:
            self.grid_readout_points = self._recapture_readout_points
            return
        if self.grid_readout_points:
            return
        self._reload_grid_readout_points()

    def refresh_grid_readout(self, current_index: int = 0) -> None:
        self._recapture_readout_points = None
        self.grid_readout_points = []
        self._reload_grid_readout_points()
        self._update_grid_readout(current_index)

    def set_recapture_points(self, points) -> None:
        self._recapture_readout_points = [dict(r=p['r'], p=p['phi'], z=p['z']) for p in points]
        self.grid_readout_points = self._recapture_readout_points
        self._update_grid_readout(0)

    def _reload_grid_readout_points(self) -> None:
        path = project.get_project_dir() / str(project.get_grid_filename())
        if not path.exists():
            grid_vars = project.get_project_data().get("grid_vars")
            if isinstance(grid_vars, dict) and grid_vars.get("output_filename"):
                path = project.get_project_dir() / str(grid_vars["output_filename"])
        if not path.exists():
            # Check for a user-supplied CSV filename in config (FileMeasurementPoints)
            try:
                parser = configparser.ConfigParser(inline_comment_prefixes=("#", ";"))
                parser.read(self.backend.config_file)
                if parser.has_section("motion_manager") and parser.has_option("motion_manager", "filename"):
                    filename = parser.get("motion_manager", "filename").strip()
                    if filename:
                        user_path = Path(filename)
                        if user_path.exists():
                            path = user_path
            except Exception:
                pass
        if not path.exists():
            self.grid_readout_points = []
            return
        try:
            import pandas as pd

            df = pd.read_csv(path)
            required = {"r_xy_mm", "phi_deg", "z_mm"}
            if not required.issubset(df.columns):
                self.grid_readout_points = []
                return
            points = []
            for r, phi, z in zip(df["r_xy_mm"], df["phi_deg"], df["z_mm"]):
                radius = _decimal_float(r)
                angle = _decimal_float(phi)
                points.append(
                    {
                        "r": radius,
                        "p": angle,
                        "z": _decimal_float(z),
                    }
                )
            self.grid_readout_points = points
        except Exception:
            self.grid_readout_points = []

    def _loaded_grid_file_exists(self, root: Path) -> bool:
        grid_vars = project.get_project_data().get("grid_vars")
        if isinstance(grid_vars, dict):
            filename = grid_vars.get("output_filename")
            if filename and (root / str(filename)).exists():
                return True
        return False

    def _measurement_outputs_exist(self, root: Path) -> bool:
        measurement_dir = root / "measurement_set"
        if not measurement_dir.exists():
            return False
        return any(path.is_file() for path in measurement_dir.rglob("*"))

    def _clear_measurement_outputs(self, root: Path) -> None:
        measurement_dir = root / "measurement_set"
        if measurement_dir.exists():
            shutil.rmtree(measurement_dir)
        for filename in ("measurement_positions.csv",):
            path = root / filename
            if path.exists():
                path.unlink()
        log_file = root / "logs" / "Scanner.log"
        if log_file.exists():
            log_file.unlink()

    def refresh_position(self) -> None:
        pos = self.backend.get_position()
        state = self.backend.get_state()
        machine_pos = self.backend.get_machine_position() if self.mcs_labels else None
        homed = self.backend.is_homed()
        homing = state is not None and state == GrblMachineState.HOME
        self._set_home_button_state(homed, homing)
        # Enable all scanner-dependent buttons when the scanner is loaded
        loaded = self.backend.is_scanner_loaded()
        self._set_control_buttons_enabled(loaded)
        self._set_jog_buttons_enabled(loaded and not self._jog_in_progress)
        self._set_position_labels(self.wcs_labels, pos, state)
        if self.mcs_labels:
            self._set_position_labels(self.mcs_labels, machine_pos, state)

    def _set_position_labels(self, labels: dict[str, QLabel], pos, state) -> None:
        def value(name: str) -> str:
            if pos is None:
                return "--"
            for attr in (name.lower(), f"pos_{name.lower()}"):
                if hasattr(pos, attr):
                    try:
                        raw = getattr(pos, attr)
                        if callable(raw):
                            raw = raw()
                        return f"{_decimal_float(raw):.2f}"
                    except Exception:
                        return str(raw)
            return "--"

        labels["T"].setText(value("t"))
        labels["R"].setText(value("r"))
        labels["Z"].setText(value("z"))
        labels["STATE"].setText(str(state).split(".")[-1] if state is not None else "--")

    def _show_detector_event(self, event):
        if self._detector_dialog is None:
            from .detector_dialog import DetectorDialog
            self._detector_dialog = DetectorDialog(self.backend.stop_measurement_set, self.window())
        self._detector_dialog.present(event)

    def refresh_progress(self) -> None:
        self._apply_progress_event(self.backend.get_measurement_progress())
        if self.backend.is_measurement_set_paused():
            self.measurement_start.setText("RESUME")
            primary_button(self.measurement_start)
            self.measurement_start.setIcon(ui_icon("play"))
        elif self.backend.is_measurement_set_running():
            self.measurement_start.setText("PAUSE")
            warning_button(self.measurement_start)
            self.measurement_start.setIcon(ui_icon("pause"))
        else:
            self.measurement_start.setText("START MEASUREMENT SET")
            primary_button(self.measurement_start)
            self.measurement_start.setIcon(ui_icon("play"))
        self.measurement_start.setIconSize(QSize(18, 18))

    def _apply_progress_event(self, event: dict) -> None:
        if event.get('recapture') and event.get('points') is not None:
            self.set_recapture_points(event['points'])
        elif event.get('status') == 'started' and self._recapture_readout_points is not None:
            self.refresh_grid_readout()
        if event.get('status') in ('finished', 'failed', 'error') and self._detector_dialog is not None:
            self._detector_dialog.dismiss()
        current = int(event.get("current") or 0)
        total = int(event.get("total") or 0)
        status = str(event.get("status") or "ready")
        error_text = str(event.get("error") or "")
        # A single point failure (point_failed) is not a set-level failure
        has_error = status in ("failed", "error") or (bool(error_text) and status != "point_failed")

        if has_error:
            label_status = "Failed"
        elif status == "finished" and total > 0 and current >= total and not event.get('stopped_early'):
            label_status = "Complete"
        elif status == "finished":
            label_status = "Stopped"
        elif status == "ready":
            label_status = "Ready"
        else:
            label_status = "Running"
        percent = current / total if total else 0.0
        self.progress.setValue(int(max(0.0, min(1.0, percent)) * 1000))
        self._update_grid_readout(max(0, current - 1 if current else 0))
        eta = format_duration(event.get("eta_seconds"))
        elapsed = format_duration(event.get("elapsed_seconds"))

        if has_error:
            err_info = event.get("error_info") or format_measurement_error(
                event.get("exception") or error_text or "Measurement set failed"
            )
            title = err_info.get("title", "Measurement Failed")
            self.progress.setFormat(f"Failed - {title}")
            self.measurement_start.setText("START MEASUREMENT SET")
            primary_button(self.measurement_start)
            self.measurement_start.setIcon(ui_icon("play"))
            self.measurement_start.setIconSize(QSize(18, 18))

            if error_text and self._last_error_notified != error_text:
                self._last_error_notified = error_text
                msg_box = QMessageBox(self)
                msg_box.setIcon(QMessageBox.Icon.Critical)
                msg_box.setWindowTitle(title)
                msg_box.setText(err_info.get("summary", error_text))
                msg_box.setInformativeText(err_info.get("details", ""))
                msg_box.setStandardButtons(QMessageBox.StandardButton.Ok)
                msg_box.exec()
        elif total:
            self.progress.setFormat(f"{label_status} - {current} of {total} points - ETA {eta} - Elapsed {elapsed}")
        else:
            self.progress.setFormat(f"{label_status} - waiting for measurement points")

    def _update_grid_readout(self, current_index: int) -> None:
        if not hasattr(self, "coord_readout"):
            return
        self._load_grid_readout_points()
        if not self.grid_readout_points:
            self.coord_readout.setText("No grid coordinates loaded")
            return
        current_index = max(0, min(current_index, len(self.grid_readout_points) - 1))
        rows = [
            "<tr style='color:#64748b; font-size:12px; font-weight:800;'>"
            "<td style='width:18px; padding:0 4px 4px 0; text-align:center;'></td>"
            "<td style='padding:0 8px 4px 0;'>Point</td>"
            "<td style='padding:0 12px 4px 0; text-align:right;'>Phi</td>"
            "<td style='padding:0 12px 4px 0; text-align:right;'>Radius</td>"
            "<td style='padding:0 2px 4px 0; text-align:right;'>Height</td>"
            "</tr>"
        ]
        for offset in (-1, 0, 1, 2, 3):
            idx = current_index + offset
            if 0 <= idx < len(self.grid_readout_points):
                point = self.grid_readout_points[idx]
                marker = "&#9654;" if offset == 0 else "&nbsp;"
                label = f"{idx}"
                style = (
                    "background:#dbeafe; color:#0f172a; font-weight:900;"
                    if offset == 0
                    else "color:#334155;"
                )
                rows.append(
                    f"<tr style='{style}'>"
                    f"<td style='width:18px; padding:3px 4px 3px 0; text-align:center; color:#2563eb;'>{marker}</td>"
                    f"<td style='padding:3px 8px 3px 0;'>{label}</td>"
                    f"<td style='padding:3px 12px 3px 0; text-align:right;'>{point['p']:7.1f}&deg;</td>"
                    f"<td style='padding:3px 12px 3px 0; text-align:right;'>{point['r']:7.1f} mm</td>"
                    f"<td style='padding:3px 2px 3px 0; text-align:right;'>{point['z']:7.1f} mm</td>"
                    "</tr>"
                )
            else:
                rows.append(
                    "<tr style='color:#94a3b8;'>"
                    "<td style='width:18px; padding:3px 4px 3px 0;'>&nbsp;</td>"
                    "<td style='padding:3px 8px 3px 0;'>--</td>"
                    "<td colspan='3' style='padding:3px 2px 3px 0;'>No point</td>"
                    "</tr>"
                )
        self.coord_readout.setText(
            "<table style='margin:0; border-collapse:collapse; font-family:Consolas, monospace; "
            "font-size:13px; width:100%;'>"
            + "".join(rows)
            + "</table>"
        )
