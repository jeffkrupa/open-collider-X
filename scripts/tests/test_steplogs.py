#!/usr/bin/env python3
"""Tests of the event-loop windows of scripts/steplogs.py for a pileup digitisation, serial (1 thread) and AthenaMP. No release:

    python3 -I -B scripts/tests/test_steplogs.py

The log lines are those of Athena 25.0.72 (log.HITtoRDOExecutorStep0 of an 8-event pileup job at 1 thread, lxplus950,
2026-12-11), shortened; the known answer is the window worked out by hand from their times.
"""
import os, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import steplogs as S

SERIAL = """11:30:20    nprocs = 0
11:30:42 ApplicationMgr       INFO Application Manager Started successfully
11:30:42 PileUpEventLoopMgr   INFO nextEvent(): overlaying original event 470000/1/49
11:31:49 PileUpEventLoopMgr   INFO Event processing successful.
11:31:49 PileUpEventLoopMgr   INFO nextEvent(): overlaying original event 470000/2/51
11:32:24 PileUpEventLoopMgr   INFO Event processing successful.
11:32:26 ApplicationMgr       INFO Application Manager Stopped successfully
11:32:26 PileUpEventLoopMgr   INFO Finalizing PileUpEventLoopMgr
"""
# an AthenaMP parent log whose end is missing (job killed): it holds the workers' PileUpEventLoopMgr lines, copied in, but is
# not a serial job and must not be read as one
MP_BROKEN = """11:30:20    nprocs = 4
11:30:50 AthMpEvtLoopMgr      INFO Workers started processing events
11:30:51 PileUpEventLoopMgr   INFO nextEvent(): overlaying original event 470000/1/49
11:31:30 PileUpEventLoopMgr   INFO Event processing successful.
"""
RAW = """11:39:16 AthenaEventLoopMgr   INFO   ===>>>  start processing event #1, run #470000 0 events processed so far  <<<===
11:39:51 AthenaEventLoopMgr   INFO   ===>>>  done processing event #1, run #470000 1 events processed so far  <<<===
11:39:53 ApplicationMgr       INFO Application Manager Stopped successfully
"""


def run(logs):
    with tempfile.TemporaryDirectory() as T:
        os.makedirs(f"{T}/atlas")
        for name, txt in logs.items():
            with open(f"{T}/atlas/{name}", "w") as f: f.write(txt)
        return S.windows(T, ends=True), S.windows(T)


class SerialPileup(unittest.TestCase):
    def test_serial_window(self):
        a, b = S.serial_pileup(SERIAL)
        self.assertEqual((a.groups(), b), (("11", "30", "42"), [("11", "31", "49"), ("11", "32", "24")]))
        ends, plain = run({"log.HITtoRDOExecutorStep0": SERIAL, "log.RAWtoALL": RAW})
        self.assertEqual(ends["atlas 3_reco"]["loop_s"], (11 * 3600 + 32 * 60 + 26) - (11 * 3600 + 30 * 60 + 42) + 37)   # 104 + 37 s (to Stopped)
        self.assertEqual(plain["atlas 3_reco"]["loop_s"], 102 + 35)                                                      # to the last event's end

    def test_all_four_subjobs_needed(self):
        ends, _ = run({f"log.HITtoRDOExecutorStep{k}": SERIAL for k in range(4)} | {"log.RAWtoALL": RAW})
        self.assertEqual(ends["atlas 3_reco"]["loop_s"], 4 * 104 + 37)
        ends, _ = run({"log.HITtoRDOExecutorStep0": SERIAL, "log.HITtoRDOExecutorStep1": "11:40:00 nothing\n", "log.RAWtoALL": RAW})
        self.assertNotIn("atlas 3_reco", ends)                    # a sub-job log without a loop: no window, as before

    def test_serial_events(self):
        """(review-flip F3) the events of the serial sub-job logs, summed: scripts/qa.py compares them with the events requested"""
        ends, plain = run({f"log.HITtoRDOExecutorStep{k}": SERIAL for k in range(4)} | {"log.RAWtoALL": RAW})
        self.assertEqual((ends["atlas 3_reco"]["serial_events"], plain["atlas 3_reco"]["serial_events"]), (8, 8))
        ends, _ = run({f"log.HITtoRDOExecutorStep{k}": SERIAL for k in (0, 1, 3)} | {"log.RAWtoALL": RAW})   # one sub-job log missing
        self.assertEqual(ends["atlas 3_reco"]["serial_events"], 6)
        cut = SERIAL.split("11:31:49 PileUpEventLoopMgr   INFO nextEvent()")[0]                               # a log cut after its first event
        ends, _ = run({f"log.HITtoRDOExecutorStep{k}": SERIAL for k in (0, 2, 3)} | {"log.HITtoRDOExecutorStep1": cut, "log.RAWtoALL": RAW})
        self.assertEqual(ends["atlas 3_reco"]["serial_events"], 7)
        ends, _ = run({"log.HITtoRDO": RAW, "log.RAWtoALL": RAW})  # no pileup: no serial log, no count (timing.json gets no key)
        self.assertIsNone(ends["atlas 3_reco"]["serial_events"])

    def test_not_for_an_athenamp_log(self):
        self.assertEqual(S.serial_pileup(MP_BROKEN)[0].groups(), ("11", "30", "51"))   # the lines are there ...
        ends, _ = run({"log.HITtoRDOExecutorStep0": MP_BROKEN, "log.RAWtoALL": RAW})
        self.assertNotIn("atlas 3_reco", ends)                    # ... but an AthenaMP log is not read as a serial one


if __name__ == "__main__":
    unittest.main(verbosity=2)
