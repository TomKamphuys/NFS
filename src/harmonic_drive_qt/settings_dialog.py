from __future__ import annotations

import configparser
import math
import shutil
from pathlib import Path
from typing import Callable


from .config_support import (
    DISPLAY_LABELS,
    EDITABLE_SCHEMA,
    CONFIG_EDITOR_SECTION_KEYS,
    CONFIG_EDITOR_HIDDEN_SECTIONS,
    MEASUREMENT_POINTS_TYPES,
    MOTION_MANAGER_TYPES,
    _parse_bool,
    _strip_inline_comment,
    _format_for_ini,
    _coerce,
    _serial_port_options,
)

from .qt_compat import (
    QCheckBox,
    QComboBox,
    QDialog,
    QEvent,
    QFileDialog,
    QObject,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
    Qt,
)
from .styles import light_combo, primary_button, toggle_style

LOG_LEVEL_LABELS = {
    "TRACE": "High",
    "DEBUG": "Medium",
    "INFO": "Med-low",
    "WARNING": "Low",
    "ERROR": "Quiet",
}

DECIMAL_TEXT_KINDS = {"int", "float", "opt_float", "optional_float"}
DEFAULT_CONFIG_FILENAME = "config_default.ini"


def _normalize_decimal_editor_text(widget: QLineEdit, text: str) -> None:
    if "," not in text:
        return
    cursor_pos = widget.cursorPosition()
    widget.setText(text.replace(",", "."))
    widget.setCursorPosition(cursor_pos)


class _ComboWheelFilter(QObject):
    """Event filter that stops combo boxes from stealing wheel scrolling.

    When a combo box is inside a scroll area, hovering over it and scrolling
    would change the selected option instead of scrolling the page. This
    filter ignores wheel events on combo boxes that do not have keyboard
    focus, letting the scroll area handle the scroll instead.
    """

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Wheel and not obj.hasFocus():
            event.ignore()
            return True
        return super().eventFilter(obj, event)


SCANNER_RELATED_SECTIONS = {"scanner", "grbl_streamer", "windows", "motion_manager"}


