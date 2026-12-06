import configparser
import datetime
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from .logging_config import setup_logging, log_version_info
from loguru import logger

from . import loader
from .audio import IAudio
from .audio_factory import AudioFactory
from .datatypes import CylindricalPosition
from .motion_manager import MotionManagerFactory, IMotionManager
from .scanner import Scanner


class NearFieldScanner:
    """
    The NearFieldScanner class is responsible for taking single and multiple
    acoustic measurements using a scanner and an audio interface. It interacts
    with a motion manager to handle positioning for a series of measurements
    and ensures safe and proper operation of the hardware.

    :ivar _scanner: The scanner object used to manage the scanning hardware.
    :type _scanner: Scanner
    :ivar _audio: The audio interface for measurement and signal capture.
    :type _audio: IAudio
    :ivar _measurement_motion_manager: Manager responsible for controlling motions
        during measurements and handling safe transitions.
    :type _measurement_motion_manager: Any
    :ivar _position_log_file: Path to the file where measurement positions are logged.
    :type _position_log_file: str
    """
    def __init__(self,
                 scanner: Scanner,
                 audio: IAudio,
                 measurement_motion_manager: IMotionManager,
                 position_log_file: str = 'measurement_positions.csv'):
        """
        Initialize the NearFieldScanner.

        :param scanner: The scanner object used to manage the scanning hardware.
        :param audio: The audio interface for measurement and signal capture.
        :param measurement_motion_manager: Manager responsible for controlling motions during measurements.
        :param position_log_file: Path to the file where measurement positions are logged.
        """
        self._scanner = scanner
        self._audio = audio
        self._measurement_motion_manager = measurement_motion_manager
        self._position_log_file = position_log_file
        self._project_dir = Path.cwd()
        self._measurement_pause_requested = threading.Event()
        self._measurement_stop_requested = threading.Event()
        self._measurement_running = False
        self._measurement_progress_lock = threading.Lock()
        self._measurement_progress = {
            "status": "ready",
            "current": 0,
            "total": 0,
            "timestamp": time.monotonic(),
            "eta_seconds": None,
            "elapsed_seconds": 0.0,
        }
        self._clear_position_log()

    def _single_measurements_dir(self) -> Path:
        """
        Get the directory path used for storing single measurement outputs.

        :return: Path to the single measurements directory.
        """
        return self._project_dir / "single_measurements"

    def _measurement_set_dir(self) -> Path:
        """
        Get the directory path used for storing measurement set outputs.

        :return: Path to the measurement set directory.
        """
        return self._project_dir / "measurement_set"

    @staticmethod
    def _safe_measurement_set_name(name: str | None) -> str:
        """
        Sanitize or generate a measurement set session name.

        If a valid name is provided, non-alphanumeric characters are replaced
        with underscores. If no valid name is provided, generates a timestamp-based name.

        :param name: Optional raw name for the measurement set.
        :return: A sanitized filename-safe measurement set name string.
        """
        if name:
            cleaned = "".join(ch if ch.isalnum() else "_" for ch in str(name).strip())
            cleaned = "_".join(part for part in cleaned.split("_") if part)
            if cleaned:
                return cleaned
        return datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")

    def _clear_position_log(self) -> None:
        """
        Clears the position log file at initialization and writes CSV header.
        :return: None
        """
        with open(self._position_log_file, 'w') as f:
            f.write('r_xy_mm,phi_deg,z_mm\n')
        logger.info(f'Position log file cleared: {self._position_log_file}')

    def _update_audio_position_callback(self, position: 'CylindricalPosition') -> None:
        """
        Update the audio mock's position callback to return the current position.
        This allows the spatial speaker model in mock mode to know the measurement position.
        :param position: The current measurement position.
        :return: None
        """
        if hasattr(self._audio, 'set_position_callback'):
            self._audio.set_position_callback(lambda: position)

    def _append_position_to_file(self, position: 'CylindricalPosition') -> None:
        """
        Appends the measurement position to the log file as CSV with numeric values only.
        :param position: The position to be logged (CylindricalPosition)
        :return: None
        """
        with open(self._position_log_file, 'a') as f:
            f.write(f'{position.r()},{position.t()},{position.z()}\n')
        logger.debug(f'Position logged: {position}')

    def take_single_measurement(self) -> None:
        """
        This function takes a single measurement. This is handy for checking
        the audio levels.
        :return: Nothing
        """
        if hasattr(self._audio, 'set_session_directory'):
            self._audio.set_session_directory(self._single_measurements_dir())
        position = self._scanner.get_position()
        self._update_audio_position_callback(position)
        self._audio.measure_ir(position)

    def test_sweep(self) -> dict[str, Any]:
        """
        Run the current sweep settings at the current position without saving files.

        This is intended for level/protection setup. The returned IR can be shown
        in the live-capture plots without creating permanent measurement output.
        """
        return self._audio.preview_ir()

    def pause_measurement_set(self) -> None:
        """Request a clean pause before the next measurement point."""
        if self._measurement_running:
            logger.info("Measurement set pause requested.")
            self._measurement_pause_requested.set()

    def resume_measurement_set(self) -> None:
        """Resume a paused measurement set."""
        logger.info("Measurement set resume requested.")
        self._measurement_pause_requested.clear()

    def stop_measurement_set(self) -> None:
        """Request a clean stop before any further measurement points are taken."""
        if self._measurement_running:
            logger.info("Measurement set stop requested.")
            self._measurement_stop_requested.set()
            self._measurement_pause_requested.clear()

    def is_measurement_set_running(self) -> bool:
        """
        Check if a measurement set is currently in progress.

        :return: True if a measurement set is running, False otherwise.
        """
        return self._measurement_running

    def is_measurement_set_paused(self) -> bool:
        """
        Check if the active measurement set is currently paused.

        :return: True if paused, False otherwise.
        """
        return self._measurement_pause_requested.is_set()

    def get_measurement_progress(self) -> dict[str, Any]:
        """
        Retrieve a copy of the current measurement set progress dictionary.

        :return: Dictionary containing progress details (status, current point,
                 total points, timestamp, and estimated time remaining in seconds).
        """
        with self._measurement_progress_lock:
            return dict(self._measurement_progress)

    def _wait_while_measurement_paused(self) -> bool:
        """
        Wait in a loop while measurement set is paused until resumed or stopped.

        :return: True if resumed and measurement should continue, False if stop was requested.
        """
        if self._measurement_pause_requested.is_set():
            logger.info("Measurement set paused.")
        while self._measurement_pause_requested.is_set():
            if self._measurement_stop_requested.is_set():
                return False
            time.sleep(0.1)
        return not self._measurement_stop_requested.is_set()

    def take_measurement_set(
        self,
        measurement_set_name: str | None = None,
        overwrite: bool = False,
        progress_callback: Optional[Callable[[dict[str, Any]], None]] = None,
        detector_callback=None,
        *, recapture_jobs=None, motion_manager=None,
    ) -> None:
        """
        Take a full set of measurements.

        Iterates through all measurement positions defined by the motion manager,
        records impulse responses at each point, logs cylindrical coordinates,
        and manages pause/stop requests and progress reporting.

        :param measurement_set_name: Optional name for the measurement session.
        :param overwrite: If True, overwrite existing measurement set directory.
        :param progress_callback: Optional callback invoked when progress updates occur.
        :return: None
        """
        if recapture_jobs is not None and (not recapture_jobs or motion_manager is None):
            raise ValueError('Re-capture requires a nonempty queue and its motion manager')
        self._measurement_pause_requested.clear()
        self._measurement_stop_requested.clear()
        self._measurement_running = True
        current = 0
        total = 0
        started_at = None
        eta_seconds = None
        elapsed_seconds = 0.0
        stopped_early = False
        failure_exc: Exception | None = None

        manager = motion_manager if motion_manager is not None else self._measurement_motion_manager
        recapturing = recapture_jobs is not None
        # 1. Setup this measurement set's output directory
        session_name = self._safe_measurement_set_name(measurement_set_name)
        measurement_dir = self._measurement_set_dir()
        if measurement_dir.exists() and overwrite and not recapturing:
            shutil.rmtree(measurement_dir)
        measurement_dir.mkdir(parents=True, exist_ok=True)

        # 2. Add a new log sink for this measurement set
        log_dir = self._project_dir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / "Scanner.log"
        from .logging_config import get_configured_level
        sink_id = logger.add(
            log_file,
            level=get_configured_level(),
            format="{time:YYYY-MM-DD HH:mm:ss.SSS} | {level: <8} | {name}:{function}:{line} - {message}"
        )
        logger.info(f"Starting measurement set {session_name} in: {self._project_dir}")

        # 3. Log version info for this session
        log_version_info(log_env=False)

        # 4. Update audio paths and position log path
        try:
            if hasattr(self._audio, 'set_session_directory'):
                self._audio.set_session_directory(measurement_dir)
                if recapturing:
                    self._audio.set_capture_output_directory(measurement_dir / recapture_jobs[0]['folder'])
            if hasattr(self._audio, 'set_detector_observer'):
                self._audio.set_detector_observer(detector_callback)
            if not recapturing:
                self._clear_position_log()

            total = manager.total_points()
            if recapturing and total != len(recapture_jobs):
                raise ValueError('Re-capture motion queue does not match the selected points')
            started_at = time.monotonic()
            self._emit_measurement_progress(
                progress_callback,
                "started",
                current,
                total,
                timestamp=started_at,
                eta_seconds=eta_seconds,
                elapsed_seconds=elapsed_seconds,
            )
            from .capture_detection import DetectorPreparationCancelled
            if hasattr(self._audio, 'begin_measurement_set'):
                try:
                    self._audio.begin_measurement_set(self._wait_while_measurement_paused)
                except DetectorPreparationCancelled:
                    stopped_early = True
                    logger.info('Measurement set stopped while preparing detectors.')
            # Validate the reference before any motion, including the initial
            # safe-radius move. A stopped preparation must not trigger parking.
            if stopped_early or not self._wait_while_measurement_paused():
                stopped_early = True
                return
            manager.move_to_safe_starting_radius()
            while not stopped_early and not manager.ready():
                if not self._wait_while_measurement_paused():
                    logger.info("Measurement set stopped before next point.")
                    stopped_early = True
                    break

                manager.next()

                if self._measurement_stop_requested.is_set():
                    logger.info("Measurement set stopped after current move.")
                    stopped_early = True
                    break

                current += 1
                progress = (current / total) * 100 if total > 0 else 0
                logger.info(f"Measuring point {current} of {total}... {progress:.1f}% complete")

                position = self._scanner.get_position()
                if recapturing:
                    from .review_attempts import coordinates
                    import numpy as np
                    job = recapture_jobs[current-1]
                    expected, _ = coordinates(job['filename'])
                    actual = np.array([position.r()*np.cos(np.radians(position.t())),
                                       position.r()*np.sin(np.radians(position.t())), position.z()])/1000
                    if np.linalg.norm(actual-expected) > .0005:
                        raise ValueError('Scanner did not reach the requested re-capture coordinate')
                else:
                    self._append_position_to_file(position)
                self._update_audio_position_callback(position)

                pos_dict = {"r": position.r(), "phi": position.t(), "z": position.z()}

                # Emit progress immediately when arriving at the next point so the GUI
                # highlights it before the measurement completes
                self._emit_measurement_progress(
                    progress_callback,
                    "point_started",
                    current,
                    total,
                    position=pos_dict,
                    timestamp=time.monotonic(),
                    eta_seconds=eta_seconds,
                    elapsed_seconds=elapsed_seconds,
                )

                try:
                    if recapturing:
                        from .review_attempts import safe_path, complete_attempt
                        from .review_capture import full_ir_path
                        output = safe_path(measurement_dir, job['folder'])
                        self._audio.set_capture_output_directory(output)
                        try:
                            archived = job.get('archived', job['filename'])
                            result = self._audio.capture_ir(output/archived,
                                full_ir_path(output, dict(filename=archived)), include_debug_artifacts=False)
                        except Exception as error:
                            complete_attempt(measurement_dir, job, error=str(error))
                            raise
                        complete_attempt(measurement_dir, job, dict(result, measured_position=pos_dict))
                    else:
                        result = self._audio.measure_ir(position, session_name)
                except DetectorPreparationCancelled:
                    stopped_early = True
                    break
                timestamp = time.monotonic()
                if started_at is not None:
                    elapsed_seconds = timestamp - started_at
                if started_at is not None and total > 0 and current >= 2:
                    seconds_per_point = (timestamp - started_at) / current
                    eta_seconds = seconds_per_point * max(0, total - current)

                # Check if the measurement failed (e.g., dropout retries exhausted)
                if result.get("error") and not recapturing:
                    from .review_attempts import register_missing
                    filename = self._audio.naming_convention.build_ir_path(position, measurement_dir, session_name).name
                    register_missing(measurement_dir, filename, (position.r(), position.t(), position.z()), result['error'])
                if result.get("error"):
                    failure_action = ('stopping scan' if result.get('stop_scan') is True
                                      else 'skipping to next point')
                    logger.warning(
                        f"Point {current}/{total} failed: {result['error']}, "
                        f"{failure_action}")
                    self._emit_measurement_progress(
                        progress_callback,
                        "point_failed",
                        current,
                        total,
                        position=pos_dict,
                        timestamp=timestamp,
                        eta_seconds=eta_seconds,
                        elapsed_seconds=elapsed_seconds,
                        error=result["error"],
                    )
                    if result.get('stop_scan') is True:
                        stopped_early = True
                        logger.info('Stopping scan after capture attempts were exhausted.')
                        break
                else:
                    retries = result.get("retries", 0)
                    if retries > 0:
                        logger.info(
                            f"Point {current}/{total} succeeded after {retries} retry(ies)")
                    self._emit_measurement_progress(
                        progress_callback,
                        "point_complete",
                        current,
                        total,
                        position=pos_dict,
                        timestamp=timestamp,
                        eta_seconds=eta_seconds,
                        elapsed_seconds=elapsed_seconds,
                        retries=retries,
                    )

            if recapturing and not stopped_early and current != len(recapture_jobs):
                raise ValueError('Re-capture motion queue ended before all selected points were reached')
            manager.reset()
            manager.move_to_park_position()

        except Exception as exc:
            failure_exc = exc
            logger.error(f"Measurement set failed: {exc}")
            raise

        finally:
            if hasattr(self._audio, 'set_detector_observer'):
                self._audio.set_detector_observer(None)
            if hasattr(self._audio, 'end_measurement_set'):
                self._audio.end_measurement_set()
            if failure_exc is not None:
                self._emit_measurement_progress(
                    progress_callback,
                    "failed",
                    current,
                    total,
                    eta_seconds=None,
                    elapsed_seconds=elapsed_seconds,
                    error=str(failure_exc),
                    exception=failure_exc,
                )
            else:
                final_current = current
                if not stopped_early and total > 0:
                    final_current = total
                finished_eta = 0 if total > 0 and final_current >= total else eta_seconds
                self._emit_measurement_progress(
                    progress_callback,
                    "finished",
                    final_current,
                    total,
                    eta_seconds=finished_eta,
                    elapsed_seconds=elapsed_seconds,
                    stopped_early=stopped_early,
                )
            self._measurement_running = False
            self._measurement_pause_requested.clear()
            self._measurement_stop_requested.clear()
            if recapturing:
                self._audio.set_capture_output_directory(measurement_dir)
            # 5. Cleanup: Restore paths and remove session log sink
            if failure_exc is not None:
                logger.error(f"Measurement set {session_name} failed: {failure_exc}")
            else:
                if elapsed_seconds > 0:
                    logger.info(f"Measurement set {session_name} complete in {elapsed_seconds:.1f}s.")
                else:
                    logger.info(f"Measurement set {session_name} complete.")
            logger.remove(sink_id)

    def _emit_measurement_progress(
        self,
        progress_callback: Optional[Callable[[dict[str, Any]], None]],
        status: str,
        current: int,
        total: int,
        position: dict[str, float] | None = None,
        timestamp: float | None = None,
        eta_seconds: float | None = None,
        elapsed_seconds: float = 0.0,
        error: str | None = None,
        exception: Exception | None = None,
        retries: int | None = None,
        stopped_early: bool = False,
    ) -> None:
        """
        Record and emit a measurement progress update.

        Updates the internal thread-safe progress status dictionary and calls the
        user-provided callback function if one was supplied.

        :param progress_callback: Optional callback receiving a copy of the progress dictionary.
        :param status: Current status string (e.g., 'started', 'point_complete', 'point_failed', 'finished', 'failed').
        :param current: Number of points measured so far.
        :param total: Total number of points in the measurement set.
        :param position: Optional position dict with 'r', 'phi', 'z' keys (cylindrical coords in mm/deg).
        :param timestamp: Monotonic timestamp of the progress event (defaults to current monotonic time).
        :param eta_seconds: Estimated remaining time in seconds, or None if undetermined.
        :param elapsed_seconds: Elapsed time in seconds since measurement started.
        :param error: Optional error description string if failed.
        :param exception: Optional Exception instance if failed.
        :param retries: Number of retries used for this point (0 = first try succeeded).
        :return: None
        """
        event: dict[str, Any] = {
            "status": status,
            "current": current,
            "total": total,
            "timestamp": timestamp if timestamp is not None else time.monotonic(),
            "eta_seconds": eta_seconds,
            "elapsed_seconds": elapsed_seconds,
        }
        if position is not None:
            event["position"] = position
        if error is not None:
            event["error"] = error
        if exception is not None:
            event["exception"] = exception
        if retries is not None:
            event["retries"] = retries
        if stopped_early:
            event['stopped_early'] = True
        with self._measurement_progress_lock:
            self._measurement_progress = dict(event)
        if progress_callback is None:
            return
        try:
            progress_callback(dict(event))
        except Exception as exc:
            logger.warning(f"Measurement progress callback failed: {exc}")

    def set_project_directory(self, project_dir: str | Path) -> None:
        """
        Set the active project directory for measurement outputs and position logging.

        Ensures the target directory exists, updates position log path and audio session
        directory, and clears the position log file.

        :param project_dir: Path to the new project root directory.
        :return: None
        """
        self._project_dir = Path(project_dir)
        self._project_dir.mkdir(parents=True, exist_ok=True)
        self._position_log_file = str(self._project_dir / "measurement_positions.csv")
        if hasattr(self._audio, 'set_session_directory'):
            self._audio.set_session_directory(self._single_measurements_dir())
        self._clear_position_log()

    def play_sine(self, frequency: float, level_dbfs: float, duration_s: Optional[float] = 1.0) -> None:
        """
        Plays a sine wave at the specified frequency and level.
        :param frequency: Frequency in Hz.
        :param level_dbfs: Level in dBFS.
        :param duration_s: Duration in seconds. If None, plays until stop_sine() is called.
        :return: None
        """
        self._audio.play_sine(frequency, level_dbfs, duration_s)

    def stop_sine(self) -> None:
        """
        Stops any active sine wave playback.
        :return: None
        """
        self._audio.stop_sine()

    def update_sine_level(self, level_dbfs: float) -> None:
        """
        Updates the active sine tone level when supported by the audio backend.
        :param level_dbfs: New level in dBFS.
        :return: None
        """
        updater = getattr(self._audio, "update_sine_level", None)
        if callable(updater):
            updater(level_dbfs)

    def shutdown(self) -> None:
        """
        Shuts down the scanner system gracefully.

        This method shuts down the scanner system by invoking the shutdown
        functionality of the internal scanner component and stopping any
        active audio signals. It ensures that all internal operations are 
        stopped and resources are tidied up properly.

        :return: None
        """
        try:
            self.stop_sine()
        except Exception as e:
            logger.warning(f"Error stopping sine during shutdown: {e}")
        self._scanner.shutdown()  # turn off stuff and tidy

    def __enter__(self) -> 'NearFieldScanner':
        """
        Context manager enter.

        :return: The NearFieldScanner instance.
        """
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: object | None,
    ) -> None:
        """
        Context manager exit, ensures shutdown is called.

        :param exc_type: Exception type if an exception occurred.
        :param exc_val: Exception value if an exception occurred.
        :param exc_tb: Traceback if an exception occurred.
        """
        self.shutdown()


