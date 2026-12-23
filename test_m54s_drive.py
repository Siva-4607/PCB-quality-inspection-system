"""Read-only communication and status check for a MOONS' M54S drive."""
import argparse

from m54s_driver import M54S


def main():
    parser = argparse.ArgumentParser(description="Read MOONS' M54S drive status without moving the motor.")
    parser.add_argument("--port", default="COM5", help="Serial port (default: COM5)")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--stopbits", type=int, choices=(1, 2), default=1)
    parser.add_argument("--sid", type=int, default=1, help="Modbus slave ID")
    args = parser.parse_args()

    drive = M54S()
    try:
        drive.connect(args.port, args.baud, args.stopbits, args.sid)
        pr, word_order = drive.detect_word_order()
        status = drive.status()
    except Exception as exc:
        detail = str(exc)
        if (isinstance(exc, PermissionError) or getattr(exc, "errno", None) == 13 or
                "permissionerror(13" in detail.lower() or "access is denied" in detail.lower()):
            print(f"Cannot open {args.port}: access denied. Close any app using the port (including the main UI), verify the COM port, and retry.")
        else:
            print(f"Drive test failed: {detail}")
        return 1
    finally:
        drive.close()

    flags = status["flags"]
    moving = flags.get("Moving", False) or flags.get("Jogging", False) or abs(status["vel"]) > 0.01
    print(f"Communication: OK ({args.port}, {args.baud} baud, slave {args.sid})")
    print(f"Word order: {word_order} (P1-13 = {pr})")
    print(f"Alarm: 0x{status['alarm']:08X}")
    print(f"Servo enabled: {'yes' if flags.get('Enabled') else 'no'}")
    print(f"Drive reports motion: {'yes' if moving else 'no'}")
    print(f"Speed: {status['vel']:.2f} rps; position: {status['pos']} pulses")
    print(f"Drive temperature: {status['temp']:.1f} C; DC bus: {status['bus']:.1f} V")
    if status["alarm"]:
        print("Check the drive alarm code and MOONS' manual before enabling or moving the motor.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
