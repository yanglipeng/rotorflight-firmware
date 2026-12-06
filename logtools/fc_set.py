"""Send CLI commands to a Rotorflight FC, in order, and print the replies.

Writes are only performed with `set`/`save`, so the caller is explicit about
them. Each command is echoed with its output so a failed `set` (unknown name,
out of range) is visible instead of silently ignored.

Usage:  python logtools/fc_set.py <port> "cmd1" "cmd2" ...
"""
import sys, time, serial

port = sys.argv[1]
cmds = sys.argv[2:]
if not cmds:
    raise SystemExit("no commands")


def drain(ser, idle=0.6, hard=20.0):
    buf = b""
    t0 = time.time()
    last = time.time()
    while time.time() - t0 < hard:
        n = ser.in_waiting
        if n:
            buf += ser.read(n)
            last = time.time()
        else:
            if buf and time.time() - last > idle:
                break
            time.sleep(0.02)
    return buf.decode("utf-8", "replace").replace("\r", "")


with serial.Serial(port, 115200, timeout=0.1) as ser:
    ser.setDTR(False)
    ser.setRTS(False)
    time.sleep(0.3)
    ser.reset_input_buffer()
    ser.write(b"#\r\n")
    time.sleep(0.8)
    banner = drain(ser, idle=0.4, hard=2.0)
    if "cli" not in banner.lower():
        print("[!] no CLI prompt, raw:")
        print(banner)
    for c in cmds:
        ser.write(c.encode() + b"\r\n")
        out = drain(ser, idle=0.5, hard=8.0).strip()
        print(f"### {c}")
        if out:
            print(out)
    ser.write(b"exit\r\n")
    time.sleep(0.2)
