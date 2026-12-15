#!/usr/bin/env python3
"""Argument refusals of tools/desktop_drm_smoke.c. Every case below must exit 2 before any device node is opened."""
import os
import subprocess
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main():
    with tempfile.TemporaryDirectory() as d:
        exe = os.path.join(d, "smoke")
        subprocess.run(["gcc", "-O0", "-Wall", "-Wextra", "-Werror", "-o", exe,
                        os.path.join(ROOT, "tools/desktop_drm_smoke.c")], check=True)
        # a positional path before --card would be silently replaced by the card, or replace it: refuse
        for args in (["/dev/nvidia-modeset", "--card", "/dev/dri/card1"],
                     ["/dev/nvidia-modeset", "--card=/dev/dri/card1"],
                     ["/dev/dri/card1", "--card", "/dev/dri/card2"]):
            cp = subprocess.run([exe, *args], capture_output=True, text=True, timeout=10)
            assert cp.returncode == 2, (args, cp.returncode, cp.stdout, cp.stderr)
            assert "--card must come before positional arguments" in cp.stderr, (args, cp.stderr)
        for args in (["--card"], ["--card="], ["--connector"], ["--bogus"], ["a", "b", "c"]):
            cp = subprocess.run([exe, *args], capture_output=True, text=True, timeout=10)
            assert cp.returncode == 2, (args, cp.returncode, cp.stderr)
    print("desktop smoke args: ok")


if __name__ == "__main__":
    main()
