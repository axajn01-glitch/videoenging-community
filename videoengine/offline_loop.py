"""Event loop for file-only model workers which need timers and worker threads.

Python 3.11 on Windows opens a loopback TCP socket pair to wake its default
event loop. A process with no network capabilities can use a threading event
for that wakeup. No network transports are implemented on this loop.
"""

import asyncio
import threading


class _Wakeup:
    def __init__(self):
        self.event = threading.Event()

    def select(self, timeout):
        self.event.wait(timeout)
        self.event.clear()
        return []


class FileEventLoop(asyncio.BaseEventLoop):
    def __init__(self):
        super().__init__()
        self._selector = _Wakeup()

    def _write_to_self(self):
        self._selector.event.set()

    def _process_events(self, events):
        pass


class _FilePolicy(asyncio.DefaultEventLoopPolicy):
    def new_event_loop(self):
        return FileEventLoop()


def install():
    """Select the file-only loop in the dedicated headless process."""
    asyncio.set_event_loop_policy(_FilePolicy())
