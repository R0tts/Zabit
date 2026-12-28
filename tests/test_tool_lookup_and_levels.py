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
from zabit.recorders.windows_wasapi import _resolve_loopbacks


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


def test_resolve_loopbacks_puts_the_default_output_first():
    speakers = {"name": "Speakers (Intel Smart Sound)", "isLoopbackDevice": False}
    pa = _FakePyAudio(
        [
            {"name": "Headphones (AirPods Pro) [Loopback]"},
            {"name": "Speakers (Intel Smart Sound) [Loopback]"},
        ]
    )
    assert _resolve_loopbacks(pa, speakers, None)[0]["name"] == "Speakers (Intel Smart Sound) [Loopback]"


def test_resolve_loopbacks_honours_a_hint_by_pinning_one_device():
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
    assert _resolve_loopbacks(pa, speakers, "AirPods")[0]["name"] == "Headphones (AirPods Pro) [Loopback]"


def test_resolve_loopbacks_raises_on_a_hint_that_matches_nothing():
    """A typo must not silently record the wrong device for a whole meeting."""
    speakers = {"name": "Speakers", "isLoopbackDevice": False}
    pa = _FakePyAudio([{"name": "Headphones (AirPods Pro) [Loopback]"}])
    with pytest.raises(RuntimeError) as exc:
        _resolve_loopbacks(pa, speakers, "Yok Boyle Aygit")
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


# --- a channel that is not silent but still carries no speech ---------------
#
# Measured on 28 December 2026, during a live meeting: the microphone channel
# peaked at -17,8 dBFS, comfortably above the silence threshold, while its RMS
# sat at -60 dBFS. One minute of that channel transcribed to 12 words; the same
# minute of the system channel gave 119. The peak alone called it healthy.


def _wasapi_with_levels(mic_peak, mic_rms_db, sys_peak, sys_rms_db):
    """Recorder whose live boxes hold the given peak and RMS, as a reader would."""
    import math

    from zabit.recorders.windows_wasapi import WindowsWASAPIRecorder

    def _box(peak, rms_db, samples=16000):
        if rms_db is None:
            return [peak, 0, 0]  # peak counted, RMS never measured
        amplitude = 32768 * (10 ** (rms_db / 20))
        return [peak, int(amplitude * amplitude * samples), samples]

    rec = WindowsWASAPIRecorder()
    rec._peak_mic[:] = _box(mic_peak, mic_rms_db)
    rec._sys_peaks = [_box(sys_peak, sys_rms_db)]
    rec._sys_names = ["Headphones (AirPods Pro) [Loopback]"]
    return rec


def test_weak_channel_is_flagged_even_though_it_is_not_silent():
    rec = _wasapi_with_levels(mic_peak=4221, mic_rms_db=-60.0, sys_peak=16000, sys_rms_db=-22.0)
    report = describe_channel_levels(rec)

    assert "ort -60 dBFS" in report, "the RMS must be reported, not only the peak"
    assert "Sessiz kalan kanal" not in report, "the channel did carry audio"
    warning = report.split("[UYARI]", 1)[1]
    assert "Cok zayif kanal" in warning
    assert "mikrofon" in warning
    assert "sistem sesi" not in warning, "a healthy channel must not be flagged"


def test_a_working_microphone_is_not_called_weak():
    """-39,5 dBFS RMS is the measured level of a mic that produced 75 segments."""
    rec = _wasapi_with_levels(mic_peak=32000, mic_rms_db=-39.5, sys_peak=16000, sys_rms_db=-22.0)
    assert "[UYARI]" not in describe_channel_levels(rec)


def test_an_unmeasured_rms_is_not_read_as_weak():
    """No RMS behind a peak means "not measured", not "too quiet"."""
    rec = _wasapi_with_levels(mic_peak=12400, mic_rms_db=None, sys_peak=9000, sys_rms_db=None)
    report = describe_channel_levels(rec)
    assert "Cok zayif" not in report
    assert "ort" not in report, "an unmeasured channel must not print an RMS"


def test_reader_accumulates_rms_as_it_reads():
    """The RMS has to come from the audio, not from a later pass over the file."""
    import array
    import queue
    import threading
    import time

    from zabit.recorders.windows_wasapi import WindowsWASAPIRecorder

    class _Tone:
        def __init__(self, amplitude: int):
            self.payload = array.array("h", [amplitude, -amplitude] * 80).tobytes()

        def read(self, frames, exception_on_overflow=False):
            time.sleep(0.001)
            return self.payload

        def stop_stream(self):
            pass

        def close(self):
            pass

    rec = WindowsWASAPIRecorder()
    rec._stop_event.clear()
    # The mic box itself, so channel_rms_db reads what the reader wrote.
    kutu = rec._peak_mic
    out_q: queue.Queue[array.array] = queue.Queue(maxsize=256)
    th = threading.Thread(
        target=rec._read_loop,
        args=(_Tone(3277), 160, 1, rec.sample_rate, out_q, kutu),
        kwargs={"name": "mic"},
        daemon=True,
    )
    th.start()
    time.sleep(0.3)
    rec._stop_event.set()
    th.join(timeout=5)

    assert kutu[2] > 0, "hic ornek sayilmadi"
    # A square wave at amplitude 3277 has RMS 3277, i.e. about -20 dBFS.
    assert -21.0 < rec.channel_rms_db["mic"] < -19.0
