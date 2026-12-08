import os
from unittest.mock import Mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from harmonic_drive_qt import project
from harmonic_drive_qt.grid_pane import GridGeneratorPane
from harmonic_drive_qt.qt_compat import QApplication, QLabel, QMessageBox, QPushButton, QRect, Qt
from harmonic_drive_qt.styles import app_stylesheet


def _app():
    return QApplication.instance() or QApplication([])


def _write_config(path):
    path.write_text(
        "[app]\n"
        "coord_viewer_backend = matplotlib\n"
        "\n"
        "[sweep]\n"
        "sweep_dur_s = 1.0\n"
        "num_sweeps = 1\n"
        "\n"
        "[motion_manager]\n"
        "type = CylindricalMeasurementMotionManager\n",
        encoding="utf-8",
    )


def test_grid_pane_starts_with_blank_waypoints_and_no_default_grid_load(tmp_path, monkeypatch):
    _app()
    config_file = tmp_path / "config.ini"
    session_dir = tmp_path / "speaker_a"
    _write_config(config_file)
    with config_file.open("a", encoding="utf-8") as config:
        config.write("\n[dut_volume]\ntop_r = 210.0\ntop_phi = 40.0\ntop_z = 320.0\n")
    project.set_project_dir(session_dir, str(config_file))
    (session_dir / project.get_grid_filename()).write_text("r_xy_mm,phi_deg,z_mm\n", encoding="utf-8")
    loaded_paths = []
    monkeypatch.setattr(GridGeneratorPane, "_load_csv_path", lambda self, path: loaded_paths.append(path))

    pane = GridGeneratorPane(Mock(), str(config_file))
    try:
        assert [field.text() for field in pane.dut_inputs["top"]] == ["", "", ""]
        assert [field.text() for field in pane.dut_inputs["bottom"]] == ["", "", ""]
        assert [field.text() for field in pane.waypoint_inputs["top"]] == ["", "", ""]
        assert [field.text() for field in pane.waypoint_inputs["bottom"]] == ["", "", ""]
        assert [field.text() for field in pane.waypoint_inputs["tweeter"]] == ["", "", ""]
        assert pane._waypoint("top") is None
        assert loaded_paths == []
        assert pane.advanced_settings_group.title() == "Advanced grid settings"
        assert pane.advanced_settings_group.isCheckable()
        assert not pane.advanced_settings_group.isChecked()
        assert pane.settings_content.isHidden()
        assert pane.settings_content.isAncestorOf(pane.waypoint_inputs["top"][0])
        assert pane.settings_content.isAncestorOf(pane.waypoint_inputs["bottom"][0])
        assert not pane.settings_content.isAncestorOf(pane.num_points)
        assert not pane.settings_content.isAncestorOf(pane.az_density)
        pane.advanced_settings_group.setChecked(True)
        assert not pane.settings_content.isHidden()
        pane.advanced_settings_group.setChecked(False)
        assert pane.settings_content.isHidden()
    finally:
        pane.shutdown()
        pane.sync_timer.stop()
        pane.deleteLater()


def test_grid_pane_restores_waypoints_only_from_saved_grid_vars(tmp_path):
    _app()
    config_file = tmp_path / "config.ini"
    _write_config(config_file)
    project.set_project_dir(tmp_path / "speaker_b", str(config_file))
    project.update_grid_vars(
        {
            "wp_top_r": 123.4,
            "wp_top_phi": -12.0,
            "wp_top_z": 456.7,
            "cap_tol_mm": "Auto: wall_thickness_mm + 1mm",
        }
    )

    pane = GridGeneratorPane(Mock(), str(config_file))
    try:
        assert [field.text() for field in pane.waypoint_inputs["top"]] == ["123.4", "-12.0", "456.7"]
        assert pane._waypoint("top") == (123.4, -12.0, 456.7)
        assert [field.text() for field in pane.waypoint_inputs["bottom"]] == ["", "", ""]
        assert pane.cap_tol.text() == "Auto"
    finally:
        pane.shutdown()
        pane.sync_timer.stop()
        pane.deleteLater()


