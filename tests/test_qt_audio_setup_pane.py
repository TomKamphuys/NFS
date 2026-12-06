import os
import configparser
from pathlib import Path
from unittest.mock import Mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from harmonic_drive_qt.audio_setup_pane import AudioSetupPane
from harmonic_drive_qt import project
from harmonic_drive_qt.config_support import EDITABLE_SCHEMA
from harmonic_drive_qt.qt_compat import QApplication, QLabel, QMessageBox, QGroupBox, QSizePolicy, QLocale, QDoubleSpinBox, QAbstractSpinBox
from harmonic_drive_qt.styles import app_stylesheet
from harmonic_drive_qt.styles import toggle_style
from nfs.audio_factory import AudioFactory
from nfs.capture_detection import DEFAULT_DETECTORS


def _app():
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize('mode', ['mock', 'mock_interface'])
def test_mock_audio_pane_saves_without_devices(tmp_path, monkeypatch, mode):
    _app()
    config = configparser.ConfigParser()
    config.read(Path(__file__).resolve().parents[1] / 'config_default.ini')
    hardware_keys = ('in_dev', 'out_dev', 'in_ch_mic', 'in_ch_loop', 'out_ch_spkr', 'out_ch_ref')
    config['audio'].update(dict.fromkeys(hardware_keys, ''))
    config['audio']['mode'] = mode
    config_file = tmp_path / 'config.ini'
    with config_file.open('w') as handle:
        config.write(handle)
    backend = Mock()
    backend.get_audio_devices.return_value = {}
    backend.get_audio_sample_rates.return_value = []
    backend.load.side_effect = lambda: AudioFactory.create(str(config_file))
    monkeypatch.setattr(project, 'update_audio_setup', Mock())
    pane = AudioSetupPane(backend, str(config_file))
    try:
        pane.sweep_dur.setValue(2.0)
        pane.apply_audio_setup_now()

        config.read(config_file)
        assert config.getfloat('sweep', 'sweep_dur_s') == 2.0
        assert all(config['audio'][key] == '' for key in hardware_keys)
        backend.load.assert_called_once()
    finally:
        pane.auto_apply_timer.stop()
        pane.cal_timer.stop()
        pane.deleteLater()


def test_detector_gui_auto_applies_and_reloads_saved_selection(tmp_path, monkeypatch):
    _app()
    config = configparser.ConfigParser()
    config.read(Path(__file__).resolve().parents[1] / 'config_default.ini')
    config['audio'].update(mode='mock_interface', in_dev='1', out_dev='2',
                           in_dev_name='', out_dev_name='',
                           in_dev_hostapi='ASIO', out_dev_hostapi='ASIO')
    for detector in DEFAULT_DETECTORS:
        config.remove_option('audio', detector.enabled_key)
    obsolete_keys = {
        'retry_check_loopback_silence', 'retry_check_mic_silence',
        'retry_check_psr', 'retry_check_thd', 'retry_check_stream_health',
        'retry_psr_threshold', 'retry_thd_threshold',
    }
    config['sweep'].update({key: 'True' for key in obsolete_keys})
    config_file = tmp_path / 'config.ini'
    with config_file.open('w') as handle:
        config.write(handle)
    backend = Mock()
    backend.get_audio_devices.return_value = {
        1: {'name': 'Input', 'hostapi': 'ASIO', 'input_channels': [0, 1], 'output_channels': []},
        2: {'name': 'Output', 'hostapi': 'ASIO', 'input_channels': [], 'output_channels': [0, 1]},
    }
    backend.get_audio_sample_rates.return_value = [48000]
    loaded = []
    backend.load.side_effect = lambda: loaded.append(AudioFactory.create(str(config_file)))
    monkeypatch.setattr(project, 'update_audio_setup', Mock())
    pane = AudioSetupPane(backend, str(config_file))
    try:
        backend.load.reset_mock()
        error_controls = pane.detector_controls["retry_check_loopback_reference"].parentWidget()
        assert error_controls.objectName() == "CaptureErrorControls"
        assert error_controls.parentWidget() is pane.wasapi.parentWidget()
        assert error_controls.isAncestorOf(pane.max_retries)
        assert error_controls.isAncestorOf(pane.stop_on_capture_failure)
        assert pane.pre_sil.parentWidget() is pane.post_sil.parentWidget()
        assert "retry_check_stream_health" not in pane.detector_controls
        assert not hasattr(pane, 'retry_psr')
        assert not hasattr(pane, 'retry_thd')
        schema_keys = {entry[0] for entry in EDITABLE_SCHEMA['sweep']}
        assert obsolete_keys.isdisjoint(schema_keys)
        for detector in DEFAULT_DETECTORS:
            control = pane.detector_controls[detector.enabled_key]
            assert control.isChecked() == detector.default_enabled
            control.setChecked(True)
            before = backend.load.call_count
            control.setChecked(False)
            assert backend.load.call_count == before + 1
            assert loaded[-1].cap[detector.enabled_key] is False
        saved = configparser.ConfigParser()
        saved.read(config_file)
        assert obsolete_keys.isdisjoint(saved.options('sweep'))
        assert saved.getboolean('audio', 'retry_check_loopback_reference') is False
        assert obsolete_keys.isdisjoint(loaded[-1].cap)
        pane.max_retries.setValue(6)
        pane.max_retries.editingFinished.emit()
        assert loaded[-1].cap['max_capture_retries'] == 6
        assert not pane.stop_on_capture_failure.isChecked()
        pane.stop_on_capture_failure.setChecked(True)
        assert loaded[-1].cap['stop_on_capture_failure'] is True
    finally:
        pane.auto_apply_timer.stop()
        pane.cal_timer.stop()
        pane.deleteLater()
    reopened = AudioSetupPane(backend, str(config_file))
    try:
        assert all(not control.isChecked() for control in reopened.detector_controls.values())
        assert not hasattr(reopened, 'retry_psr')
        assert not hasattr(reopened, 'retry_thd')
        assert reopened.max_retries.value() == 6
        assert reopened.stop_on_capture_failure.isChecked()
    finally:
        reopened.auto_apply_timer.stop()
        reopened.cal_timer.stop()
        reopened.deleteLater()


