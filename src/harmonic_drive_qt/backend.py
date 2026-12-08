"""Backend adapter for the native Qt prototype.

The goal is to keep the Qt UI decoupled from any web UI framework while reusing
the existing scanner, NFS, project, and audio code.
"""

from __future__ import annotations

import ctypes
import queue
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from loguru import logger

from nfs import NearFieldScannerFactory, ScannerFactory
from nfs.audio_factory import AudioFactory
from nfs.audio_process import get_audio_process, shutdown_audio_process
from nfs.logging_config import setup_logging
from nfs.motion_manager import SafetyConfigurationError

from .qt_compat import QObject, QRunnable, Signal, Slot


DUT_VOLUME_REQUIRED = "Enter the DUT Volume in Grid Generation & Planning before capturing measurements."


def is_audio_setup_error(message: str) -> bool:
    text = str(message).casefold()
    return any(
        marker in text
        for marker in (
            "open audio setup",
            "audio setup",
            "audio device",
            "audio api",
            "host api",
            "input device",
            "output device",
        )
    )


def format_scanner_error(exc: Exception) -> str:
    text = str(exc)
    match = re.search(r"port '([^']+)'", text, re.IGNORECASE)
    if match:
        return (
            f"Scanner connection failed on {match.group(1)}. "
            "Check the port and controller connection."
        )
    if "No GRBL response" in text:
        return "Scanner not responding on the selected port. Check the port and controller type."
    return f"Scanner unavailable: {exc}"


def format_nfs_error(exc: Exception) -> str:
    text = str(exc)
    if is_audio_setup_error(text):
        return f"Audio setup needs attention: {text}"
    return f"Near Field Scanner unavailable: {text}"


def format_measurement_error(exc: Exception | str) -> dict[str, str]:
    """Format a measurement execution error into structured user-friendly feedback."""
    msg = str(exc)
    exc_type = exc.__class__.__name__ if isinstance(exc, Exception) else ""
    if "no-fly zone" in msg.lower() or "unsafemeasurementpoint" in exc_type.lower():
        pos_match = re.search(r"Measurement point \(([^)]+)\)", msg)
        pos_text = pos_match.group(1) if pos_match else "A measurement point"
        return {
            "title": "Safety Alert: Point Inside DUT Properties (No-Fly Zone)",
            "summary": (
                f"Measurement scan aborted to prevent a physical collision:\n"
                f"{pos_text} is located inside the configured DUT Properties / No-Fly Zone."
            ),
            "details": (
                "What happened:\n"
                f"• {msg}\n\n"
                "Why this is protected:\n"
                "• The scanner automatically enforces a safety keep-out zone around your loudspeaker (DUT) "
                "to prevent the microphone or arm from colliding with the device under test.\n\n"
                "How to fix:\n"
                "1. Adjust DUT Properties: Check the 'DUT Properties' section and adjust Top & Bot waypoints (Radius, Height) "
                "so the boundary closely matches the actual speaker dimensions.\n"
                "2. Regenerate Grid: In 'Grid Generation & Planning', generate or load measurement points with radii "
                "and heights that remain outside the DUT Properties boundaries."
            ),
            "how_to_fix": (
                "1. Check and adjust Top/Bot waypoints in the 'DUT Properties' section.\n"
                "2. Regenerate your grid points in 'Grid Generation & Planning' to stay outside the DUT Properties."
            ),
        }
    return {
        "title": "Measurement Set Failed",
        "summary": f"An error occurred during the measurement set: {msg}",
        "details": msg,
        "how_to_fix": "Review the system log (logs/Scanner.log) and check hardware and audio connections.",
    }


