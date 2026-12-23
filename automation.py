"""Conveyor startup sequence for the M54S drive and DVP-12SE PLC."""
import logging
import threading
import time

from plc_driver import OUT_MAP

log = logging.getLogger("auto")

START_DELAY_S = 3.0
INPUT_POLL_S = 0.1
IC_Y22_DELAY_S = 4.0
IC_Y23_RESET_DELAY_S = 2.0
Y20_PULSE_S = 5.0
Y21_PULSE_S = 2.0
ASSEMBLY_Y22_OFF_DELAY_S = 4.0
Y24_PULSE_S = 5.0
Y26_PULSE_S = 2.0
CAMERA_VERDICT_FRESH_S = 3.0
OUT = {name: m for name, m, _ in OUT_MAP
       if name in ("Y20", "Y21", "Y22", "Y23", "Y24", "Y26")}
AUTO_COIL = 0x0800 + 20


class Stopped(Exception):
    pass


class IO:
    def set(self, tag, on):
        raise NotImplementedError

    def conveyor(self, on):
        raise NotImplementedError

    def auto(self, on):
        raise NotImplementedError

    def input_active(self, tag):
        raise NotImplementedError

    def input_triggered(self, tag):
        return self.input_active(tag)

    def all_off(self):
        self.set("Y20", False)
        self.set("Y21", False)
        self.set("Y22", False)
        self.set("Y23", False)
        self.set("Y24", False)
        self.set("Y26", False)
        self.conveyor(False)


class InputEdgeLatch:
    def __init__(self):
        self._lock = threading.Lock()
        self._active = False
        self._pending_edge = False

    def sample(self, active):
        active = bool(active)
        with self._lock:
            if active and not self._active:
                self._pending_edge = True
            self._active = active

    def active(self):
        with self._lock:
            return self._active

    def consume_rising_edge(self):
        with self._lock:
            pending = self._pending_edge
            self._pending_edge = False
            return pending

    def clear_pending(self):
        with self._lock:
            self._pending_edge = False

    def reset(self):
        with self._lock:
            self._active = False
            self._pending_edge = False


class RejectionGate:
    """Consumes a fresh camera verdict on each X3 rising edge."""
    def __init__(self, freshness_s=CAMERA_VERDICT_FRESH_S, clock=time.monotonic):
        self.freshness_s = freshness_s
        self.clock = clock
        self._lock = threading.Lock()
        self._pending_defect = None
        self._captured_at = None
        self._x3_active = False

    def record(self, prediction):
        defect = str(prediction).casefold() != "normal"
        with self._lock:
            self._pending_defect = defect
            self._captured_at = self.clock()

    def observe_x3(self, active):
        now = self.clock()
        with self._lock:
            active = bool(active)
            rising_edge = active and not self._x3_active
            self._x3_active = active
            if not rising_edge:
                return None

            defect = self._pending_defect
            captured_at = self._captured_at
            self._pending_defect = None
            self._captured_at = None

        if defect is None or captured_at is None:
            return None
        age = now - captured_at
        if age < 0 or age > self.freshness_s:
            return None
        return defect

    def reset(self):
        with self._lock:
            self._x3_active = False
            self._pending_defect = None
            self._captured_at = None

    def status(self):
        with self._lock:
            defect = self._pending_defect
            captured_at = self._captured_at
        if defect is None or captured_at is None:
            return "No fresh camera verdict"
        age = self.clock() - captured_at
        if age < 0 or age > self.freshness_s:
            return "No fresh camera verdict"
        return "NOT OKAY" if defect else "OK"