def test_pyside_double_spin_box_accepts_dot_and_comma_regardless_locale():
    _app()
    original_locale = QLocale()
    QLocale.setDefault(QLocale(QLocale.Language.Dutch, QLocale.Country.Netherlands))
    spin = QDoubleSpinBox()
    try:
        spin.setRange(-200.0, 200.0)
        spin.setDecimals(2)

        assert spin.valueFromText("1.25") == 1.25
        assert spin.valueFromText("1,25") == 1.25
        assert spin.textFromValue(1.25) == "1.25"
        spin.lineEdit().setText("1,25")
        spin.lineEdit().textEdited.emit("1,25")
        assert spin.lineEdit().text() == "1.25"
    finally:
        QLocale.setDefault(original_locale)
        spin.deleteLater()


def test_plain_audio_combos_use_content_sizing_without_custom_popup(tmp_path, monkeypatch):
    _app()
    config_file = tmp_path / "config.ini"
    config_file.write_text(
        "[audio]\n"
        "in_dev = 1\n"
        "out_dev = 2\n"
        "in_ch_mic = 0\n"
        "in_ch_loop = 1\n"
        "out_ch_spkr = 0\n"
        "out_ch_ref = 1\n"
        "wasapi_exclusive = False\n"
        "in_dev_hostapi = ASIO\n"
        "out_dev_hostapi = ASIO\n"
        "[sweep]\n"
        "sweep_level_dbfs = -20.0\n"
        "sweep_dur_s = 1.0\n"
        "num_sweeps = 1\n"
        "protect_hpf_hz = None\n"
        "protect_hpf_order = 1\n"
        "protect_hpf_correction = False\n"
        "protect_hpf_corr_db_cap = 12.0\n"
        "naming_convention = dimitri\n"
        "align_to_first_marker = False\n"
        "pre_sil_ms = 0.0\n"
        "post_sil_ms = 0.0\n"
        "mic_tail_taper_ms = 0.0\n"
        "debug_saves = False\n"
        "h2_test_db = None\n"
        "h3_test_db = None\n",
        encoding="utf-8",
    )
    catalog = {
        1: {
            "name": "Input",
            "hostapi": "ASIO",
            "input_channels": [0, 1],
            "output_channels": [],
        },
        2: {
            "name": "Output",
            "hostapi": "ASIO",
            "input_channels": [],
            "output_channels": [0, 1],
        },
    }

    backend = Mock()
    backend.get_audio_devices.return_value = catalog
    backend.get_audio_sample_rates.return_value = [44100, 48000, 96000]

    pane = AudioSetupPane(backend, str(config_file))
    try:
        assert pane.sweep_start.styleSheet() == pane.api_select.styleSheet()
        assert pane.sweep_start.currentData() == 10
        for combo in (pane.api_select, pane.fs, pane.sweep_start):
            style = combo.styleSheet()
            assert "border: 1px solid #bfc8d4" in style
            assert "border-radius: 4px" in style
            assert "QComboBox::drop-down { border: 0; width: 0px; }" in style
            assert combo.sizePolicy().horizontalPolicy() == QSizePolicy.Policy.Fixed
            longest = max(combo.itemText(index) for index in range(combo.count()))
            assert combo.sizeAdjustPolicy() == combo.SizeAdjustPolicy.AdjustToContents
            assert combo.minimumContentsLength() >= len(longest)
            assert combo.width() >= combo.sizeHint().width()
            assert combo.width() < pane.width()

        fs_text = "96000 (recommended)"
        assert pane.fs.itemText(0) == fs_text
        assert pane.fs.currentText() == fs_text
        assert pane.fs.width() >= pane.fs.fontMetrics().horizontalAdvance(fs_text) + 24

        for combo in (
            pane.api_select,
            pane.fs,
            pane.sweep_start,
            pane.in_device,
            pane.out_device,
            pane.in_mic_channel,
            pane.in_loop_channel,
            pane.out_speaker_channel,
            pane.out_ref_channel,
        ):
            assert combo.view().parent() is not combo
            combo.showPopup()
            combo.hidePopup()

        assert pane.hpf.text() == "500.0"
        assert pane.hpf.placeholderText() == ""
    finally:
        pane.cal_timer.stop()
        pane.deleteLater()


def test_audio_pane_saves_comma_decimal_text_fields_as_dot_decimals(tmp_path, monkeypatch):
    _app()
    config_file = tmp_path / "config.ini"
    config_file.write_text(
        "[audio]\n"
        "in_dev = 1\n"
        "out_dev = 2\n"
        "in_ch_mic = 0\n"
        "in_ch_loop = 1\n"
        "out_ch_spkr = 0\n"
        "out_ch_ref = 1\n"
        "fs = 48000\n"
        "wasapi_exclusive = False\n"
        "in_dev_hostapi = ASIO\n"
        "out_dev_hostapi = ASIO\n"
        "[sweep]\n"
        "sweep_level_dbfs = -20.0\n"
        "sweep_dur_s = 1.0\n"
        "num_sweeps = 1\n"
        "protect_hpf_hz = None\n"
        "protect_hpf_order = 1\n"
        "protect_hpf_correction = False\n"
        "protect_hpf_corr_db_cap = 12.0\n"
        "naming_convention = dimitri\n"
        "align_to_first_marker = False\n"
        "pre_sil_ms = 0.0\n"
        "post_sil_ms = 0.0\n"
        "mic_tail_taper_ms = 0.0\n"
        "debug_saves = False\n"
        "h2_test_db = -20.5\n"
        "h3_test_db = None\n",
        encoding="utf-8",
    )
    catalog = {
        1: {"name": "Input", "hostapi": "ASIO", "input_channels": [0, 1], "output_channels": []},
        2: {"name": "Output", "hostapi": "ASIO", "input_channels": [], "output_channels": [0, 1]},
    }

    backend = Mock()
    backend.get_audio_devices.return_value = catalog
    backend.get_audio_sample_rates.return_value = [48000]

    pane = AudioSetupPane(backend, str(config_file))
    try:
        pane.hpf_enable.setChecked(True)
        pane.hpf.setText("600,5")
        assert not hasattr(pane, "h2")
        assert not hasattr(pane, "h3")
        pane.save_audio_setup(notify=False)

        saved = config_file.read_text(encoding="utf-8")
        assert "protect_hpf_hz = 600.5" in saved
        assert "h2_test_db = -20.5" in saved
        assert "h3_test_db = None" in saved
    finally:
        pane.auto_apply_timer.stop()
        pane.cal_timer.stop()
        pane.deleteLater()


