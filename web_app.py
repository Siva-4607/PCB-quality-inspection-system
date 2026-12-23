"""Local-only browser UI for the MOONS' M54S drive and Delta DVP-12SE PLC."""
import base64
import json
import logging
import threading
import time
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from serial.tools import list_ports

from automation import (OUT as AUTOMATION_OUT, Y26_PULSE_S, InputEdgeLatch,
                        PlcIO, RejectionGate, Sequencer)
from inspection import IMAGE_CONTENT_TYPES, MAX_IMAGE_BYTES, VisualInspector
from m54s_driver import M54S, SC_BITS
from pi_camera_ssh import PiCameraSSHClient
from plc_driver import AUTO, DVPRtu, HEARTBEAT, OUT_MAP, X

HOST = "127.0.0.1"
PORT = 8765
WEB_ROOT = Path(__file__).resolve().parent / "web_ui"
ALLOWED_COMMANDS = {"ME", "MD", "AX", "CJ", "SJ", "SK"}
BAUD_RATES = {9600, 19200, 38400, 57600, 115200}
X2_SAMPLE_INTERVAL_S = 0.05


class Controller:
    def __init__(self):
        self.drive = M54S()
        self.plc = DVPRtu()
        self.heartbeat = False
        self.drive_status = None
        self.drive_errors = 0
        self.plc_snapshot = None
        self.plc_errors = 0
        self.drive_online = False
        self.plc_online = False
        self.seq = None
        self.seq_state = "Idle"
        self.visual_inspector = VisualInspector()
        self.pi_camera = PiCameraSSHClient()
        self.rejection_gate = RejectionGate()
        self._y26_active = False
        self._y26_pulse_until = None
        self.ports = []
        self._logs = deque(maxlen=200)
        self._lock = threading.RLock()
        self._stop_monitor = threading.Event()
        self._x2_latch = InputEdgeLatch()
        self._x2_poll_errors = 0
        self.refresh_ports()
        self._monitor_thread = threading.Thread(target=self._monitor, daemon=True)
        self._monitor_thread.start()
        self._x2_thread = threading.Thread(target=self._sample_x2, daemon=True)
        self._x2_thread.start()

    def log(self, message):
        with self._lock:
            self._logs.append(time.strftime("%H:%M:%S ") + str(message))

    def refresh_ports(self):
        self.ports = [port.device for port in list_ports.comports()]
        return list(self.ports)

    def _automation_running(self):
        return bool(self.seq and self.seq.thread and self.seq.thread.is_alive())

    def _set_plc_snapshot(self, snapshot):
        with self._lock:
            self.plc_snapshot = snapshot

    def _x2_active(self):
        return self._x2_latch.active()

    def _x2_triggered(self):
        return self._x2_latch.consume_rising_edge()

    def _sample_x2(self):
        while not self._stop_monitor.wait(X2_SAMPLE_INTERVAL_S):
            if not self.plc.connected:
                self._x2_latch.reset()
                self._x2_poll_errors = 0
                continue
            try:
                active = self.plc.read_bits(X(2), 1, fc=2)[0]
                self._x2_latch.sample(active)
                self._x2_poll_errors = 0
                with self._lock:
                    if self.plc_snapshot:
                        self.plc_snapshot["x"][2] = active
            except Exception as exc:
                self._x2_poll_errors += 1
                self._x2_latch.sample(False)
                if self._x2_poll_errors == 3:
                    self._x2_latch.reset()
                    self.log(f"X2 input poll error: {exc}")

    def state(self):
        with self._lock:
            seq = self.seq
            return {
                "ports": list(self.ports),
                "drive": {
                    "connected": self.drive.connected,
                    "online": self.drive_online,
                    "status": self.drive_status,
                    "flags": SC_BITS,
                },
                "plc": {
                    "connected": self.plc.connected,
                    "online": self.plc_online,
                    "snapshot": self.plc_snapshot,
                },
                "automation": {
                    "state": self.seq_state,
                    "running": self._automation_running(),
                    "fault": seq.fault if seq else None,
                },
                "camera": self.pi_camera.state(),
                "rejection": {
                    "camera_verdict": self.rejection_gate.status(),
                    "y26_active": bool(self.plc_snapshot and self.plc_snapshot["y"][6]),
                },
                "logs": list(self._logs),
            }

    def _monitor(self):
        while not self._stop_monitor.wait(0.3):
            if self.drive.connected:
                try:
                    self.drive_status = self.drive.status()
                    self.drive_errors = 0
                    if not self.drive_online:
                        self.log("Drive online")
                    self.drive_online = True
                except Exception as exc:
                    self.drive_errors += 1
                    if self.drive_errors == 3:
                        self.log(f"Drive comm error: {exc}")
                    if self.drive_errors >= 3:
                        self.drive_online = False
            else:
                if self.drive_online:
                    self.log("Drive disconnected")
                self.drive_status = None
                self.drive_errors = 0
                self.drive_online = False

            if self.plc.connected:
                self.heartbeat = not self.heartbeat
                try:
                    self.plc.write_bit(HEARTBEAT, self.heartbeat)
                    snapshot = self.plc.snapshot()
                    self._set_plc_snapshot(snapshot)
                    verdict = self.rejection_gate.observe_x3(snapshot["x"][3])
                    self._process_rejection(snapshot, verdict)
                    self.plc_errors = 0
                    if not self.plc_online:
                        self.log("PLC online")
                    self.plc_online = True
                except Exception as exc:
                    self.plc_errors += 1
                    if self.plc_errors == 3:
                        self.log(f"PLC comm error: {exc}")
                    if self.plc_errors >= 3:
                        self.plc_online = False
                        self._x2_latch.reset()
                        self._set_plc_snapshot(None)
                        self.rejection_gate.reset()
            else:
                if self.plc_online:
                    self.log("PLC disconnected")
                self._x2_latch.reset()
                self._set_plc_snapshot(None)
                self.plc_errors = 0
                self.plc_online = False
                self.rejection_gate.reset()

    @staticmethod
    def _baud(value):
        baud = int(value)
        if baud not in BAUD_RATES:
            raise ValueError("Unsupported baud rate")
        return baud

    def drive_connect(self, data):
        if self.drive.connected:
            raise RuntimeError("Drive is already connected")
        port = str(data.get("port", "")).strip()
        if not port:
            raise ValueError("Select the servo COM port")
        if self.plc.connected and port == self.plc.ser.port:
            raise ValueError("Servo port must be different from PLC port")
        baud = self._baud(data.get("baud", 115200))
        stopbits = int(data.get("stop", 1))
        sid = int(data.get("sid", 1))
        if stopbits not in (1, 2) or not 1 <= sid <= 31:
            raise ValueError("Invalid servo stop bits or slave ID")
        self.drive.connect(port, baud, stopbits, sid)
        self.drive_online = True
        self.log(f"Opened servo port {port}")
        try:
            pr, order = self.drive.detect_word_order()
            self.log(f"Drive P1-13 (PR) = {pr} -> {order}")
        except Exception as exc:
            self.log(f"Word-order check failed ({exc}); using Big-endian")

    def drive_disconnect(self):
        self.drive.close()
        self.drive_status = None
        self.drive_online = False
        self.log("Servo disconnected")

    @staticmethod
    def _jog_values(data):
        try:
            accel, decel, speed = (float(data[key]) for key in ("ja", "jl", "js"))
        except (KeyError, TypeError, ValueError):
            raise ValueError("Enter numeric acceleration, deceleration, and speed values")
        if not (0 < accel <= 5000 and 0 < decel <= 5000 and abs(speed) <= 100):
            raise ValueError("Jog value out of range")
        return accel, decel, speed

    def apply_jog(self, data):
        if not self.drive.connected:
            raise RuntimeError("Servo is not connected")
        accel, decel, speed = self._jog_values(data)
        self.drive.set_jog(accel, decel, speed)
        self.log(f"Jog set: accel {accel}, decel {decel}, speed {speed} rps")

    def drive_command(self, data):
        if not self.drive.connected:
            raise RuntimeError("Servo is not connected")
        command = str(data.get("command", ""))
        if command not in ALLOWED_COMMANDS:
            raise ValueError("Unsupported servo command")
        if command == "CJ":
            self.apply_jog(data)
        self.drive.cmd(command)
        self.log(f"Sent {command}")

    def plc_connect(self, data):
        if self.plc.connected:
            raise RuntimeError("PLC is already connected")
        port = str(data.get("port", "")).strip()
        if not port:
            raise ValueError("Select the PLC COM port")
        if self.drive.connected and port == self.drive.ser.port:
            raise ValueError("PLC port must be different from servo port")
        baud = self._baud(data.get("baud", 9600))
        parity = str(data.get("parity", "E"))
        stopbits = int(data.get("stop", 1))
        unit = int(data.get("unit", 1))
        if parity not in ("E", "N", "O") or stopbits not in (1, 2) or not 1 <= unit <= 254:
            raise ValueError("Invalid PLC parity, stop bits, or station number")
        ascii_mode = data.get("mode", "ASCII 7E1") == "ASCII 7E1"
        self.plc.connect(port, baud, parity, stopbits, unit, ascii_mode=ascii_mode)
        self.plc_online = False
        self.log(f"PLC port {port} opened")

    def plc_disconnect(self):
        self.plc.close()
        self._x2_latch.reset()
        self._set_plc_snapshot(None)
        self.plc_online = False
        self.log("PLC disconnected")

    def _write_plc(self, address, enabled, what):
        self.plc.write_bit(address, enabled)
        self.log(f"PLC {what} -> {'ON' if enabled else 'OFF'}")

    def _process_rejection(self, snapshot, verdict, now=None):
        now = time.monotonic() if now is None else now
        enabled = bool(snapshot["auto"] and self._automation_running())
        if not enabled:
            if self._y26_active:
                self._write_plc(AUTOMATION_OUT["Y26"], False, "AUTO Y26")
                self._y26_active = False
                self._y26_pulse_until = None
            if verdict is True:
                self.log("Rejection skipped: automation/AUTO is not active")
            return

        if (self._y26_active and self._y26_pulse_until is not None
                and now >= self._y26_pulse_until):
            self._write_plc(AUTOMATION_OUT["Y26"], False, "AUTO Y26")
            self._y26_active = False
            self._y26_pulse_until = None

        if verdict is None:
            return
        if not verdict:
            self.log("Rejection X3: camera verdict OK; Y26 not triggered")
            return

        self._write_plc(AUTOMATION_OUT["Y26"], True, "AUTO Y26")
        self._y26_active = True
        self._y26_pulse_until = now + Y26_PULSE_S
        self.log(f"Rejection X3: anomalous part; Y26 pulsed for {Y26_PULSE_S:g}s")

    def toggle_auto(self):
        if not self.plc.connected or self.plc_snapshot is None:
            raise RuntimeError("PLC is not online")
        self._write_plc(AUTO, not self.plc_snapshot["auto"], "AUTO M20")

    def toggle_output(self, data):
        if not self.plc.connected or self.plc_snapshot is None:
            raise RuntimeError("PLC is not online")
        index = int(data.get("index", -1))
        if not 0 <= index < len(OUT_MAP):
            raise ValueError("Invalid PLC output index")
        if not self.plc_snapshot["auto"]:
            raise RuntimeError("AUTO (M20) is OFF - outputs blocked by ladder")
        self._write_plc(OUT_MAP[index][1], not self.plc_snapshot["m_out"][index],
                        f"M{10 + index} ({OUT_MAP[index][0]})")

    def _servo_start(self):
        if not self.drive.connected:
            raise IOError("Servo is not connected")
        self.drive.cmd("ME")
        self.log("Sent ME")
        self.drive.cmd("CJ")
        self.log("Sent CJ")

    def _servo_stop(self):
        if self.drive.connected:
            self.drive.cmd("SJ")
            self.log("Sent SJ")

    def _automation_state(self, name, **info):
        detail = " ".join(f"{key}={value}" for key, value in info.items() if value is not None)
        self.seq_state = name if not detail else f"{name}: {detail}"
        if name in ("FAULT", "STOPPED", "RUNNING"):
            self.log(f"Automation {self.seq_state}")

    def start_automation(self, data):
        if not self.plc.connected:
            raise RuntimeError("Automation requires a connected PLC")
        if not self.drive.connected:
            raise RuntimeError("Automation requires a connected M54S servo")
        if self._automation_running():
            raise RuntimeError("Automation is already running")
        self._x2_latch.clear_pending()
        accel, decel, speed = self._jog_values(data)
        self.drive.set_jog(accel, decel, speed)
        io = PlcIO(self._write_plc, self._servo_start, self._servo_stop,
                   self._x2_active, self._x2_triggered)
        self.seq = Sequencer(io, on_state=self._automation_state)
        self.seq.start()
        self.log("Automation sequencer started")

    def inspect_image(self, image_data, content_type):
        result = self.visual_inspector.inspect(image_data, content_type)
        return self._inspection_status(result)

    def connect_pi_camera(self, data):
        message = self.pi_camera.connect(
            data.get("host", ""),
            data.get("username", ""),
            data.get("password", ""),
        )
        self.log(message)
        return message

    def disconnect_pi_camera(self):
        self.pi_camera.disconnect()
        self.log("Pi camera disconnected")

    def inspect_pi_camera_frame(self):
        image_data = self.pi_camera.capture()
        result = self.visual_inspector.inspect(image_data, "image/jpeg")
        if result["prediction"] in ("normal", "anomalous"):
            self.rejection_gate.record(result["prediction"])
        result = self._inspection_status(result)
        preview = result.pop("preview_base64", None)
        result["image_base64"] = preview or base64.b64encode(image_data).decode("ascii")
        return result

    @staticmethod
    def _inspection_status(result):
        result = dict(result)
        prediction = str(result.get("prediction", "")).casefold()
        if prediction == "normal":
            result["status"] = "OK"
            result["defect_detected"] = False
            result["verdict_available"] = True
        elif prediction == "anomalous":
            result["status"] = "NOT OKAY"
            result["defect_detected"] = True
            result["verdict_available"] = True
        elif prediction == "unknown":
            result["status"] = "NO PCB DETECTED"
            result["defect_detected"] = None
            result["verdict_available"] = False
        else:
            raise RuntimeError(f"Unsupported inspection prediction: {prediction}")
        return result

    def stop_automation(self):
        self._x2_latch.clear_pending()
        if self.seq:
            self.seq.stop()
        self._servo_stop()

    def close(self):
        self._stop_monitor.set()
        if self.seq and self._automation_running():
            self.seq.stop()
        self._monitor_thread.join(timeout=1)
        self._x2_thread.join(timeout=1)
        self.pi_camera.close()
        self.drive.close()
        self.plc.close()


