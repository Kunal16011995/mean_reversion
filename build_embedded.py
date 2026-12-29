#!/usr/bin/env python3
"""Build a packaged binary for the MCX spread engine.

This script:
  1. Reads CONFIG_MCX.ini and dashboard.html.
  2. Generates _embedded.py so strategy rules and HTML are baked into the binary.
  3. Compiles mcx_spread_dhan.py to a standalone executable with Nuitka.

Run inside the project venv after installing Nuitka and a C compiler.
"""
import os
import subprocess
import sys

BASE = os.path.dirname(os.path.abspath(__file__))


def main():
    # Read protected assets
    config_path = os.path.join(BASE, "CONFIG_MCX.ini")
    html_path = os.path.join(BASE, "dashboard.html")

    with open(config_path, "r", encoding="utf-8") as fh:
        strategy_ini = fh.read()

    with open(html_path, "r", encoding="utf-8") as fh:
        dashboard_html = fh.read()

    # Generate embedded module
    embedded_path = os.path.join(BASE, "_embedded.py")
    with open(embedded_path, "w", encoding="utf-8") as fh:
        fh.write("# Auto-generated: strategy config + dashboard HTML baked into the binary.\n")
        fh.write("STRATEGY_INI = ")
        fh.write(repr(strategy_ini))
        fh.write("\n\n")
        fh.write("DASHBOARD_HTML = ")
        fh.write(repr(dashboard_html))
        fh.write("\n")
    print(f"Generated {embedded_path}")

    # Compile engine binary
    print("\nCompiling MCX engine with Nuitka (this may take a few minutes)...")
    cmd = [
        sys.executable, "-m", "nuitka",
        "--standalone",
        "--follow-imports",
        "--include-module=_embedded",
        "--include-module=synth_ladder",
        "--include-module=depth20",
        "--include-module=synth_orders",
        "--output-dir=dist",
        "mcx_spread_dhan.py",
    ]
    subprocess.run(cmd, cwd=BASE, check=True)
    print("\nBuild complete.")
    print(f"Engine binary: {os.path.join(BASE, 'dist', 'mcx_spread_dhan.dist', 'mcx_spread_dhan')}")


if __name__ == "__main__":
    main()