def test_audio_spin_edits_save_only_after_editing_finished(tmp_path, monkeypatch):
    _app()
    config_file = tmp_path / "config.ini"
    config_file.write_text(
        "[audio]\n"
        "in_dev = 1\n"
        "out_dev = 2\n"
        "in_ch_mic = 0\n"
        "in_ch_loop = 1\n"
        "out_ch_spkr = 0\n"
        "out_ch_ref = 1\n"
        "fs = 48000\n"
        "wasapi_exclusive = False\n"
        "in_dev_hostapi = ASIO\n"
        "out_dev_hostapi = ASIO\n"
        "[sweep]\n"
        "sweep_level_dbfs = -20.0\n"
        "sweep_dur_s = 1.0\n"
        "num_sweeps = 1\n"
        "protect_hpf_hz = None\n"
        "protect_hpf_order = 1\n"
        "protect_hpf_correction = False\n"
        "protect_hpf_corr_db_cap = 12.0\n"
        "naming_convention = dimitri\n"
        "align_to_first_marker = False\n"
        "pre_sil_ms = 0.0\n"
        "post_sil_ms = 0.0\n"
        "mic_tail_taper_ms = 0.0\n"
        "debug_saves = False\n"
        "h2_test_db = None\n"
        "h3_test_db = None\n",
        encoding="utf-8",
    )
    catalog = {
        1: {"name": "Input", "hostapi": "ASIO", "input_channels": [0, 1], "output_channels": []},
        2: {"name": "Output", "hostapi": "ASIO", "input_channels": [], "output_channels": [0, 1]},
    }

    backend = Mock()
    backend.get_audio_devices.return_value = catalog
    backend.get_audio_sample_rates.return_value = [48000]

    pane = AudioSetupPane(backend, str(config_file))
    try:
        backend.load.reset_mock()
        pane.sweep_dur.setValue(2.0)
        assert "sweep_dur_s = 1.0" in config_file.read_text(encoding="utf-8")
        backend.load.assert_not_called()

        pane.sweep_dur.editingFinished.emit()

        assert "sweep_dur_s = 2.0" in config_file.read_text(encoding="utf-8")
        backend.load.assert_called_once()
    finally:
        pane.auto_apply_timer.stop()
        pane.cal_timer.stop()
        pane.deleteLater()


def test_output_level_spin_arrows_save_without_reload_and_update_running_sine(tmp_path, monkeypatch):
    _app()
    config_file = tmp_path / "config.ini"
    config_file.write_text(
        "[audio]\n"
        "in_dev = 1\n"
        "out_dev = 2\n"
        "in_ch_mic = 0\n"
        "in_ch_loop = 1\n"
        "out_ch_spkr = 0\n"
        "out_ch_ref = 1\n"
        "fs = 48000\n"
        "wasapi_exclusive = False\n"
        "in_dev_hostapi = ASIO\n"
        "out_dev_hostapi = ASIO\n"
        "[sweep]\n"
        "sweep_level_dbfs = -20.0\n"
        "sweep_dur_s = 1.0\n"
        "num_sweeps = 1\n"
        "protect_hpf_hz = None\n"
        "protect_hpf_order = 1\n"
        "protect_hpf_correction = False\n"
        "protect_hpf_corr_db_cap = 12.0\n"
        "naming_convention = dimitri\n"
        "align_to_first_marker = False\n"
        "pre_sil_ms = 0.0\n"
        "post_sil_ms = 0.0\n"
        "mic_tail_taper_ms = 0.0\n"
        "debug_saves = False\n"
        "h2_test_db = None\n"
        "h3_test_db = None\n",
        encoding="utf-8",
    )
    catalog = {
        1: {"name": "Input", "hostapi": "ASIO", "input_channels": [0, 1], "output_channels": []},
        2: {"name": "Output", "hostapi": "ASIO", "input_channels": [], "output_channels": [0, 1]},
    }

    backend = Mock()
    backend.get_audio_devices.return_value = catalog
    backend.get_audio_sample_rates.return_value = [48000]

    pane = AudioSetupPane(backend, str(config_file))
    try:
        backend.load.reset_mock()
        pane.sine_running = True

        assert pane.level.buttonSymbols() == QAbstractSpinBox.ButtonSymbols.UpDownArrows
        assert pane.level.singleStep() == 1.0
        assert pane.level.objectName() == "OutputLevelSpin"
        assert "spin-chevron-up.svg" in pane.level.styleSheet()
        pane.level.stepBy(1)

        assert pane.level.value() == -19.0
        backend.update_sine_level.assert_called_once_with(-19.0)
        backend.load.assert_not_called()
        assert "sweep_level_dbfs = -19.0" in config_file.read_text(encoding="utf-8")
    finally:
        pane.auto_apply_timer.stop()
        pane.cal_timer.stop()
        pane.deleteLater()


def test_audio_pane_prefers_saved_name_and_hostapi_over_stale_id(tmp_path, monkeypatch):
    _app()
    config_file = tmp_path / "config.ini"
    config_file.write_text(
        "[audio]\n"
        "in_dev = 4\n"
        "out_dev = 4\n"
        "in_ch_mic = 0\n"
        "in_ch_loop = 1\n"
        "out_ch_spkr = 0\n"
        "out_ch_ref = 1\n"
        "fs = 48000\n"
        "wasapi_exclusive = False\n"
        "in_dev_name = RME Interface\n"
        "in_dev_hostapi = ASIO\n"
        "out_dev_name = RME Interface\n"
        "out_dev_hostapi = ASIO\n"
        "[sweep]\n"
        "sweep_level_dbfs = -20.0\n"
        "sweep_dur_s = 1.0\n"
        "num_sweeps = 1\n"
        "protect_hpf_hz = None\n"
        "protect_hpf_order = 1\n"
        "protect_hpf_correction = False\n"
        "protect_hpf_corr_db_cap = 12.0\n"
        "naming_convention = dimitri\n"
        "align_to_first_marker = False\n"
        "pre_sil_ms = 0.0\n"
        "post_sil_ms = 0.0\n"
        "mic_tail_taper_ms = 0.0\n"
        "debug_saves = False\n"
        "h2_test_db = None\n"
        "h3_test_db = None\n",
        encoding="utf-8",
    )
    catalog = {
        4: {
            "name": "RME Interface",
            "hostapi": "MME",
            "input_channels": [0, 1],
            "output_channels": [0, 1],
        },
        20: {
            "name": "RME Interface",
            "hostapi": "ASIO",
            "input_channels": [0, 1],
            "output_channels": [0, 1],
        },
    }

    backend = Mock()
    backend.get_audio_devices.return_value = catalog
    backend.get_audio_sample_rates.return_value = [48000]

    pane = AudioSetupPane(backend, str(config_file))
    try:
        assert pane.api_select.currentText() == "ASIO"
        assert pane.selected_device_id("in") == 20
        assert pane.selected_device_id("out") == 20
    finally:
        pane.cal_timer.stop()
        pane.deleteLater()


