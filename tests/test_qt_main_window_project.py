import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from harmonic_drive_qt import project
from harmonic_drive_qt.main_window import MainWindow, NO_SESSION_FOLDER_TEXT
from harmonic_drive_qt.qt_compat import QApplication, QLineEdit, QStackedWidget, QWidget, Signal
from harmonic_drive_qt.live_capture import LiveCapturePane


def _app():
    return QApplication.instance() or QApplication([])


def _write_config(path: Path) -> None:
    path.write_text(
        "[sweep]\n"
        "sweep_dur_s = 1.0\n"
        "num_sweeps = 1\n"
        "protect_hpf_hz = None\n"
        "protect_hpf_order = 1\n"
        "protect_hpf_correction = False\n"
        "protect_hpf_corr_db_cap = 12.0\n"
        "\n"
        "[motion_manager]\n"
        "type = CylindricalMeasurementMotionManager\n",
        encoding="utf-8",
    )


def _window_shell(config_file: Path):
    _app()
    window = MainWindow.__new__(MainWindow)
    window.config_file = str(config_file)
    window.project_path = QLineEdit(NO_SESSION_FOLDER_TEXT)
    window.project_name = QLineEdit(project.DEFAULT_PROJECT_NAME)
    window.backend = Mock()
    window.control_pane = Mock()
    window.live_capture = Mock()
    window._rebuild_grid_pane = Mock()
    return window


@pytest.mark.parametrize('section', ['app', 'logging'])
@pytest.mark.parametrize('control_visible', [True, False])
def test_settings_rebuild_keeps_live_capture_progress_connected(monkeypatch, section, control_visible):
    _app()

    class ControlSignals(QWidget):
        measurement_saved = Signal()
        progress_event = Signal(dict)

        def __init__(self, backend=None, require_session_folder=False):
            super().__init__()

    window = MainWindow.__new__(MainWindow)
    window.backend = Mock()
    window.require_session_folder = False
    window.left_stack = QStackedWidget()
    window.control_pane = ControlSignals()
    other_pane = QWidget()
    window.left_stack.addWidget(window.control_pane)
    window.left_stack.addWidget(other_pane)
    if not control_visible:
        window.left_stack.setCurrentWidget(other_pane)
    live = SimpleNamespace(
        _completed_positions=[], refresh_positions=Mock(),
        refresh_progress_viewer=Mock(), refresh_all=Mock(),
    )
    live.on_progress_event = lambda event: LiveCapturePane.on_progress_event(live, event)
    window.live_capture = live
    window.grid_pane = Mock()
    window._apply_menu_auto_hide = Mock()
    window._refresh_motion_preview_visibility = Mock()
    monkeypatch.setattr('harmonic_drive_qt.main_window.ControlPane', ControlSignals)

    try:
        # Apply settings twice to cover replacement of an already rebuilt pane.
        for index in range(2):
            window.on_settings_applied({section})
            window.control_pane.progress_event.emit({'status': 'started'})
            position = {'r': 100.0, 'phi': float(index * 30), 'z': 50.0}
            window.control_pane.progress_event.emit({
                'status': 'point_complete', 'current': 1, 'total': 2, 'position': position,
            })
            expected_position = dict(position)
            expected_position['status'] = 'ok'
            assert live._completed_positions == [expected_position]
            assert live.refresh_positions.call_count == (index + 1) * 2
            expected_current = window.control_pane if control_visible else other_pane
            assert window.left_stack.currentWidget() is expected_current

        live.refresh_all.reset_mock()
        window.control_pane.measurement_saved.emit()
        live.refresh_all.assert_called_once_with()
    finally:
        window.left_stack.deleteLater()


@pytest.mark.parametrize(
    "app_config, visible",
    [
        ("", True),
        ("[app]\nshow_motion_preview = True\n", True),
        ("[app]\nshow_motion_preview = False\n", False),
    ],
)
def test_motion_preview_menu_defaults_on_and_respects_explicit_choice(tmp_path, app_config, visible):
    _app()
    config_file = tmp_path / "config.ini"
    config_file.write_text(app_config, encoding="utf-8")
    window = MainWindow.__new__(MainWindow)
    window.config_file = str(config_file)

    window.menu = window._build_menu()

    assert window.motion_preview_button.isHidden() is not visible


def test_qt_activating_session_folder_does_not_save_project_json(tmp_path):
    config_file = tmp_path / "config.ini"
    session_dir = tmp_path / "speaker_a"
    _write_config(config_file)
    project.set_project_dir(tmp_path / "working", str(config_file))

    window = _window_shell(config_file)

    window.activate_project_context(session_dir, preserve_entered_name=False)

    assert project.get_project_dir() == session_dir.resolve()
    assert window.project_path.text() == str(session_dir.resolve())
    assert window.project_name.text() == "speaker_a"
    assert not list(session_dir.glob("*_project.json"))
    for rel_path in (
        "measurement_set",
        "measurement_set/Distortion",
        "single_measurements",
        "single_measurements/Distortion",
        "logs",
    ):
        assert (session_dir / rel_path).is_dir()
    window.backend.set_project_dir.assert_called_with(session_dir)
    window._rebuild_grid_pane.assert_called_once_with()


