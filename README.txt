MOONS' M54S Controller (Modbus RTU over RS-485)

Run:  double-click run.bat   (needs Python 3 for Windows + USB-RS485 adapter on drive CN6/CN7)

Browser UI: double-click run_web.bat. It opens the local web interface at
http://127.0.0.1:8765 and keeps the Python backend on the hardware-connected PC.
The top navigation separates the Automation and Visual Inspection pages.
The web server binds to localhost only; other devices cannot access it. Close the
web server window to stop it. Do not run the desktop UI and web UI at the same time,
because only one program can own each COM port.

Drive settings (set once, via panel or MOONS software):
  P1-00 = 21   SCL/Modbus command mode
  P1-02 = 10   Modbus mode, no auto-enable, Q program not auto-run
  P1-13 = 5    Big-endian word order
  P1-15 = baud (1=9600 ... 5=115200), P1-16 = slave ID   -> power cycle after change

UI: Connect -> SERVO ON -> set Accel/Decel/Speed -> START / STOP / E-STOP. ALARM RESET clears alarms.
Status polls every 300 ms (registers 40001-40022). Status LED bits follow the standard MOONS
status-code definition; confirm with MOONS Host Command Reference. Alarm codes: manual section 11.6.

Read-only drive check (does not enable or move the motor):
  Close the main UI and other serial tools first, then run:
    python test_m54s_drive.py --port COM5 --baud 115200 --sid 1
  Use the drive's configured baud, stop bits, and slave ID if they differ. "Drive reports motion"
  is based on status reported by the drive; it does not physically verify the motor or load.
  If opening COM5 is denied, another program may own the port. Close it, confirm the adapter's
  COM number in Device Manager, and retry. The main UI already controls the MOONS' M54S drive.

sim_test.py = driver test against a simulated drive (Linux only).

--- PLC DVP-12SE integration (RS-485 Modbus RTU) ---
Two RS-485 links, two separate USB-RS485 adapters (two COM ports):
  Servo M54S : CN6/CN7       -> "Communication" panel (top)
  PLC DVP12SE: COM2 (RS-485) -> "PLC DVP-12SE" panel (bottom)  default 9600, E, 1, station 1
The UI refuses to open the same COM port for both.

PLC Mode: "ASCII 7E1" works with DVP factory default (no ladder change). For "RTU 8-bit" add at program start:
    LD   M1002
    MOV  H87  D1120   ; COM2 9600, 8 data, Even, 1 stop
    SET  M1120        ; keep COM2 settings
    SET  M1143        ; COM2 RTU mode
    MOV  K1   D1121   ; station number 1
(Verify D1120 bit values in the DVP-SE programming manual for other baud rates.)

UI PLC panel: AUTO button toggles M20.
Inputs:  X0-X7 green when ON, ORANGE if AUTO is ON but mirror M0-M7 does not match (ladder not running).
Outputs: click toggles M10-M17. Green = real output Y20-Y27 ON (extension module). Orange = commanded but output OFF.
Modbus addresses: X0=0x0400, Y20=0x0510 ... Y27=0x0517, M0=0x0800, M20=0x0814, M30=0x081E.

Heartbeat: the UI toggles M30 every 300 ms. Add this watchdog so the PLC drops AUTO and
all outputs if the PC / RS-485 link dies (otherwise outputs stay ON):
    LDP  M30
    ORF  M30
    OUT  M31
    LDI  M31
    TMR  T0  K20      ; 2.0 s without heartbeat
    LD   T0
    RST  M20
    ZRST M10 M17

Troubleshooting
  Drive exception 0x13 = value out of range. The log now names the register (JA/JL/JS) and value.
  On connect the UI reads P1-13 and logs the word order it uses (5 = Big, 133 = Little).
  PLC "no response": check Mode / baud / parity / station match D1120/D1121, and swap RS-485 A/B (+/-).

  IC Feeding + Feeding + Assembly + Rejection Automation
    The automation panel provides START AUTOMATION and STOP.
    START AUTOMATION requires both Servo and PLC connections. It enables M20, starts the
    conveyor using the jog values from the Servo & Motion panel, waits 3 seconds, then runs
    IC Feeding: Y23 turns ON, Y22 turns ON 4 seconds later, and Y23 turns OFF 2 seconds after
    that. Y22 stays ON until STOP. Feeding Automation follows: Y20 turns ON for 5 seconds,
    then Y24 turns ON for 5 seconds. Outputs are commanded through M10, M12, M13, and M14
    using the existing AUTO ladder mapping. Assembly Automation samples X2 every 50 ms on a
    best-effort basis. Each detected X2 rising edge stops the conveyor and pulses Y21 for
    2 seconds; 4 seconds after the trigger, it turns Y22 OFF and restarts the conveyor, then
    waits for X2 to clear before handling another activation. Pulses shorter than the sampling
    interval can still be missed; use a PLC-side latch for reliable capture of shorter pulses.
    STOP stops the conveyor, clears
    the Y20-Y24 and Y26 automation outputs, and disables M20. The UI shows live output indicators.

    Rejection Automation runs alongside the sequence. Keep Pi Live Inspection running; its
    latest camera verdict is valid for 3 seconds. On each X3 rising edge, a fresh anomalous
    verdict is consumed once and pulses Y26 (M16) for 2 seconds. A normal, stale, or missing
    verdict does not trigger Y26. X3 must return OFF before another rejection event. This
    requires one component at a time between camera inspection and X3; multiple items in
    transit need separate part tracking.

  Visual inspection
    The web UI uses the YOLOv8 detector at
    %USERPROFILE%\Downloads\pcb inspection demo.v2i.yolov8\pcb_yolov8n.pt.
    It detects "not ok" and "ok" objects in JPEG, PNG, or WebP images up to 8 MB, draws
    the detected boxes on the preview, and displays each class confidence. A "not ok"
    detection takes priority if both classes appear; no detections display NO PCB DETECTED.
    No-detection frames do not replace the last known camera verdict, which expires after
    3 seconds. Uploaded images are processed locally and are not saved.

  Raspberry Pi camera live inspection
    Camera capture uses SSH from the existing Windows web app; no separate Pi HTTP
    service or camera API server is required. Enable SSH on the Pi, ensure rpicam-jpeg is
    installed (Raspberry Pi OS Bookworm package: rpicam-apps), and keep the Pi and Windows
    PC on the same trusted private network. SSH uses port 22.

    Before connecting in the UI, run `ssh <pi-username>@<pi-ip-address>` once in Windows Terminal,
    verify the host-key fingerprint on the Pi, and accept it so Paramiko can validate the
    same key. In Visual Inspection, enter the Pi address, SSH username, and password, then
    select Connect Camera and Start Live Inspection. The password is used only for the
    in-memory SSH connection; it is not saved or logged. The app captures 640x480 JPEG
    frames about once per second and classifies them on Windows. The M54S+PLC web server
    remains localhost-only. Camera capture and defect status must be verified with the
    actual Pi camera and PCB.