def test_audio_pane_prompts_when_saved_devices_are_not_found(tmp_path, monkeypatch):
    _app()
    config_file = tmp_path / "config.ini"
    original_config = (
        "[audio]\n"
        "in_dev = 1\n"
        "out_dev = 2\n"
        "in_dev_name = Missing Input\n"
        "in_dev_hostapi = ASIO\n"
        "out_dev_name = Missing Output\n"
        "out_dev_hostapi = ASIO\n"
    )
    config_file.write_text(original_config, encoding="utf-8")
    catalog = {
        1: {
            "name": "Replacement Input",
            "hostapi": "ASIO",
            "input_channels": [0, 1],
            "output_channels": [],
        },
        2: {
            "name": "Replacement Output",
            "hostapi": "ASIO",
            "input_channels": [],
            "output_channels": [0, 1],
        },
    }

    backend = Mock()
    backend.get_audio_devices.return_value = catalog
    backend.get_audio_sample_rates.return_value = [48000]

    pane = AudioSetupPane(backend, str(config_file))
    try:
        assert pane.api_select.placeholderText() == "Select an API"
        assert pane.api_select.currentIndex() == -1
        assert pane.api_select.findText("Select an API") == -1
        assert pane.in_device.placeholderText() == "Select a device"
        assert pane.out_device.placeholderText() == "Select a device"
        assert pane.in_device.currentIndex() == -1
        assert pane.out_device.currentIndex() == -1
        assert pane.in_device.findText("Select a device") == -1
        assert pane.out_device.findText("Select a device") == -1
        assert pane.selected_device_id("in") is None
        assert pane.selected_device_id("out") is None
        assert config_file.read_text(encoding="utf-8") == original_config
        backend.load.assert_not_called()

        pane.api_select.setCurrentIndex(pane.api_select.findText("ASIO"))

        assert pane.in_device.currentIndex() == -1
        assert pane.out_device.currentIndex() == -1
        assert pane.in_device.count() == 1
        assert pane.out_device.count() == 1
        assert pane.in_device.itemData(0) == 1
        assert pane.out_device.itemData(0) == 2
        assert config_file.read_text(encoding="utf-8") == original_config
        backend.load.assert_not_called()

        pane.in_device.setCurrentIndex(0)

        assert config_file.read_text(encoding="utf-8") == original_config
        backend.load.assert_not_called()

        pane.out_device.setCurrentIndex(0)

        content = config_file.read_text(encoding="utf-8")
        assert "in_dev_name = Replacement Input" in content
        assert "out_dev_name = Replacement Output" in content
        backend.load.assert_called_once()
    finally:
        pane.cal_timer.stop()
        pane.deleteLater()


def test_audio_pane_resets_channels_to_first_then_second_on_api_change(tmp_path, monkeypatch):
    _app()
    config_file = tmp_path / "config.ini"
    config_file.write_text(
        "[audio]\n"
        "in_ch_mic = 1\n"
        "in_ch_loop = 0\n"
        "out_ch_spkr = 1\n"
        "out_ch_ref = 0\n"
        "fs = 48000\n"
        "wasapi_exclusive = False\n"
        "in_dev_name = Direct Device\n"
        "in_dev_hostapi = Windows DirectSound\n"
        "out_dev_name = Direct Device\n"
        "out_dev_hostapi = Windows DirectSound\n"
        "[sweep]\n"
        "sweep_level_dbfs = -20.0\n"
        "sweep_dur_s = 1.0\n"
        "num_sweeps = 1\n"
        "protect_hpf_hz = None\n"
        "protect_hpf_order = 1\n"
        "protect_hpf_correction = False\n"
        "protect_hpf_corr_db_cap = 12.0\n"
        "naming_convention = dimitri\n"
        "align_to_first_marker = False\n"
        "pre_sil_ms = 0.0\n"
        "post_sil_ms = 0.0\n"
        "mic_tail_taper_ms = 0.0\n"
        "debug_saves = False\n"
        "h2_test_db = None\n"
        "h3_test_db = None\n",
        encoding="utf-8",
    )
    catalog = {
        4: {
            "name": "Direct Device",
            "hostapi": "Windows DirectSound",
            "input_channels": [0, 1],
            "output_channels": [0, 1],
        },
        5: {
            "name": "ASIO Device",
            "hostapi": "ASIO",
            "input_channels": [0, 1],
            "output_channels": [0, 1],
        },
    }

    backend = Mock()
    backend.get_audio_devices.return_value = catalog
    backend.get_audio_sample_rates.return_value = [48000]

    pane = AudioSetupPane(backend, str(config_file))
    try:
        assert pane.in_mic_channel.currentData() == 1
        assert pane.in_loop_channel.currentData() == 0

        pane._set_combo_data(pane.api_select, "ASIO")
        pane.refresh_devices_for_api()

        assert pane.in_mic_channel.currentData() == 0
        assert pane.in_loop_channel.currentData() == 1
        assert pane.out_speaker_channel.currentData() == 0
        assert pane.out_ref_channel.currentData() == 1
    finally:
        pane.auto_apply_timer.stop()
        pane.cal_timer.stop()
        pane.deleteLater()


@pytest.mark.parametrize("rates, expected", [([48000, 96000], 96000), ([48000], 48000)])
def test_audio_pane_prefers_96khz_when_api_changes(tmp_path, rates, expected):
    _app()
    config_file = tmp_path / "config.ini"
    config_file.write_text(
        "[audio]\n"
        "in_ch_mic = 0\n"
        "in_ch_loop = 1\n"
        "out_ch_spkr = 0\n"
        "out_ch_ref = 1\n"
        "fs = 48000\n"
        "wasapi_exclusive = False\n"
        "in_dev_name = Direct Device\n"
        "in_dev_hostapi = Windows DirectSound\n"
        "out_dev_name = Direct Device\n"
        "out_dev_hostapi = Windows DirectSound\n"
        "[sweep]\n"
        "sweep_level_dbfs = -20.0\n"
        "sweep_dur_s = 1.0\n"
        "num_sweeps = 1\n"
        "protect_hpf_hz = None\n"
        "protect_hpf_order = 1\n"
        "protect_hpf_correction = False\n"
        "protect_hpf_corr_db_cap = 12.0\n"
        "naming_convention = dimitri\n"
        "align_to_first_marker = False\n"
        "pre_sil_ms = 0.0\n"
        "post_sil_ms = 0.0\n"
        "mic_tail_taper_ms = 0.0\n"
        "debug_saves = False\n"
        "h2_test_db = None\n"
        "h3_test_db = None\n",
        encoding="utf-8",
    )
    catalog = {
        4: {
            "name": "Direct Device",
            "hostapi": "Windows DirectSound",
            "input_channels": [0, 1],
            "output_channels": [0, 1],
        },
        5: {
            "name": "ASIO Device",
            "hostapi": "ASIO",
            "input_channels": [0, 1],
            "output_channels": [0, 1],
        },
    }

    backend = Mock()
    backend.get_audio_devices.return_value = catalog
    backend.get_audio_sample_rates.return_value = [48000, 96000]

    pane = AudioSetupPane(backend, str(config_file))
    try:
        assert pane.fs.currentData() == 48000

        backend.get_audio_sample_rates.return_value = rates
        pane._set_combo_data(pane.api_select, "ASIO")
        pane.refresh_devices_for_api()

        assert pane.fs.currentData() == expected
    finally:
        pane.auto_apply_timer.stop()
        pane.cal_timer.stop()
        pane.deleteLater()


