"""MOONS' M54S Controller - one window: comms, servo ON/OFF, jog start/stop, alarm & status."""
import tkinter as tk, time
from tkinter import ttk
from serial.tools import list_ports
from m54s_driver import M54S, SC_BITS
from plc_driver import DVPRtu, IN_MAP, OUT_MAP, AUTO, HEARTBEAT
from automation import PlcIO, Sequencer

POLL_MS = 300

class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Melcon - M54S Servo + DVP-12SE PLC Controller")
        self.drv, self.errs = M54S(), 0
        self.plc, self.hb, self.plc_ok = DVPRtu(), False, False
        self.seq = None
        self.v = {k: tk.StringVar(value=d) for k, d in [("port", ""), ("baud", "115200"), ("stop", "1"),
                  ("sid", "1"), ("ja", "100"), ("jl", "100"), ("js", "-4"), ("pcom", ""), ("pmode", "ASCII 7E1"), ("pbaud", "9600"), ("ppar", "E"), ("pstop", "1"), ("unit", "1")]}
        self._comm(); self._ctrl(); self._stat(); self._plc(); self._automation(); self._logbox()
        self.refresh_ports(); self.after(POLL_MS, self.poll)

    def _comm(self):
        f = ttk.LabelFrame(self, text="Communication (Modbus RTU)"); f.grid(row=0, column=0, columnspan=2, sticky="ew", padx=6, pady=4)
        ttk.Label(f, text="Port").grid(row=0, column=0)
        self.cb = ttk.Combobox(f, textvariable=self.v["port"], width=10); self.cb.grid(row=0, column=1)
        ttk.Button(f, text="↻", width=3, command=self.refresh_ports).grid(row=0, column=2)
        for c, (lbl, k, vals) in enumerate([("Baud", "baud", ["9600", "19200", "38400", "57600", "115200"]),
                                           ("Stop bits", "stop", ["1", "2"])]):
            ttk.Label(f, text=lbl).grid(row=0, column=3 + 2 * c)
            ttk.Combobox(f, textvariable=self.v[k], values=vals, width=7, state="readonly").grid(row=0, column=4 + 2 * c)
        ttk.Label(f, text="Slave ID").grid(row=0, column=7)
        ttk.Spinbox(f, from_=1, to=31, textvariable=self.v["sid"], width=4).grid(row=0, column=8)
        self.bconn = ttk.Button(f, text="Connect", command=self.toggle_conn); self.bconn.grid(row=0, column=9, padx=4)
        self.lconn = tk.Label(f, text="● Disconnected", fg="gray"); self.lconn.grid(row=0, column=10)

    def _ctrl(self):
        f = ttk.LabelFrame(self, text="Servo & Motion"); f.grid(row=1, column=0, sticky="nsew", padx=6, pady=4)
        btn = lambda t, c, r, col, **kw: tk.Button(f, text=t, width=12, command=c, **kw).grid(row=r, column=col, padx=3, pady=3)
        btn("SERVO ON", lambda: self.send("ME"), 0, 0, bg="#2e7d32", fg="white")
        btn("SERVO OFF", lambda: self.send("MD"), 0, 1, bg="#757575", fg="white")
        btn("ALARM RESET", lambda: self.send("AX"), 0, 2, bg="#f9a825")
        for r, (lbl, k) in enumerate([("Accel (rps/s)", "ja"), ("Decel (rps/s)", "jl"), ("Speed (rps, - = rev)", "js")], 1):
            ttk.Label(f, text=lbl).grid(row=r, column=0, sticky="e")
            ttk.Entry(f, textvariable=self.v[k], width=10).grid(row=r, column=1, sticky="w")
        btn("APPLY SPEED", self.apply_jog, 2, 2)
        btn("START", self.start, 4, 0, bg="#1565c0", fg="white")
        btn("STOP", lambda: self.send("SJ"), 4, 1, bg="#ef6c00", fg="white")
        btn("E-STOP", lambda: self.send("SK"), 4, 2, bg="#c62828", fg="white")

    def _stat(self):
        f = ttk.LabelFrame(self, text="Drive Status"); f.grid(row=1, column=1, sticky="nsew", padx=6, pady=4)
        self.sv = {}
        for r, (k, lbl) in enumerate([("alarm", "Alarm code"), ("status", "Status code"), ("pos", "Position (pulses)"),
                                      ("vel", "Speed (rps)"), ("temp", "Drive temp (°C)"), ("bus", "DC bus (V)"),
                                      ("di", "Inputs"), ("do", "Outputs")]):
            ttk.Label(f, text=lbl).grid(row=r, column=0, sticky="w")
            self.sv[k] = tk.Label(f, text="-", width=18, anchor="w", font=("Consolas", 10)); self.sv[k].grid(row=r, column=1)
        g = tk.Frame(f); g.grid(row=8, column=0, columnspan=2, pady=4)
        self.leds = {}
        for i, n in enumerate(SC_BITS.values()):
            self.leds[n] = tk.Label(g, text=n, width=10, bg="#ddd", relief="groove"); self.leds[n].grid(row=i // 3, column=i % 3, padx=1, pady=1)

    def _logbox(self):
        self.log_t = tk.Text(self, height=8, font=("Consolas", 9)); self.log_t.grid(row=4, column=0, columnspan=2, sticky="ew", padx=6, pady=4)

    def _plc(self):
        f = ttk.LabelFrame(self, text="PLC DVP-12SE (RS-485 Modbus RTU, COM2) - AUTO program I/O"); f.grid(row=3, column=0, columnspan=2, sticky="ew", padx=6, pady=4)
        h = tk.Frame(f); h.grid(row=0, column=0, columnspan=6, sticky="w")
        self.cbp = ttk.Combobox(h, textvariable=self.v["pcom"], width=9)
        for c, (lbl, w) in enumerate([("Port", self.cbp),
                ("Mode", ttk.Combobox(h, textvariable=self.v["pmode"], values=["ASCII 7E1", "RTU 8-bit"], width=9, state="readonly")),
                ("Baud", ttk.Combobox(h, textvariable=self.v["pbaud"], values=["9600", "19200", "38400", "57600", "115200"], width=7, state="readonly")),
                ("Parity", ttk.Combobox(h, textvariable=self.v["ppar"], values=["E", "N", "O"], width=3, state="readonly")),
                ("Stop", ttk.Combobox(h, textvariable=self.v["pstop"], values=["1", "2"], width=3, state="readonly")),
                ("Station", ttk.Spinbox(h, from_=1, to=254, textvariable=self.v["unit"], width=4))]):
            ttk.Label(h, text=lbl).grid(row=0, column=2 * c, padx=(6, 1)); w.grid(row=0, column=2 * c + 1)
        self.bplc = ttk.Button(f, text="Connect PLC", command=self.toggle_plc); self.bplc.grid(row=0, column=6, padx=4)
        self.lplc = tk.Label(f, text="● Disconnected", fg="gray"); self.lplc.grid(row=0, column=7)
        self.bauto = tk.Button(f, text="AUTO (M20) OFF", width=16, command=self.toggle_auto); self.bauto.grid(row=0, column=8, padx=6)
        g = tk.Frame(f); g.grid(row=1, column=0, columnspan=9, sticky="w", pady=3)
        tk.Label(g, text="Inputs  X / M").grid(row=0, column=0, sticky="w")
        self.lx = [tk.Label(g, text=f"{n}\n{'M%d' % i}", width=6, bg="#ddd", relief="groove") for i, (n, _, _) in enumerate(IN_MAP)]
        for i, l in enumerate(self.lx): l.grid(row=0, column=i + 1, padx=1)
        tk.Label(g, text="Outputs (click)").grid(row=1, column=0, sticky="w")
        self.by = []
        for i, (n, m, _) in enumerate(OUT_MAP):
            b = tk.Button(g, text=f"{n}\nM{10 + i}", width=6, bg="#ddd", command=lambda i=i: self.toggle_out(i)); b.grid(row=1, column=i + 1, padx=1, pady=2); self.by.append(b)
        self.plc_last = None

    def _automation(self):
        f = ttk.LabelFrame(self, text="IC Feeding + Feeding + Assembly Automation"); f.grid(row=2, column=0, columnspan=2, sticky="ew", padx=6, pady=4)
        self.bseq = tk.Button(f, text="START AUTOMATION", width=18, command=self.start_automation,
                              bg="#1565c0", fg="white")
        self.bseq.grid(row=0, column=0, padx=6, pady=4)
        self.bsseq = tk.Button(f, text="STOP", width=12, command=self.stop_automation,
                               bg="#ef6c00", fg="white")
        self.bsseq.grid(row=0, column=1, padx=3, pady=4)
        self.seq_state = tk.StringVar(value="Idle")
        ttk.Label(f, text="State:").grid(row=0, column=2, padx=(12, 2))
        ttk.Label(f, textvariable=self.seq_state, width=42).grid(row=0, column=3, sticky="w")
        ttk.Label(f, text="Outputs:").grid(row=0, column=4, padx=(10, 2))
        self.automation_y_leds = {}
        for col, tag in enumerate(("Y20", "Y21", "Y22", "Y23", "Y24"), 5):
            led = tk.Label(f, text=f"{tag} OFF", width=8, bg="#ddd", relief="groove")
            led.grid(row=0, column=col, padx=2, pady=4)
            self.automation_y_leds[tag] = led

    def toggle_plc(self):
        if self.plc.connected:
            self.plc.close(); self.bplc["text"] = "Connect PLC"; self.lplc.config(text="● Disconnected", fg="gray"); self.log("PLC disconnected"); return
        port = self.v["pcom"].get()
        if self.drv.connected and port == self.v["port"].get(): self.log("PLC port must be different from servo port"); return
        try:
            self.plc.connect(port, self.v["pbaud"].get(), self.v["ppar"].get(), self.v["pstop"].get(), self.v["unit"].get(),
                             ascii_mode=self.v["pmode"].get().startswith("ASCII"))
            self.bplc["text"] = "Disconnect PLC"; self.log(f"PLC port {port} opened")
        except Exception as e: self.log(f"PLC connect failed: {e}")

    def _automation_state(self, name, **info):
        detail = " ".join(f"{key}={value}" for key, value in info.items() if value is not None)
        text = name if not detail else f"{name}: {detail}"
        self.after(0, lambda: self.seq_state.set(text))

    def automation_servo_start(self):
        if not self.drv.connected:
            raise IOError("Servo is not connected")
        if not self.apply_jog():
            raise IOError("Invalid jog settings")
        self.send("ME")
        self.send("CJ")

    def automation_servo_stop(self):
        self.send("SJ")

    def start_automation(self):
        if not self.plc.connected:
            self.log("Automation requires a connected PLC")
            return
        if not self.drv.connected:
            self.log("Automation requires a connected M54S servo")
            return
        if self.seq and self.seq.thread and self.seq.thread.is_alive():
            self.log("Automation is already running")
            return

        io = PlcIO(
            lambda addr, on, what: self.plc_write(addr, on, what),
            self.automation_servo_start,
            self.automation_servo_stop,
            lambda: bool(self.plc_last and self.plc_last["x"][2]),
        )
        self.seq = Sequencer(io, on_state=self._automation_state)
        self.seq.start()
        self.log("Automation sequencer started")

    def stop_automation(self):
        if self.seq:
            self.seq.stop()
        self.automation_servo_stop()

    def plc_write(self, addr, on, what):
        try: self.plc.write_bit(addr, on); self.log(f"PLC {what} -> {'ON' if on else 'OFF'}")
        except Exception as e: self.log(f"PLC write failed: {e}")

    def toggle_auto(self):
        if self.plc_last: self.plc_write(AUTO, not self.plc_last["auto"], "AUTO M20")

    def toggle_out(self, i):
        if not self.plc_last: return
        if not self.plc_last["auto"]: self.log("AUTO (M20) is OFF - outputs blocked by ladder"); return
        self.plc_write(OUT_MAP[i][1], not self.plc_last["m_out"][i], f"M{10 + i} ({OUT_MAP[i][0]})")

    def poll_plc(self):
        if not self.plc.connected:
            if self.plc_ok: self.log("PLC link lost"); self.plc_ok = False
            self.bplc["text"] = "Connect PLC"; self.lplc.config(text="● Disconnected", fg="gray"); self.plc_last = None
            return
        try:
            self.hb = not self.hb; self.plc.write_bit(HEARTBEAT, self.hb)
            s = self.plc_last = self.plc.snapshot(); self.plc_ok = True
            self.lplc.config(text="● Online", fg="green")
            self.bauto.config(text=f"AUTO (M20) {'ON' if s['auto'] else 'OFF'}", bg="#43a047" if s["auto"] else "#ddd")
            for tag, bit in (("Y20", 0), ("Y21", 1), ("Y22", 2), ("Y23", 3), ("Y24", 4)):
                on = s["y"][bit]
                self.automation_y_leds[tag].config(text=f"{tag} {'ON' if on else 'OFF'}",
                                                   bg="#43a047" if on else "#ddd")
            for i, l in enumerate(self.lx):
                mism = s["auto"] and s["x"][i] != s["m_in"][i]
                l.config(bg="#fb8c00" if mism else ("#43a047" if s["x"][i] else "#ddd"))
            for i, b in enumerate(self.by):
                on, cmd = s["y"][i], s["m_out"][i]
                b.config(bg="#43a047" if on else ("#fb8c00" if cmd and s["auto"] else "#ddd"))
        except Exception as e:
            self.plc_err = getattr(self, "plc_err", 0) + 1
            if self.plc_err == 3: self.log(f"PLC comm error: {e}")
            if self.plc_err >= 3: self.lplc.config(text="● No response", fg="red"); self.plc_last = None
            return
        self.plc_err = 0

    def log(self, m):
        self.log_t.insert("end", time.strftime("%H:%M:%S ") + m + "\n"); self.log_t.see("end")

    def refresh_ports(self):
        ports = [p.device for p in list_ports.comports()]
        self.cb["values"] = ports
        if hasattr(self, "cbp"): self.cbp["values"] = ports
        if ports and not self.v["port"].get(): self.v["port"].set(ports[0])
        if len(ports) > 1 and not self.v["pcom"].get(): self.v["pcom"].set(ports[1])

    def toggle_conn(self):
        if self.drv.connected:
            self.drv.close(); self.bconn["text"] = "Connect"; self.lconn.config(text="● Disconnected", fg="gray"); self.log("Disconnected"); return
        if self.plc.connected and self.v["port"].get() == self.v["pcom"].get(): self.log("Servo port must be different from PLC port"); return
        try:
            self.drv.connect(self.v["port"].get(), self.v["baud"].get(), self.v["stop"].get(), self.v["sid"].get())
            self.bconn["text"] = "Disconnect"; self.errs = 0; self.log(f"Opened {self.v['port'].get()}")
            try: pr, order = self.drv.detect_word_order(); self.log(f"Drive P1-13 (PR) = {pr} -> {order}")
            except Exception as e: self.log(f"Word-order check failed ({e}); using Big-endian")
        except Exception as e:
            detail = str(e)
            if (isinstance(e, PermissionError) or getattr(e, "errno", None) == 13 or
                    "permissionerror(13" in detail.lower() or "access is denied" in detail.lower()):
                self.log(f"Connect failed: {detail}")
                self.log("COM port is in use or access is denied. Close other serial tools or copies of this app, verify the adapter's COM port, then retry. No drive command was sent.")
            else:
                self.log(f"Connect failed: {detail}")

    def send(self, name):
        try: self.drv.cmd(name); self.log(f"Sent {name}")
        except Exception as e: self.log(f"{name} failed: {e}")

    def apply_jog(self):
        try:
            a, d, s = (float(self.v[k].get()) for k in ("ja", "jl", "js"))
            if not (0 < a <= 5000 and 0 < d <= 5000 and abs(s) <= 100): raise ValueError("value out of range")
            self.drv.set_jog(a, d, s); self.log(f"Jog set: JA {round(a*6)}, JL {round(d*6)}, JS {round(s*240)} (accel {a}, decel {d}, speed {s} rps)"); return True
        except Exception as e: self.log(f"Apply failed: {e}"); return False

    def start(self):
        if self.apply_jog(): self.send("CJ")

    def poll(self):
        if self.drv.connected:
            try:
                s = self.drv.status(); self.errs = 0
                self.lconn.config(text="● Online", fg="green")
                self.sv["alarm"].config(text=f"0x{s['alarm']:08X}", fg="red" if s["alarm"] else "black")
                self.sv["status"].config(text=f"0x{s['status']:08X}")
                for k, fmt in (("pos", "{}"), ("vel", "{:.2f}"), ("temp", "{:.1f}"), ("bus", "{:.1f}")): self.sv[k].config(text=fmt.format(s[k]))
                for k in ("di", "do"): self.sv[k].config(text=f"{s[k]:012b}")
                for n, on in s["flags"].items():
                    bad = n in ("Fault", "Alarm")
                    self.leds[n].config(bg=("#e53935" if bad else "#43a047") if on else "#ddd", fg="white" if on else "black")
            except Exception as e:
                self.errs += 1
                if self.errs == 3: self.log(f"Comm error: {e}")
                if self.errs >= 3: self.lconn.config(text="● No response", fg="red")
        self.poll_plc()
        self.after(POLL_MS, self.poll)

if __name__ == "__main__":
    App().mainloop()
