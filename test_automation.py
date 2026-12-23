import threading
import time
import unittest
from unittest.mock import patch

from automation import InputEdgeLatch, IO, PlcIO, RejectionGate, Sequencer, Stopped
from plc_driver import M


class RecordingIO(IO):
    def __init__(self):
        self.events = []
        self.inputs = {"X2": False}
        self._input_lock = threading.Lock()

    def set(self, tag, on):
        self.events.append((tag, bool(on)))

    def conveyor(self, on):
        self.events.append(("conveyor", bool(on)))

    def auto(self, on):
        self.events.append(("auto", bool(on)))

    def input_active(self, tag):
        with self._input_lock:
            return self.inputs[tag]

    def set_input(self, tag, on):
        with self._input_lock:
            self.inputs[tag] = bool(on)


class AutomationSequenceTests(unittest.TestCase):
    def test_ic_feeding_waits_four_seconds_before_y22_and_two_before_y23_off(self):
        io = RecordingIO()
        sequence = Sequencer(io)
        waits = []
        sequence.sleep = waits.append

        sequence.ic_feeding()

        self.assertEqual(io.events, [
            ("Y23", True),
            ("Y22", True),
            ("Y23", False),
        ])
        self.assertEqual(waits, [4.0, 2.0])

    def test_feeding_outputs_each_reset_after_five_seconds(self):
        io = RecordingIO()
        sequence = Sequencer(io)
        waits = []
        sequence.sleep = waits.append

        sequence.feeding_automation()

        self.assertEqual(io.events, [
            ("Y20", True),
            ("Y20", False),
            ("Y24", True),
            ("Y24", False),
        ])
        self.assertEqual(waits, [5.0, 5.0])

    def test_automation_outputs_use_their_existing_m_coils(self):
        writes = []
        io = PlcIO(lambda address, on, what: writes.append((address, on)),
                   lambda: None, lambda: None, lambda: False)

        for tag in ("Y20", "Y21", "Y22", "Y23", "Y24", "Y26"):
            io.set(tag, True)

        self.assertEqual(writes, [
            (M(10), True),
            (M(11), True),
            (M(12), True),
            (M(13), True),
            (M(14), True),
            (M(16), True),
        ])

    def test_x2_rising_edge_is_latched_until_consumed_once(self):
        latch = InputEdgeLatch()
        io = PlcIO(lambda address, on, what: None, lambda: None, lambda: None,
                   lambda: False, latch.consume_rising_edge)
        latch.sample(True)
        latch.sample(False)

        self.assertFalse(latch.active())
        self.assertTrue(io.input_triggered("X2"))
        self.assertFalse(io.input_triggered("X2"))

    def test_assembly_turns_y22_off_and_restarts_four_seconds_after_x2(self):
        class OneCycleIO(RecordingIO):
            def __init__(self):
                super().__init__()
                self.read_count = 0

            def input_active(self, tag):
                self.read_count += 1
                if self.read_count == 1:
                    return True
                if self.read_count == 2:
                    return False
                raise Stopped()

        io = OneCycleIO()
        sequence = Sequencer(io)
        now = [10.0]
        waits = []

        def advance(seconds):
            waits.append(seconds)
            now[0] += seconds

        sequence.sleep = advance
        with patch("automation.time.monotonic", lambda: now[0]), \
                patch("automation.Y21_PULSE_S", 2.0), \
                patch("automation.ASSEMBLY_Y22_OFF_DELAY_S", 4.0):
            with self.assertRaises(Stopped):
                sequence.assembly_automation()

        self.assertEqual(waits, [2.0, 2.0])
        self.assertEqual(io.events, [
            ("conveyor", False),
            ("Y21", True),
            ("Y21", False),
            ("Y22", False),
            ("conveyor", True),
        ])

    def test_ic_feeding_precedes_feeding_automation_and_y22_stays_on_until_stop(self):
        io = RecordingIO()
        states = []
        state_condition = threading.Condition()

        def on_state(name, **info):
            with state_condition:
                states.append(name)
                state_condition.notify_all()

        def wait_for_state(name, count=1):
            with state_condition:
                return state_condition.wait_for(lambda: states.count(name) >= count, timeout=2)

        sequence = Sequencer(io, on_state=on_state)
        with patch("automation.START_DELAY_S", 0.01), \
                patch("automation.INPUT_POLL_S", 0.01), \
                patch("automation.IC_Y22_DELAY_S", 0.01), \
                patch("automation.IC_Y23_RESET_DELAY_S", 0.01), \
                patch("automation.Y20_PULSE_S", 0.01), \
                patch("automation.Y24_PULSE_S", 0.01):
            sequence.start()
            self.assertTrue(wait_for_state("ASSEMBLY AUTOMATION: WAITING FOR X2"))
            self.assertEqual(io.events, [
                ("auto", True),
                ("conveyor", True),
                ("Y23", True),
                ("Y22", True),
                ("Y23", False),
                ("Y20", True),
                ("Y20", False),
                ("Y24", True),
                ("Y24", False),
            ])
            self.assertNotIn(("Y22", False), io.events)
            self.assertTrue(sequence.thread.is_alive())
            stop_event_index = len(io.events)

            sequence.stop()
            sequence.thread.join(2)

        self.assertFalse(sequence.thread.is_alive())
        self.assertEqual(io.events[stop_event_index:], [
            ("Y20", False),
            ("Y21", False),
            ("Y22", False),
            ("Y23", False),
            ("Y24", False),
            ("Y26", False),
            ("conveyor", False),
            ("auto", False),
        ])
        self.assertIn("STOPPED", states)

    def test_assembly_stops_conveyor_pulses_y21_and_repeats_on_new_x2_edges(self):
        io = RecordingIO()
        states = []
        state_condition = threading.Condition()

        def on_state(name, **info):
            with state_condition:
                states.append(name)
                state_condition.notify_all()

        def wait_for_state(name, count=1):
            with state_condition:
                return state_condition.wait_for(lambda: states.count(name) >= count, timeout=2)

        sequence = Sequencer(io, on_state=on_state)
        with patch("automation.START_DELAY_S", 0.01), \
                patch("automation.INPUT_POLL_S", 0.005), \
                patch("automation.IC_Y22_DELAY_S", 0.01), \
                patch("automation.IC_Y23_RESET_DELAY_S", 0.01), \
                patch("automation.Y20_PULSE_S", 0.01), \
                patch("automation.Y21_PULSE_S", 0.03), \
                patch("automation.ASSEMBLY_Y22_OFF_DELAY_S", 0.06), \
                patch("automation.Y24_PULSE_S", 0.01):
            sequence.start()
            try:
                self.assertTrue(wait_for_state("ASSEMBLY AUTOMATION: WAITING FOR X2"))
                io.set_input("X2", True)
                self.assertTrue(wait_for_state("ASSEMBLY AUTOMATION: WAITING FOR X2 CLEAR"))
                time.sleep(0.04)
                self.assertEqual(io.events.count(("Y21", True)), 1)

                io.set_input("X2", False)
                self.assertTrue(wait_for_state("ASSEMBLY AUTOMATION: WAITING FOR X2", 2))
                io.set_input("X2", True)
                self.assertTrue(wait_for_state("ASSEMBLY AUTOMATION: WAITING FOR X2 CLEAR", 2))
                self.assertEqual(io.events.count(("Y21", True)), 2)

                first_stop = io.events.index(("conveyor", False))
                first_y21_on = io.events.index(("Y21", True), first_stop)
                first_y21_off = io.events.index(("Y21", False), first_y21_on)
                first_y22_off = io.events.index(("Y22", False), first_y21_off)
                first_restart = io.events.index(("conveyor", True), first_y22_off)
                self.assertLess(first_stop, first_y21_on)
                self.assertLess(first_y21_on, first_y21_off)
                self.assertLess(first_y21_off, first_y22_off)
                self.assertLess(first_y22_off, first_restart)
            finally:
                sequence.stop()
                sequence.thread.join(2)

        self.assertFalse(sequence.thread.is_alive())


class RejectionGateTests(unittest.TestCase):
    def test_anomalous_verdict_is_consumed_on_one_fresh_x3_rising_edge(self):
        now = [10.0]
        gate = RejectionGate(freshness_s=3.0, clock=lambda: now[0])
        gate.record("anomalous")

        self.assertEqual(gate.status(), "NOT OKAY")
        self.assertIsNone(gate.observe_x3(False))
        self.assertTrue(gate.observe_x3(True))
        self.assertIsNone(gate.observe_x3(True))
        self.assertEqual(gate.status(), "No fresh camera verdict")

    def test_normal_and_stale_camera_verdicts_do_not_reject(self):
        now = [10.0]
        gate = RejectionGate(freshness_s=3.0, clock=lambda: now[0])
        gate.record("normal")
        self.assertFalse(gate.observe_x3(True))

        gate.observe_x3(False)
        gate.record("anomalous")
        now[0] = 13.01
        self.assertIsNone(gate.observe_x3(True))

if __name__ == "__main__":
    unittest.main()
