"""Capture settings associated with a measurement dataset."""
import configparser
import json
from pathlib import Path


CAPTURE_ERROR_KEYS = {"max_capture_retries", "stop_on_capture_failure", "retry_check_loopback_reference"}
SYSTEM_SWEEP_KEYS = CAPTURE_ERROR_KEYS | {"sweep_level_dbfs"}


def capture_error_section(config, audio_section, key, sweep_section="sweep"):
    return audio_section if config.has_option(audio_section, key) else sweep_section


CAPTURE_SECTIONS = {
    "sweep": "sweep_settings",
    "dut_volume": "dut_volume",
}


def locked_project(root):
    root = Path(root)
    for path in sorted(root.glob("*_project.json")) + [root / "project.json"]:
        if path.is_file():
            document = json.loads(path.read_text(encoding="utf-8"))
            if document.get("capture_locked") is True:
                return path, document
    return None


def capture_settings(config_file):
    config = configparser.ConfigParser(inline_comment_prefixes=("#", ";"))
    config.read(config_file)
    settings = {section: dict(config[section]) for section in CAPTURE_SECTIONS if section in config}
    return _without_system_sweep_settings(settings, default_start_hz="10")


def project_capture_settings(document):
    settings = {section: document[key] for section, key in CAPTURE_SECTIONS.items() if key in document}
    return _without_system_sweep_settings(settings)


def _without_system_sweep_settings(settings, default_start_hz="1"):
    if "sweep" in settings:
        settings["sweep"] = {key: value for key, value in settings["sweep"].items() if key not in SYSTEM_SWEEP_KEYS}
        settings["sweep"].setdefault("sweep_start_hz", default_start_hz)
    return settings


def measurement_root(folder):
    folder = Path(folder)
    for parent in (folder, *folder.parents):
        if parent.name == "measurement_set":
            return parent
    return None
