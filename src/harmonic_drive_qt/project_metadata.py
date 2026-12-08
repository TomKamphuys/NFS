"""Read-only presentation of the measurement configuration saved in a project."""
from html import escape

from .project import PROJECT_CALIBRATION_KEYS
from .qt_compat import QColor, QIcon, QPainter, QPen, QPixmap, Qt


def lock_icon():
    pixmap = QPixmap(24, 24)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor("#d89512"))
    pen.setWidthF(1.8)
    painter.setPen(pen)
    painter.drawRoundedRect(5, 10, 14, 11, 2, 2)
    painter.drawArc(8, 3, 8, 10, 0, 180 * 16)
    painter.drawLine(8, 8, 8, 10)
    painter.drawLine(16, 8, 16, 10)
    painter.drawLine(12, 14, 12, 17)
    painter.end()
    return QIcon(pixmap)


SECTIONS = (
    ("audio_settings_used_at_time_of_capture", "Audio settings used at time of capture"),
    ("audio_settings", "Audio settings"),
    ("stage5_vars", "Calibration"),
    ("sweep_settings", "Sweep settings"),
    ("dut_volume", "DUT volume"),
    ("grid_vars", "Measurement grid and reference geometry"),
    ("stage1_vars", "Reflection-free time"),
)

LABELS = {
    "fs": "Sample rate (Hz)",
    "in_dev_name": "Input device", "out_dev_name": "Output device",
    "in_ch_loop": "Loopback input channel", "in_ch_mic": "Microphone input channel",
    "out_ch_ref": "Reference output channel", "out_ch_spkr": "Speaker output channel",
    "sweep_level_dbfs": "Output level (dBFS)", "retry_check_loopback_reference": "Golden loopback enabled",
    "fdw_rft_ms": "Reflection-free time (ms)", "num_sweeps": "Number of sweeps",
    "top_r": "Top radius (mm)", "bot_r": "Bottom radius (mm)",
    "top_phi": "Top angle (degrees)", "bot_phi": "Bottom angle (degrees)",
    "top_z": "Top height (mm)", "bot_z": "Bottom height (mm)",
}


WAYPOINTS = (
    ("DUT top", ("wp_top", "top")),
    ("DUT bottom", ("wp_bot", "bottom", "bot")),
    ("Reference origin", ("wp_ref_origin", "ref_origin")),
    ("Tweeter", ("wp_tw", "tweeter")),
    ("Baffle bottom left", ("wp_baffle_bl",)),
    ("Baffle top left", ("wp_baffle_tl",)),
    ("Baffle top right", ("wp_baffle_tr",)),
)
AXES = (("phi", "\u00b0 Phi"), ("r", " mm R"), ("z", " mm Z"))


def _waypoint_values(settings):
    rows = {}
    for label, prefixes in WAYPOINTS:
        coordinates = []
        for axis, suffix in AXES:
            values = [settings.pop(f"{prefix}_{axis}", None) for prefix in prefixes]
            value = next((value for value in values if value not in ("", None)), None)
            if value is not None:
                coordinates.append(f"{value}{suffix}")
        if coordinates:
            rows[label] = ", ".join(coordinates)
    for index, point in enumerate(settings.pop("user_positions", ()), start=1):
        label = point.get("name") or f"Waypoint {index}"
        rows[f"{index}. {label}" if label in rows else label] = ", ".join(
            f"{point[axis]}{suffix}" for axis, suffix in AXES if point.get(axis) not in ("", None))
    return {**rows, **settings}


def _audio_device_values(settings):
    settings = dict(settings)
    for direction in ("in", "out"):
        name_key = f"{direction}_dev_name"
        name = settings.get(name_key)
        device_id = settings.pop(f"{direction}_dev", None)
        if device_id not in (None, ""):
            settings[name_key] = f"{name} (Device ID {device_id})" if name else f"Device ID {device_id}"
    return settings


def _rows(settings, prefix=""):
    for key, value in settings.items():
        label = prefix + LABELS.get(key, key if "_" not in key and " " in key else key.replace("_", " ").capitalize())
        if isinstance(value, dict):
            yield from _rows(value, label + " / ")
        else:
            if isinstance(value, list):
                value = ", ".join(map(str, value))
            value = {"true": "Yes", "false": "No", "none": "None"}.get(str(value).lower(), str(value))
            yield (f'<tr><td width="45%" style="color:#475569">{escape(label)}</td>'
                   f'<td>{escape(value)}</td></tr>')


def metadata_html(document):
    if document is None:
        return "<h1>Unsaved project</h1><p>Save the project to view its settings here.</p>"
    title = escape(str(document.get("project_name", "Project")))
    status = ("This project is locked to its measurement dataset. These are the settings saved when capture started."
              if document.get("capture_locked") is True else "Unlocked project. These are the last saved settings.")
    parts = [f"<h1>{title}</h1><p>{status}</p>"]
    for key, heading in SECTIONS:
        settings = document.get(key, {})
        if key in {"audio_settings", "audio_settings_used_at_time_of_capture"}:
            settings = _audio_device_values(settings)
        if key == "stage5_vars":
            settings = {k: v for k, v in settings.items() if k in PROJECT_CALIBRATION_KEYS}
        if key == "stage1_vars":
            settings = {k: v for k, v in settings.items() if k == "fdw_rft_ms"}
        if key in {"dut_volume", "grid_vars"}:
            settings = _waypoint_values(dict(settings))
        if not settings:
            continue
        parts.append(f'<h2 style="color:#24527a">{heading}</h2><table width="100%" cellpadding="4">')
        parts.extend(_rows(settings))
        parts.append("</table>")
    return "".join(parts)