def test_grid_generation_uses_advanced_settings_when_waypoints_are_blank(tmp_path, monkeypatch):
    _app()
    config_file = tmp_path / "config.ini"
    _write_config(config_file)
    project.set_project_dir(tmp_path / "speaker_c", str(config_file))
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, title, message: warnings.append((title, message)))

    pane = GridGeneratorPane(Mock(), str(config_file))
    try:
        assert pane._generation_geometry_mode() == "manual"
        assert warnings == [
            (
                "Grid Generation",
                "No waypoints are defined, so the grid will use the cylinder height, cylinder radius, bottom cutoff, and Z midpoint settings from Advanced grid settings.",
            )
        ]
        assert pane._optional_float("Auto: wall_thickness_mm + 1mm") is None
    finally:
        pane.shutdown()
        pane.sync_timer.stop()
        pane.deleteLater()


def test_saved_grid_geometry_uses_waypoints_over_advanced_settings(tmp_path, qtbot):
    _app()
    config_file = tmp_path / "config.ini"
    _write_config(config_file)
    project.set_project_dir(tmp_path / "speaker_waypoints", str(config_file))

    pane = GridGeneratorPane(Mock(), str(config_file))
    try:
        pane.cyl_radius.setValue(999.0)
        pane.cyl_height.setValue(888.0)
        pane.bottom_cutoff.setValue(777.0)
        for field, value in zip(pane.waypoint_inputs["top"], (240.0, "", 350.0)):
            field.setText(str(value))
        for field, value in zip(pane.waypoint_inputs["bottom"], (42.0, -20.0, -50.0)):
            field.setText(str(value))

        geometry = pane._generation_geometry_mode()
        assert geometry == "waypoints"
        assert pane._waypoint("top") == (240.0, 0.0, 350.0)
        pane._add_extra_position_to_dut({"phi": 20.0})
        extra_phi = pane.extra_position_rows[0]["phi"]
        extra_phi.selectAll()
        qtbot.keyClick(extra_phi, Qt.Key.Key_Backspace)
        qtbot.keyClick(extra_phi, Qt.Key.Key_Return)
        effective = {
            "cyl_radius_mm": 240.0,
            "cyl_height_mm": 400.0,
            "bottom_cutoff_mm": 42.0,
        }
        grid_vars = pane._grid_vars("grid.csv", effective)

        assert grid_vars["cyl_radius_mm"] == 240.0
        assert grid_vars["cyl_height_mm"] == 400.0
        assert grid_vars["bottom_cutoff_mm"] == 42.0
        assert grid_vars["wp_top_phi"] == 0.0
        assert grid_vars["wp_bot_phi"] == -20.0
        assert grid_vars["wp_tw_phi"] == ""
        assert grid_vars["user_positions"][0]["phi"] == 0.0
    finally:
        pane.shutdown()
        pane.sync_timer.stop()
        pane.deleteLater()


def test_grid_pane_accepts_comma_decimal_text_inputs(tmp_path):
    _app()
    config_file = tmp_path / "config.ini"
    _write_config(config_file)
    project.set_project_dir(tmp_path / "speaker_comma", str(config_file))

    pane = GridGeneratorPane(Mock(), str(config_file))
    try:
        top_r, top_phi, top_z = pane.waypoint_inputs["top"]
        top_r.setText("123,4")
        top_phi.setText("-12,5")
        top_z.setText("456,7")
        pane.cap_fraction.setText("0,25")
        pane.cap_tol.setText("12,5")

        assert pane._waypoint("top") == (123.4, -12.5, 456.7)
        assert pane._optional_float(pane.cap_fraction.text()) == 0.25
        assert pane._optional_float(pane.cap_tol.text()) == 12.5
    finally:
        pane.shutdown()
        pane.sync_timer.stop()
        pane.deleteLater()


