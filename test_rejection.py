import unittest

from plc_driver import M
from web_app import Controller


class RejectionPulseTests(unittest.TestCase):
    def setUp(self):
        self.controller = Controller.__new__(Controller)
        self.controller._y26_active = False
        self.controller._y26_pulse_until = None
        self.controller._automation_running = lambda: True
        self.writes = []
        self.logs = []
        self.controller._write_plc = lambda address, enabled, what: self.writes.append(
            (address, enabled, what)
        )
        self.controller.log = self.logs.append

    def test_anomalous_x3_pulses_y26_for_two_seconds(self):
        snapshot = {"auto": True}

        self.controller._process_rejection(snapshot, True, now=10.0)
        self.assertEqual(self.writes, [(M(16), True, "AUTO Y26")])
        self.assertTrue(self.controller._y26_active)
        self.assertEqual(self.controller._y26_pulse_until, 12.0)

        self.controller._process_rejection(snapshot, None, now=11.99)
        self.assertEqual(len(self.writes), 1)
        self.controller._process_rejection(snapshot, None, now=12.0)
        self.assertEqual(self.writes[-1], (M(16), False, "AUTO Y26"))
        self.assertFalse(self.controller._y26_active)

    def test_inactive_automation_does_not_trigger_y26(self):
        self.controller._automation_running = lambda: False

        self.controller._process_rejection({"auto": True}, True, now=10.0)

        self.assertEqual(self.writes, [])
        self.assertTrue(any("not active" in message for message in self.logs))


if __name__ == "__main__":
    unittest.main()
