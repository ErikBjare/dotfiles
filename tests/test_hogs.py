#!/usr/bin/env python3
"""Tests for home/.bin/hogs. Run: python3 tests/test_hogs.py"""

import importlib.machinery
import importlib.util
import queue
import sys
import unittest
from pathlib import Path

HOGS = Path(__file__).resolve().parent.parent / "home/.bin/hogs"


def load_hogs():
    sys.dont_write_bytecode = True
    loader = importlib.machinery.SourceFileLoader("hogs", str(HOGS))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("hogs", loader))
    sys.modules["hogs"] = mod
    loader.exec_module(mod)
    return mod


class MacSamplerCpu(unittest.TestCase):
    def cpu_values(self, *top_cpu):
        """The CPU values hogs keeps for processes that macOS top reports with these ones."""
        hogs = load_hogs()
        s = hogs.MacSampler.__new__(hogs.MacSampler)  # skip __init__: it needs macOS libraries
        s.blocks, s.ncpu, s.popen, s.out = 0, 8, None, queue.Queue()
        s.info, s._hosts, s._ff_names = {}, {}, {}
        s.lookup = lambda pids: {p: (1, "/usr/bin/x", "/usr/bin/x") for p in pids}
        s.sysinfo = lambda hdr, t: {}
        s.block({}, [[str(100 + i), cpu, "3/1", "1M", "0B", "0", "me", "x"] for i, cpu in enumerate(top_cpu)])
        return [p[0] for p in s.out.get_nowait()["procs"].values()]

    def test_keeps_real_values(self):
        self.assertEqual(self.cpu_values("0.0", "64.8", "799.0"), [0.0, 64.8, 799.0])

    def test_drops_garbage_from_top(self):
        # Averages hogs recorded on 2026-12-27, on 8 cores.
        self.assertEqual(self.cpu_values("51765100.0", "13664600.0", "-1039300.0"), [0.0, 0.0, 0.0])


if __name__ == "__main__":
    unittest.main()