class RequestHandler(BaseHTTPRequestHandler):
    server_version = "SRECP2Web/1.0"
    sys_version = ""

    def log_message(self, fmt, *args):
        logging.info("%s - %s", self.address_string(), fmt % args)

    def _local_request(self):
        expected = f"{HOST}:{self.server.server_port}"
        if self.headers.get("Host", "") not in (expected, f"localhost:{self.server.server_port}"):
            return False
        origin = self.headers.get("Origin")
        if origin:
            parsed = urlsplit(origin)
            if parsed.scheme != "http" or parsed.netloc not in (expected, f"localhost:{self.server.server_port}"):
                return False
        return True

    def _send(self, status, body, content_type):
        raw = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; connect-src 'self'; img-src 'self' blob: data:; style-src 'self'; script-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(raw)

    def _json(self, status, data):
        self._send(status, json.dumps(data, separators=(",", ":")), "application/json; charset=utf-8")

    def do_GET(self):
        if not self._local_request():
            self._json(403, {"error": "Local access only"})
            return
        path = urlsplit(self.path).path
        if path == "/api/state":
            self._json(200, self.server.controller.state())
            return
        if path == "/api/inspection/camera/frame":
            try:
                result = self.server.controller.inspect_pi_camera_frame()
            except Exception as exc:
                logging.exception("Pi camera inspection failed")
                self._json(502, {"error": str(exc)})
            else:
                self._json(200, result)
            return
        static_files = {
            "/": ("index.html", "text/html; charset=utf-8"),
            "/styles.css": ("styles.css", "text/css; charset=utf-8"),
            "/app.js": ("app.js", "text/javascript; charset=utf-8"),
        }
        entry = static_files.get(path)
        if not entry:
            self._json(404, {"error": "Not found"})
            return
        filename, content_type = entry
        try:
            body = (WEB_ROOT / filename).read_bytes()
        except OSError:
            self._json(500, {"error": "Web UI files are missing"})
            return
        self._send(200, body, content_type)

    def do_POST(self):
        if not self._local_request():
            self._json(403, {"error": "Local access only"})
            return
        if urlsplit(self.path).path == "/api/inspection/classify":
            self._inspect_image()
            return
        if not self.headers.get("Content-Type", "").lower().startswith("application/json"):
            self._json(415, {"error": "Expected application/json"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 <= length <= 16384:
                raise ValueError("Invalid request size")
            data = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(data, dict):
                raise ValueError("Expected a JSON object")
            result = self._dispatch(urlsplit(self.path).path, data)
            self._json(200, {"ok": True, "message": result or "OK"})
        except (ValueError, KeyError) as exc:
            self._json(400, {"error": str(exc)})
        except RuntimeError as exc:
            self._json(409, {"error": str(exc)})
        except Exception as exc:
            logging.exception("Request failed")
            self._json(500, {"error": str(exc)})

    def _inspect_image(self):
        content_type = self.headers.get("Content-Type", "").partition(";")[0].strip().lower()
        if content_type not in IMAGE_CONTENT_TYPES:
            self._json(415, {"error": "Use a JPEG, PNG, or WebP image"})
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._json(400, {"error": "Invalid image request size"})
            return
        if length <= 0:
            self._json(400, {"error": "Choose an image to inspect"})
            return
        if length > MAX_IMAGE_BYTES:
            self._json(413, {"error": "Image exceeds the 8 MB upload limit"})
            return

        image_data = self.rfile.read(length)
        if len(image_data) != length:
            self._json(400, {"error": "Incomplete image upload"})
            return
        try:
            result = self.server.controller.inspect_image(image_data, content_type)
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
        except Exception as exc:
            logging.exception("Visual inspection failed")
            self._json(500, {"error": f"Visual inspection failed: {exc}"})
        else:
            self._json(200, result)

    def _dispatch(self, path, data):
        controller = self.server.controller
        actions = {
            "/api/ports/refresh": lambda: controller.refresh_ports(),
            "/api/drive/connect": lambda: controller.drive_connect(data),
            "/api/drive/disconnect": controller.drive_disconnect,
            "/api/drive/apply-jog": lambda: controller.apply_jog(data),
            "/api/drive/command": lambda: controller.drive_command(data),
            "/api/plc/connect": lambda: controller.plc_connect(data),
            "/api/plc/disconnect": controller.plc_disconnect,
            "/api/plc/auto/toggle": controller.toggle_auto,
            "/api/plc/output/toggle": lambda: controller.toggle_output(data),
            "/api/automation/start": lambda: controller.start_automation(data),
            "/api/automation/stop": controller.stop_automation,
            "/api/inspection/camera/connect": lambda: controller.connect_pi_camera(data),
            "/api/inspection/camera/disconnect": controller.disconnect_pi_camera,
        }
        action = actions.get(path)
        if action is None:
            raise ValueError("Unknown API action")
        result = action()
        return result if isinstance(result, str) else "OK"


def create_server(controller=None, port=PORT):
    server = ThreadingHTTPServer((HOST, port), RequestHandler)
    server.daemon_threads = True
    server.controller = controller or Controller()
    return server


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    server = create_server()
    address = f"http://{HOST}:{server.server_port}/"
    print(f"SRECP2 web UI running locally at {address}")
    threading.Timer(0.8, webbrowser.open, args=(address,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping web UI")
    finally:
        server.controller.close()
        server.server_close()


if __name__ == "__main__":
    main()
