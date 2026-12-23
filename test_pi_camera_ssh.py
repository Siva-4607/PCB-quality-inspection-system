import base64
import http.client
import json
import sys
import threading
import unittest
from unittest.mock import patch

from automation import RejectionGate
from pi_camera_ssh import CAPTURE_COMMAND, PiCameraSSHClient
from web_app import Controller, create_server as create_web_server


JPEG_FRAME = b"\xff\xd8fake-jpeg-frame\xff\xd9"


class FakeChannel:
    def __init__(self):
        self.closed = False

    def recv_exit_status(self):
        return 0

    def close(self):
        self.closed = True


class FakeStream:
    def __init__(self, data=b""):
        self.data = data
        self.channel = FakeChannel()

    def read(self, size=-1):
        if size < 0:
            return self.data
        return self.data[:size]

    def close(self):
        pass


class FakeSSHClient:
    connect_error = None

    def __init__(self):
        self.commands = []
        self.credentials = None
        self.closed = False

    def load_system_host_keys(self):
        pass

    def set_missing_host_key_policy(self, policy):
        self.policy = policy

    def connect(self, **kwargs):
        if self.connect_error is not None:
            error = self.connect_error
            self.connect_error = None
            raise error
        self.credentials = kwargs

    def get_transport(self):
        return self

    def is_active(self):
        return True

    def set_keepalive(self, interval):
        self.keepalive = interval

    def exec_command(self, command, timeout):
        self.commands.append((command, timeout))
        return FakeStream(), FakeStream(JPEG_FRAME), FakeStream()

    def close(self):
        self.closed = True


class FakeParamiko:
    class SSHClient:
        instance = None

        def __new__(cls):
            cls.instance = FakeSSHClient()
            return cls.instance

    class RejectPolicy:
        pass

    class AuthenticationException(Exception):
        pass

    class BadHostKeyException(Exception):
        pass

    class ssh_exception:
        class SSHException(Exception):
            pass

        class MissingHostKeyException(Exception):
            pass

        class NoValidConnectionsError(Exception):
            pass


class FakeInspector:
    def __init__(self, prediction="normal"):
        self.prediction = prediction
        self.received = None

    def inspect(self, image_data, content_type):
        self.received = (image_data, content_type)
        return {
            "prediction": self.prediction,
            "confidence": 0.99,
            "scores": [{"label": self.prediction, "confidence": 0.99}],
        }


class PiCameraSSHTests(unittest.TestCase):
    def test_ssh_capture_and_live_api_return_preview_and_ok_status(self):
        camera = PiCameraSSHClient()
        with patch.dict(sys.modules, {"paramiko": FakeParamiko}):
            camera.connect("192.168.50.20", "pi", "test-password")

        ssh_client = FakeParamiko.SSHClient.instance
        self.assertEqual(ssh_client.commands, [])
        self.assertEqual(camera.state()["address"], "pi@192.168.50.20")
        self.assertEqual(camera.capture(), JPEG_FRAME)
        self.assertEqual(ssh_client.commands[0][0], CAPTURE_COMMAND)
        self.assertEqual(ssh_client.credentials["port"], 22)
        self.assertNotIn("password", camera.state())

        controller = Controller.__new__(Controller)
        controller.pi_camera = camera
        controller.visual_inspector = FakeInspector()
        controller.rejection_gate = RejectionGate()
        web_server = create_web_server(controller, port=0)
        web_thread = threading.Thread(target=web_server.serve_forever, daemon=True)
        web_thread.start()
        connection = http.client.HTTPConnection("127.0.0.1", web_server.server_port, timeout=3)
        try:
            connection.request("GET", "/api/inspection/camera/frame")
            response = connection.getresponse()
            payload = json.loads(response.read())

            self.assertEqual(response.status, 200)
            self.assertEqual(payload["status"], "OK")
            self.assertFalse(payload["defect_detected"])
            self.assertEqual(payload["image_base64"], base64.b64encode(JPEG_FRAME).decode("ascii"))
            self.assertEqual(controller.visual_inspector.received, (JPEG_FRAME, "image/jpeg"))
        finally:
            connection.close()
            web_server.shutdown()
            web_server.server_close()
            web_thread.join(2)
            camera.disconnect()
        self.assertTrue(ssh_client.closed)

    def test_untrusted_host_key_error_is_reported_without_missing_paramiko_type(self):
        camera = PiCameraSSHClient()
        FakeSSHClient.connect_error = FakeParamiko.ssh_exception.SSHException(
            "Server '192.168.50.20' not found in known_hosts"
        )
        with patch.dict(sys.modules, {"paramiko": FakeParamiko}):
            with self.assertRaisesRegex(RuntimeError, "host key is not trusted"):
                camera.connect("192.168.50.20", "pi", "test-password")

        self.assertTrue(FakeParamiko.SSHClient.instance.closed)

    def test_anomalous_prediction_is_not_okay(self):
        result = Controller._inspection_status({
            "prediction": "anomalous",
            "confidence": 0.91,
        })

        self.assertEqual(result["status"], "NOT OKAY")
        self.assertTrue(result["defect_detected"])

    def test_ssh_connection_rejects_public_hosts(self):
        with self.assertRaisesRegex(ValueError, "private"):
            PiCameraSSHClient().connect("example.com", "pi", "test-password")


if __name__ == "__main__":
    unittest.main()