class NearFieldScannerFactory:
    """
    A factory class for creating Near Field Scanner objects.

    This class provides a method to create a Near Field Scanner by using
    the given scanner and a configuration file. It handles loading plugins,
    creating necessary audio configurations, parsing the configuration file,
    and initializing the measurement manager for the scanner.
    """
    @staticmethod
    def create(scanner: Scanner, config_file: str = "config.ini") -> NearFieldScanner:
        """
        Create a Near Field Scanner based on a config file.

        :param scanner: The scanner instance to use.
        :param config_file: Path to the configuration file. Default is "config.ini".
        :return: A fully initialized NearFieldScanner instance.
        """
        setup_logging(config_file)
        
        config_parser = configparser.ConfigParser(inline_comment_prefixes="#")
        config_parser.read(config_file)

        section = 'nfs'

        plugins_section = config_parser.get(section, 'plugins', fallback='plugins')
        # We need to ensure plugins are reloaded/re-registered if they changed,
        # but loader.load_plugins currently doesn't support easy unregistering.
        # For now, we just call it again which might be redundant but safe for most plugins.
        loader.load_plugins(config_file, plugins_section)

        audio_section = config_parser.get(section, 'audio')
        audio = AudioFactory.create(config_file, audio_section)

        motion_manager_section = config_parser.get(section, 'motion_manager')
        measurement_manager = MotionManagerFactory.create(config_file, motion_manager_section, scanner)

        return NearFieldScanner(scanner, audio, measurement_manager)