class PlcIO(IO):
    """Hardware adapter for the app's PLC and servo drivers."""
    def __init__(self, write_coil, servo_start, servo_stop, read_x2,
                 read_x2_triggered=None):
        self.write_coil = write_coil
        self.servo_start = servo_start
        self.servo_stop = servo_stop
        self.read_x2 = read_x2
        self.read_x2_triggered = read_x2_triggered

    def set(self, tag, on):
        self.write_coil(OUT[tag], bool(on), "AUTO " + tag)

    def conveyor(self, on):
        (self.servo_start if on else self.servo_stop)()

    def auto(self, on):
        self.write_coil(AUTO_COIL, bool(on), "AUTO M20")

    def input_active(self, tag):
        if tag != "X2":
            raise ValueError(f"Unsupported automation input: {tag}")
        return bool(self.read_x2())

    def input_triggered(self, tag):
        if tag != "X2":
            raise ValueError(f"Unsupported automation input: {tag}")
        if self.read_x2_triggered:
            return bool(self.read_x2_triggered())
        return self.input_active(tag)


class Sequencer:
    def __init__(self, io, on_state=None):
        self.io = io
        self.on_state = on_state or (lambda name, **info: None)
        self._stop = threading.Event()
        self.thread = None
        self.fault = None

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self._stop.clear()
        self.fault = None
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def stop(self):
        self._stop.set()

    def state(self, name, **info):
        log.info("[%s] %s", name, info or "")
        self.on_state(name, **info)

    def sleep(self, seconds):
        if self._stop.wait(seconds):
            raise Stopped()

    def pulse(self, tag, seconds):
        self.io.set(tag, True)
        try:
            self.sleep(seconds)
        finally:
            self.io.set(tag, False)

    def ic_feeding(self):
        self.state("IC FEEDING: Y23 ON")
        self.io.set("Y23", True)
        self.sleep(IC_Y22_DELAY_S)
        self.state("IC FEEDING: Y22 ON")
        self.io.set("Y22", True)
        self.sleep(IC_Y23_RESET_DELAY_S)
        self.state("IC FEEDING: Y23 OFF")
        self.io.set("Y23", False)

    def feeding_automation(self):
        self.state("FEEDING AUTOMATION: Y20 ON", duration_s=Y20_PULSE_S)
        self.pulse("Y20", Y20_PULSE_S)
        self.state("FEEDING AUTOMATION: Y24 ON", duration_s=Y24_PULSE_S)
        self.pulse("Y24", Y24_PULSE_S)

    def wait_for_input(self, tag, active):
        while not self._stop.is_set():
            input_active = (self.io.input_triggered(tag) if tag == "X2" and active
                            else self.io.input_active(tag))
            if input_active == active:
                if self._stop.is_set():
                    raise Stopped()
                return
            self.sleep(INPUT_POLL_S)
        raise Stopped()

    def assembly_automation(self):
        while True:
            self.state("ASSEMBLY AUTOMATION: WAITING FOR X2")
            self.wait_for_input("X2", True)
            self.state("ASSEMBLY AUTOMATION: X2 TRIGGERED")
            restart_at = time.monotonic() + ASSEMBLY_Y22_OFF_DELAY_S
            self.io.conveyor(False)
            self.state("ASSEMBLY AUTOMATION: Y21 ON", duration_s=Y21_PULSE_S)
            self.pulse("Y21", Y21_PULSE_S)
            self.sleep(max(0.0, restart_at - time.monotonic()))
            self.state("ASSEMBLY AUTOMATION: Y22 OFF")
            self.io.set("Y22", False)
            self.state("ASSEMBLY AUTOMATION: CONVEYOR START")
            self.io.conveyor(True)
            self.state("ASSEMBLY AUTOMATION: WAITING FOR X2 CLEAR")
            self.wait_for_input("X2", False)

    def run(self):
        try:
            self.state("START")
            self.io.auto(True)
            self.state("CONVEYOR START")
            self.io.conveyor(True)
            self.state("STARTUP DELAY", seconds=START_DELAY_S)
            self.sleep(START_DELAY_S)
            self.ic_feeding()
            self.feeding_automation()
            self.assembly_automation()
            self._stop.wait()
            raise Stopped()
        except Stopped:
            self.state("STOPPED")
        except Exception as exc:
            self.fault = str(exc)
            log.exception("Automation sequence failed")
            self.state("FAULT", msg=self.fault)
        finally:
            try:
                self.io.all_off()
            finally:
                self.io.auto(False)