def test_disabled_protection_hpf_shows_500hz_default_and_saves_when_enabled(tmp_path, monkeypatch):
    _app()
    config_file = tmp_path / "config.ini"
    config_file.write_text(
        "[audio]\n"
        "in_ch_mic = 0\n"
        "in_ch_loop = 1\n"
        "out_ch_spkr = 0\n"
        "out_ch_ref = 1\n"
        "fs = 48000\n"
        "wasapi_exclusive = False\n"
        "in_dev_name = ASIO Device\n"
        "in_dev_hostapi = ASIO\n"
        "out_dev_name = ASIO Device\n"
        "out_dev_hostapi = ASIO\n"
        "[sweep]\n"
        "sweep_level_dbfs = -20.0\n"
        "sweep_dur_s = 1.0\n"
        "num_sweeps = 1\n"
        "protect_hpf_hz = None\n"
        "protect_hpf_order = 1\n"
        "protect_hpf_correction = False\n"
        "protect_hpf_corr_db_cap = 12.0\n"
        "naming_convention = dimitri\n"
        "align_to_first_marker = False\n"
        "pre_sil_ms = 0.0\n"
        "post_sil_ms = 0.0\n"
        "mic_tail_taper_ms = 0.0\n"
        "debug_saves = False\n"
        "h2_test_db = None\n"
        "h3_test_db = None\n",
        encoding="utf-8",
    )
    catalog = {
        5: {
            "name": "ASIO Device",
            "hostapi": "ASIO",
            "input_channels": [0, 1],
            "output_channels": [0, 1],
        },
    }

    backend = Mock()
    backend.get_audio_devices.return_value = catalog
    backend.get_audio_sample_rates.return_value = [48000]

    pane = AudioSetupPane(backend, str(config_file))
    try:
        assert pane.hpf.text() == "500.0"
        assert not pane.hpf.isEnabled()

        pane.hpf_enable.setChecked(True)

        assert pane.hpf.text() == "500.0"
        assert pane.hpf.isEnabled()
        assert "protect_hpf_hz = 500.0" in config_file.read_text(encoding="utf-8")
    finally:
        pane.auto_apply_timer.stop()
        pane.cal_timer.stop()
        pane.deleteLater()


def test_app_base_font_uses_points_for_combo_popup_compatibility():
    stylesheet = app_stylesheet()

    assert "QWidget {" in stylesheet
    assert "font-size: 10pt;" in stylesheet
    assert "font-size: 13px;" not in stylesheet
    assert "disclosure-closed.svg" in stylesheet
    assert "disclosure-open.svg" in stylesheet
    assert 'QGroupBox::indicator:checked' in stylesheet


def test_checked_disabled_toggle_uses_muted_indicator():
    stylesheet = toggle_style()

    assert "QCheckBox::indicator:checked:disabled" in stylesheet
    assert "toggle-disabled-on.svg" in stylesheet


def test_audio_pane_updates_config_and_project_memory_without_project_json(tmp_path, monkeypatch):
    _app()
    config_file = tmp_path / "config.ini"
    config_file.write_text(
        "[audio]\n"
        "in_dev = 1\n"
        "out_dev = 2\n"
        "in_ch_mic = 0\n"
        "in_ch_loop = 1\n"
        "out_ch_spkr = 0\n"
        "out_ch_ref = 1\n"
        "fs = 48000\n"
        "wasapi_exclusive = False\n"
        "in_dev_hostapi = ASIO\n"
        "out_dev_hostapi = ASIO\n"
        "[sweep]\n"
        "sweep_level_dbfs = -20.0\n"
        "sweep_dur_s = 1.0\n"
        "num_sweeps = 1\n"
        "protect_hpf_hz = None\n"
        "protect_hpf_order = 1\n"
        "protect_hpf_correction = False\n"
        "protect_hpf_corr_db_cap = 12.0\n"
        "naming_convention = dimitri\n"
        "align_to_first_marker = False\n"
        "pre_sil_ms = 0.0\n"
        "post_sil_ms = 0.0\n"
        "mic_tail_taper_ms = 0.0\n"
        "debug_saves = False\n"
        "h2_test_db = None\n"
        "h3_test_db = None\n",
        encoding="utf-8",
    )
    catalog = {
        1: {"name": "Input", "hostapi": "ASIO", "input_channels": [0, 1], "output_channels": []},
        2: {"name": "Output", "hostapi": "ASIO", "input_channels": [], "output_channels": [0, 1]},
    }

    backend = Mock()
    backend.get_audio_devices.return_value = catalog
    backend.get_audio_sample_rates.return_value = [48000]
    monkeypatch.setattr(QMessageBox, "information", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *args, **kwargs: QMessageBox.StandardButton.Cancel,
    )

    session_dir = tmp_path / "session"
    project.set_project_dir(session_dir, str(config_file))
    pane = AudioSetupPane(backend, str(config_file))
    try:
        pane.loopback_correction.setChecked(False)
        assert "loopback_correction = False" in config_file.read_text(encoding="utf-8")
        pane.post_sil.setValue(350.0)
        pane.post_sil.editingFinished.emit()
        assert "post_sil_ms = 350.0" in config_file.read_text(encoding="utf-8")
        pane.level.setValue(-12.0)
        pane.sweep_dur.setValue(2.5)
        pane.held_cal_level_dbfs = -27.5
        pane.spl_reading.setValue(82.0)
        pane.spl_offset.setValue(109.75)
        pane.save_spl_calibration()

        data = project.get_project_data()
        assert data["sweep_settings"]["sweep_dur_s"] == "2.5"
        assert data["sweep_settings"]["loopback_correction"] == "False"
        assert data["sweep_settings"]["post_sil_ms"] == "350.0"
        assert "sweep_level_dbfs" not in data["sweep_settings"]
        assert "stage5_vars" not in data
        assert project.get_system_calibration(str(config_file)) == {
            "frd_db_offset": 109.75,
            "spl_db": 82.0,
            "reference_input_rms_dbfs": -27.5,
            "spl_meter_weighting": "C",
            "input_calibration_method": "spl_meter",
        }
        assert not list(session_dir.glob("*_project.json"))
        content = config_file.read_text(encoding="utf-8")
        assert "sweep_level_dbfs = -12.0" in content
        assert "post_sil_ms = 350.0" in content
        assert "in_dev = 1" in content
        assert "out_dev = 2" in content
    finally:
        pane.auto_apply_timer.stop()
        pane.cal_timer.stop()
        pane.deleteLater()


