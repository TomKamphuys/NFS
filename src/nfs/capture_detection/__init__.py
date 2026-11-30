"""Swappable capture detectors, independent of audio capture and DSP processing."""

from .base import (CaptureContext, CaptureDetector, CaptureIssue, DetectorSession,
                   DetectorPreparationCancelled, stream_health, find_issue, prepare_detectors, archive_detector_state)
from .events import DetectorDecision, DetectorEvent
from .loopback_reference import (loopback_reference, prepare_loopback_reference,
                                 archive_loopback_reference)

# The GUI and config loader use this same registry for configurable detectors.
DEFAULT_DETECTORS = (
    CaptureDetector("loopback_reference", "raw", loopback_reference, "retry_check_loopback_reference",
                    "Check golden loopback reference",
                    "Experimental: before each measurement set, capture three single-sweep sequences, "
                    "and require them to agree. Compare every later repeat's "
                    "loopback to their fixed median using a frequency-dependent tolerance. "
                    "Applies to measurement sets only.",
                    default_enabled=False, group="Experimental reference detector",
                    prepare=prepare_loopback_reference, archive=archive_loopback_reference,
                    preparation_failure_message='The three reference loopbacks do not match.',
                    setup_hint='Review Audio Setup.'),
)
