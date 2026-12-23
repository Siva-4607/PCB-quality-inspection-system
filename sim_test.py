"""Test M54S driver against a simulated drive on a virtual serial port (Linux pty)."""
import os, select, pty, struct, threading, time, tty
from m54s_driver import M54S, crc16
R = {i: 0 for i in range(40001, 40400)}
def setl(reg, v): v &= 0xFFFFFFFF; R[reg], R[reg + 1] = v >> 16, v & 0xFFFF
def getl(reg): v = (R[reg] << 16) | R[reg + 1]; return v - (1 << 32) if v >> 31 else v
setl(40001, 0); setl(40289, 5); R[40019] = 352; R[40022] = 3100
def opcode(op):
    sc = R[40004]
    if op == 0x9F: sc |= 1
    elif op == 0x9E: sc &= ~0x31
    elif op == 0x96 and sc & 1: sc |= 0x30; R[40017] = getl(40343) & 0xFFFF
    elif op in (0xD8, 0xE1): sc &= ~0x30; R[40017] = 0
    elif op == 0xBA: setl(40001, 0)
    R[40004] = sc
def slave(fd):
    buf = b""
    while True:
        buf += os.read(fd, 256)
        while select.select([fd], [], [], 0.02)[0]: buf += os.read(fd, 256)
        f, buf = buf, b""
        if crc16(f[:-2]) != f[-2:]: continue
        fn, addr = f[1], struct.unpack(">H", f[2:4])[0] + 40001
        if fn == 3:
            n = struct.unpack(">H", f[4:6])[0]; out = bytes([1, 3, 2 * n]) + b"".join(struct.pack(">H", R[addr + i]) for i in range(n))
        elif fn == 6:
            R[addr] = struct.unpack(">H", f[4:6])[0]; out = f[:6]
            if addr == 40125: opcode(R[addr])
        elif fn == 16:
            n = struct.unpack(">H", f[4:6])[0]
            for i in range(n): R[addr + i] = struct.unpack(">H", f[7 + 2 * i:9 + 2 * i])[0]
            out = f[:6]
        os.write(fd, out + crc16(out))
m, s = pty.openpty(); tty.setraw(m); tty.setraw(s)
threading.Thread(target=slave, args=(m,), daemon=True).start()
d = M54S(); d.connect(os.ttyname(s), 115200, 1, 1)
assert d.detect_word_order() == (5, "Big-endian")
d.set_jog(100, 100, -4); assert (getl(40339), getl(40341), getl(40343)) == (600, 600, -960)
d.cmd("ME"); assert d.status()["flags"]["Enabled"]
d.cmd("CJ"); st = d.status(); assert st["flags"]["Jogging"] and st["vel"] == -4.0, st
d.cmd("SJ"); st = d.status(); assert not st["flags"]["Moving"] and st["vel"] == 0
setl(40001, 0x20); assert d.status()["alarm"] == 0x20; d.cmd("AX"); assert d.status()["alarm"] == 0
d.cmd("MD"); st = d.status(); assert not st["flags"]["Enabled"]
R[40289], R[40290] = 133, 0; assert d.detect_word_order() == (133, "Little-endian")
d.set_jog(100, 100, -4); assert (R[40343], R[40344]) == (0xFC40, 0xFFFF)
print("temp", st["temp"], "bus", st["bus"]); print("ALL TESTS PASSED")