def test_audio_auto_apply_does_not_overwrite_saved_calibration(tmp_path, monkeypatch):
    _app()
    config_file = tmp_path / "config.ini"
    config_file.write_text(
        "[audio]\n"
        "in_dev = 1\n"
        "out_dev = 2\n"
        "in_ch_mic = 0\n"
        "in_ch_loop = 1\n"
        "out_ch_spkr = 0\n"
        "out_ch_ref = 1\n"
        "fs = 48000\n"
        "wasapi_exclusive = False\n"
        "in_dev_hostapi = ASIO\n"
        "out_dev_hostapi = ASIO\n"
        "[sweep]\n"
        "sweep_level_dbfs = -20.0\n"
        "sweep_dur_s = 1.0\n"
        "num_sweeps = 1\n"
        "protect_hpf_hz = None\n"
        "protect_hpf_order = 1\n"
        "protect_hpf_correction = False\n"
        "protect_hpf_corr_db_cap = 12.0\n"
        "naming_convention = dimitri\n"
        "align_to_first_marker = False\n"
        "pre_sil_ms = 0.0\n"
        "post_sil_ms = 0.0\n"
        "mic_tail_taper_ms = 0.0\n"
        "debug_saves = False\n"
        "h2_test_db = None\n"
        "h3_test_db = None\n",
        encoding="utf-8",
    )
    catalog = {
        1: {"name": "Input", "hostapi": "ASIO", "input_channels": [0, 1], "output_channels": []},
        2: {"name": "Output", "hostapi": "ASIO", "input_channels": [], "output_channels": [0, 1]},
    }

    backend = Mock()
    backend.get_audio_devices.return_value = catalog
    backend.get_audio_sample_rates.return_value = [48000]

    project.set_project_dir(tmp_path / "session", str(config_file))
    project.update_spl_calibration(
        {
            "frd_db_offset": 100.0,
            "spl_db": 80.0,
            "reference_input_rms_dbfs": -20.0,
        }
    )
    pane = AudioSetupPane(backend, str(config_file))
    try:
        pane.held_cal_level_dbfs = -30.0
        pane.spl_reading.setValue(90.0)
        pane.spl_offset.setValue(120.0)
        pane.save_audio_setup(notify=False)

        assert project.get_project_data()["stage5_vars"] == {
            "frd_db_offset": 100.0,
            "spl_db": 80.0,
            "reference_input_rms_dbfs": -20.0,
        }
    finally:
        pane.auto_apply_timer.stop()
        pane.cal_timer.stop()
        pane.deleteLater()


def test_audio_pane_loads_saved_calibration_fields_without_live_mic_level(tmp_path, monkeypatch):
    _app()
    config_file = tmp_path / "config.ini"
    config_file.write_text(
        "[audio]\n"
        "in_dev = 1\n"
        "out_dev = 2\n"
        "in_ch_mic = 0\n"
        "in_ch_loop = 1\n"
        "out_ch_spkr = 0\n"
        "out_ch_ref = 1\n"
        "fs = 48000\n"
        "wasapi_exclusive = False\n"
        "in_dev_hostapi = ASIO\n"
        "out_dev_hostapi = ASIO\n"
        "[sweep]\n"
        "sweep_level_dbfs = -20.0\n"
        "sweep_dur_s = 1.0\n"
        "num_sweeps = 1\n"
        "protect_hpf_hz = None\n"
        "protect_hpf_order = 1\n"
        "protect_hpf_correction = False\n"
        "protect_hpf_corr_db_cap = 12.0\n"
        "naming_convention = dimitri\n"
        "align_to_first_marker = False\n"
        "pre_sil_ms = 0.0\n"
        "post_sil_ms = 0.0\n"
        "mic_tail_taper_ms = 0.0\n"
        "debug_saves = False\n"
        "h2_test_db = None\n"
        "h3_test_db = None\n",
        encoding="utf-8",
    )
    catalog = {
        1: {"name": "Input", "hostapi": "ASIO", "input_channels": [0, 1], "output_channels": []},
        2: {"name": "Output", "hostapi": "ASIO", "input_channels": [], "output_channels": [0, 1]},
    }

    backend = Mock()
    backend.get_audio_devices.return_value = catalog
    backend.get_audio_sample_rates.return_value = [48000]

    project.set_project_dir(tmp_path / "session", str(config_file))
    project.update_system_calibration(
        str(config_file),
        {
            "frd_db_offset": 109.75,
            "spl_db": 82.0,
            "reference_input_rms_dbfs": -27.5,
            "spl_meter_weighting": "A",
            "input_calibration_method": "spl_meter",
        },
        replace_input=True,
    )
    project.update_spl_calibration(
        {
            "frd_db_offset": 120.0,
            "spl_db": 90.0,
            "reference_input_rms_dbfs": -30.0,
            "spl_meter_weighting": "C",
        }
    )

    pane = AudioSetupPane(backend, str(config_file))
    try:
        assert pane.spl_offset.value() == 109.75
        assert pane.spl_reading.value() == 82.0
        assert pane.cal_weighting.currentData() == "a_weighted_inputs"
        assert pane.held_cal_level_dbfs is None
        assert pane.cal_level.text() == "-inf dBFS"
    finally:
        pane.auto_apply_timer.stop()
        pane.cal_timer.stop()
        pane.deleteLater()