class SettingsDialog(QDialog):
    def __init__(self, config_file: str, on_apply: Callable[[set[str]], None], parent=None):
        super().__init__(parent)
        self.config_file = config_file
        self.on_apply = on_apply
        self.parser = configparser.ConfigParser(inline_comment_prefixes=("#", ";"))
        self.parser.optionxform = str
        self._combo_wheel_filter = _ComboWheelFilter(self)
        self._reload_config_state()
        self._initial_config = self._snapshot_config()

        if self.parser.has_option("scanner", "reflection_free_time_ms"):
            from . import project
            project.get_system_rft_default(config_file)
            self.parser.read(config_file)

        self.setWindowTitle("Edit configuration")
        self.resize(760, 560)
        self.setMinimumSize(560, 360)
        self.setSizeGripEnabled(True)
        self.setStyleSheet("background-color: #ffffff;")
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 14)
        layout.setSpacing(8)
        
        title = QLabel("Edit configuration")
        title.setStyleSheet("font-size: 15pt; font-weight: bold; color: #0f172a; border: none;")
        subtitle = QLabel("config.ini")
        subtitle.setStyleSheet("color: #64748b; font-size: 9pt; border: none; margin-bottom: 8px;")
        
        layout.addWidget(title)
        layout.addWidget(subtitle)
        
        self.tabs = QTabWidget()
        self.tabs.setStyleSheet(
            "QTabWidget::pane { border: 1px solid #e2e8f0; border-radius: 4px; top: -1px; } "
            "QTabBar::tab { background: transparent; color: #475569; padding: 7px 14px; font-weight: bold; } "
            "QTabBar::tab:selected { color: #0f172a; border-bottom: 2px solid #0f172a; }"
        )
        layout.addWidget(self.tabs)
        
        self._populate_tabs()
            
        btn_layout = QHBoxLayout()
        restore = QPushButton("RESTORE DEFAULTS")
        restore.setStyleSheet("color: #dc2626; font-weight: bold; padding: 8px 16px; border: 1px solid #fca5a5; border-radius: 4px; background: white;")
        restore.clicked.connect(self.restore_defaults)
        
        cancel = QPushButton("CANCEL")
        cancel.setStyleSheet("color: #3b82f6; font-weight: bold; padding: 8px 16px; border: none; background: transparent;")
        cancel.clicked.connect(self.reject)
        
        ok = QPushButton("OK")
        primary_button(ok)
        ok.clicked.connect(self.save)
        
        btn_layout.addWidget(restore)
        btn_layout.addStretch(1)
        btn_layout.addWidget(cancel)
        btn_layout.addWidget(ok)
        layout.addLayout(btn_layout)

    def _reload_config_state(self) -> None:
        self.parser.clear()
        self.parser.read(self.config_file)
        self.inputs = {}
        self.tab_sections: dict[str, int] = {}
        self.motion_manager_extra_keys = {
            key
            for entries in MOTION_MANAGER_TYPES.values()
            for key, _kind, _tooltip, _options in entries
        }
        self.motion_manager_extra_widgets = {}
        self.motion_manager_mp_section_name = _strip_inline_comment(
            self.parser.get("motion_manager", "measurement_points", fallback="")
        )
        self.measurement_points_extra_keys = {
            key
            for entries in MEASUREMENT_POINTS_TYPES.values()
            for key, _kind, _tooltip, _options in entries
        }
        self.measurement_points_extra_widgets = {}
        self.measurement_points_section_input = None
        self.measurement_points_type_input = None

    def _snapshot_config(self) -> dict[str, dict[str, str]]:
        """Return a snapshot of all config section/key/value pairs as strings."""
        snapshot: dict[str, dict[str, str]] = {}
        for section in self.parser.sections():
            snapshot[section] = {
                key: self.parser.get(section, key) for key in self.parser.options(section)
            }
        return snapshot

    def _changed_sections(self) -> set[str]:
        """Compare current parser state against the initial snapshot to find changed sections."""
        current = self._snapshot_config()
        changed: set[str] = set()
        all_sections = set(self._initial_config.keys()) | set(current.keys())
        for section in all_sections:
            old_vals = self._initial_config.get(section, {})
            new_vals = current.get(section, {})
            if old_vals != new_vals:
                changed.add(section)
        return changed

    def _populate_tabs(self) -> None:
        self.tabs.clear()
        if not self.parser.has_section("app"):
            self.parser.add_section("app")
        for section in EDITABLE_SCHEMA:
            if self.parser.has_section(section) and section not in CONFIG_EDITOR_HIDDEN_SECTIONS:
                self._add_tab(section)

        if self.parser.has_section("motion_manager"):
            self._add_tab("motion_manager")

    def _default_config_path(self) -> Path:
        config_path = Path(self.config_file)
        candidates = [
            config_path.with_name(DEFAULT_CONFIG_FILENAME),
            Path(DEFAULT_CONFIG_FILENAME),
        ]
        for candidate in candidates:
            if candidate.exists():
                return candidate
        return candidates[0]

    def restore_defaults(self) -> None:
        default_path = self._default_config_path()
        if not default_path.exists():
            QMessageBox.warning(
                self,
                "Restore Defaults",
                f"Default config not found:\n\n{default_path}",
            )
            return

        result = QMessageBox.question(
            self,
            "Restore Defaults",
            "Replace the current configuration with config_default.ini?\n\n"
            "A .old backup will be saved first.",
            QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes,
            QMessageBox.StandardButton.Cancel,
        )
        if result != QMessageBox.StandardButton.Yes:
            return

        config_path = Path(self.config_file)
        backup_path = config_path.with_suffix(".old")
        try:
            if config_path.exists():
                shutil.copy2(config_path, backup_path)
            shutil.copy2(default_path, config_path)
        except OSError as exc:
            QMessageBox.warning(
                self,
                "Restore Defaults",
                f"Could not restore default config:\n\n{exc}",
            )
            return

        self.on_apply(SCANNER_RELATED_SECTIONS | {"audio", "sweep", "logging", "app", "debug"})
        self._reload_config_state()
        self._initial_config = self._snapshot_config()
        self._populate_tabs()

    def _add_tab(self, section: str) -> None:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame if hasattr(QFrame, "Shape") else 0)
        
        w = QWidget()
        w.setStyleSheet("background: white;")
        layout = QVBoxLayout(w)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(7)
        
        if section == "scanner":
            lbl = QLabel("Scanner")
            lbl.setStyleSheet("font-weight: bold; font-size: 10.5pt;")
            layout.addWidget(lbl)
            self._build_fields(layout, "scanner", EDITABLE_SCHEMA["scanner"])
            
            lbl2 = QLabel("GRBL connection")
            lbl2.setStyleSheet("font-weight: bold; font-size: 10.5pt; margin-top: 16px;")
            layout.addWidget(lbl2)
            
            grbl_type_input = None
            mock_dro_rows = []
            for grbl_sec, key, label in (
                ("grbl_streamer", "type", "Grbl Streamer Type"),
                ("grbl_streamer", "baudrate", "Baudrate"),
                ("grbl_streamer", "mock_linear_speed_mm_s", "Mock linear speed (mm/s)"),
                ("grbl_streamer", "mock_angular_speed_deg_s", "Mock angular speed (degrees/s)"),
                ("grbl_streamer", "mock_status_hz", "Mock DRO update rate (Hz)"),
                ("windows", "port", "Com Port"),
                ("debug", "serial_comms", "Log serial comms on startup"),
            ):
                if not self.parser.has_section(grbl_sec): continue
                entry = next(e for e in EDITABLE_SCHEMA[grbl_sec] if e[0] == key)
                raw = _strip_inline_comment(self.parser.get(grbl_sec, key, fallback=""))
                options = entry[3]
                if grbl_sec == "windows" and key == "port":
                    options = list(_serial_port_options(raw).keys())
                field, row = self._add_field(
                    layout, grbl_sec, key, label, entry[1], raw, options
                )
                if grbl_sec == "grbl_streamer" and key == "type":
                    grbl_type_input = field
                elif key in {
                    "mock_linear_speed_mm_s",
                    "mock_angular_speed_deg_s",
                    "mock_status_hz",
                }:
                    mock_dro_rows.append(row)

            def update_mock_dro_visibility(streamer_type: str) -> None:
                visible = streamer_type in {"MockSimulatedDRO", "MockWithDRO"}
                for row in mock_dro_rows:
                    row.setVisible(visible)

            if isinstance(grbl_type_input, QComboBox):
                grbl_type_input.currentTextChanged.connect(update_mock_dro_visibility)
                update_mock_dro_visibility(grbl_type_input.currentText())
        elif section == "motion_manager":
            lbl = QLabel("Motion Manager")
            lbl.setStyleSheet("font-weight: bold; font-size: 10.5pt;")
            layout.addWidget(lbl)
            self._build_motion_manager_fields(layout)
        elif section == "audio":
            lbl = QLabel("Audio")
            lbl.setStyleSheet("font-weight: bold; font-size: 10.5pt;")
            layout.addWidget(lbl)
            self._build_fields(layout, "audio", EDITABLE_SCHEMA.get("audio", []))

            # Sweep section
            if self.parser.has_section("sweep"):
                lbl2 = QLabel("Sweep")
                lbl2.setStyleSheet("font-weight: bold; font-size: 10.5pt; margin-top: 16px;")
                layout.addWidget(lbl2)
                self._build_fields(layout, "sweep", EDITABLE_SCHEMA.get("sweep", []))

            # Mock-only options: spatial model selector + directivity viewer
            mode_field = self.inputs.get(("audio", "mode"))
            mock_only_widgets: list[QWidget] = []
            
            # Spatial model selector
            spatial_row = QWidget()
            spatial_row.setStyleSheet("border: 1px solid #cbd5e1; border-radius: 4px; padding: 4px;")
            spatial_layout = QVBoxLayout(spatial_row)
            spatial_layout.setContentsMargins(8, 2, 8, 2)
            spatial_layout.setSpacing(0)
            spatial_lbl = QLabel("Spatial model")
            spatial_lbl.setStyleSheet("color: #64748b; font-size: 7.5pt; border: none;")
            spatial_layout.addWidget(spatial_lbl)
            spatial_combo = QComboBox()
            light_combo(spatial_combo)
            spatial_combo.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            spatial_combo.installEventFilter(self._combo_wheel_filter)
            spatial_combo.addItems(["none", "spherical_harmonic", "discrete_piston"])
            spatial_combo.setToolTip(
                "Virtual speaker model for mock audio: 'none' is omnidirectional, "
                "'spherical_harmonic' uses spherical harmonics, "
                "'discrete_piston' uses a Rayleigh integral piston model."
            )
            spatial_combo.setStyleSheet(
                "QComboBox { border: none; background: transparent; "
                "font-size: 9.75pt; color: #0f172a; min-height: 22px; padding: 0; }"
            )
            raw_spatial = _strip_inline_comment(
                self.parser.get("sweep", "spatial_model", fallback="none")
            ).strip().lower()
            if raw_spatial in {"true", "1", "yes"}:
                spatial_combo.setCurrentText("spherical_harmonic")
            elif raw_spatial in ("none", "spherical_harmonic", "discrete_piston"):
                spatial_combo.setCurrentText(raw_spatial)
            spatial_layout.addWidget(spatial_combo)
            layout.addWidget(spatial_row)
            mock_only_widgets.append(spatial_row)
            self.inputs[("sweep", "spatial_model")] = (spatial_combo, "choice")
            
            # Directivity viewer button
            directivity_btn = QPushButton("View Speaker Directivity")
            directivity_btn.setToolTip("Show the horizontal and vertical directivity patterns of the virtual speaker model.")
            directivity_btn.setStyleSheet(
                "QPushButton { color: #2563eb; background: white; "
                "border: 1px solid #cbd5e1; border-radius: 4px; "
                "padding: 6px 14px; font-weight: bold; }"
                "QPushButton:hover { background: #eff6ff; }"
            )
            directivity_btn.clicked.connect(self._open_directivity_viewer)
            btn_row = QWidget()
            btn_row_layout = QHBoxLayout(btn_row)
            btn_row_layout.setContentsMargins(0, 8, 0, 0)
            btn_row_layout.addWidget(directivity_btn)
            btn_row_layout.addStretch(1)
            layout.addWidget(btn_row)
            mock_only_widgets.append(btn_row)
            
            def update_mock_visibility(mode_value: str) -> None:
                visible = mode_value == "mock_interface"
                for w in mock_only_widgets:
                    w.setVisible(visible)

            if isinstance(mode_field, QComboBox):
                mode_field.currentTextChanged.connect(update_mock_visibility)
                update_mock_visibility(mode_field.currentText())
            else:
                raw_mode = _strip_inline_comment(self.parser.get("audio", "mode", fallback="hardware"))
                update_mock_visibility(raw_mode)
        else:
            self._build_fields(layout, section, EDITABLE_SCHEMA.get(section, []))
            
        layout.addStretch(1)
        scroll.setWidget(w)
        index = self.tabs.addTab(scroll, section.upper())
        self.tab_sections[section] = index

    def select_section(self, section: str) -> None:
        index = self.tab_sections.get(section)
        if index is not None:
            self.tabs.setCurrentIndex(index)

    def _build_fields(self, layout, section, schema) -> None:
        visible_keys = CONFIG_EDITOR_SECTION_KEYS.get(section)
        for key, kind, tooltip, options in schema:
            if section == "app" and key == "use_alternative_motion_controls":
                continue
            if visible_keys is not None and key not in visible_keys:
                continue
            is_rft = section == "scanner" and key == "reflection_free_time_ms"
            is_preview = section == "app" and key == "show_motion_preview"
            if not self.parser.has_option(section, key) and not (is_rft or is_preview): continue
            fallback = "True" if is_preview else "0"
            raw = _strip_inline_comment(self.parser.get(section, key, fallback=fallback))
            label = DISPLAY_LABELS.get(key, key.replace('_', ' ').capitalize())
            field, row = self._add_field(layout, section, key, label, kind, raw, options)
            if is_rft:
                button = QPushButton("RFT Calculator")
                button.clicked.connect(self._open_rft_calculator)
                field_label = row.layout().takeAt(0).widget()
                row.layout().removeWidget(field)
                value_layout = QVBoxLayout()
                value_layout.setSpacing(0)
                value_layout.addWidget(field_label)
                value_layout.addWidget(field)
                inline = QHBoxLayout()
                inline.setContentsMargins(0, 0, 0, 0)
                inline.addLayout(value_layout, 1)
                button.setStyleSheet(
                    "QPushButton { color: #2563eb; background: white; "
                    "border: 1px solid #cbd5e1; border-radius: 4px; "
                    "padding: 4px 10px; font-weight: bold; }"
                    "QPushButton:hover { background: #eff6ff; }"
                )
                inline.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
                default_button = QPushButton("Set as system default")
                default_button.setToolTip("Use this RFT for new projects and future app starts.")
                default_button.setStyleSheet(button.styleSheet())
                default_button.clicked.connect(self._set_rft_system_default)
                inline.addWidget(default_button, 0, Qt.AlignmentFlag.AlignVCenter)
                row.layout().addLayout(inline)

    def _set_rft_system_default(self) -> None:
        from . import project

        field, _kind = self.inputs[("scanner", "reflection_free_time_ms")]
        try:
            value = float(field.text())
            project.set_system_rft_default(self.config_file, value)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "Error", f"Could not set RFT default: {exc}")
            return
        self.parser.set("scanner", "default_reflection_free_time_ms", str(value))

    def _open_directivity_viewer(self) -> None:
        from .directivity_viewer import DirectivityViewerWindow

        spatial_model, _kind = self.inputs[("sweep", "spatial_model")]
        window = DirectivityViewerWindow(
            self.config_file, self, spatial_model=spatial_model.currentText()
        )
        window.exec()

    def _open_rft_calculator(self) -> None:
        from rft_calc.dialog import RFTDialog

        dialog = RFTDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            field, _kind = self.inputs[("scanner", "reflection_free_time_ms")]
            field.setText(f"{dialog.result["rft_ms"]:.4f}")

    def _build_motion_manager_fields(self, layout) -> None:
        raw_type = _strip_inline_comment(
            self.parser.get("motion_manager", "type", fallback="FastCylindricalMeasurementMotionManager")
        )
        type_widget, _type_row = self._add_field(
            layout,
            "motion_manager",
            "type",
            "Motion Manager Type",
            "choice",
            raw_type or "FastCylindricalMeasurementMotionManager",
            ["FastCylindricalMeasurementMotionManager"],
        )
        if isinstance(type_widget, QComboBox):
            type_widget.setEnabled(False)

        for key, kind, tooltip, options in self._all_motion_manager_fields():
            raw = _strip_inline_comment(
                self.parser.get("motion_manager", key, fallback="")
            )
            label = DISPLAY_LABELS.get(key, key.replace('_', ' ').title())
            _widget, row = self._add_field(
                layout, "motion_manager", key, label, kind, raw, options
            )
            self.motion_manager_extra_widgets[key] = row

        def update_extra_visibility(manager_type: str) -> None:
            active_keys = {
                key
                for key, _kind, _tooltip, _options in MOTION_MANAGER_TYPES.get(
                    manager_type, []
                )
            }
            for key, row in self.motion_manager_extra_widgets.items():
                row.setVisible(key in active_keys)

        if isinstance(type_widget, QComboBox):
            type_widget.currentTextChanged.connect(update_extra_visibility)
            update_extra_visibility(type_widget.currentText())

        separator = QFrame()
        separator.setFrameShape(QFrame.Shape.HLine if hasattr(QFrame, "Shape") else 4)
        separator.setStyleSheet("color: #e2e8f0; margin-top: 8px; margin-bottom: 8px;")
        layout.addWidget(separator)

        lbl = QLabel("Measurement Points")
        lbl.setStyleSheet("font-weight: bold; font-size: 10.5pt;")
        layout.addWidget(lbl)
        self._build_measurement_points_fields(layout)

    def _build_measurement_points_fields(self, layout) -> None:
        mp_section_name = self.motion_manager_mp_section_name
        current_type = ""
        if mp_section_name and self.parser.has_section(mp_section_name):
            current_type = _strip_inline_comment(
                self.parser.get(mp_section_name, "type", fallback="")
            )
        else:
            current_type = _strip_inline_comment(
                self.parser.get("motion_manager", "measurement_points_type", fallback="")
            )
            if not current_type:
                fallback_type = _strip_inline_comment(
                    self.parser.get("motion_manager", "type", fallback="")
                )
                if fallback_type in MEASUREMENT_POINTS_TYPES:
                    current_type = fallback_type

        self.measurement_points_section_input, _section_row = self._add_field(
            layout,
            "__motion_manager_ui__",
            "measurement_points_section",
            "Measurement Points Section",
            "str",
            mp_section_name,
            None,
        )
        self.measurement_points_type_input, _type_row = self._add_field(
            layout,
            "__motion_manager_ui__",
            "measurement_points_type",
            "Measurement Points Type",
            "choice",
            current_type or "FileMeasurementPoints",
            ["FileMeasurementPoints"],
        )
        if isinstance(self.measurement_points_type_input, QComboBox):
            self.measurement_points_type_input.setEnabled(False)

        for key, kind, tooltip, options in self._all_measurement_points_fields():
            raw = self._measurement_points_raw_value(mp_section_name, key)
            label = DISPLAY_LABELS.get(key, key.replace('_', ' ').title())
            widget, row = self._add_field(
                layout, "__measurement_points__", key, label, kind, raw, options
            )
            self.measurement_points_extra_widgets[key] = row
            if key == "filename" and isinstance(widget, QLineEdit):
                self._add_filename_browse_button(widget, row)

        def update_measurement_points_fields(*_args) -> None:
            mp_type = self._combo_or_text(self.measurement_points_type_input)
            section_name = self._line_text(self.measurement_points_section_input)
            active_keys = {
                key
                for key, _kind, _tooltip, _options in MEASUREMENT_POINTS_TYPES.get(
                    mp_type, []
                )
            }
            for key, row in self.measurement_points_extra_widgets.items():
                row.setVisible(key in active_keys)
                if key in active_keys:
                    widget, _kind = self.inputs[("__measurement_points__", key)]
                    self._set_widget_text(
                        widget, self._measurement_points_raw_value(section_name, key)
                    )

        if isinstance(self.measurement_points_type_input, QComboBox):
            self.measurement_points_type_input.currentTextChanged.connect(
                update_measurement_points_fields
            )
        if isinstance(self.measurement_points_section_input, QLineEdit):
            self.measurement_points_section_input.textChanged.connect(
                update_measurement_points_fields
            )
        update_measurement_points_fields()

    def _all_motion_manager_fields(self):
        seen = set()
        for entries in MOTION_MANAGER_TYPES.values():
            for entry in entries:
                key = entry[0]
                if key in seen:
                    continue
                seen.add(key)
                yield entry

    def _all_measurement_points_fields(self):
        seen = set()
        for entries in MEASUREMENT_POINTS_TYPES.values():
            for entry in entries:
                key = entry[0]
                if key in seen:
                    continue
                seen.add(key)
                yield entry

    def _options_with_current(self, options, current):
        if current and current not in options:
            return [*options, current]
        return options

    def _measurement_points_raw_value(self, section_name: str, key: str) -> str:
        target_section = section_name or "motion_manager"
        if not self.parser.has_section(target_section):
            return ""
        return _strip_inline_comment(self.parser.get(target_section, key, fallback=""))

    def _combo_or_text(self, widget) -> str:
        if isinstance(widget, QComboBox):
            data = widget.currentData()
            return str(data) if data is not None else widget.currentText()
        return self._line_text(widget)

    def _line_text(self, widget) -> str:
        return widget.text().strip() if isinstance(widget, QLineEdit) else ""

    def _set_widget_text(self, widget, raw: str) -> None:
        if isinstance(widget, QComboBox):
            if widget.currentText() != raw:
                widget.setCurrentText(raw)
        elif isinstance(widget, QLineEdit) and widget.text() != raw:
            widget.setText(raw)

    def _add_filename_browse_button(self, line_edit: QLineEdit, row: QWidget) -> None:
        """Add a Select button next to a filename line edit for browsing files."""
        old_layout = row.layout()
        if old_layout is None:
            return
        # Remove the line edit from the vertical layout
        old_layout.removeWidget(line_edit)
        # Also remove the label from the old layout so we can regroup everything
        label = None
        for i in range(old_layout.count()):
            item = old_layout.itemAt(i)
            if item and item.widget() and isinstance(item.widget(), QLabel):
                label = item.widget()
                old_layout.removeWidget(label)
                break
        # Create a container widget with a vertical layout: label on top, then textbox + button
        container = QWidget()
        v_layout = QVBoxLayout(container)
        v_layout.setContentsMargins(0, 0, 0, 0)
        v_layout.setSpacing(2)
        if label:
            v_layout.addWidget(label)
        # Horizontal row for the line edit and button side by side
        h_layout = QHBoxLayout()
        h_layout.setContentsMargins(0, 0, 0, 0)
        h_layout.setSpacing(4)
        h_layout.addWidget(line_edit)
        select_btn = QPushButton("Select")
        select_btn.setFixedWidth(60)
        select_btn.setStyleSheet(
            "QPushButton { border: 1px solid #cbd5e1; border-radius: 3px; "
            "background: #f8fafc; color: #334155; font-size: 8.5pt; "
            "padding: 2px 8px; min-height: 20px; }"
            "QPushButton:hover { background: #e2e8f0; }"
        )
        select_btn.clicked.connect(lambda: self._browse_filename(line_edit))
        h_layout.addWidget(select_btn)
        v_layout.addLayout(h_layout)
        # Insert the container widget where the line edit was
        old_layout.insertWidget(0, container)

    def _browse_filename(self, line_edit: QLineEdit) -> None:
        """Open a file dialog and set the selected file path into the line edit."""
        current_text = line_edit.text().strip()
        initial_dir = ""
        if current_text:
            path = Path(current_text)
            if path.is_absolute():
                initial_dir = str(path.parent)
            else:
                initial_dir = str(path)
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Select measurement points file",
            initial_dir,
            "CSV Files (*.csv);;All Files (*)",
        )
        if file_path:
            line_edit.setText(file_path)

    def _add_field(self, layout, section, key, label, kind, raw, options):
        w = QWidget()
        w.setStyleSheet("border: 1px solid #cbd5e1; border-radius: 4px; padding: 4px;")
        if kind == "bool":
            l = QHBoxLayout(w)
            l.setContentsMargins(8, 4, 8, 4)
            l.setSpacing(10)
        else:
            l = QVBoxLayout(w)
            l.setContentsMargins(8, 2, 8, 2)
            l.setSpacing(0)
        
        lbl = QLabel(label)
        lbl.setStyleSheet("color: #64748b; font-size: 7.5pt; border: none;")
        
        if kind == "bool":
            widget = QCheckBox()
            widget.setChecked(_parse_bool(raw))
            widget.setStyleSheet(toggle_style())
            l.addWidget(widget)
            l.addWidget(lbl)
            l.addStretch(1)
        elif kind == "choice" or options:
            l.addWidget(lbl)
            widget = QComboBox()
            light_combo(widget)
            widget.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            widget.installEventFilter(self._combo_wheel_filter)
            if section == "logging" and key == "level":
                for value in options or []:
                    widget.addItem(LOG_LEVEL_LABELS.get(value, value), value)
                index = widget.findData(raw)
                if index >= 0:
                    widget.setCurrentIndex(index)
            else:
                widget.addItems(options or [])
                widget.setCurrentText(raw)
            widget.setStyleSheet(
                "QComboBox { border: none; background: transparent; "
                "font-size: 9.75pt; color: #0f172a; min-height: 22px; padding: 0; }"
            )
        else:
            l.addWidget(lbl)
            widget = QLineEdit(raw)
            if kind in DECIMAL_TEXT_KINDS:
                widget.textEdited.connect(
                    lambda text, widget=widget: _normalize_decimal_editor_text(widget, text)
                )
            widget.setStyleSheet("border: none; background: transparent; font-size: 9.75pt; color: #0f172a; min-height: 22px; padding: 0;")
            
        if kind != "bool":
            l.addWidget(widget)
        layout.addWidget(w)
        self.inputs[(section, key)] = (widget, kind)
        return widget, w

    def save(self):
        selected_motion_manager_type = None
        motion_manager_widget = self.inputs.get(("motion_manager", "type"))
        if motion_manager_widget is not None:
            widget, _kind = motion_manager_widget
            data = widget.currentData() if isinstance(widget, QComboBox) else None
            selected_motion_manager_type = (
                str(data) if data is not None else widget.currentText()
            )
            if selected_motion_manager_type not in MOTION_MANAGER_TYPES:
                QMessageBox.warning(
                    self,
                    "Error",
                    f"Invalid value for motion manager type: {selected_motion_manager_type}",
                )
                return


        active_motion_manager_keys = set()
        if selected_motion_manager_type is not None:
            active_motion_manager_keys = {
                key
                for key, _kind, _tooltip, _options in MOTION_MANAGER_TYPES[
                    selected_motion_manager_type
                ]
            }

        for (section, key), (widget, kind) in self.inputs.items():
            if section in {"__motion_manager_ui__", "__measurement_points__"}:
                continue
            if section == "motion_manager" and key in self.motion_manager_extra_keys:
                if key not in active_motion_manager_keys:
                    continue

            if kind == "bool":
                raw = "True" if widget.isChecked() else "False"
            elif isinstance(widget, QComboBox):
                data = widget.currentData()
                raw = str(data) if data is not None else widget.currentText()
            else:
                raw = widget.text()
                
            try:
                typed = _coerce(kind, raw)
                if section == "scanner" and key == "reflection_free_time_ms":
                    if not math.isfinite(typed) or typed < 0:
                        raise ValueError("Reflection Free Time must be finite and non-negative")
                if kind == "optional_float" and typed is None:
                    if self.parser.has_option(section, key):
                        self.parser.remove_option(section, key)
                    continue
                self.parser.set(section, key, _format_for_ini(kind, typed))
            except Exception as e:
                QMessageBox.warning(self, "Error", f"Invalid value for {key}: {e}")
                return

        if self.parser.has_section("motion_manager"):
            for key in self.motion_manager_extra_keys - active_motion_manager_keys:
                if self.parser.has_option("motion_manager", key):
                    self.parser.remove_option("motion_manager", key)

        if not self._save_measurement_points_fields():
            return

        with open(self.config_file, "w") as f:
            self.parser.write(f)
            
        from . import project
        from nfs.dataset import locked_project
        project.sync_rft_from_config(self.config_file, save=not locked_project(project.get_project_dir()))
        changed = self._changed_sections()
        self.on_apply(changed)
        self.accept()

    def _save_measurement_points_fields(self) -> bool:
        if self.measurement_points_type_input is None:
            return True

        mp_type = self._combo_or_text(self.measurement_points_type_input).strip()
        if not mp_type:
            QMessageBox.warning(self, "Error", "Measurement points type must be set")
            return False

        new_mp_section = self._line_text(self.measurement_points_section_input)
        old_mp_section = self.motion_manager_mp_section_name

        if old_mp_section and old_mp_section != new_mp_section and self.parser.has_section(old_mp_section):
            self.parser.remove_section(old_mp_section)

        if new_mp_section:
            self.parser.set("motion_manager", "measurement_points", new_mp_section)
            if not self.parser.has_section(new_mp_section):
                self.parser.add_section(new_mp_section)
            target_section = new_mp_section
            type_key = "type"
        else:
            if self.parser.has_option("motion_manager", "measurement_points"):
                self.parser.remove_option("motion_manager", "measurement_points")
            target_section = "motion_manager"
            type_key = "measurement_points_type"

        self.parser.set(target_section, type_key, mp_type)

        active_keys = {
            key
            for key, _kind, _tooltip, _options in MEASUREMENT_POINTS_TYPES.get(mp_type, [])
        }
        for key in active_keys:
            widget, kind = self.inputs[("__measurement_points__", key)]
            raw = self._combo_or_text(widget) if isinstance(widget, QComboBox) else widget.text()
            try:
                typed = _coerce(kind, raw)
                if kind == "optional_float" and typed is None:
                    if self.parser.has_option(target_section, key):
                        self.parser.remove_option(target_section, key)
                    continue
                self.parser.set(target_section, key, _format_for_ini(kind, typed))
            except Exception as e:
                QMessageBox.warning(self, "Error", f"Invalid value for {key}: {e}")
                return False

        known_base_keys = {"type", "measurement_points_type"}
        for stale_key in (known_base_keys | self.measurement_points_extra_keys) - (
            known_base_keys | active_keys
        ):
            if target_section == "motion_manager" and stale_key in {
                "type",
                "unsafe_point_policy",
                "measurement_points",
                "measurement_points_type",
            }:
                continue
            if self.parser.has_option(target_section, stale_key):
                self.parser.remove_option(target_section, stale_key)

        return True
