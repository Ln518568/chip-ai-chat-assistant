# -*- coding: utf-8 -*-
import io
import sys
import threading
import time
import traceback
from collections import deque

MAX = 800
class LogBus(io.TextIOBase):
    def __init__(self):
        self.lines = deque(maxlen=MAX)
        self.lock = threading.Lock()
        self.seq = 0

    def write(self, s):
        if not s:
            return 0
        for line in str(s).rstrip("\n").split("\n"):
            if not line.strip():
                continue
            with self.lock:
                self.seq += 1
                self.lines.append({"n": self.seq, "t": time.strftime("%H:%M:%S"), "s": line})
        return len(s)

    def flush(self):
        pass

    def since(self, n):
        with self.lock:
            return [x for x in self.lines if x["n"] > n]

bus = LogBus()

def install():
    class Tee(io.TextIOBase):
        def __init__(self, *streams):
            self.streams = [s for s in streams if s is not None]
        def write(self, s):
            bus.write(s)
            for st in self.streams:
                try:
                    st.write(s); st.flush()
                except Exception:
                    pass
            return len(s)
        def flush(self):
            for st in self.streams:
                try: st.flush()
                except Exception: pass
    sys.stdout = Tee(sys.__stdout__, sys.stdout)
    sys.stderr = Tee(sys.__stderr__, sys.stderr)
    def excepthook(t, v, tb):
        sys.stderr.write("".join(traceback.format_exception(t, v, tb)))
    sys.excepthook = excepthook

def log(msg):
    print("[%s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)
