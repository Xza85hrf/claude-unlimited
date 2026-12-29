"""_memory_mb() per platform, with ctypes.windll faked in for the Windows
branch.

The Windows case proves the ctypes plumbing (struct layout, handle, function
names, byte math). That a real Windows answers with a figure is shown by
test_get_process_stats_are_real in test_dashboard_service_api.py.
"""

import ctypes
from unittest.mock import MagicMock, patch

import pytest

import claude_unlimited.daemon as daemon


def test_memory_mb_darwin_reads_kb_from_ps(monkeypatch):
    monkeypatch.setattr(daemon.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(daemon.subprocess, "run", lambda argv, **kw: MagicMock(stdout=" 204800\n"))
    assert daemon._memory_mb() == 200.0


def test_memory_mb_linux_reads_what_is_held_now_not_the_peak(monkeypatch):
    monkeypatch.setattr(daemon.platform, "system", lambda: "Linux")
    monkeypatch.setattr(daemon.Path, "read_text",
                        lambda self, **kw: "Name:\tpython\nVmHWM:\t  614400 kB\nVmRSS:\t  204800 kB\n")
    assert daemon._memory_mb() == 200.0


@pytest.mark.parametrize("system", ["Darwin", "Linux"])
def test_memory_mb_is_none_where_it_cannot_be_read(monkeypatch, system):
    def missing(*args, **kw):
        raise FileNotFoundError

    monkeypatch.setattr(daemon.platform, "system", lambda: system)
    monkeypatch.setattr(daemon.subprocess, "run", missing)
    monkeypatch.setattr(daemon.Path, "read_text", missing)
    assert daemon._memory_mb() is None


def test_memory_mb_windows_reads_working_set_via_ctypes(monkeypatch):
    monkeypatch.setattr(daemon.platform, "system", lambda: "Windows")

    fake_windll = MagicMock()
    fake_windll.kernel32.GetCurrentProcess.return_value = -1   # what the real one returns

    def fake_get_process_memory_info(handle, counters_byref, cb):
        assert isinstance(handle, ctypes.c_void_p) and handle.value == ctypes.c_void_p(-1).value   # all 64 bits
        assert cb == ctypes.sizeof(daemon._PROCESS_MEMORY_COUNTERS)
        # counters_byref is the ctypes.byref() of the struct instance
        # _memory_mb() constructed — fill in WorkingSetSize the way the Win32
        # API call would.
        ptr = ctypes.cast(counters_byref, ctypes.POINTER(daemon._PROCESS_MEMORY_COUNTERS))
        ptr.contents.WorkingSetSize = 300 * 1024 * 1024  # 300 MB, in bytes
        return 1

    fake_windll.psapi.GetProcessMemoryInfo.side_effect = fake_get_process_memory_info

    with patch("ctypes.windll", fake_windll, create=True):
        result = daemon._memory_mb()

    assert result == 300.0
    assert fake_windll.kernel32.GetCurrentProcess.called
    assert fake_windll.psapi.GetProcessMemoryInfo.called
