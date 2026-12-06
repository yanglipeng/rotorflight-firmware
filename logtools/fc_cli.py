"""Minimal Rotorflight CLI client over USB VCP.

Usage:  python logtools/fc_cli.py <port> "cmd1" "cmd2" ...
Reads the config, never writes. Enter CLI with '#', exit with 'exit'.
"""
import sys, time, serial

port = sys.argv[1]
cmds = sys.argv[2:] or ["version"]

def drain(ser, wait=0.25):
    out = b""
    t0 = time.time()
    while time.time() - t0 < wait:
        n = ser.in_waiting
        if n:
            out += ser.read(n)
            t0 = time.time()
        else:
            time.sleep(0.02)
    return out.decode("utf-8", "replace")

with serial.Serial(port, 115200, timeout=0.1) as ser:
    ser.setDTR(False); ser.setRTS(False)
    time.sleep(0.3)
    ser.reset_input_buffer()
    ser.write(b"#\r\n")
    banner = drain(ser, 1.2)
    if "cli" not in banner.lower():
        print("[!] no CLI prompt; raw banner:")
        print(banner)
    for c in cmds:
        ser.write(c.encode() + b"\r\n")
        print(f"### {c}")
        print(drain(ser, 0.7).replace("\r", ""))
    ser.write(b"exit\r\n")
    time.sleep(0.2)
