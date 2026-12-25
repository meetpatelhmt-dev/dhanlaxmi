"""Per-run Tally pacing and bounded, local performance measurements."""
import os
import time
from collections import deque


def memory():
    if os.name != 'nt':
        return {}
    import ctypes as c
    from ctypes import wintypes as w

    class MemoryStatus(c.Structure):
        _fields_ = [('size', w.DWORD), ('load', w.DWORD)] + [
            (name, c.c_ulonglong) for name in
            ('physical', 'available', 'limit', 'remaining', 'virtual', 'free', 'extended')]

    class ProcessMemory(c.Structure):
        _fields_ = [('size', w.DWORD), ('faults', w.DWORD)] + [
            (name, c.c_size_t) for name in
            ('peak', 'current', 'pool_peak', 'pool', 'other_peak', 'other', 'commit', 'commit_peak')]

    system = MemoryStatus()
    process = ProcessMemory()
    system.size = c.sizeof(system)
    process.size = c.sizeof(process)
    values = {}
    if c.windll.kernel32.GlobalMemoryStatusEx(c.byref(system)):
        values.update(load_percent=system.load, available_mb=system.available >> 20,
                      commit_remaining_mb=system.remaining >> 20)
    if c.windll.psapi.GetProcessMemoryInfo(w.HANDLE(-1), c.byref(process), process.size):
        values.update(app_mb=process.current >> 20, app_peak_mb=process.peak >> 20)
    return values


class Load:
    def __init__(self):
        self.ready = 0
        self.started = None
        self.waited = 0
        self.count = 0
        self.slow = deque(maxlen=12)
        self.samples = deque(maxlen=24)
        self.minimum = {}
        self.last_sample = -10

    def sample(self, stage, force=False):
        now = time.monotonic()
        if not force and now - self.last_sample < 5:
            return
        self.last_sample = now
        try:
            values = memory()
        except (OSError, AttributeError, ValueError):
            return
        if values:
            self.samples.append(dict(stage=stage, at=time.time(), **values))
            for key in ('available_mb', 'commit_remaining_mb'):
                if key in values:
                    self.minimum[key] = min(values[key], self.minimum.get(key, values[key]))

    def before(self, check):
        remaining = self.ready - time.monotonic()
        if remaining > 0:
            if check:
                check()
            time.sleep(remaining)
            self.waited += remaining
            if check:
                check()
        self.started = time.monotonic()

    def finish(self, stage):
        if self.started is None:
            return
        now = time.monotonic()
        elapsed = now - self.started
        self.started = None
        self.count += 1
        # Leave a gap after each response. Longer exports earn up to two seconds.
        self.ready = now + min(2.0, max(0.25, elapsed * 0.5))
        if elapsed >= 2:
            self.slow.append(dict(stage=stage, seconds=round(elapsed, 3), at=time.time()))
        self.sample(stage)

    def report(self):
        self.sample('report', force=True)
        return dict(requests=self.count, pacing_seconds=round(self.waited, 2),
                    recent_slow_requests=list(self.slow), minimum_mb=self.minimum,
                    memory_samples=list(self.samples))