def test_spl_calibration_weighting_selector_changes_meter_source_and_label(tmp_path, monkeypatch):
    _app()
    config_file = tmp_path / "config.ini"
    config_file.write_text(
        "[audio]\n"
        "in_dev = 1\n"
        "out_dev = 2\n"
        "in_ch_mic = 0\n"
        "in_ch_loop = 1\n"
        "out_ch_spkr = 0\n"
        "out_ch_ref = 1\n"
        "fs = 48000\n"
        "wasapi_exclusive = False\n"
        "in_dev_hostapi = ASIO\n"
        "out_dev_hostapi = ASIO\n"
        "[sweep]\n"
        "sweep_level_dbfs = -20.0\n"
        "sweep_dur_s = 1.0\n"
        "num_sweeps = 1\n"
        "protect_hpf_hz = None\n"
        "protect_hpf_order = 1\n"
        "protect_hpf_correction = False\n"
        "protect_hpf_corr_db_cap = 12.0\n"
        "naming_convention = dimitri\n"
        "align_to_first_marker = False\n"
        "pre_sil_ms = 0.0\n"
        "post_sil_ms = 0.0\n"
        "mic_tail_taper_ms = 0.0\n"
        "debug_saves = False\n"
        "h2_test_db = None\n"
        "h3_test_db = None\n",
        encoding="utf-8",
    )
    catalog = {
        1: {"name": "Input", "hostapi": "ASIO", "input_channels": [0, 1], "output_channels": []},
        2: {"name": "Output", "hostapi": "ASIO", "input_channels": [], "output_channels": [0, 1]},
    }
    meter_state = {
        "active": True,
        "inputs": [{"peak_dbfs": -90.0, "rms_dbfs": -95.0}, {"peak_dbfs": -12.0, "rms_dbfs": -15.0}],
        "a_weighted_inputs": [{"peak_dbfs": -90.0, "rms_dbfs": -95.0}, {"peak_dbfs": -22.0, "rms_dbfs": -25.0}],
        "c_weighted_inputs": [{"peak_dbfs": -90.0, "rms_dbfs": -95.0}, {"peak_dbfs": -17.0, "rms_dbfs": -20.0}],
    }

    backend = Mock()
    backend.get_audio_devices.return_value = catalog
    backend.get_audio_sample_rates.return_value = [48000]
    monkeypatch.setattr("harmonic_drive_qt.audio_setup_pane.get_audio_meter_state", lambda: meter_state)

    project.set_project_dir(tmp_path / "session", str(config_file))
    pane = AudioSetupPane(backend, str(config_file))
    try:
        assert pane.cal_weighting.currentData() == "c_weighted_inputs"
        for _ in range(5):
            pane.refresh_cal_meter()
        assert pane.cal_label.text() == "Mic RMS\ndBFS(C)"
        assert pane.held_cal_level_dbfs == -20.0
        assert pane.cal_level.text() == "-20.0 dBFS"
        assert "stage5_vars" not in project.get_project_data()

        pane._set_combo_data(pane.cal_weighting, "a_weighted_inputs")
        for _ in range(5):
            pane.refresh_cal_meter()
        assert pane.cal_label.text() == "Mic RMS\ndBFS(A)"
        assert pane.held_cal_level_dbfs == -25.0
        assert pane.cal_level.text() == "-25.0 dBFS"
        assert "stage5_vars" not in project.get_project_data()

        pane._set_combo_data(pane.cal_weighting, "inputs")
        for _ in range(5):
            pane.refresh_cal_meter()
        assert pane.cal_label.text() == "Mic RMS\ndBFS Unweighted"
        assert pane.held_cal_level_dbfs == -15.0
        assert pane.cal_level.text() == "-15.0 dBFS"
        assert "stage5_vars" not in project.get_project_data()
        assert pane.spl_reading.width() < 100
        assert pane.spl_offset.width() < 100

        assert any("frequency_weighting.png" in label.toolTip() for label in pane.findChildren(QLabel))
    finally:
        pane.auto_apply_timer.stop()
        pane.cal_timer.stop()
        pane.deleteLater()


def test_save_spl_calibration_can_create_missing_project_json_after_prompt(tmp_path, monkeypatch):
    _app()
    config_file = tmp_path / "config.ini"
    config_file.write_text(
        "[audio]\n"
        "in_dev = 1\n"
        "out_dev = 2\n"
        "in_ch_mic = 0\n"
        "in_ch_loop = 1\n"
        "out_ch_spkr = 0\n"
        "out_ch_ref = 1\n"
        "fs = 48000\n"
        "wasapi_exclusive = False\n"
        "in_dev_hostapi = ASIO\n"
        "out_dev_hostapi = ASIO\n"
        "[sweep]\n"
        "sweep_level_dbfs = -20.0\n"
        "sweep_dur_s = 1.0\n"
        "num_sweeps = 1\n"
        "protect_hpf_hz = None\n"
        "protect_hpf_order = 1\n"
        "protect_hpf_correction = False\n"
        "protect_hpf_corr_db_cap = 12.0\n"
        "naming_convention = dimitri\n"
        "align_to_first_marker = False\n"
        "pre_sil_ms = 0.0\n"
        "post_sil_ms = 0.0\n"
        "mic_tail_taper_ms = 0.0\n"
        "debug_saves = False\n"
        "h2_test_db = None\n"
        "h3_test_db = None\n",
        encoding="utf-8",
    )
    catalog = {
        1: {"name": "Input", "hostapi": "ASIO", "input_channels": [0, 1], "output_channels": []},
        2: {"name": "Output", "hostapi": "ASIO", "input_channels": [], "output_channels": [0, 1]},
    }

    backend = Mock()
    backend.get_audio_devices.return_value = catalog
    backend.get_audio_sample_rates.return_value = [48000]
    monkeypatch.setattr(QMessageBox, "information", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *args, **kwargs: QMessageBox.StandardButton.Save,
    )

    session_dir = tmp_path / "session"
    project.set_project_dir(session_dir, str(config_file))
    project.set_project_name("Speaker A")
    project.update_grid_vars({"output_filename": "Speaker_A_grid.csv"})
    pane = AudioSetupPane(backend, str(config_file))
    try:
        pane.sweep_dur.setValue(2.5)
        pane.held_cal_level_dbfs = -27.5
        pane.spl_reading.setValue(82.0)
        pane.spl_offset.setValue(109.75)
        pane.save_spl_calibration()

        assert not (session_dir / "Speaker_A_project.json").exists()
        assert project.get_system_calibration(str(config_file)) == {
            "frd_db_offset": 109.75,
            "spl_db": 82.0,
            "reference_input_rms_dbfs": -27.5,
            "spl_meter_weighting": "C",
            "input_calibration_method": "spl_meter",
        }
    finally:
        pane.auto_apply_timer.stop()
        pane.cal_timer.stop()
        pane.deleteLater()


