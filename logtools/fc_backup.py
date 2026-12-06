"""Dump the full CLI config (diff all) of a Rotorflight FC to a file.

The plain fc_cli.py drain window is too short for `diff all` (hundreds of
lines), so this reads until the line goes quiet for a while.

Usage:  python logtools/fc_backup.py <port> <outfile> [cmd]
"""
import sys, time, serial

port = sys.argv[1]
outfile = sys.argv[2]
cmd = sys.argv[3] if len(sys.argv) > 3 else "diff all"


def drain(ser, idle=1.5, hard=45.0):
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
    return buf.decode("utf-8", "replace")


with serial.Serial(port, 115200, timeout=0.1) as ser:
    ser.setDTR(False)
    ser.setRTS(False)
    time.sleep(0.3)
    ser.reset_input_buffer()
    ser.write(b"#\r\n")
    time.sleep(0.8)
    drain(ser, idle=0.4, hard=2.0)
    ser.reset_input_buffer()
    ser.write(cmd.encode() + b"\r\n")
    txt = drain(ser)
    ser.write(b"exit\r\n")
    time.sleep(0.2)

txt = txt.replace("\r", "")
with open(outfile, "w", encoding="utf-8", newline="\n") as f:
    f.write(txt)

lines = [l for l in txt.split("\n") if l.strip() and not l.strip().startswith("#")]
print(f"wrote {outfile}: {len(txt.splitlines())} lines, {len(lines)} settings")