class BackendManager:
    """Owns scanner/audio objects and exposes thread-safe UI operations."""

    def __init__(self, config_file: str = "config.ini") -> None:
        self.config_file = config_file
        self.scanner = None
        self.nfs = None
        self.audio = None
        self.sine_audio = None
        self.load_warning: str | None = None
        self.preview_ir: dict[str, Any] | None = None
        self.project_dir = self._initial_project_dir()
        self._worker_lock = threading.Lock()
        self._measurement_thread: threading.Thread | None = None
        self._progress_callback: Callable[[dict[str, Any]], None] | None = None
        self._detector_callback = None
        self._recapture_points = None
        self._audio_queue: queue.Queue = queue.Queue()
        self._audio_thread = threading.Thread(
            target=self._audio_worker,
            daemon=True,
            name="qt-audio-worker",
        )
        self._audio_thread.start()

    def _initial_project_dir(self) -> Path:
        try:
            from . import project

            return project.get_project_dir()
        except Exception:
            return Path.cwd()

    def _audio_worker(self) -> None:
        com_owned = False
        try:
            if sys.platform == "win32":
                result = ctypes.windll.ole32.CoInitializeEx(None, 2) & 0xFFFFFFFF
                # S_OK and S_FALSE both acquire a reference. A different
                # existing apartment does not give us a reference to release.
                com_owned = result in (0, 1)
                if result not in (0, 1, 0x80010106):
                    raise RuntimeError(f"COM initialization failed: 0x{result:08X}")
                logger.info("Qt audio worker COM ready (0x{:08X}).", result)
        except Exception as exc:
            logger.warning(f"Qt audio worker COM initialization failed: {exc}")

        while True:
            item = self._audio_queue.get()
            if item is None:
                self._audio_queue.task_done()
                break
            func, args, kwargs, done_event, result_holder = item
            try:
                result_holder["result"] = func(*args, **kwargs)
            except Exception as exc:
                result_holder["error"] = exc
                logger.exception("Qt audio worker failed")
            finally:
                done_event.set()
                self._audio_queue.task_done()

        try:
            if com_owned:
                ctypes.windll.ole32.CoUninitialize()
        except Exception:
            pass

    def _run_audio(self, func: Callable, *args, **kwargs):
        # Nested audio operations must not enqueue work and wait on themselves.
        if threading.current_thread() is self._audio_thread:
            return func(*args, **kwargs)
        if not self._audio_thread.is_alive():
            raise RuntimeError("Audio worker has stopped")
        done_event = threading.Event()
        result_holder: dict[str, Any] = {}
        self._audio_queue.put((func, args, kwargs, done_event, result_holder))
        done_event.wait()
        if "error" in result_holder:
            raise result_holder["error"]
        return result_holder.get("result")

    def get_audio_devices(self) -> dict:
        return self._run_audio(get_audio_process().get_devices_and_channels)

    def get_audio_sample_rates(self, input_device_id, output_device_id) -> list[int]:
        return self._run_audio(
            get_audio_process().get_supported_sample_rates, input_device_id, output_device_id)

    def load(self, status: Callable[[str], None] | None = None) -> None:
        # Keep object creation, stream use and cleanup on one owning thread.
        if threading.current_thread() is not self._audio_thread:
            return self._run_audio(self.load, status)
        def set_status(message: str) -> None:
            logger.info(message)
            if status is not None:
                status(message)

        # Close any active stream on its owner before discarding audio objects.
        self.stop_sine()
        set_status("(Re)loading configuration")
        setup_logging(self.config_file, force=True)
        set_status("Connecting to GRBL")
        self.load_warning = None
        self.scanner = None
        self.nfs = None
        try:
            self.scanner = ScannerFactory.create(self.config_file)
        except Exception as exc:
            self.load_warning = format_scanner_error(exc)
            logger.error("{}: {}", self.load_warning, exc)
            set_status("Scanner unavailable; continuing without motion hardware")

        if self.scanner is not None:
            self.reload_nfs()

    def reload_nfs(self) -> None:
        """(Re)instantiate NearFieldScanner using the current scanner and config_file."""
        if self._measurement_thread is not None and self._measurement_thread.is_alive():
            raise RuntimeError("Cannot replace the audio backend during a measurement set")
        if threading.current_thread() is not self._audio_thread:
            return self._run_audio(self.reload_nfs)
        self.stop_sine()
        self.audio = None
        self.sine_audio = None
        if self.scanner is None:
            return
        self.nfs = None
        try:
            self.nfs = NearFieldScannerFactory.create(self.scanner, self.config_file)
            if self.project_dir is not None and hasattr(self.nfs, "set_project_directory"):
                self.nfs.set_project_directory(self.project_dir)
            self.load_warning = None
        except Exception as exc:
            if (
                isinstance(exc, SafetyConfigurationError)
                and str(exc).startswith("Missing required safety parameter ")
                and "in section [dut_volume]." in str(exc)
            ):
                self.load_warning = DUT_VOLUME_REQUIRED
                logger.info(DUT_VOLUME_REQUIRED)
            else:
                self.load_warning = format_nfs_error(exc)
                logger.warning("{}", self.load_warning)

        if self.project_dir is not None:
            self.set_project_dir(self.project_dir)

    def set_project_dir(self, path: str | Path) -> None:
        resolved = Path(path).expanduser().resolve()
        if resolved != self.project_dir:
            self._recapture_points = None
        self.project_dir = resolved
        self.project_dir.mkdir(parents=True, exist_ok=True)
        self.clear_preview_ir()
        if self.nfs is not None and hasattr(self.nfs, "set_project_directory"):
            self.nfs.set_project_directory(self.project_dir)

    def get_position(self):
        if self.scanner is None:
            return None
        return self.scanner.get_position()

    def get_machine_position(self):
        if self.scanner is None:
            return None
        getter = getattr(self.scanner, "get_machine_position", None)
        return getter() if callable(getter) else None

    def get_state(self):
        if self.scanner is None:
            return None
        return self.scanner.get_state()

    def is_homed(self) -> bool:
        if self.scanner is None:
            return False
        return self.scanner.is_homed()

    def is_scanner_loaded(self) -> bool:
        """Return whether the scanner has been successfully loaded."""
        return self.scanner is not None

    def jog(self, method_name: str, value: float) -> None:
        if self.scanner is None:
            raise RuntimeError(self.load_warning or "Scanner is not loaded")
        getattr(self.scanner, method_name)(value)

    def scanner_command(self, method_name: str) -> None:
        if self.scanner is None:
            raise RuntimeError(self.load_warning or "Scanner is not loaded")
        getattr(self.scanner, method_name)()

    def set_as_zero(self) -> None:
        if self.scanner is None:
            raise RuntimeError(self.load_warning or "Scanner is not loaded")
        self.scanner.set_as_zero()

    def set_speaker_center_above_stool(self, height: float = 0.0) -> None:
        if self.scanner is None:
            raise RuntimeError(self.load_warning or "Scanner is not loaded")
        self.scanner.set_speaker_center_above_stool(height)

    def take_single_measurement(self) -> None:
        # Keep object creation, stream use and cleanup on one owning thread.
        if threading.current_thread() is not self._audio_thread:
            return self._run_audio(self.take_single_measurement)
        if self.nfs is None:
            self.reload_nfs()
        if self.nfs is None:
            raise RuntimeError(self.load_warning or "NFS backend is not loaded")
        self.clear_preview_ir()
        self.stop_sine()
        self._run_audio(self.nfs.take_single_measurement)

    def test_sweep(self):
        # Keep object creation, stream use and cleanup on one owning thread.
        if threading.current_thread() is not self._audio_thread:
            return self._run_audio(self.test_sweep)
        self.stop_sine()
        if hasattr(self.nfs, "test_sweep"):
            result = self._run_audio(self.nfs.test_sweep)
            if isinstance(result, dict):
                self.preview_ir = {**result, "preview_created_at": time.time()}
            return result
        if self.nfs is not None:
            result = self._run_audio(self.nfs.take_single_measurement)
        else:
            if self.audio is None:
                self.audio = AudioFactory.create(self.config_file)
            result = self._run_audio(self.audio.preview_ir)
        if isinstance(result, dict):
            self.preview_ir = {**result, "preview_created_at": time.time()}
        return result

    def get_preview_ir(self) -> dict[str, Any] | None:
        return self.preview_ir

    def clear_preview_ir(self) -> None:
        self.preview_ir = None

    def start_measurement_set(
        self,
        name: str,
        progress_callback: Callable[[dict[str, Any]], None],
        overwrite: bool = False,
        detector_callback=None,
    ) -> None:
        if self.is_measurement_set_running() or (
            self._measurement_thread is not None and self._measurement_thread.is_alive()
        ):
            return
        self._recapture_points = None
        self.reload_nfs()
        if self.nfs is None:
            raise RuntimeError(self.load_warning or "NFS backend is not loaded")
        if self.is_measurement_set_running():
            return
        self.clear_preview_ir()
        self._progress_callback = progress_callback
        self._detector_callback = detector_callback
        self._measurement_thread = threading.Thread(
            target=self._run_measurement_set,
            args=(name, overwrite),
            daemon=True,
            name="qt-measurement-set",
        )
        self._measurement_thread.start()

    def _run_measurement_set(self, name: str, overwrite: bool) -> None:
        try:
            if self.nfs is None:
                raise RuntimeError(self.load_warning or "NFS backend is not loaded")
            self._run_audio(
                self._capture_measurement_set,
                name,
                overwrite,
                self._progress_callback,
            )
        except Exception as exc:
            logger.exception(f"Measurement set failed: {exc}")
            if self._progress_callback is not None:
                err_info = format_measurement_error(exc)
                try:
                    self._progress_callback({
                        "status": "failed",
                        "current": 0,
                        "total": 0,
                        "error": str(exc),
                        "exception": exc,
                        "error_info": err_info,
                    })
                except Exception as cb_exc:
                    logger.warning(f"Failed to emit measurement error progress event: {cb_exc}")

    def _capture_measurement_set(self, name, overwrite, progress_callback) -> None:
        # Closing a continuous tone and starting the scan are one queued task.
        self.stop_sine()
        if self._detector_callback is None:
            self.nfs.take_measurement_set(name, overwrite, progress_callback)
        else:
            self.nfs.take_measurement_set(name, overwrite, progress_callback,
                                          detector_callback=self._detector_callback)

    def start_recapture(self, folder, rows, progress_callback, detector_callback=None):
        """Queue selected points using the live scanner and its normal safety manager."""
        if self.is_measurement_set_running() or (self._measurement_thread and self._measurement_thread.is_alive()):
            raise RuntimeError('A measurement is already running')
        if self.nfs is None:
            self.reload_nfs()
        if self.nfs is None:
            raise RuntimeError(self.load_warning or 'NFS backend is not loaded')
        folder = Path(folder).resolve()
        if folder != (self.nfs._project_dir/'measurement_set').resolve():
            raise ValueError('Review dataset is not the active scanner project')
        from nfs.dataset import capture_settings, locked_project, project_capture_settings
        locked = locked_project(folder.parent)
        if locked and capture_settings(self.config_file) != project_capture_settings(locked[1]):
            raise ValueError("Re-capture requires the settings saved when this measurement started.")
        if locked:
            from .project import calibration_config_values, get_system_calibration, PROJECT_CALIBRATION_KEYS
            calibration = {key: value for key, value in locked[1].get("stage5_vars", {}).items()
                           if key in PROJECT_CALIBRATION_KEYS}
            current = get_system_calibration(self.config_file)
            if calibration_config_values(calibration) != calibration_config_values(current):
                raise ValueError("Re-capture requires the calibration saved in the project.")
            if not (folder / "debug" / "reference.npz").is_file():
                raise ValueError("Restore the dataset reference.npz before re-capturing.")
            self.reload_nfs()
            if self.nfs is None:
                raise RuntimeError(self.load_warning or "Cannot load the locked capture configuration")
        import configparser
        from nfs.datatypes import CylindricalPosition
        from nfs.measurement_points import SelectedMeasurementPoints
        from nfs.measurement_review import coordinates
        from nfs.motion_manager import MotionManagerFactory
        from nfs.review_attempts import reserve_attempts, validate_recapture_settings, load_state, complete_attempt
        config = configparser.ConfigParser(inline_comment_prefixes='#')
        config.read(self.config_file)
        points = SelectedMeasurementPoints([CylindricalPosition(*coordinates(r['filename'].removesuffix('.blacklisted'))[1]) for r in rows])
        manager = MotionManagerFactory.create(self.config_file, config.get('nfs', 'motion_manager'),
                                              self.nfs._scanner, points=points)
        validate_recapture_settings(folder, rows, self.nfs._audio)
        jobs = reserve_attempts(folder, rows)
        if not jobs:
            raise ValueError('No points selected')
        self._recapture_points = [dict(zip(('r', 'phi', 'z'), job['position'])) for job in jobs]
        def progress(event):
            progress_callback(dict(event, recapture=True, points=self._recapture_points))
        def capture():
            self.stop_sine()
            self.nfs.take_measurement_set(progress_callback=progress,
                detector_callback=detector_callback, recapture_jobs=jobs, motion_manager=manager)
        def run():
            failure = None
            try:
                self._run_audio(capture)
            except Exception as error:
                failure = str(error)
                progress_callback(dict(status='failed', error=str(error), current=0, total=len(jobs)))
            finally:
                try:
                    state = load_state(folder)
                    for job in jobs:
                        attempt = next(a for a in state['points'][job['filename']]['attempts']
                                       if a['number'] == job['number'])
                        if not attempt.get('finished_utc'):
                            complete_attempt(folder, job, error=failure or 'Not captured: re-capture batch stopped')
                except Exception as error:
                    logger.exception('Could not finalise re-capture history')
                    progress_callback(dict(status='failed', error=str(error), current=0, total=len(jobs)))
                finally:
                    progress_callback(dict(status='recapture_done', current=0, total=len(jobs)))
        self._measurement_thread = threading.Thread(target=run, daemon=True, name='qt-recapture')
        self._measurement_thread.start()

    def pause_measurement_set(self) -> None:
        if self.nfs is not None and hasattr(self.nfs, "pause_measurement_set"):
            self.nfs.pause_measurement_set()

    def resume_measurement_set(self) -> None:
        if self.nfs is not None and hasattr(self.nfs, "resume_measurement_set"):
            self.nfs.resume_measurement_set()

    def stop_measurement_set(self) -> None:
        if self.nfs is not None and hasattr(self.nfs, "stop_measurement_set"):
            self.nfs.stop_measurement_set()

    def is_measurement_set_running(self) -> bool:
        return bool(
            self.nfs is not None
            and hasattr(self.nfs, "is_measurement_set_running")
            and self.nfs.is_measurement_set_running()
        )

    def is_measurement_set_paused(self) -> bool:
        return bool(
            self.nfs is not None
            and hasattr(self.nfs, "is_measurement_set_paused")
            and self.nfs.is_measurement_set_paused()
        )

    def get_measurement_progress(self) -> dict[str, Any]:
        if self.nfs is None or not hasattr(self.nfs, "get_measurement_progress"):
            return {"status": "ready", "current": 0, "total": 0, "eta_seconds": None, "elapsed_seconds": 0.0}
        event = self.nfs.get_measurement_progress()
        if self._recapture_points is not None:
            event = dict(event, recapture=True, points=self._recapture_points)
        return event

    def get_audio_meter_state(self) -> dict[str, Any]:
        return get_audio_process().get_audio_meter_state()

    def play_sine(self, frequency: float, level: float, duration: Optional[float]) -> None:
        # Keep object creation, stream use and cleanup on one owning thread.
        if threading.current_thread() is not self._audio_thread:
            return self._run_audio(self.play_sine, frequency, level, duration)
        self.stop_sine()
        if self.nfs is not None and hasattr(self.nfs, "play_sine"):
            return self._run_audio(self.nfs.play_sine, frequency, level, duration)
        if self.sine_audio is None:
            self.sine_audio = AudioFactory.create(self.config_file)
        return self._run_audio(self.sine_audio.play_sine, frequency, level, duration)

    def update_sine_level(self, level: float) -> None:
        targets = []
        if self.nfs is not None and hasattr(self.nfs, "update_sine_level"):
            targets.append(self.nfs)
        if self.audio is not None and hasattr(self.audio, "update_sine_level"):
            targets.append(self.audio)
        if self.sine_audio is not None and hasattr(self.sine_audio, "update_sine_level"):
            targets.append(self.sine_audio)
        for target in targets:
            self._run_audio(target.update_sine_level, level)

    def stop_sine(self) -> None:
        # Keep object creation, stream use and cleanup on one owning thread.
        if threading.current_thread() is not self._audio_thread:
            return self._run_audio(self.stop_sine)
        if self.nfs is not None and hasattr(self.nfs, "stop_sine"):
            self._run_audio(self.nfs.stop_sine)
        if self.audio is not None and hasattr(self.audio, "stop_sine"):
            self._run_audio(self.audio.stop_sine)
        if self.sine_audio is not None and hasattr(self.sine_audio, "stop_sine"):
            self._run_audio(self.sine_audio.stop_sine)

    def shutdown(self) -> None:
        if not self._audio_thread.is_alive():
            return
        # Release any preparation/result decision wait before queueing work on
        # the audio thread that is currently waiting for that decision.
        self.stop_measurement_set()
        try:
            self.stop_sine()
        except Exception:
            logger.exception("Could not stop sine audio")
        try:
            if self.nfs is not None and hasattr(self.nfs, "shutdown"):
                self._run_audio(self.nfs.shutdown)
        finally:
            # Stop/close and COM release complete before the worker exits.
            shutdown_audio_process()
            self._audio_queue.put(None)
            if threading.current_thread() is not self._audio_thread:
                self._audio_thread.join(timeout=5.0)


class WorkerSignals(QObject):
    finished = Signal()
    failed = Signal(str)


class Worker(QRunnable):
    """Run blocking backend calls off the Qt UI thread."""

    def __init__(self, func: Callable, *args, **kwargs) -> None:
        super().__init__()
        self.func = func
        self.args = args
        self.kwargs = kwargs
        self.signals = WorkerSignals()

    @Slot()
    def run(self) -> None:
        try:
            self.func(*self.args, **self.kwargs)
        except Exception as exc:
            logger.exception("Qt worker failed")
            self.signals.failed.emit(str(exc))
        else:
            self.signals.finished.emit()


def format_duration(seconds: float | None) -> str:
    if seconds is None:
        return "--"
    seconds = max(0, int(round(seconds)))
    minutes, sec = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {sec:02d}s"
    return f"{sec}s"
