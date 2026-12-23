"""SSH capture client for a Raspberry Pi camera on a private network."""
import ipaddress
import socket
import threading

MAX_FRAME_BYTES = 8 * 1024 * 1024
CAPTURE_COMMAND = (
    "rpicam-jpeg --nopreview --timeout 1000 --width 640 --height 480 --output -"
)


class PiCameraSSHClient:
    def __init__(self):
        self._operation_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._connection = None

    def state(self):
        with self._state_lock:
            connection = self._connection
        return {
            "connected": connection is not None,
            "address": (
                f"{connection['username']}@{connection['host']}"
                if connection else None
            ),
        }

    @staticmethod
    def _validate_connection(host, username, password):
        try:
            address = ipaddress.ip_address(str(host).strip())
        except ValueError as exc:
            raise ValueError("Enter the Pi's private IP address") from exc
        if not (address.is_private or address.is_loopback):
            raise ValueError("Pi camera address must be private")
        username = str(username).strip()
        if not username or len(username) > 64 or any(ord(char) < 33 for char in username):
            raise ValueError("Enter a valid Pi SSH username")
        if not isinstance(password, str) or not password or len(password) > 1024:
            raise ValueError("Enter the Pi SSH password")
        return str(address), username

    @staticmethod
    def _capture_from(client):
        stdin, stdout, stderr = client.exec_command(CAPTURE_COMMAND, timeout=15)
        stdin.close()
        try:
            frame = stdout.read(MAX_FRAME_BYTES + 1)
            error = stderr.read(4096).decode("utf-8", errors="replace").strip()
            exit_code = stdout.channel.recv_exit_status()
        finally:
            stdout.channel.close()
        if exit_code != 0:
            detail = error or "No camera error details were returned"
            raise RuntimeError(f"Pi camera capture failed (exit {exit_code}): {detail}")
        if len(frame) > MAX_FRAME_BYTES:
            raise RuntimeError("Pi camera frame exceeds the 8 MB limit")
        if not frame.startswith(b"\xff\xd8") or b"\xff\xd9" not in frame[-2:]:
            raise RuntimeError("Pi camera did not return a valid JPEG frame")
        return frame

    def connect(self, host, username, password):
        host, username = self._validate_connection(host, username, password)
        with self._operation_lock:
            with self._state_lock:
                if self._connection is not None:
                    raise RuntimeError("Pi camera is already connected")

            try:
                import paramiko
            except ImportError as exc:
                raise RuntimeError("Install the app requirements to enable Pi SSH camera capture") from exc

            client = paramiko.SSHClient()
            client.load_system_host_keys()
            client.set_missing_host_key_policy(paramiko.RejectPolicy())
            try:
                client.connect(
                    hostname=host,
                    port=22,
                    username=username,
                    password=password,
                    timeout=5,
                    banner_timeout=5,
                    auth_timeout=5,
                    allow_agent=False,
                    look_for_keys=False,
                )
                transport = client.get_transport()
                if transport is None or not transport.is_active():
                    raise RuntimeError("SSH connection to the Pi is not active")
                transport.set_keepalive(15)
            except paramiko.AuthenticationException as exc:
                client.close()
                raise RuntimeError(
                    "Pi SSH authentication failed; check the username and password"
                ) from exc
            except paramiko.BadHostKeyException as exc:
                client.close()
                raise RuntimeError(
                    "Pi SSH host key changed; verify the Pi fingerprint before updating known_hosts"
                ) from exc
            except paramiko.ssh_exception.NoValidConnectionsError as exc:
                client.close()
                raise RuntimeError(
                    f"Cannot reach SSH on {host}:22; verify the Pi IP, network, and that SSH is enabled"
                ) from exc
            except (socket.timeout, TimeoutError) as exc:
                client.close()
                raise RuntimeError(
                    f"Timed out connecting to SSH on {host}:22; verify the Pi is online and reachable"
                ) from exc
            except paramiko.ssh_exception.SSHException as exc:
                client.close()
                detail = str(exc)
                if "not found in known_hosts" in detail:
                    message = (
                        "Pi SSH host key is not trusted; verify it with Windows OpenSSH before connecting"
                    )
                else:
                    message = f"Pi SSH handshake failed: {detail}"
                raise RuntimeError(message) from exc
            except Exception as exc:
                client.close()
                if isinstance(exc, RuntimeError):
                    raise
                raise RuntimeError(f"Pi SSH camera connection failed: {exc}") from exc

            with self._state_lock:
                self._connection = {
                    "client": client,
                    "host": host,
                    "username": username,
                }
        return f"Connected to Pi camera at {host} over SSH"

    def disconnect(self):
        with self._operation_lock:
            with self._state_lock:
                connection = self._connection
                self._connection = None
            if connection:
                connection["client"].close()

    def capture(self):
        with self._operation_lock:
            with self._state_lock:
                connection = self._connection
            if connection is None:
                raise RuntimeError("Pi camera is not connected")
            return self._capture_from(connection["client"])

    def close(self):
        self.disconnect()
