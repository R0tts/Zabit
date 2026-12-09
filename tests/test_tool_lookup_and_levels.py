"""Tests for external tool discovery and per-channel level reporting.

Both exist because of failures that produced no error at all: ffmpeg installed
but invisible to the running process (speaker separation silently dropped), and
a recorded channel that stayed silent for a whole meeting (the note came back
as a monologue).
"""

import os

import pytest

from zabit import _tools
from zabit.recorders.base import describe_channel_levels
from zabit.recorders.windows_wasapi import _resolve_loopback


class _Recorder:
    SILENCE_PEAK = 150

    def __init__(self, peaks):
        self.channel_peaks = peaks


class _FakePyAudio:
    """Minimal stand-in for pyaudiowpatch's PyAudio object."""

    def __init__(self, loopbacks):
        self._loopbacks = loopbacks

    def get_loopback_device_info_generator(self):
        return iter(self._loopbacks)


def test_find_tool_uses_path_when_available(monkeypatch):
    monkeypatch.setattr(_tools.shutil, "which", lambda name: f"/usr/bin/{name}")
    assert _tools.find_tool("ffmpeg") == "/usr/bin/ffmpeg"


def test_find_tool_gives_up_off_windows(monkeypatch):
    monkeypatch.setattr(_tools.shutil, "which", lambda name: None)
    monkeypatch.setattr(_tools.sys, "platform", "linux")
    assert _tools.find_tool("ffmpeg") is None


def test_find_tool_finds_winget_layout_whose_folder_is_not_named_after_the_tool(
    tmp_path, monkeypatch
):
    """ffprobe ships inside a package folder called Gyan.FFmpeg_...

    Filtering package folders by the executable's own name finds ffmpeg and
    misses ffprobe, which is the one the channel probe needs. Measured: the
    probe returned 1 channel and speaker separation was dropped.
    """
    packages = tmp_path / "Packages"
    bin_dir = packages / "Gyan.FFmpeg_Microsoft.Winget.Source" / "ffmpeg-9.1-full_build" / "bin"
    bin_dir.mkdir(parents=True)
    exe = bin_dir / "ffprobe.exe"
    exe.write_text("", encoding="utf-8")

    monkeypatch.setattr(_tools.shutil, "which", lambda name: None)
    monkeypatch.setattr(_tools.sys, "platform", "win32")
    monkeypatch.setattr(_tools, "_WINDOWS_EXTRA_DIRS", (str(packages),))
    monkeypatch.setenv("PATH", "/pre/existing")

    assert _tools.find_tool("ffprobe") == str(exe)
    assert str(bin_dir) in os.environ["PATH"], "found dir must reach child processes too"


def test_find_tool_returns_none_when_nothing_is_installed(tmp_path, monkeypatch):
    monkeypatch.setattr(_tools.shutil, "which", lambda name: None)
    monkeypatch.setattr(_tools.sys, "platform", "win32")
    monkeypatch.setattr(_tools, "_WINDOWS_EXTRA_DIRS", (str(tmp_path / "Packages"),))
    assert _tools.find_tool("ffprobe") is None


def test_describe_channel_levels_names_the_silent_channel():
    report = describe_channel_levels(_Recorder({"mic": 12400, "system": 3}))
    assert "[UYARI]" in report
    assert "sistem sesi" in report
    assert "monitor_device" in report, "the report must say how to fix it"


def test_describe_channel_levels_stays_quiet_when_both_channels_carry_audio():
    report = describe_channel_levels(_Recorder({"mic": 12400, "system": 8000}))
    assert "[UYARI]" not in report
    assert "mikrofon" in report


def test_describe_channel_levels_is_empty_for_recorders_that_do_not_measure():
    class _NoLevels:
        pass

    assert describe_channel_levels(_NoLevels()) == ""


def test_resolve_loopback_follows_the_default_output_without_a_hint():
    speakers = {"name": "Speakers (Intel Smart Sound)", "isLoopbackDevice": False}
    pa = _FakePyAudio(
        [
            {"name": "Headphones (AirPods Pro) [Loopback]"},
            {"name": "Speakers (Intel Smart Sound) [Loopback]"},
        ]
    )
    assert _resolve_loopback(pa, speakers, None)["name"] == "Speakers (Intel Smart Sound) [Loopback]"


def test_resolve_loopback_honours_a_hint_for_a_non_default_device():
    """The user may listen on a device that is not the Windows default output.

    Recording the default one then captures silence with nothing raised, which
    is the failure this hint exists for.
    """
    speakers = {"name": "Speakers (Intel Smart Sound)", "isLoopbackDevice": False}
    pa = _FakePyAudio(
        [
            {"name": "Headphones (AirPods Pro) [Loopback]"},
            {"name": "Speakers (Intel Smart Sound) [Loopback]"},
        ]
    )
    assert _resolve_loopback(pa, speakers, "AirPods")["name"] == "Headphones (AirPods Pro) [Loopback]"


def test_resolve_loopback_raises_on_a_hint_that_matches_nothing():
    """A typo must not silently record the wrong device for a whole meeting."""
    speakers = {"name": "Speakers", "isLoopbackDevice": False}
    pa = _FakePyAudio([{"name": "Headphones (AirPods Pro) [Loopback]"}])
    with pytest.raises(RuntimeError) as exc:
        _resolve_loopback(pa, speakers, "Yok Boyle Aygit")
    assert "AirPods" in str(exc.value), "the error must list what is available"


def test_real_recorder_threshold_calls_the_measured_failure_silent():
    """The shipped threshold, not a stub's, must flag the channel that failed.

    Measured on a 3-minute meeting: the system channel peaked at 3 of 32767
    (about -81 dBFS) while the mic peaked at 12400 (about -8 dBFS). A threshold
    that does not separate those two numbers would let the same meeting through
    silently again.
    """
    from zabit.recorders.windows_wasapi import WindowsWASAPIRecorder

    recorder = WindowsWASAPIRecorder()
    recorder.channel_peaks = {"mic": 12400, "system": 3}
    report = describe_channel_levels(recorder)

    assert "[UYARI]" in report
    warning = report.split("[UYARI]", 1)[1]
    assert "sistem sesi" in warning
    assert "mikrofon" not in warning, "a channel that carried audio must not be flagged"