def test_qt_save_button_persists_selected_session_with_entered_name(tmp_path):
    config_file = tmp_path / "config.ini"
    session_dir = tmp_path / "speaker_b"
    _write_config(config_file)
    project.set_project_dir(tmp_path / "working", str(config_file))

    window = _window_shell(config_file)
    window.activate_project_context(session_dir, preserve_entered_name=False)
    window.project_name.setText("Speaker B")

    window.save_project_context()

    saved_files = list(session_dir.glob("*_project.json"))
    assert [path.name for path in saved_files] == ["Speaker_B_project.json"]


def test_qt_save_button_does_not_reload_and_reset_flushed_hpf_settings(tmp_path):
    config_file = tmp_path / "config.ini"
    session_dir = tmp_path / "speaker_c"
    _write_config(config_file)
    project.set_project_dir(tmp_path / "working", str(config_file))

    window = _window_shell(config_file)
    window.activate_project_context(session_dir, preserve_entered_name=False)
    window.project_name.setText("Speaker C")
    window.audio_pane = Mock()

    def flush_pending_changes():
        project.update_audio_setup(
            {},
            {
                "sweep_dur_s": "2.5",
                "num_sweeps": "3",
                "protect_hpf_hz": "500",
                "protect_hpf_order": "4",
                "protect_hpf_correction": "True",
                "protect_hpf_corr_db_cap": "9.0",
            },
        )

    window.audio_pane.flush_pending_changes.side_effect = flush_pending_changes

    window.save_project_context()

    parser = project.configparser.ConfigParser()
    parser.read(config_file)
    assert parser.get("sweep", "protect_hpf_hz") == "500"
    assert parser.get("sweep", "protect_hpf_order") == "4"
    saved_file = session_dir / "Speaker_C_project.json"
    content = saved_file.read_text(encoding="utf-8")
    assert '"protect_hpf_hz": "500"' in content
    assert '"protect_hpf_order": "4"' in content


def test_qt_save_button_updates_existing_json_with_flushed_hpf_settings(tmp_path):
    config_file = tmp_path / "config.ini"
    session_dir = tmp_path / "speaker_d"
    _write_config(config_file)
    project.set_project_dir(session_dir, str(config_file))
    project.set_project_name("Speaker D")
    project.update_audio_setup(
        {},
        {
            "sweep_dur_s": "1.0",
            "num_sweeps": "1",
            "protect_hpf_hz": "None",
            "protect_hpf_order": "1",
            "protect_hpf_correction": "False",
            "protect_hpf_corr_db_cap": "12.0",
        },
    )
    project.save_project()

    window = _window_shell(config_file)
    window.project_path.setText(str(session_dir.resolve()))
    window.project_name.setText("Speaker D")
    window.audio_pane = Mock()

    def flush_pending_changes():
        project.update_audio_setup(
            {},
            {
                "sweep_dur_s": "3.0",
                "num_sweeps": "2",
                "protect_hpf_hz": "700",
                "protect_hpf_order": "3",
                "protect_hpf_correction": "True",
                "protect_hpf_corr_db_cap": "8.0",
            },
        )

    window.audio_pane.flush_pending_changes.side_effect = flush_pending_changes

    window.save_project_context()

    content = (session_dir / "Speaker_D_project.json").read_text(encoding="utf-8")
    assert '"protect_hpf_hz": "700"' in content
    assert '"protect_hpf_order": "3"' in content
    assert '"protect_hpf_hz": "None"' not in content

def test_project_activation_applies_timing_before_backend_reload(tmp_path):
    import configparser
    import json
    config = tmp_path / "config.ini"
    config.write_text("[sweep]\nretry_check_stream_health = True\n", encoding="utf8")
    folder = tmp_path / "session"
    folder.mkdir()
    (folder / "session_project.json").write_text(json.dumps({"sweep_settings": {
        "pre_sil_ms": "700", "post_sil_ms": "900", "retry_check_stream_health": "False"
    }}))
    window = _window_shell(config)
    window._rebuild_audio_pane = Mock()
    def check_config():
        parser = configparser.ConfigParser()
        parser.read(config)
        assert parser.getint("sweep", "pre_sil_ms") == 700
        assert parser.getint("sweep", "post_sil_ms") == 900
        assert not parser.has_option("sweep", "retry_check_stream_health")
    window.backend.reload_nfs.side_effect = check_config
    window.activate_project_context(folder, False)
    window.backend.reload_nfs.assert_called_once()
    assert "retry_check_stream_health" not in project.get_project_data()["sweep_settings"]
