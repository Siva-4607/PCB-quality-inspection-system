"""Test DVPRtu (RS-485 Modbus RTU) against a simulated DVP-12SE running the AUTO ladder.
(Servo driver is tested separately in sim_test.py.)"""
import os, pty, select, struct, threading, tty
from m54s_driver import crc16, M54S
from plc_driver import DVPRtu, X, Y, M, AUTO, OUT_MAP, IN_MAP
B = {}
def scan():
    for n, xa, ma in IN_MAP: B[ma] = B.get(AUTO, 0) and B.get(xa, 0)
    for n, ma, ya in OUT_MAP: B[ya] = B.get(AUTO, 0) and B.get(ma, 0)
def slave(fd, sid=1):
    while True:
        f = os.read(fd, 256)
        while select.select([fd], [], [], 0.02)[0]: f += os.read(fd, 256)
        asc = f[:1] == b":"
        if asc: f = bytes.fromhex(f.strip()[1:].decode()); f = f[:-1] + b"xx"
        elif crc16(f[:-2]) != f[-2:]: continue
        if f[0] != sid: continue
        fc, a, q = struct.unpack(">BHH", f[1:6])
        if fc in (1, 2):
            by = bytearray((q + 7) // 8)
            for i in range(q):
                if B.get(a + i): by[i // 8] |= 1 << (i % 8)
            out = bytes([sid, fc, len(by)]) + by
        elif fc == 5: B[a] = q == 0xFF00; scan(); out = f[:6]
        if asc: os.write(fd, b":" + (out + bytes([-sum(out) & 0xFF])).hex().upper().encode() + b"\r\n")
        else: os.write(fd, out + crc16(out))
def vport(target):
    m, s = pty.openpty(); tty.setraw(m); tty.setraw(s)
    threading.Thread(target=target, args=(m,), daemon=True).start(); return os.ttyname(s)
port = vport(slave)
p = DVPRtu(); p.connect(port, 9600, "E", 1, 1, ascii_mode=False)
B[X(3)] = True; scan(); s = p.snapshot(); assert s["x"][3] and not s["m_in"][3]
p.write_bit(M(10), True); assert not p.snapshot()["y"][0]
assert [o[2] for o in OUT_MAP] == list(range(0x510, 0x518)) and OUT_MAP[7][1] == M(17)
p.write_bit(AUTO, True); s = p.snapshot(); assert s["auto"] and s["m_in"][3] and s["y"][0], s
p.write_bit(M(17), True); assert p.snapshot()["y"][7]   # M17 -> Y27
p.write_bit(AUTO, False); s = p.snapshot(); assert not any(s["y"]) and not any(s["m_in"])
p.unit = 2
try: p.snapshot(); raise SystemExit("expected no response")
except IOError: pass
p.unit = 1; p.ascii = True   # pty cannot set 7 data bits; ASCII framing tested here
p.write_bit(AUTO, True); s = p.snapshot(); assert s["auto"] and s["m_in"][3], s
print("PLC RTU + ASCII TESTS PASSED")