def test_voltage_calibration_can_save_output_only_then_input_spl(tmp_path, monkeypatch):
    _app()
    config_file = tmp_path / "config.ini"
    config_file.write_text(
        "[audio]\n"
        "in_dev = 1\n"
        "out_dev = 2\n"
        "in_ch_mic = 1\n"
        "in_ch_loop = 0\n"
        "out_ch_spkr = 0\n"
        "out_ch_ref = 1\n"
        "fs = 48000\n"
        "wasapi_exclusive = False\n"
        "in_dev_hostapi = ASIO\n"
        "out_dev_hostapi = ASIO\n"
        "[sweep]\n"
        "sweep_level_dbfs = -20.0\n"
        "sweep_dur_s = 1.0\n"
        "num_sweeps = 1\n"
        "protect_hpf_hz = None\n"
        "protect_hpf_order = 1\n"
        "protect_hpf_correction = False\n"
        "protect_hpf_corr_db_cap = 12.0\n"
        "naming_convention = dimitri\n"
        "align_to_first_marker = False\n"
        "pre_sil_ms = 0.0\n"
        "post_sil_ms = 0.0\n"
        "mic_tail_taper_ms = 0.0\n"
        "debug_saves = False\n"
        "h2_test_db = None\n"
        "h3_test_db = None\n",
        encoding="utf-8",
    )
    catalog = {
        1: {"name": "Input", "hostapi": "ASIO", "input_channels": [0, 1], "output_channels": []},
        2: {"name": "Output", "hostapi": "ASIO", "input_channels": [], "output_channels": [0, 1]},
    }
    meter_state = {
        "active": True,
        "inputs": [{"peak_dbfs": -90.0, "rms_dbfs": -95.0}, {"peak_dbfs": -12.0, "rms_dbfs": -30.0}],
        "c_weighted_inputs": [{"peak_dbfs": -90.0, "rms_dbfs": -95.0}, {"peak_dbfs": -12.0, "rms_dbfs": -30.0}],
    }

    backend = Mock()
    backend.get_audio_devices.return_value = catalog
    backend.get_audio_sample_rates.return_value = [48000]
    monkeypatch.setattr("harmonic_drive_qt.audio_setup_pane.get_audio_meter_state", lambda: meter_state)
    monkeypatch.setattr(QMessageBox, "information", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *args, **kwargs: QMessageBox.StandardButton.Save,
    )

    session_dir = tmp_path / "session"
    project.set_project_dir(session_dir, str(config_file))
    project.set_project_name("Voltage Speaker")
    pane = AudioSetupPane(backend, str(config_file))
    try:
        assert not any("Measured output" in group.toolTip() for group in pane.findChildren(QGroupBox))
        assert any(
            label.text() == "?" and "Measured output" in label.toolTip()
            for label in pane.findChildren(QLabel)
        )
        assert pane.voltage_input_label.text() == "Input RMS\ndBFS"
        assert "#831843" in pane.voltage_input_label.styleSheet()

        pane.level.setValue(-20.0)
        assert pane.voltage_output_vrms._unit_label.text() == "mVrms"
        pane.voltage_output_vrms.setValue(250)
        next(group for group in pane.findChildren(QGroupBox) if group.title() == "Calibration").setChecked(True)
        for _ in range(2):
            pane.voltage_amp_gain._unit_label.click()
            assert not pane.voltage_amp_gain.text().strip()
        pane.voltage_amp_gain._unit_label.click()
        pane.save_output_voltage_calibration()

        data = project.get_system_calibration(str(config_file))
        assert data["output_voltage_calibration"] == {
            "output_level_dbfs": -20.0,
            "output_vrms": 0.25,
        }
        assert "voltage_calibration" not in data
        assert "250 mVrms interface output" in pane.sweep_level_voltage.text()
        assert "speaker input" not in pane.sweep_level_voltage.text()

        pane.level.setValue(-10.0)
        assert pane.sweep_level_voltage.text() == "791 mVrms interface output"

        pane.level.setValue(-20.0)
        pane.voltage_amp_gain.setValue(26.0)
        pane.save_output_voltage_calibration()
        pane.level.setValue(-10.0)
        assert pane.sweep_level_voltage.text() == (
            "791 mVrms interface output / 15.77 Vrms speaker input"
        )
        pane.level.setValue(-20.0)

        next(group for group in pane.findChildren(QGroupBox) if group.title() == "Calibration").setChecked(True)
        pane.voltage_output_vrms._unit_label.click()
        assert pane.voltage_output_vrms.value() == 0.25
        pane.voltage_amp_gain._unit_label.click()
        assert pane.voltage_amp_gain.value() == pytest.approx(10 ** (26 / 20))
        pane.voltage_amp_gain._unit_label.click()
        pane.voltage_amp_gain.setValue(2.5)
        pane.save_output_voltage_calibration()
        saved = project.get_system_calibration(str(config_file))["output_voltage_calibration"]
        assert saved["amplifier_gain_db"] == pytest.approx(20)
        assert saved["output_vrms"] == 0.25
        pane.sweep_level_voltage.click()
        assert "0.25 Vrms interface output" in pane.sweep_level_voltage.text()
        pane.sweep_level_voltage.click()
        assert pane.sweep_level_voltage.text() == "250 mVrms interface output / 2.50 Vrms speaker input"
        pane.voltage_amp_gain._unit_label.click()
        pane.voltage_amp_gain.setValue(26.0)

        for _ in range(5):
            pane.refresh_cal_meter()
        pane.mic_sensitivity.setValue(12.5)
        pane.save_voltage_spl_calibration()

        data = project.get_system_calibration(str(config_file))
        assert data["output_voltage_calibration"]["amplifier_gain_db"] == 26.0
        assert data["voltage_calibration"] == {
            "microphone_sensitivity_mv_pa": 12.5,
            "reference_input_rms_dbfs": -30.0,
            "reference_input_vrms": 0.25,
        }
        assert data["spl_meter_weighting"] == "Unweighted"
        assert data["frd_db_offset"] == 150.02
        assert pane.cal_weighting.currentData() == "inputs"
        assert not (session_dir / "Voltage_Speaker_project.json").exists()
    finally:
        pane.auto_apply_timer.stop()
        pane.cal_timer.stop()
        pane.deleteLater()
