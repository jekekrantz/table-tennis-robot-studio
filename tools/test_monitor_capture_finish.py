from concurrent.futures import Future
from types import SimpleNamespace

import pytest

from tools.monitor_camera_calibration import Capture, CaptureStopped, Guide


def test_escape_hides_target_while_capture_and_finalization_are_pending(monkeypatch, tmp_path):
    states = []
    callbacks = []
    final_report = Future()
    guide = Guide.__new__(Guide)
    guide.root = SimpleNamespace(
        withdraw=lambda: states.append("target hidden"),
        destroy=lambda: states.append("window destroyed"),
        after=lambda _, callback: callbacks.append(callback),
    )
    guide.capture = Capture(SimpleNamespace(photo_focus=None))
    guide.pool = SimpleNamespace(
        submit=lambda worker: (states.append("finalization queued"), final_report)[1],
        shutdown=lambda **kwargs: states.append("worker shut down"),
    )
    guide.args = SimpleNamespace(output=tmp_path)
    guide.session_started = 0
    guide.attempt = 1
    guide.busy = True
    guide.preview_pending = False
    guide.finish_requested = False
    guide.finalizing = False
    monkeypatch.setattr("tools.monitor_camera_calibration.print_session_summary",
                        lambda *_: states.append("terminal summary"))

    guide.finish()
    assert states == ["target hidden"]
    assert guide.capture.stop_requested.is_set()
    with pytest.raises(CaptureStopped):
        guide.switch_target(lambda: pytest.fail("A target must not appear after Escape."))
    with pytest.raises(CaptureStopped):
        guide.capture.motion_wait(10)

    guide.busy = False
    guide.finish()
    guide.finish()
    assert states == ["target hidden", "finalization queued"]
    callbacks.pop(0)()
    assert states == ["target hidden", "finalization queued"]
    final_report.set_result(None)
    callbacks.pop(0)()
    assert states[2:] == ["worker shut down", "window destroyed", "terminal summary"]
