"""Delta DVP-12SE Modbus client: RTU over RS-485 (DVPRtu) or TCP (DVPTcp). DVP addresses: X0=0x0400, Y0=0x0500, M0=0x0800 (X/Y octal)."""
import socket, struct, threading, serial
from m54s_driver import crc16

def X(n): return 0x0400 + int(str(n), 8)
def Y(n): return 0x0500 + int(str(n), 8)
def M(n): return 0x0800 + n

IN_MAP  = [(f"X{i}", X(i), M(i)) for i in range(8)]                  # input -> mirror M0..M7
OUT_MAP = [(f"Y2{i}", M(10 + i), Y(20 + i)) for i in range(8)]  # M10..M17 -> Y20..Y27 (SRECP2 AUTO)
AUTO, HEARTBEAT = M(20), M(30)

class DVPBase:
    def read_bits(self, addr, n, fc=1):
        b = self._xfer(struct.pack(">BHH", fc, addr, n), 2 + (n + 7) // 8)
        return [bool(b[2 + i // 8] >> (i % 8) & 1) for i in range(n)]

    def write_bit(self, addr, on):
        self._xfer(struct.pack(">BHH", 5, addr, 0xFF00 if on else 0), 5)

    def snapshot(self):
        x = self.read_bits(X(0), 8, fc=2)
        y = self.read_bits(Y(20), 8)
        return {"x": x, "y": y, "m_in": self.read_bits(M(0), 8), "m_out": self.read_bits(M(10), 8),
                "auto": self.read_bits(AUTO, 1)[0]}

class DVPRtu(DVPBase):
    """Modbus RTU on PLC COM2 (RS-485). PLC must be in RTU 8-bit mode."""
    def __init__(self): self.ser, self.unit, self.lock = None, 1, threading.Lock()
    @property
    def connected(self): return bool(self.ser and self.ser.is_open)

    def connect(self, port, baud=9600, parity="E", stopbits=1, unit=1, timeout=0.3, ascii_mode=True):
        """ascii_mode=True: Modbus ASCII 7 data bits (DVP COM2 factory default). False: RTU 8 data bits."""
        self.close(); self.ascii = ascii_mode
        self.ser = serial.Serial(port, int(baud), 7 if ascii_mode else 8, parity, int(stopbits), timeout=timeout)
        self.unit = int(unit)

    def close(self):
        if self.ser:
            try: self.ser.close()
            except Exception: pass
        self.ser = None

    def _xfer(self, pdu, plen):
        if not self.connected: raise IOError("Not connected")
        if self.ascii: return self._xfer_ascii(pdu, plen)
        f = bytes([self.unit]) + pdu; f += crc16(f)
        with self.lock:
            self.ser.reset_input_buffer(); self.ser.write(f); r = self.ser.read(plen + 3)
        if len(r) >= 5 and r[1] & 0x80 and crc16(r[:3]) == r[3:5]: raise IOError(f"PLC exception 0x{r[2]:02X}")
        if len(r) != plen + 3 or crc16(r[:-2]) != r[-2:] or r[0] != self.unit: raise IOError("PLC no response / bad CRC")
        return r[1:-2]

    def _xfer_ascii(self, pdu, plen):
        body = bytes([self.unit]) + pdu
        f = b":" + (body + bytes([-sum(body) & 0xFF])).hex().upper().encode() + b"\r\n"
        with self.lock:
            self.ser.reset_input_buffer(); self.ser.write(f); r = self.ser.read_until(b"\n")
        try: d = bytes.fromhex(r.strip()[1:].decode())
        except Exception: raise IOError("PLC no response / bad frame (ASCII)")
        if len(d) < 3 or sum(d) & 0xFF or d[0] != self.unit: raise IOError("PLC no response / bad LRC (ASCII)")
        if d[1] & 0x80: raise IOError(f"PLC exception 0x{d[2]:02X}")
        if len(d) != plen + 2: raise IOError("PLC bad response length")
        return d[1:-1]

class DVPTcp(DVPBase):
    def __init__(self): self.sock, self.tid, self.unit, self.lock = None, 0, 1, threading.Lock()
    @property
    def connected(self): return self.sock is not None

    def connect(self, ip, port=502, unit=1, timeout=0.5):
        self.close()
        self.sock = socket.create_connection((ip, int(port)), timeout=timeout); self.unit = int(unit)

    def close(self):
        if self.sock:
            try: self.sock.close()
            except Exception: pass
        self.sock = None

    def _recv(self, n):
        b = b""
        while len(b) < n:
            c = self.sock.recv(n - len(b))
            if not c: raise IOError("Connection closed")
            b += c
        return b

    def _xfer(self, pdu, plen=None):
        if not self.sock: raise IOError("Not connected")
        with self.lock:
            self.tid = (self.tid + 1) & 0xFFFF
            try:
                self.sock.sendall(struct.pack(">HHHB", self.tid, 0, len(pdu) + 1, self.unit) + pdu)
                hdr = self._recv(7); body = self._recv(struct.unpack(">H", hdr[4:6])[0] - 1)
            except (OSError, socket.timeout) as e:
                self.close(); raise IOError(f"PLC comm lost: {e}")
        if body[0] & 0x80: raise IOError(f"PLC exception 0x{body[1]:02X}")
        return body

