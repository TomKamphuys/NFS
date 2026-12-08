"""Native grid generator and replay pane."""

from __future__ import annotations

import configparser
from collections.abc import Callable
from math import isfinite
from pathlib import Path

import pandas as pd
from loguru import logger
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.backends.backend_qtagg import NavigationToolbar2QT as NavigationToolbar

from . import project
from grid_generator.coord_viewer_core_matplot import CoordViewerEngine
from grid_generator.grid_gen import (
    calculate_geometry_from_cylindrical_waypoints,
    generate_measurement_grid,
)
from grid_generator.grid_optimizer import optimize_grid
from grid_generator.path_plan import plan_path

from .backend import BackendManager, Worker
from .styles import light_combo, primary_button, toggle_style
from .widgets import FlowLayout
from .qt_compat import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QAbstractSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPixmap,
    QPushButton,
    QScrollArea,
    QSlider,
    QSizePolicy,
    QThreadPool,
    QTimer,
    QVBoxLayout,
    QWidget,
    Qt,
    Signal,
)

GRID_IMAGE_DIR = Path(__file__).resolve().parents[1] / "grid_generator" / "images_grid_gen"
SECTION_HEADING_STYLE = "font-size: 14px; font-weight: bold; color: #1e293b; border: none;"


def _normalize_decimal_text(value: str) -> str:
    return value.strip().replace(",", ".")


def _normalize_decimal_editor_text(widget: QLineEdit, text: str) -> None:
    if "," not in text:
        return
    cursor_pos = widget.cursorPosition()
    widget.setText(text.replace(",", "."))
    widget.setCursorPosition(cursor_pos)


class DiagramLabel(QLabel):
    def __init__(self, text: str, image_path: Path | None = None, parent=None) -> None:
        super().__init__(text, parent)
        self.image_path = image_path
        self.popup: QFrame | None = None

    def enterEvent(self, event) -> None:  # noqa: N802
        if self.image_path is None or not self.image_path.exists():
            return super().enterEvent(event)
        popup = QFrame(None, Qt.WindowType.ToolTip)
        popup.setStyleSheet("background: white; border: 1px solid #cbd5e1; padding: 4px;")
        layout = QVBoxLayout(popup)
        layout.setContentsMargins(4, 4, 4, 4)
        image = QLabel()
        pixmap = QPixmap(str(self.image_path))
        if not pixmap.isNull():
            image.setPixmap(pixmap.scaledToWidth(256, Qt.TransformationMode.SmoothTransformation))
        layout.addWidget(image)
        popup.adjustSize()
        popup.move(self.mapToGlobal(self.rect().bottomLeft()))
        popup.show()
        self.popup = popup
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if self.popup is not None:
            self.popup.close()
            self.popup = None
        super().leaveEvent(event)


class PhiSpinBox(QDoubleSpinBox):
    def fixup(self, text: str) -> str:
        return super().fixup(text) if text.strip() else "0"