def test_grid_generation_requires_waypoints_or_advanced_geometry(tmp_path, monkeypatch):
    _app()
    config_file = tmp_path / "config.ini"
    _write_config(config_file)
    project.set_project_dir(tmp_path / "speaker_d", str(config_file))
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, title, message: warnings.append((title, message)))

    pane = GridGeneratorPane(Mock(), str(config_file))
    try:
        pane.cyl_radius.lineEdit().clear()
        assert pane._generation_geometry_mode() is None
        assert warnings == [
            (
                "Grid Generation",
                "Grid generation needs either Top and Bottom waypoints or cylinder height, cylinder radius, bottom cutoff, and Z midpoint settings from Advanced grid settings.",
            )
        ]
    finally:
        pane.shutdown()
        pane.sync_timer.stop()
        pane.deleteLater()


def test_dut_waypoint_columns_stay_compact_and_aligned(qtbot, tmp_path):
    app = _app()
    config = tmp_path / "config.ini"
    _write_config(config)
    project.set_project_dir(tmp_path / "speaker", str(config))
    old_stylesheet = app.styleSheet()
    app.setStyleSheet(app_stylesheet())
    pane = GridGeneratorPane(Mock(), str(config))
    qtbot.addWidget(pane)
    try:
        pane.resize(1300, 900)
        pane.show()
        app.processEvents()
        left = [pane.dut_inputs[key] for key in ("top", "bottom")]
        right = [pane.waypoint_inputs[key] for key in
                 ("tweeter", "ref_origin", "baffle_bot_l", "baffle_top_l", "baffle_top_r")]

        for column in (left, right):
            field_positions = []
            for fields in column:
                row = fields[0].parentWidget()
                title = row.layout().itemAt(0).layout().itemAt(0).widget()
                button = row.findChild(QPushButton)
                assert row.width() > row.minimumSizeHint().width()
                assert row.width() - button.geometry().right() - 1 == 5
                assert fields[0].x() - title.geometry().right() - 1 == 10
                assert [field.minimumWidth() for field in fields] == [62, 62, 62]
                assert all(field.width() > 62 for field in fields)
                assert max(field.width() for field in fields) - min(field.width() for field in fields) <= 1
                coordinate_columns = [row.layout().itemAt(index).layout() for index in (2, 3, 4)]
                for field, coordinate_column in zip(fields, coordinate_columns):
                    caption = coordinate_column.itemAt(0).widget()
                    assert coordinate_column.geometry().width() == max(field.width(), caption.sizeHint().width())
                assert all(second.geometry().left() - first.geometry().right() - 1 == 4
                           for first, second in zip(coordinate_columns, coordinate_columns[1:]))
                field_positions.append(tuple(field.x() for field in fields) + (button.x(),))
            assert len(set(field_positions)) == 1

        volume_note = next(label for label in pane.findChildren(QLabel)
                           if label.text().startswith("The volume"))
        volume_row = left[0][0].parentWidget()
        assert volume_note.wordWrap() and volume_note.width() == volume_row.width()
        width_at_wide_size = left[0][0].width()
        pane.resize(800, 900)
        app.processEvents()
        assert volume_note.width() == volume_row.width()
        assert 62 <= left[0][0].width() < width_at_wide_size

        required = {label.text() for label in pane.findChildren(QLabel) if "*" in label.text()}
        assert {"Top Waypoint *", "Bot Waypoint *", "Tweeter Point *", "* Required"} <= required
        required_note = next(label for label in pane.findChildren(QLabel) if label.text() == "* Required")
        additional_points = next(label for label in pane.findChildren(QLabel) if label.text() == "Additional Points")
        assert abs(required_note.mapToGlobal(required_note.rect().center()).y()
                   - additional_points.mapToGlobal(additional_points.rect().center()).y()) <= 1
        assert pane.layout().contentsMargins().right() == 0
        point_field = pane.num_points.parentWidget()
        density_field = pane.az_density.parentWidget()
        assert point_field.width() == density_field.width() == max(
            point_field.sizeHint().width(), density_field.sizeHint().width()
        )
    finally:
        pane.close()
        pane.sync_timer.stop()
        pane.shutdown()
        app.setStyleSheet(old_stylesheet)


