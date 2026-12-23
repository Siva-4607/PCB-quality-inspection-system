"""MOONS' M54S Modbus RTU driver (RS-485). Word order: big-endian (P1-13 = 5)."""
import struct, threading, serial

OP = {"ME": 0x9F, "MD": 0x9E, "AX": 0xBA, "CJ": 0x96, "SJ": 0xD8, "SK": 0xE1, "SKD": 0xE2}
# Standard MOONS status code (SC) bits - verify against MOONS Host Command Reference
SC_BITS = {0: "Enabled", 2: "Fault", 3: "In Position", 4: "Moving", 5: "Jogging",
           6: "Stopping", 9: "Alarm", 10: "Homing", 14: "Q Running"}

EXC = {0x01: "function not supported", 0x02: "illegal register", 0x03: "illegal data",
       0x12: "register read-only", 0x13: "value out of range"}

def crc16(b):
    c = 0xFFFF
    for x in b:
        c ^= x
        for _ in range(8):
            c = (c >> 1) ^ 0xA001 if c & 1 else c >> 1
    return bytes([c & 0xFF, c >> 8])

def s16(v): return v - 0x10000 if v & 0x8000 else v

class M54S:
    def __init__(self):
        self.ser, self.sid, self.lock, self.big = None, 1, threading.Lock(), True

    @property
    def connected(self): return bool(self.ser and self.ser.is_open)

    def connect(self, port, baud=115200, stopbits=1, sid=1, timeout=0.3):
        self.close()
        self.ser = serial.Serial(port, int(baud), 8, "N", int(stopbits), timeout=timeout)
        self.sid = int(sid)

    def detect_word_order(self):
        """Read P1-13 (PR) at 40289: 5 = big-endian, 133 = little-endian."""
        hi, lo = self.read(40289, 2)
        if hi == 0 and lo: self.big = True
        elif lo == 0 and hi: self.big = False
        pr = (hi << 16 | lo) if self.big else (lo << 16 | hi)
        return pr, "Big-endian" if self.big else "Little-endian"

    def _long_words(self, v):
        hi, lo = struct.unpack(">HH", struct.pack(">i", int(v)))
        return (hi, lo) if self.big else (lo, hi)

    def _long(self, a, b):
        v = (a << 16 | b) if self.big else (b << 16 | a)
        return v - (1 << 32) if v >> 31 else v

    def close(self):
        if self.ser:
            try: self.ser.close()
            except Exception: pass
        self.ser = None

    def _xfer(self, pdu, rlen):
        if not self.connected: raise IOError("Not connected")
        f = bytes([self.sid]) + pdu
        f += crc16(f)
        with self.lock:
            self.ser.reset_input_buffer()
            self.ser.write(f)
            r = self.ser.read(rlen)
        if len(r) >= 5 and r[1] & 0x80 and crc16(r[:3]) == r[3:5]:
            raise IOError(f"Drive exception 0x{r[2]:02X} ({EXC.get(r[2], 'unknown')})")
        if len(r) != rlen or crc16(r[:-2]) != r[-2:] or r[0] != self.sid:
            raise IOError("No response / bad CRC")
        return r

    def read(self, reg, n):
        r = self._xfer(struct.pack(">BHH", 3, reg - 40001, n), 5 + 2 * n)
        return struct.unpack(f">{n}H", r[3:-2])

    def write1(self, reg, val):
        self._xfer(struct.pack(">BHH", 6, reg - 40001, val & 0xFFFF), 8)

    def write_longs(self, reg, vals):
        data = b"".join(struct.pack(">HH", *self._long_words(v)) for v in vals)
        n = 2 * len(vals)
        self._xfer(struct.pack(">BHHB", 0x10, reg - 40001, n, 2 * n) + data, 8)

    def cmd(self, name): self.write1(40125, OP[name])

    def set_jog(self, accel_rps2, decel_rps2, speed_rps):
        # JA, JL (1/6 rps/s) and JS (1/240 rps) at 40339..40344
        for reg, name, val in ((40339, "JA", round(accel_rps2 * 6)), (40341, "JL", round(decel_rps2 * 6)),
                               (40343, "JS", round(speed_rps * 240))):
            try: self.write_longs(reg, [val])
            except IOError as e: raise IOError(f"{name} ({reg}) = {val}: {e}")

    def status(self):
        w = self.read(40001, 22)
        L = lambda i: self._long(w[i], w[i + 1]) & 0xFFFFFFFF
        sc = L(2)
        return {"alarm": L(0), "status": sc, "do": w[4], "di": w[5],
                "pos": struct.unpack(">i", struct.pack(">I", L(6)))[0],
                "enc": struct.unpack(">i", struct.pack(">I", L(10)))[0],
                "vel": s16(w[16]) / 240, "temp": s16(w[18]) / 10, "bus": w[21] / 10,
                "flags": {n: bool(sc >> b & 1) for b, n in SC_BITS.items()}}