class GridGeneratorPane(QWidget):
    generation_progress = Signal(str)
    grid_saved = Signal(str, dict)
    generated = Signal(object, str)

    def __init__(
        self,
        backend: BackendManager,
        config_file: str,
        require_session_folder: Callable[[], bool] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.backend = backend
        self.config_file = config_file
        self.require_session_folder = require_session_folder or (lambda: True)
        self.pool = QThreadPool.globalInstance()
        self.viewer_backend = self._read_viewer_backend()
        self.current_viewer_input = None
        self.canvas = None
        self.viewer_widget: QWidget | None = None
        self.viewer_layout: QVBoxLayout | None = None
        self._pyvista_error: str | None = None
        self._pyvista_fallback_message_shown = False
        self.engine = self._create_viewer_engine(self.viewer_backend)
        self.viewer_more_popup: QFrame | None = None
        self.generated.connect(self._load_dataframe_on_ui)
        self._build_ui()
        self.generation_progress.connect(self.status_label.setText)
        if self._pyvista_error is not None:
            QTimer.singleShot(0, self._show_pyvista_fallback_message)
        self._load_existing_project_grid()

        self.sync_timer = QTimer(self)
        self.sync_timer.setInterval(100)
        self.sync_timer.timeout.connect(self._sync_viewer_controls)
        self.sync_timer.start()

    def _read_viewer_backend(self) -> str:
        parser = configparser.ConfigParser(inline_comment_prefixes=("#", ";"))
        parser.read(self.config_file)
        backend = parser.get("app", "coord_viewer_backend", fallback="matplotlib").strip().lower()
        return backend if backend in {"matplotlib", "pyvista"} else "matplotlib"

    def _create_viewer_engine(self, backend: str):
        if backend == "pyvista":
            try:
                from grid_generator.coord_viewer_core_pyvista import CoordViewerPyVista  # noqa: PLC0415

                self._pyvista_error = None
                return CoordViewerPyVista()
            except Exception as exc:
                self._pyvista_error = str(exc)
                logger.exception("Could not create PyVista coordinate viewer; falling back to Matplotlib")
                self.viewer_backend = "matplotlib"
        return CoordViewerEngine()

    def _build_ui(self) -> None:
        self.setStyleSheet("background-color: #ffffff;")
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 0, 0, 16)
        root.setSpacing(16)
        
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content_widget = QWidget()
        content_layout = QVBoxLayout(content_widget)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(16)
        scroll.setWidget(content_widget)
        root.addWidget(scroll)

        # We construct form inputs first
        self._init_waypoint_inputs()
        self.output_filename = QLineEdit(project.get_grid_filename())

        # DUT Volume Card
        dut_card = self._build_dut_volume_card()
        content_layout.addWidget(dut_card)

        # Main Card for Generation
        gen_card = QFrame()
        gen_card.setObjectName("Card")
        gen_layout = QVBoxLayout(gen_card)
        gen_layout.setContentsMargins(20, 16, 20, 12)
        gen_layout.setSpacing(4)
        
        title = QLabel("Grid Generation & Planning")
        title.setStyleSheet(SECTION_HEADING_STYLE)
        gen_layout.addWidget(title)
        
        advanced_settings = self._build_settings_group()
        main_settings = QHBoxLayout()
        main_settings.setSpacing(8)
        stats = (
            self._labeled_stat("Total Points", self.num_points),
            self._labeled_stat("Azimuth Density Ratio", self.az_density),
        )
        field_width = max(field.sizeHint().width() for field in stats)
        for field in stats:
            field.setFixedWidth(field_width)
            main_settings.addWidget(field)
        main_settings.addStretch(1)
        gen_layout.addLayout(main_settings)
        gen_layout.addWidget(advanced_settings)

        generate = QPushButton("GENERATE & PLAN PATH")
        self.generate_button = generate
        primary_button(generate)
        generate.setMinimumHeight(38)
        generate.clicked.connect(self.generate_and_plan)
        gen_layout.addWidget(generate)
        
        self.status_label = QLabel("Ready")
        self.status_label.setStyleSheet("color: #64748b; border: none;")
        gen_layout.addWidget(self.status_label)
        
        content_layout.addWidget(gen_card)
        
        # Playback Card
        play_card = QFrame()
        play_card.setObjectName("Card")
        play_layout = QVBoxLayout(play_card)
        play_layout.setContentsMargins(12, 16, 12, 16)
        
        scrub_row = QHBoxLayout()
        scrub_lbl = QLabel("Scrub:")
        scrub_lbl.setStyleSheet("font-weight: bold; border: none;")
        scrub_row.addWidget(scrub_lbl)
        self.scrub = QSlider(Qt.Orientation.Horizontal)
        self.scrub.setRange(0, 0)
        self.scrub.setStyleSheet("border: none;")
        self.scrub.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.scrub.valueChanged.connect(self._set_current_index)
        scrub_row.addWidget(self.scrub, 1)
        play_layout.addLayout(scrub_row)
        
        play_layout.addLayout(self._build_viewer_controls())
        content_layout.addWidget(play_card)
        
        # Viewer Card
        view_card = QFrame()
        view_card.setObjectName("Card")
        view_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.viewer_layout = QVBoxLayout(view_card)
        self.viewer_layout.setContentsMargins(4, 4, 4, 4)
        self._install_viewer_widget()
        content_layout.addWidget(view_card, 1)

    def _install_viewer_widget(self) -> None:
        if self.viewer_layout is None:
            return

        if self.viewer_widget is not None:
            self.viewer_layout.removeWidget(self.viewer_widget)
            self.viewer_widget.setParent(None)
            self.viewer_widget.deleteLater()
            self.viewer_widget = None

        if self.viewer_backend == "pyvista":
            widget = self.engine
            widget.setMinimumHeight(700)
            self.canvas = None
        else:
            widget = FigureCanvas(self.engine.fig)
            widget.setMinimumHeight(360)
            self.canvas = widget

        if self.viewer_backend != "pyvista":
            widget.setMinimumHeight(360)
        widget.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.viewer_layout.addWidget(widget)
        self.viewer_widget = widget

    def _init_waypoint_inputs(self) -> None:
        self.dut_inputs: dict[str, tuple[QLineEdit, QLineEdit, QLineEdit]] = {}
        self.waypoint_inputs: dict[str, tuple[QLineEdit, QLineEdit, QLineEdit]] = {}
        self.slave_top = True
        self.slave_bottom = True
        self.slave_checkboxes: dict[str, QCheckBox] = {}
        self.extra_position_rows: list[dict[str, object]] = []
        self.pending_extra_positions: list[dict] = []

        # DUT Volume inputs - the primary source for Top/Bottom
        dut_volume = project.get_project_data().get("dut_volume", {})
        if not isinstance(dut_volume, dict):
            dut_volume = {}
        for key, prefix in (("top", "top"), ("bottom", "bot")):
            self.dut_inputs[key] = tuple(
                self._optional_coord(dut_volume.get(f"{prefix}_{axis}")) for axis in ("r", "phi", "z")
            )

        for dut_k in ("top", "bottom"):
            for edit in self.dut_inputs[dut_k]:
                edit.textEdited.connect(lambda _text, k=dut_k: self._sync_slaved_grid_waypoint(k))
                edit.editingFinished.connect(self._save_dut_volume_to_config)

        # All waypoint rows including DUT-specific ones
        rows = [
            ("Top", "top", "wp_top"),
            ("Bottom", "bottom", "wp_bot"),
            ("Tweeter", "tweeter", "wp_tw"),
            ("Ref Origin", "ref_origin", "wp_ref_origin"),
            ("Baffle Bot L", "baffle_bot_l", "wp_baffle_bl"),
            ("Baffle Top L", "baffle_top_l", "wp_baffle_tl"),
            ("Baffle Top R", "baffle_top_r", "wp_baffle_tr"),
        ]
        grid_vars = project.get_project_data().get("grid_vars", {})
        grid_vars = grid_vars if isinstance(grid_vars, dict) else {}
        for (_label, key, saved_key) in rows:
            saved_r = grid_vars.get(f"{saved_key}_r")
            saved_phi = grid_vars.get(f"{saved_key}_phi")
            saved_z = grid_vars.get(f"{saved_key}_z")
            if key in ("top", "bottom"):
                # Top/Bottom in Grid Generation are slaved to DUT Volume by default
                if saved_r is not None or saved_phi is not None or saved_z is not None:
                    r = self._optional_coord(saved_r)
                    phi = self._optional_coord(saved_phi)
                    z = self._optional_coord(saved_z)
                    # Check if saved values differ from DUT Volume - if so, break slave
                    dut_r_txt = self.dut_inputs[key][0].text().strip()
                    dut_phi_txt = self.dut_inputs[key][1].text().strip()
                    dut_z_txt = self.dut_inputs[key][2].text().strip()
                    if (r.text().strip() != dut_r_txt or
                            (phi.text().strip() or "0.0") != (dut_phi_txt or "0.0") or
                            z.text().strip() != dut_z_txt):
                        if key == "top":
                            self.slave_top = False
                        else:
                            self.slave_bottom = False
                else:
                    # No saved grid vars - slave to DUT Volume
                    dut_r, dut_phi, dut_z = self.dut_inputs[key]
                    r = self._optional_coord(dut_r.text())
                    phi = self._optional_coord(dut_phi.text())
                    z = self._optional_coord(dut_z.text())
            else:
                # Non-Top/Bottom waypoints: blank unless saved
                r = self._optional_coord(saved_r)
                phi = self._optional_coord(saved_phi)
                z = self._optional_coord(saved_z)
            self.waypoint_inputs[key] = (r, phi, z)
            if key in ("top", "bottom"):
                for edit in (r, phi, z):
                    edit.textEdited.connect(lambda _text, k=key: self._break_slave(k))
        
        saved_positions = grid_vars.get("user_positions")
        if isinstance(saved_positions, list):
            for position in saved_positions:
                if isinstance(position, dict):
                    self.pending_extra_positions.append(position)

    def _build_dut_volume_card(self) -> QFrame:
        dut_card = QFrame()
        dut_card.setObjectName("Card")
        dut_layout = QVBoxLayout(dut_card)
        dut_layout.setContentsMargins(12, 12, 12, 12)

        form_row = QGridLayout()
        form_row.setHorizontalSpacing(6)
        form_row.setVerticalSpacing(4)
        for column, (heading, note) in enumerate((
            ("DUT Volume", "The volume the DUT occupies. Used to define the no-fly zone "
                           "and build the measurement cylinder."),
            ("DUT Geometry", "Defines key geometry such as driver and baffle positions."),
        )):
            title = QLabel(heading)
            title.setStyleSheet(SECTION_HEADING_STYLE)
            description = QLabel(note)
            description.setStyleSheet("color: #64748b; font-size: 12px; border: none;")
            description.setWordWrap(True)
            description.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            form_row.addWidget(title, 0, column)
            form_row.addWidget(description, 1, column, Qt.AlignmentFlag.AlignTop)
            form_row.setColumnStretch(column, 1)

        left_col = QVBoxLayout()
        right_col = QVBoxLayout()
        left_col.setSpacing(6)
        right_col.setSpacing(6)

        for column, waypoints in (
            (left_col, (
                ("Top Waypoint", "top", "waypoint_top.png"),
                ("Bot Waypoint", "bottom", "waypoint_bottom.png"),
            )),
            (right_col, (
                ("Tweeter Point", "tweeter", "tweeter_point.png"),
                ("Ref Origin", "ref_origin", None),
                ("Baffle Bot L", "baffle_bot_l", None),
                ("Baffle Top L", "baffle_top_l", None),
                ("Baffle Top R", "baffle_top_r", None),
            )),
        ):
            for title, key, image in waypoints:
                column.addWidget(self._build_dut_waypoint_row(title, key, image))

        self.extra_positions_layout = QVBoxLayout()
        self.extra_positions_layout.setSpacing(6)
        right_col.addLayout(self.extra_positions_layout)
        for position in self.pending_extra_positions:
            self._add_extra_position_to_dut(position)

        extra_widget = QWidget()
        extra_widget.setStyleSheet("border: none; background: transparent;")
        extra_widget.setFixedHeight(42)
        extra_row = QHBoxLayout(extra_widget)
        extra_row.setContentsMargins(16, 0, 0, 0)
        extra_row.setSpacing(8)
        add_btn = QPushButton("+")
        add_btn.setFixedSize(32, 30)
        add_btn.setStyleSheet("color: #3b82f6; font-size: 24px; font-weight: 900; border: none; background: transparent; padding: 0; min-width: 0;")
        add_btn.clicked.connect(self._add_extra_position_to_dut)
        rem_btn = QPushButton("-")
        rem_btn.setFixedSize(32, 30)
        rem_btn.setStyleSheet("color: #ef4444; font-size: 24px; font-weight: 900; border: none; background: transparent; padding: 0; min-width: 0;")
        rem_btn.clicked.connect(self._remove_extra_position)
        extra_row.addWidget(add_btn)
        extra_row.addWidget(rem_btn)
        extra_lbl = QLabel("Additional Points")
        extra_lbl.setStyleSheet("font-weight: bold; border: none;")
        extra_row.addWidget(extra_lbl)
        extra_row.addStretch(1)
        left_col.addStretch(1)
        right_col.addStretch(1)

        form_row.addLayout(left_col, 2, 0)
        form_row.addLayout(right_col, 2, 1)
        required_note = QLabel("* Required")
        required_note.setStyleSheet("color: #64748b; font-size: 11px; border: none;")
        form_row.addWidget(required_note, 3, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        form_row.addWidget(extra_widget, 3, 1)
        dut_layout.addLayout(form_row)
        return dut_card

    def _build_dut_waypoint_row(self, title: str, key: str, help_image: str | None = None) -> QWidget:
        w = QWidget()
        w.setStyleSheet("background: #fbfdff; border: 1px solid #e2e8f0; border-radius: 4px;")
        layout = QHBoxLayout(w)
        layout.setContentsMargins(5, 4, 5, 4)
        layout.setSpacing(4)
        w.setFixedHeight(58)
        w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        label_box = QVBoxLayout()
        label_box.setSpacing(1)
        is_volume = key in ("top", "bottom")
        suffix = " *" if is_volume or key == "tweeter" else ""
        lbl = QLabel(title + suffix)
        lbl.setStyleSheet("font-weight: bold; font-size: 12px; color: #0f172a; border: none;")
        lbl.ensurePolished()
        titles = ("Top Waypoint *", "Bot Waypoint *") if is_volume else ("Tweeter Point *",)
        lbl.setFixedWidth(max(lbl.fontMetrics().horizontalAdvance(text) for text in titles) + 2)
        diagram = DiagramLabel("DIAGRAM", self._diagram_path(help_image))
        diagram.setStyleSheet("font-weight: bold; font-size: 9px; color: #3978bd; border: none;")
        label_box.addWidget(lbl)
        label_box.addWidget(diagram)
        layout.addLayout(label_box)
        layout.addSpacing(6)

        r, phi, z = self.dut_inputs[key] if is_volume else self.waypoint_inputs[key]

        for name, spin in [("R (mm)", r), ("Phi (deg)", phi), ("Z (mm)", z)]:
            sl = QVBoxLayout()
            sl.setSpacing(0)
            sl_lbl = QLabel(name)
            sl_lbl.setStyleSheet("color: #64748b; font-size: 10px; font-weight: 800; border: none;")
            spin.setMinimumWidth(62)
            spin.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            spin.setStyleSheet("border: none; border-bottom: 1px solid #cbd5e1; background: transparent; font-size: 12px;")
            sl.addWidget(sl_lbl)
            sl.addWidget(spin)
            layout.addLayout(sl, 1)

        btn = QPushButton("SET")
        primary_button(btn)
        btn.setFixedSize(46, 30)
        btn.clicked.connect(lambda _=False, k=key: self._set_dut_waypoint_from_scanner(k))
        layout.addWidget(btn)
        return w

    def _sync_slaved_grid_waypoint(self, key: str) -> None:
        if key == "top" and self.slave_top:
            dut_r, dut_phi, dut_z = self.dut_inputs["top"]
            grid_r, grid_phi, grid_z = self.waypoint_inputs["top"]
            grid_r.setText(dut_r.text())
            grid_phi.setText(dut_phi.text())
            grid_z.setText(dut_z.text())
        elif key == "bottom" and self.slave_bottom:
            dut_r, dut_phi, dut_z = self.dut_inputs["bottom"]
            grid_r, grid_phi, grid_z = self.waypoint_inputs["bottom"]
            grid_r.setText(dut_r.text())
            grid_phi.setText(dut_phi.text())
            grid_z.setText(dut_z.text())

    def _on_slave_toggled(self, key: str, checked: bool) -> None:
        if key == "top":
            self.slave_top = checked
            if checked:
                self._sync_slaved_grid_waypoint("top")
        elif key == "bottom":
            self.slave_bottom = checked
            if checked:
                self._sync_slaved_grid_waypoint("bottom")

    def _break_slave(self, key: str) -> None:
        if key == "top":
            self.slave_top = False
            if "top" in self.slave_checkboxes:
                self.slave_checkboxes["top"].blockSignals(True)
                self.slave_checkboxes["top"].setChecked(False)
                self.slave_checkboxes["top"].blockSignals(False)
        elif key == "bottom":
            self.slave_bottom = False
            if "bottom" in self.slave_checkboxes:
                self.slave_checkboxes["bottom"].blockSignals(True)
                self.slave_checkboxes["bottom"].setChecked(False)
                self.slave_checkboxes["bottom"].blockSignals(False)

    def _set_dut_waypoint_from_scanner(self, key: str) -> None:
        pos = self.backend.get_position()
        if pos is None:
            QMessageBox.warning(self, "Scanner", "No scanner position is available.")
            return
        if key in ("top", "bottom"):
            r, phi, z = self.dut_inputs[key]
        else:
            r, phi, z = self.waypoint_inputs[key]
        r.setText(f"{float(pos.r()):.1f}")
        phi.setText(f"{float(pos.t()):.1f}")
        z.setText(f"{float(pos.z()):.1f}")
        if key in ("top", "bottom"):
            self._save_dut_volume_to_config()
            self._sync_slaved_grid_waypoint(key)

    def _save_dut_volume_to_config(self) -> None:
        dut_vars = self._dut_volume_settings()
        parser = configparser.ConfigParser(inline_comment_prefixes=("#", ";"))
        parser.optionxform = str  # type: ignore[assignment]
        parser.read(self.config_file)
        if not parser.has_section("dut_volume"):
            parser.add_section("dut_volume")
        for k, v in dut_vars.items():
            if v:
                parser.set("dut_volume", k, v)
            elif parser.has_option("dut_volume", k):
                # Remove the option so stale values don't persist when a field is cleared
                parser.remove_option("dut_volume", k)
        try:
            with open(self.config_file, "w", encoding="utf-8") as f:
                parser.write(f)
        except OSError:
            pass
        project.update_dut_volume(dut_vars)

    def _dut_volume_settings(self) -> dict:
        settings = {}
        for key, prefix in (("top", "top"), ("bottom", "bot")):
            r, phi, z = (field.text().strip() for field in self.dut_inputs[key])
            settings[f"{prefix}_r"] = r
            settings[f"{prefix}_phi"] = phi or ("0.0" if r and z else "")
            settings[f"{prefix}_z"] = z
        return settings
                    
    def _diagram_path(self, image_name: str | None) -> Path | None:
        if not image_name:
            return None
        path = GRID_IMAGE_DIR / image_name
        if not path.exists():
            return None
        return path

    def _build_waypoint_row(self, title: str, key: str, help_image: str | None = None) -> QWidget:
        w = QWidget()
        w.setStyleSheet("background: #fbfdff; border: 1px solid #e2e8f0; border-radius: 4px;")
        layout = QHBoxLayout(w)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(6)
        w.setFixedHeight(52)
        
        label_box = QVBoxLayout()
        label_box.setSpacing(0)
        lbl = QLabel(title.rstrip(":"))
        lbl.setStyleSheet("font-weight: bold; font-size: 11px; color: #0f172a; border: none;")
        lbl.setFixedWidth(90)
        diagram = DiagramLabel("DIAGRAM", self._diagram_path(help_image))
        diagram.setStyleSheet("font-weight: bold; font-size: 9px; color: #3978bd; border: none;")
        diagram.setFixedWidth(90)
        label_box.addWidget(lbl)
        label_box.addWidget(diagram)
        layout.addLayout(label_box)
        
        r, phi, z = self.waypoint_inputs[key]
        
        for name, spin in [("Radius (mm)", r), ("Phi (deg)", phi), ("Height (mm)", z)]:
            sl = QVBoxLayout()
            sl.setSpacing(0)
            sl_lbl = QLabel(name)
            sl_lbl.setStyleSheet("color: #64748b; font-size: 9px; font-weight: 800; border: none;")
            spin.setMinimumWidth(64)
            spin.setStyleSheet("border: none; border-bottom: 1px solid #cbd5e1; background: transparent; font-size: 11px;")
            sl.addWidget(sl_lbl)
            sl.addWidget(spin)
            layout.addLayout(sl, 1)

        if key in ("top", "bottom"):
            slave_box = QVBoxLayout()
            slave_box.setSpacing(2)
            slave_lbl = QLabel("Slave")
            slave_lbl.setStyleSheet("color: #64748b; font-size: 9px; font-weight: 800; border: none;")
            slave_cb = QCheckBox("")
            slave_cb.setStyleSheet("border: none; font-size: 11px; font-weight: bold; color: #475569;")
            slave_cb.setChecked(self.slave_top if key == "top" else self.slave_bottom)
            slave_cb.toggled.connect(lambda checked, k=key: self._on_slave_toggled(k, checked))
            self.slave_checkboxes[key] = slave_cb
            slave_box.addWidget(slave_lbl)
            slave_box.addWidget(slave_cb)
            layout.addLayout(slave_box)
            
        btn = QPushButton("SET")
        primary_button(btn)
        btn.setFixedSize(54, 28)
        btn.clicked.connect(lambda _=False, k=key: self._set_waypoint_from_scanner(k))
        layout.addWidget(btn)
        return w
        
    def _labeled_stat(self, label: str, widget: QWidget) -> QWidget:
        field = QFrame()
        field.setObjectName("GridStatField")
        field.setStyleSheet("QFrame#GridStatField { border: 1px solid #cbd5e1; border-radius: 4px; }")
        field.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        layout = QVBoxLayout(field)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(2)
        caption = QLabel(label)
        caption.setStyleSheet("color: #64748b; font-size: 10px; border: none; padding: 0;")
        widget.setStyleSheet("border: none; background: transparent; font-weight: bold; "
                             "color: #334155; padding: 0; min-height: 0;")
        layout.addWidget(caption)
        layout.addWidget(widget)
        return field

    def _build_settings_group(self) -> QWidget:
        w = QGroupBox("Advanced grid settings")
        w.setObjectName("AdvancedGridSettings")
        w.setStyleSheet("QGroupBox#AdvancedGridSettings { padding-top: 4px; font-size: 14px; }")
        self.advanced_settings_group = w
        w.setCheckable(True)
        w.setChecked(False)
        layout = QVBoxLayout(w)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.settings_content = QWidget()
        self.settings_content.setVisible(False)
        self.settings_content.setStyleSheet("background: #fbfdff; border: 1px solid #e2e8f0; border-top: none; border-radius: 0 0 4px 4px;")
        w.toggled.connect(self.settings_content.setVisible)
        
        grid = QGridLayout(self.settings_content)
        grid.setContentsMargins(12, 12, 12, 12)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        
        grid_vars = project.get_project_data().get("grid_vars", {})
        grid_vars = grid_vars if isinstance(grid_vars, dict) else {}
        self.num_points = self._spin(self._gv_float(grid_vars, "num_points", 1000), 1, 100000, "", decimals=0)
        self.az_density = self._spin(self._gv_float(grid_vars, "azimuth_density_ratio", 1.0), 1.0, 20.0, "", decimals=2)
        self.cyl_radius = self._spin(self._gv_float(grid_vars, "cyl_radius_mm", 200.0), 1, 5000, " mm")
        self.cyl_height = self._spin(self._gv_float(grid_vars, "cyl_height_mm", 500.0), 1, 5000, " mm")
        self.phi_min = self._spin(self._gv_float(grid_vars, "phi_min_deg", -170.0), -180, 180, " deg")
        self.phi_max = self._spin(self._gv_float(grid_vars, "phi_max_deg", 170.0), -180, 180, " deg")
        self.bottom_cutoff = self._spin(self._gv_float(grid_vars, "bottom_cutoff_mm", 30.0), 0, 1000, " mm")
        self.delta_theta = self._spin(self._gv_float(grid_vars, "delta_theta_deg", 7.5), 0.1, 90, " deg")
        self.wall_thickness = self._spin(self._gv_float(grid_vars, "wall_thickness_mm", 50.0), 0, 1000, " mm")
        self.cap_fraction = QLineEdit(self._auto_text(grid_vars.get("cap_fraction")))
        self._normalize_decimal_editor(self.cap_fraction)
        self.cap_tol = QLineEdit(self._auto_text(grid_vars.get("cap_tol_mm")))
        self._normalize_decimal_editor(self.cap_tol)
        self.az_weight = self._spin(self._gv_float(grid_vars, "azimuth_weight_center_deg", 0.0), -180, 180, " deg")
        self.z_midpoint_zero = QCheckBox("Z midpoint = 0")
        self.z_midpoint_zero.setChecked(self._gv_bool(grid_vars, "z_midpoint_zero", False))
        self.snake_start = QComboBox()
        light_combo(self.snake_start)
        self.snake_start.addItems(["up", "down"])
        if str(grid_vars.get("side_snake_start") or "") in {"up", "down"}:
            self.snake_start.setCurrentText(str(grid_vars.get("side_snake_start")))

        fields = [
            ("Cyl Radius", self.cyl_radius), ("Cyl Height", self.cyl_height),
            ("Phi Min", self.phi_min), ("Phi Max", self.phi_max),
            ("Bottom Cutoff", self.bottom_cutoff), ("Delta Theta", self.delta_theta),
            ("Wall Thickness", self.wall_thickness), ("Cap Fraction", self.cap_fraction),
            ("Cap Tol (mm)", self.cap_tol), ("Az Weight Center", self.az_weight),
            ("Side Snake Start", self.snake_start),
        ]
        
        grid.addWidget(self._build_waypoint_row("Top Waypoint:", "top", "waypoint_top.png"), 0, 0, 1, 4)
        grid.addWidget(self._build_waypoint_row("Bot Waypoint:", "bottom", "waypoint_bottom.png"), 1, 0, 1, 4)
        for index, (label, widget) in enumerate(fields):
            row = 2 + index // 4
            col = index % 4
            grid.addWidget(self._settings_field(label, widget), row, col)

        self.z_midpoint_zero.setStyleSheet(toggle_style())
        grid.addWidget(self.z_midpoint_zero, 5, 0)
        self.optimizer_enabled = QCheckBox("Run pairwise optimization")
        self.optimizer_enabled.setChecked(self._gv_bool(grid_vars, "optimizer_enabled", True))
        grid.addWidget(self.optimizer_enabled, 6, 0, 1, 4)
        self.optimizer_level = QComboBox()
        light_combo(self.optimizer_level)
        self.optimizer_level.addItems(["Low", "Medium", "High"])
        level = str(grid_vars.get("optimizer_level", "medium")).title()
        self.optimizer_level.setCurrentText(level if level in ("Low", "Medium", "High") else "Medium")
        self.optimizer_frequency = self._spin(
            self._gv_float(grid_vars, "optimizer_frequencies_per_octave", 12), 1, 24, "", decimals=0
        )
        self.optimizer_orders = QLineEdit(str(grid_vars.get("optimizer_orders") or "6"))
        for col, (label, control) in enumerate((
            ("Optimizer level", self.optimizer_level),
            ("Frequencies per octave", self.optimizer_frequency),
            ("Harmonic orders (comma separated)", self.optimizer_orders),
        )):
            field = self._settings_field(label, control)
            grid.addWidget(field, 7, col)
            field.setEnabled(self.optimizer_enabled.isChecked())
            self.optimizer_enabled.toggled.connect(field.setEnabled)
        for col in range(4):
            grid.setColumnStretch(col, 1)
        
        layout.addWidget(self.settings_content)
        return w

    def _settings_field(self, label: str, widget: QWidget) -> QWidget:
        cell = QWidget()
        cell.setStyleSheet("background: #ffffff; border: 1px solid #e2e8f0; border-radius: 4px;")
        layout = QVBoxLayout(cell)
        layout.setContentsMargins(8, 4, 8, 6)
        layout.setSpacing(2)
        lbl = QLabel(label)
        lbl.setStyleSheet("color: #64748b; font-size: 10px; font-weight: 800; border: none;")
        widget.setStyleSheet("border: none; border-bottom: 1px solid #cbd5e1; background: transparent; font-size: 12px;")
        layout.addWidget(lbl)
        layout.addWidget(widget)
        return cell



    def _build_viewer_controls(self) -> FlowLayout:
        controls = FlowLayout()
        
        btn_style = "QPushButton { border: 1px solid #8bb8e6; border-radius: 3px; padding: 4px 6px; background: white; font-weight: bold; color: #3978bd; }"
        
        rewind = QPushButton("|<")
        rewind.setFixedWidth(32)
        rewind.setStyleSheet(btn_style)
        rewind.clicked.connect(self._rewind)
        step_back = QPushButton("<")
        step_back.setFixedWidth(28)
        step_back.setStyleSheet(btn_style)
        step_back.clicked.connect(self._step_back)
        self.play_button = QPushButton("PLAY")
        self.play_button.setFixedWidth(56)
        primary_button(self.play_button)
        self.play_button.clicked.connect(self.toggle_play)
        step_fwd = QPushButton(">")
        step_fwd.setFixedWidth(28)
        step_fwd.setStyleSheet(btn_style)
        step_fwd.clicked.connect(self._step_fwd)
        
        self.rate = self._spin(600, 1, 5000, "", decimals=0)
        self.rate.setFixedWidth(64)
        self.rate.valueChanged.connect(lambda value: self.engine.set_speed(value))
        
        top = QPushButton("TOP")
        top.setFixedWidth(44)
        top.setStyleSheet(btn_style)
        top.clicked.connect(lambda: self.engine.set_view(90, 0))
        front = QPushButton("FRONT")
        front.setFixedWidth(54)
        front.setStyleSheet(btn_style)
        front.clicked.connect(lambda: self.engine.set_view(0, -90))
        side = QPushButton("SIDE")
        side.setFixedWidth(46)
        side.setStyleSheet(btn_style)
        side.clicked.connect(lambda: self.engine.set_view(0, 0))
        
        self.ortho = QCheckBox("Ortho")
        self.ortho.setStyleSheet(toggle_style() + "QCheckBox { font-weight: bold; }")
        self.ortho.stateChanged.connect(lambda state: self.engine.set_ortho(bool(state)))
        self.bounds = QCheckBox("Bounds")
        self.bounds.setStyleSheet(toggle_style() + "QCheckBox { font-weight: bold; }")
        self.bounds.setChecked(True)
        self.bounds.stateChanged.connect(lambda state: self.engine.set_bounds_visibility(bool(state)))
        self.grid = QCheckBox("Grid")
        self.grid.setStyleSheet(toggle_style() + "QCheckBox { font-weight: bold; }")
        self.grid.setChecked(False)
        self.grid.stateChanged.connect(lambda state: self.engine.set_grid_visibility(bool(state)))
        
        self.rot_angle = self._spin(45, 5, 180, "", decimals=0)
        self.rot_angle.setFixedWidth(54)
        rotate = QPushButton("ROTATE")
        rotate.setFixedWidth(62)
        rotate.setStyleSheet(btn_style)
        rotate.clicked.connect(self.toggle_rotation)
        
        more = QPushButton("MORE")
        more.setFixedWidth(52)
        more.setStyleSheet(btn_style)
        more.clicked.connect(lambda: self._toggle_viewer_more_popup(more))

        for widget in (rewind, step_back, self.play_button, step_fwd, top, front, side,
                       self.ortho, self.bounds, rotate, more):
            controls.addWidget(widget)
        return controls

    def _toggle_viewer_more_popup(self, anchor: QWidget) -> None:
        previous_popup = self.viewer_more_popup
        if previous_popup is not None and previous_popup.isVisible():
            previous_popup.close()
            return

        popup = QFrame(self, Qt.WindowType.Popup)
        popup.setStyleSheet(
            "QFrame { background: white; border: 1px solid #cbd5e1; border-radius: 4px; }"
            "QLabel { color: #64748b; font-size: 10px; font-weight: 800; border: none; }"
            "QCheckBox { border: none; font-weight: 700; }"
            "QSlider { border: none; }"
            "QDoubleSpinBox { border: none; border-bottom: 1px solid #cbd5e1; background: transparent; }"
        )
        layout = QGridLayout(popup)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setHorizontalSpacing(10)
        layout.setVerticalSpacing(8)

        tail = self._spin(float(self.engine.tail_length), 1, 5000, "", decimals=0)
        tail.valueChanged.connect(self.engine.set_tail_length)
        layout.addWidget(QLabel("Tail Length"), 0, 0)
        layout.addWidget(tail, 0, 1, 1, 2)

        rot_speed = self._spin(float(self.engine.rotation_speed_deg_per_sec), 0.1, 180, " deg/s", decimals=1)
        rot_speed.valueChanged.connect(self.engine.set_rotation_speed)
        layout.addWidget(QLabel("Rot Speed"), 1, 0)
        layout.addWidget(rot_speed, 1, 1, 1, 2)

        fade_hist = QCheckBox("Fade history")
        fade_hist.setChecked(bool(self.engine.use_history_fading))
        fade_hist.stateChanged.connect(lambda state: self.engine.set_history_mode(bool(state)))
        readout = QCheckBox("Readout")
        readout.setChecked(bool(self.engine.show_readout))
        readout.stateChanged.connect(lambda state: self.engine.toggle_readout(bool(state)))
        layout.addWidget(QLabel("Rate"), 2, 0)
        layout.addWidget(self.rate, 2, 1, 1, 2)
        layout.addWidget(QLabel("Rotation Angle"), 3, 0)
        layout.addWidget(self.rot_angle, 3, 1, 1, 2)
        layout.addWidget(fade_hist, 4, 0, 1, 3)
        layout.addWidget(readout, 5, 0, 1, 3)
        layout.addWidget(self.grid, 6, 0, 1, 3)

        if previous_popup is not None:
            previous_popup.deleteLater()
        popup.adjustSize()
        popup.move(anchor.mapToGlobal(anchor.rect().bottomLeft()))
        popup.show()
        self.viewer_more_popup = popup

    def _spin(self, value: float, min_value: float, max_value: float, suffix: str, decimals: int = 1,
              *, spin_type: type[QDoubleSpinBox] = QDoubleSpinBox) -> QDoubleSpinBox:
        spin = spin_type()
        spin.setRange(min_value, max_value)
        spin.setDecimals(decimals)
        spin.setValue(value)
        spin.setSuffix(suffix)
        spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        return spin

    def _optional_coord(self, value) -> QLineEdit:
        text = ""
        if value not in (None, ""):
            try:
                text = f"{float(_normalize_decimal_text(str(value))):.1f}"
            except (TypeError, ValueError):
                text = str(value)
        edit = QLineEdit(text)
        edit.setValidator(None)
        self._normalize_decimal_editor(edit)
        return edit

    def _normalize_decimal_editor(self, widget: QLineEdit) -> None:
        widget.textEdited.connect(lambda text, widget=widget: _normalize_decimal_editor_text(widget, text))

    def _gv_float(self, grid_vars: dict, key: str, fallback: float) -> float:
        try:
            value = grid_vars.get(key, fallback)
            if value in (None, ""):
                return fallback
            return float(_normalize_decimal_text(str(value)))
        except (TypeError, ValueError):
            return fallback

    def _gv_bool(self, grid_vars: dict, key: str, fallback: bool) -> bool:
        value = grid_vars.get(key, fallback)
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in {"1", "true", "yes", "on"}

    def _coord_value(self, widget: QLineEdit) -> float | None:
        text = widget.text().strip()
        if not text:
            return None
        return float(_normalize_decimal_text(text))

    def _waypoint(self, key: str) -> tuple[float, float, float] | None:
        r, phi, z = self.waypoint_inputs[key]
        radius, height = self._coord_value(r), self._coord_value(z)
        if radius is None or height is None:
            return None
        angle = self._coord_value(phi)
        return radius, 0.0 if angle is None else angle, height

    def _add_extra_position_to_dut(self, saved: dict | None = None) -> None:
        """Add an extra position row to the DUT Geometry column."""
        saved = saved or {}
        name = QLineEdit(str(saved.get("name") or f"point_{len(self.extra_position_rows) + 1}"))
        r = self._spin(float(_normalize_decimal_text(str(saved.get("r") or 0.0))), -2000, 2000, "")
        phi = self._spin(float(_normalize_decimal_text(str(saved.get("phi") or 0.0))), -360, 360, "",
                         spin_type=PhiSpinBox)
        z = self._spin(float(_normalize_decimal_text(str(saved.get("z") or 0.0))), -2000, 2000, "")

        w = QWidget()
        w.setStyleSheet("background: #fbfdff; border: 1px solid #e2e8f0; border-radius: 4px;")
        l = QHBoxLayout(w)
        l.setContentsMargins(5, 4, 5, 4)
        l.setSpacing(4)
        w.setFixedHeight(58)

        name_box = QVBoxLayout()
        name_box.setSpacing(1)
        name_label = QLabel("Name")
        name_label.setStyleSheet("color: #64748b; font-size: 10px; font-weight: 800; border: none;")
        name.setFixedWidth(84)
        name.setStyleSheet("background: transparent; border: none; border-bottom: 1px solid #cbd5e1; font-weight: bold; font-size: 12px;")
        name_box.addWidget(name_label)
        name_box.addWidget(name)
        l.addLayout(name_box)

        for field_label, spin in (("R (mm)", r), ("Phi (deg)", phi), ("Z (mm)", z)):
            spin_box = QVBoxLayout()
            spin_box.setSpacing(0)
            lbl = QLabel(field_label)
            lbl.setStyleSheet("color: #64748b; font-size: 10px; font-weight: 800; border: none;")
            spin.setMinimumWidth(62)
            spin.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            spin.setStyleSheet("border: none; border-bottom: 1px solid #cbd5e1; background: transparent; font-size: 12px;")
            spin_box.addWidget(lbl)
            spin_box.addWidget(spin)
            l.addLayout(spin_box, 1)

        btn = QPushButton("SET")
        primary_button(btn)
        btn.setFixedSize(46, 30)
        btn.clicked.connect(lambda _=False, row={"r": r, "phi": phi, "z": z}: self._set_extra_position_from_scanner(row))
        l.addWidget(btn)

        self.extra_positions_layout.addWidget(w)
        widgets = [w]
        self.extra_position_rows.append({"name": name, "r": r, "phi": phi, "z": z, "widgets": widgets, "set_button": btn})

    def _add_extra_position(self, saved: dict | None = None) -> None:
        """Alias for backward compatibility - delegates to _add_extra_position_to_dut."""
        self._add_extra_position_to_dut(saved)

    def _remove_extra_position(self) -> None:
        if not self.extra_position_rows:
            return
        row = self.extra_position_rows.pop()
        for widget in row["widgets"]:
            widget.setParent(None)

    def _additional_positions(self) -> list[tuple[str, tuple[float, float, float]]]:
        positions = []
        for index, row in enumerate(self.extra_position_rows, start=1):
            name_widget = row["name"]
            r_widget = row["r"]
            phi_widget = row["phi"]
            z_widget = row["z"]
            name = name_widget.text().strip() or f"point_{index}"
            positions.append((name, (r_widget.value(), phi_widget.value(), z_widget.value())))
        return positions

    def _optional_float(self, text: str) -> float | None:
        value = text.strip()
        if not value or value.lower().startswith("auto"):
            return None
        return float(_normalize_decimal_text(value))

    def _auto_text(self, value) -> str:
        if value in (None, ""):
            return "Auto"
        text = str(value).strip()
        return "Auto" if text.lower().startswith("auto") else text

    def _set_waypoint_from_scanner(self, key: str) -> None:
        pos = self.backend.get_position()
        if pos is None:
            QMessageBox.warning(self, "Scanner", "No scanner position is available.")
            return
        r, phi, z = self.waypoint_inputs[key]
        r.setText(f"{float(pos.r()):.1f}")
        phi.setText(f"{float(pos.t()):.1f}")
        z.setText(f"{float(pos.z()):.1f}")
        if key in ("top", "bottom"):
            self._break_slave(key)

    def _set_extra_position_from_scanner(self, row: dict[str, object]) -> None:
        pos = self.backend.get_position()
        if pos is None:
            QMessageBox.warning(self, "Scanner", "No scanner position is available.")
            return
        row["r"].setValue(float(pos.r()))
        row["phi"].setValue(float(pos.t()))
        row["z"].setValue(float(pos.z()))

    def _output_path(self) -> Path:
        filename = self.output_filename.text().strip() or project.get_grid_filename()
        return project.get_project_dir() / filename

    def generate_and_plan(self) -> None:
        if not self.require_session_folder():
            return
        from nfs.dataset import locked_project
        if locked_project(project.get_project_dir()):
            QMessageBox.warning(self, "Locked measurement project", "Save the settings as a new project before generating a grid.")
            return
        try:
            tweeter = self._waypoint("tweeter")
        except ValueError:
            tweeter = None
        if tweeter is None or not all(isfinite(value) for value in tweeter):
            QMessageBox.warning(
                self, "Grid Generation",
                "Set the Tweeter Point in DUT Geometry before generating a grid. "
                "Enter the radius (R) and height (Z). Phi defaults to 0° when left blank.",
            )
            return
        geometry_mode = self._generation_geometry_mode()
        if geometry_mode is None:
            return
        optimizer = None
        if self.optimizer_enabled.isChecked():
            try:
                orders = tuple(int(n.strip()) for n in self.optimizer_orders.text().split(","))
                if min(orders) < 0 or len(set(orders)) != len(orders):
                    raise ValueError
            except ValueError:
                QMessageBox.warning(self, "Optimizer settings", "Enter unique nonnegative harmonic orders separated by commas.")
                return
            minimum = 2 * (max(orders) + 1) ** 2
            if self.num_points.value() < minimum:
                QMessageBox.warning(self, "Optimizer settings", f"These orders need at least {minimum} points. Lower the order or turn off optimization.")
                return
            optimizer = dict(orders=orders, frequencies_per_octave=int(self.optimizer_frequency.value()),
                             proposals={"Low": 500, "Medium": 1000, "High": 2000}[self.optimizer_level.currentText()])
        top = self._waypoint("top") if geometry_mode == "waypoints" else None
        bottom = self._waypoint("bottom") if geometry_mode == "waypoints" else None
        geometry = calculate_geometry_from_cylindrical_waypoints(top, bottom) if top is not None else None
        output_path = self._output_path()
        grid_vars = self._grid_vars(output_path.name, geometry)
        try:
            cap_tol = self._optional_float(self.cap_tol.text())
            cap_fraction = self._optional_float(self.cap_fraction.text())
        except ValueError:
            QMessageBox.warning(self, "Grid settings", "Enter a number or Auto for cap fraction and cap tolerance.")
            return
        settings = {key: grid_vars[key] for key in (
            "cyl_radius_mm", "cyl_height_mm", "bottom_cutoff_mm", "num_points",
            "wall_thickness_mm", "z_midpoint_zero", "phi_min_deg", "phi_max_deg",
            "azimuth_density_ratio", "azimuth_weight_center_deg",
        )}
        settings.update(cap_fraction=cap_fraction,
                        top_crit_pos=top, bot_crit_pos=bottom)
        worker = Worker(
            self._generate_and_plan_blocking, output_path, grid_vars, optimizer, settings,
            self.wall_thickness.value() + 1 if cap_tol is None else cap_tol, project.get_project_dir(),
        )
        self.generate_button.setEnabled(False)
        self.status_label.setText("Generating grid...")
        worker.signals.failed.connect(self._generation_failed)
        worker.signals.finished.connect(self._generation_finished)
        self.pool.start(worker)

    def _generation_failed(self, message):
        self.generate_button.setEnabled(True)
        self.status_label.setText("Grid generation failed")
        QMessageBox.warning(self, "Grid Generation Error", message)

    def _generation_finished(self):
        self.generate_button.setEnabled(True)

    def _generation_geometry_mode(self) -> str | None:
        top = self._waypoint("top")
        bottom = self._waypoint("bottom")
        any_waypoint_defined = any(
            self._waypoint(key) is not None
            for key in (
                "top",
                "bottom",
                "tweeter",
                "ref_origin",
                "baffle_bot_l",
                "baffle_top_l",
                "baffle_top_r",
            )
        )

        if top is not None and bottom is not None:
            return "waypoints"

        if self._manual_geometry_values_available():
            if any_waypoint_defined:
                QMessageBox.warning(
                    self,
                    "Grid Generation",
                    "Top and Bottom waypoints are not both defined, so the grid will use the cylinder height, cylinder radius, bottom cutoff, and Z midpoint settings from Advanced grid settings.",
                )
            else:
                QMessageBox.warning(
                    self,
                    "Grid Generation",
                    "No waypoints are defined, so the grid will use the cylinder height, cylinder radius, bottom cutoff, and Z midpoint settings from Advanced grid settings.",
                )
            return "manual"

        QMessageBox.warning(
            self,
            "Grid Generation",
            "Grid generation needs either Top and Bottom waypoints or cylinder height, cylinder radius, bottom cutoff, and Z midpoint settings from Advanced grid settings.",
        )
        return None

    def _manual_geometry_values_available(self) -> bool:
        return all(
            self._spin_has_text(spin)
            for spin in (self.cyl_radius, self.cyl_height, self.bottom_cutoff)
        )

    def _spin_has_text(self, spin: QDoubleSpinBox) -> bool:
        line_edit = spin.lineEdit()
        if line_edit is not None and not line_edit.text().strip():
            return False
        return bool(spin.cleanText().strip())

    def _generate_and_plan_blocking(self, output_path, grid_vars, optimizer, settings, cap_tol, project_dir):
        from nfs.dataset import locked_project

        generated = generate_measurement_grid(**settings)
        if optimizer is not None:
            def progress(event):
                count = f"{event['completed']}/{event['total']}"
                if event["stage"] == "starting_workers":
                    self.generation_progress.emit("Starting workers…")
                elif event["stage"] == "optimizing":
                    self.generation_progress.emit(f"Optimizing {count} point pairs")
                elif event["stage"] == "initializing":
                    self.generation_progress.emit(f"Initializing {count} matrices")
            generated, _ = optimize_grid(generated, **optimizer, progress=None, progress_callback=progress)
        if project.get_project_dir() != project_dir or locked_project(project_dir):
            raise RuntimeError("The project changed or became locked during grid generation.")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        planned = plan_path(
            generated,
            cap_tol_mm=cap_tol,
            output_path=str(output_path),
            delta_theta_deg=grid_vars["delta_theta_deg"],
            side_snake_start=grid_vars["side_snake_start"],
            show_replay=False,
        )
        project.update_grid_vars(grid_vars)
        project.apply_to_config(self.config_file)
        project.save_project()
        self.grid_saved.emit(output_path.name, grid_vars)
        self.generated.emit(planned, str(output_path))

    def sync_project_settings(self) -> None:
        saved_grid = project.get_project_data().get("grid_vars")
        filename = saved_grid.get("output_filename") if isinstance(saved_grid, dict) else None
        geometry = None
        if filename:
            try:
                top, bottom = self._waypoint("top"), self._waypoint("bottom")
            except ValueError:
                top = bottom = None
            if top is not None and bottom is not None:
                geometry = calculate_geometry_from_cylindrical_waypoints(top, bottom)
        settings = self._grid_vars(filename, geometry)
        project.update_dut_volume(self._dut_volume_settings())
        project.update_grid_vars(settings)

    def _grid_vars(self, filename: str | None, effective_geometry: dict | None = None) -> dict:
        def wp_value(key: str, index: int):
            fields = self.waypoint_inputs[key]
            field = fields[index]
            try:
                value = self._coord_value(field)
            except ValueError:
                return field.text().strip()
            if value is None and index == 1 and fields[0].text().strip() and fields[2].text().strip():
                return 0.0
            return "" if value is None else value

        effective_geometry = effective_geometry or {}
        return {
            "grid_constructor": "balanced",
            "seed": 42,
            "optimizer_enabled": self.optimizer_enabled.isChecked(),
            "optimizer_level": self.optimizer_level.currentText().lower(),
            "optimizer_frequencies_per_octave": int(self.optimizer_frequency.value()),
            "optimizer_orders": self.optimizer_orders.text().strip(),
            "output_filename": filename,
            "top_r": wp_value("top", 0),
            "top_phi": wp_value("top", 1),
            "top_z": wp_value("top", 2),
            "wp_top_r": wp_value("top", 0),
            "wp_top_phi": wp_value("top", 1),
            "wp_top_z": wp_value("top", 2),
            "bottom_r": wp_value("bottom", 0),
            "bottom_phi": wp_value("bottom", 1),
            "bottom_z": wp_value("bottom", 2),
            "wp_bot_r": wp_value("bottom", 0),
            "wp_bot_phi": wp_value("bottom", 1),
            "wp_bot_z": wp_value("bottom", 2),
            "tweeter_r": wp_value("tweeter", 0),
            "tweeter_phi": wp_value("tweeter", 1),
            "tweeter_z": wp_value("tweeter", 2),
            "wp_tw_r": wp_value("tweeter", 0),
            "wp_tw_phi": wp_value("tweeter", 1),
            "wp_tw_z": wp_value("tweeter", 2),
            "wp_ref_origin_r": wp_value("ref_origin", 0),
            "wp_ref_origin_phi": wp_value("ref_origin", 1),
            "wp_ref_origin_z": wp_value("ref_origin", 2),
            "wp_baffle_bl_r": wp_value("baffle_bot_l", 0),
            "wp_baffle_bl_phi": wp_value("baffle_bot_l", 1),
            "wp_baffle_bl_z": wp_value("baffle_bot_l", 2),
            "wp_baffle_tl_r": wp_value("baffle_top_l", 0),
            "wp_baffle_tl_phi": wp_value("baffle_top_l", 1),
            "wp_baffle_tl_z": wp_value("baffle_top_l", 2),
            "wp_baffle_tr_r": wp_value("baffle_top_r", 0),
            "wp_baffle_tr_phi": wp_value("baffle_top_r", 1),
            "wp_baffle_tr_z": wp_value("baffle_top_r", 2),
            "num_points": int(self.num_points.value()),
            "azimuth_density_ratio": self.az_density.value(),
            "cyl_radius_mm": effective_geometry.get("cyl_radius_mm", self.cyl_radius.value()),
            "cyl_height_mm": effective_geometry.get("cyl_height_mm", self.cyl_height.value()),
            "phi_min_deg": self.phi_min.value(),
            "phi_max_deg": self.phi_max.value(),
            "bottom_cutoff_mm": effective_geometry.get("bottom_cutoff_mm", self.bottom_cutoff.value()),
            "delta_theta_deg": self.delta_theta.value(),
            "wall_thickness_mm": self.wall_thickness.value(),
            "cap_fraction": self.cap_fraction.text(),
            "cap_tol_mm": self.cap_tol.text(),
            "azimuth_weight_center_deg": self.az_weight.value(),
            "z_midpoint_zero": self.z_midpoint_zero.isChecked(),
            "side_snake_start": self.snake_start.currentText(),
            "user_positions": [
                {
                    "name": row["name"].text().strip(),
                    "r": row["r"].value(),
                    "phi": row["phi"].value(),
                    "z": row["z"].value(),
                }
                for row in self.extra_position_rows
            ],
        }

    def _load_dataframe_on_ui(self, df: pd.DataFrame, path_text: str) -> None:
        path = Path(path_text)
        self.current_viewer_input = df.copy()
        settings = self._get_viewer_settings()
        try:
            self.engine.load_data(self.current_viewer_input, settings)
        except Exception as exc:
            if not self._fallback_to_matplotlib_viewer(exc, "generated grid load"):
                logger.exception("Could not load generated grid into viewer")
                QMessageBox.warning(self, "Grid Viewer", str(exc))
                return
        self._redraw_viewer()
        self._update_slider_range()
        self.status_label.setText(f"Loaded {len(df)} points from {path.name}")

    def load_csv(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Load Grid CSV",
            str(project.get_project_dir()),
            "CSV files (*.csv);;All files (*.*)",
        )
        if path:
            self._load_csv_path(Path(path))

    def _load_csv_path(self, path: Path) -> None:
        self.current_viewer_input = str(path)
        settings = self._get_viewer_settings()
        try:
            self.engine.load_data(self.current_viewer_input, settings)
            self._redraw_viewer()
            self._update_slider_range()
            self.status_label.setText(f"Loaded {self.engine.N} points from {path.name}")
        except Exception as exc:
            if self._fallback_to_matplotlib_viewer(exc, "grid CSV load"):
                self._update_slider_range()
                self.status_label.setText(f"Loaded {self.engine.N} points from {path.name}")
                return
            logger.exception("Could not load grid CSV")
            QMessageBox.warning(self, "Load Grid", str(exc))

    def _get_viewer_settings(self) -> dict[str, str] | None:
        """Build a settings dict from project.json grid_vars for the 3D viewer."""
        grid_vars = project.get_project_data().get("grid_vars", {})
        if not isinstance(grid_vars, dict) or not grid_vars:
            return None
        settings: dict[str, str] = {}
        cyl_radius = grid_vars.get("cyl_radius_mm")
        cyl_height = grid_vars.get("cyl_height_mm")
        wall_thickness = grid_vars.get("wall_thickness_mm")
        if cyl_radius is not None:
            settings["cyl_radius_mm"] = str(cyl_radius)
        if cyl_height is not None:
            settings["cyl_height_mm"] = str(cyl_height)
        if wall_thickness is not None:
            settings["wall_thickness_mm"] = str(wall_thickness)
            try:
                r = float(cyl_radius or 0)
                wt = float(wall_thickness)
                settings["cyl_radius_internal"] = f"{r / 1000.0:.3f}"
                settings["cyl_radius_external"] = f"{(r + wt) / 1000.0:.3f}"
                h = float(cyl_height or 0)
                settings["cyl_height_internal"] = f"{h / 1000.0:.3f}"
                settings["cyl_height_external"] = f"{(h + 2 * wt) / 1000.0:.3f}"
            except (ValueError, TypeError):
                pass
        z_mid = grid_vars.get("z_midpoint_zero")
        if z_mid is not None:
            settings["z_midpoint_zero"] = str(z_mid).capitalize()
        # Compute z_offset from top/bottom waypoints if available
        top_z = grid_vars.get("wp_top_z")
        bot_z = grid_vars.get("wp_bot_z")
        if top_z is not None and bot_z is not None:
            try:
                z_offset = (float(top_z) + float(bot_z)) / 2.0
                settings["z_offset_mm"] = str(z_offset)
            except (ValueError, TypeError):
                pass
        return settings if settings else None

    def _load_existing_project_grid(self) -> None:
        grid_vars = project.get_project_data().get("grid_vars", {})
        if not isinstance(grid_vars, dict):
            return
        filename = grid_vars.get("output_filename")
        if not filename:
            return
        path = project.get_project_dir() / str(filename)
        if path.exists():
            self.output_filename.setText(path.name)
            self._load_csv_path(path)

    def _update_slider_range(self) -> None:
        self.scrub.blockSignals(True)
        self.scrub.setRange(0, max(0, int(self.engine.N) - 1))
        self.scrub.setValue(int(self.engine.curr_idx))
        self.scrub.blockSignals(False)

    def _set_current_index(self, idx: int) -> None:
        try:
            self.engine.set_current_index(idx)
        except Exception as exc:
            self._fallback_to_matplotlib_viewer(exc, "scrub update")

    def _redraw_viewer(self) -> None:
        if self.canvas is not None:
            self.canvas.draw_idle()
        elif hasattr(self.engine, "plotter"):
            try:
                self.engine.plotter.render()
            except Exception as exc:
                self._fallback_to_matplotlib_viewer(exc, "viewer render")

    def _fallback_to_matplotlib_viewer(self, exc: Exception, context: str) -> bool:
        if self.viewer_backend != "pyvista":
            return False
        self._pyvista_error = str(exc)
        logger.exception("PyVista coordinate viewer failed during {}; falling back to Matplotlib", context)
        self.status_label.setText("PyVista viewer failed; using Matplotlib 3D viewer.")
        self._switch_viewer_backend("matplotlib")
        self._show_pyvista_fallback_message()
        return True

    def _show_pyvista_fallback_message(self) -> None:
        if self._pyvista_error is None or self._pyvista_fallback_message_shown:
            return
        self._pyvista_fallback_message_shown = True
        QMessageBox.warning(
            self,
            "PyVista Viewer",
            "Advanced 3D visualisation with PyVista failed, falling back to Matplotlib.\n\n"
            f"{self._pyvista_error}",
        )

    def refresh_from_config(self) -> None:
        requested_backend = self._read_viewer_backend()
        if requested_backend == self.viewer_backend and self._pyvista_error is None:
            return
        self._switch_viewer_backend(requested_backend)

    def _switch_viewer_backend(self, backend: str) -> None:
        try:
            self.engine.pause()
            self.engine.stop_rotation()
            if hasattr(self.engine, "shutdown"):
                self.engine.shutdown()
        except Exception:
            pass
        if self.viewer_more_popup is not None:
            self.viewer_more_popup.close()

        previous_input = self.current_viewer_input
        self.viewer_backend = backend
        self.engine = self._create_viewer_engine(backend)
        self._install_viewer_widget()

        if self._pyvista_error is not None and backend == "pyvista":
            self._show_pyvista_fallback_message()

        self.engine.set_speed(self.rate.value())
        self.engine.set_ortho(self.ortho.isChecked())
        self.engine.set_bounds_visibility(self.bounds.isChecked())
        self.engine.set_grid_visibility(self.grid.isChecked())

        if previous_input is not None:
            try:
                self.engine.load_data(previous_input)
            except Exception as exc:
                logger.exception("Could not reload grid after viewer backend switch")
                QMessageBox.warning(self, "Viewer Backend", f"Switched viewer, but could not reload grid:\n\n{exc}")
        self._update_slider_range()
        self._redraw_viewer()

    def shutdown(self) -> None:
        try:
            self.engine.pause()
            self.engine.stop_rotation()
            if hasattr(self.engine, "shutdown"):
                self.engine.shutdown()
        except Exception:
            pass

    def toggle_play(self) -> None:
        try:
            if self.engine.is_playing:
                self.engine.pause()
                self.play_button.setText("Play")
            else:
                self.engine.play()
                self.play_button.setText("Pause")
        except Exception as exc:
            self._fallback_to_matplotlib_viewer(exc, "playback toggle")

    def toggle_rotation(self) -> None:
        try:
            if self.engine.is_rotating:
                self.engine.stop_rotation()
            else:
                self.engine.start_rotation(self.rot_angle.value())
        except Exception as exc:
            self._fallback_to_matplotlib_viewer(exc, "rotation toggle")

    def _rewind(self) -> None:
        try:
            self.engine.rewind()
            self._update_slider_range()
        except Exception as exc:
            self._fallback_to_matplotlib_viewer(exc, "rewind")

    def _step_back(self) -> None:
        try:
            self.engine.step_back()
            self._update_slider_range()
        except Exception as exc:
            self._fallback_to_matplotlib_viewer(exc, "step back")

    def _step_fwd(self) -> None:
        try:
            self.engine.step_fwd()
            self._update_slider_range()
        except Exception as exc:
            self._fallback_to_matplotlib_viewer(exc, "step forward")

    def _sync_viewer_controls(self) -> None:
        if self.scrub.maximum() != max(0, int(self.engine.N) - 1):
            self._update_slider_range()
        elif self.engine.is_playing and self.scrub.value() != self.engine.curr_idx:
            self.scrub.blockSignals(True)
            self.scrub.setValue(int(self.engine.curr_idx))
            self.scrub.blockSignals(False)
        self.play_button.setText("Pause" if self.engine.is_playing else "Play")