def test_viewer_toolbar_wraps_and_scrubber_shrinks(qtbot, tmp_path):
    app = _app()
    config = tmp_path / "config.ini"
    _write_config(config)
    project.set_project_dir(tmp_path / "speaker", str(config))
    pane = GridGeneratorPane(Mock(), str(config))
    qtbot.addWidget(pane)
    try:
        pane.resize(1400, 900)
        pane.show()
        app.processEvents()
        wide_scrub = pane.scrub.width()
        pane.resize(800, 900)
        app.processEvents()
        assert pane.scrub.width() < wide_scrub

        toolbar = pane.scrub.parentWidget().layout().itemAt(1).layout()
        items = [toolbar.itemAt(index) for index in range(toolbar.count())]
        assert toolbar.minimumSize().width() == max(item.minimumSize().width() for item in items)
        wide_width = toolbar.sizeHint().width()
        narrow_width = wide_width // 2
        assert toolbar.heightForWidth(narrow_width) > toolbar.heightForWidth(wide_width)

        for width in (wide_width, narrow_width, wide_width):
            toolbar.setGeometry(QRect(0, 0, width, toolbar.heightForWidth(width)))
            geometry = [item.geometry() for item in items]
            assert all(rect.right() < width for rect in geometry)
            assert (len({rect.top() for rect in geometry}) > 1) == (width == narrow_width)
    finally:
        pane.close()
        pane.sync_timer.stop()
        pane.shutdown()


@pytest.mark.parametrize("coordinates", [("", "", ""), ("200", "", ""), ("200", "abc", "300"), ("200", "", "inf")])
def test_generate_and_plan_requires_tweeter_point(tmp_path, monkeypatch, qtbot, coordinates):
    config_file = tmp_path / "config.ini"
    _write_config(config_file)
    project.set_project_dir(tmp_path / "missing_tweeter", str(config_file))
    pane = GridGeneratorPane(Mock(), str(config_file))
    qtbot.addWidget(pane)
    pane.pool = Mock()
    warning = Mock()
    monkeypatch.setattr(QMessageBox, "warning", warning)
    try:
        for field, value in zip(pane.waypoint_inputs["tweeter"], coordinates):
            field.setText(value)
        pane.generate_button.click()
        warning.assert_called_once()
        assert "Tweeter Point" in warning.call_args.args[2]
        pane.pool.start.assert_not_called()
    finally:
        pane.shutdown()


def test_generate_and_plan_saves_optimized_grid(tmp_path, monkeypatch, qtbot):
    config_file = tmp_path / "config.ini"
    _write_config(config_file)
    project.set_project_dir(tmp_path / "optimized", str(config_file))
    pane = GridGeneratorPane(Mock(), str(config_file))
    qtbot.addWidget(pane)
    progress = []
    pane.generation_progress.connect(progress.append)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: None)
    try:
        tweeter_r, _, tweeter_z = pane.waypoint_inputs["tweeter"]
        tweeter_r.setText("150")
        tweeter_z.setText("200")
        pane.num_points.setValue(100)
        pane.optimizer_orders.setText("1")
        pane.optimizer_level.setCurrentText("Low")
        pane.optimizer_frequency.setValue(1)
        with qtbot.waitSignal(pane.generated, timeout=30000) as result:
            pane.generate_button.click()
        planned, filename = result.args
        assert len(planned) == 100
        assert list(planned.columns) == ["r_xy_mm", "phi_deg", "z_mm"]
        from pathlib import Path
        assert Path(filename).is_file()
        saved = project.get_project_data()["grid_vars"]
        assert saved["grid_constructor"] == "balanced"
        assert saved["optimizer_enabled"] is True
        assert saved["optimizer_level"] == "low"
        assert saved["wp_tw_phi"] == 0.0
        assert progress[0] == "Starting workers…"
        assert progress[1].startswith("Initializing 0/") and progress[1].endswith(" matrices")
        assert "Optimizing 1/500 point pairs" in progress
    finally:
        pane.shutdown()
