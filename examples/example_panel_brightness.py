"""Check panel-level brightness on M-DOT-4 0x1F3E, without saving a rule.

Run from the repository root. Dry-run is the default:
    python -m examples.example_panel_brightness 20 20
    python -m examples.example_panel_brightness 20 20 --send --host 172.31.11.67

Restore the values captured from the configurator:
    python -m examples.example_panel_brightness 100 100 --send --host 172.31.11.67

The first percentage sets symbol backlighting, the second sets status indicators.
Their roles were visually verified on this panel. The status 20-to-100 change
was not visually distinguishable; setting status brightness to zero extinguished
the enabled blue indicator. This action has no field mask and addresses the whole panel.
It leaves colors and output switches alone. Existing rules can override it.
Successful transmission is not a panel acknowledgement or visual confirmation.
"""

from __future__ import annotations

import argparse
import time

import can

from aioampio.codec.helper import generate_multican_payload
from examples.example_panel_led import CONTROLLER, PANEL, observe


def brightness_command(backlight_percent: int, status_percent: int) -> bytes:
    """Build the captured asserted-trigger B0 action with validated percentages."""
    for value in (backlight_percent, status_percent):
        if (
            not isinstance(value, int)
            or isinstance(value, bool)
            or not 0 <= value <= 100
        ):
            msg = "Brightness percentages must be integers in 0..100"
            raise ValueError(msg)
    return bytes.fromhex("0c0703b0") + bytes((backlight_percent, status_percent))


def percent(value: str) -> int:
    """Reject values outside the percentage range before opening a connection."""
    number = int(value)
    if not 0 <= number <= 100:
        msg = "Brightness must be in 0..100 percent"
        raise argparse.ArgumentTypeError(msg)
    return number


def main() -> None:
    """Send one panel-level action after a receive-only connection check."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "backlight_percent", type=percent, help="Symbol brightness, 0..100%%"
    )
    parser.add_argument(
        "status_percent", type=percent, help="Status LED brightness, 0..100%%"
    )
    parser.add_argument("--send", action="store_true", help="Send the printed frames")
    parser.add_argument("--host", help="Waveshare gateway host")
    parser.add_argument("--port", type=int, default=20001)
    args = parser.parse_args()
    if args.send and not args.host:
        parser.error("--send requires --host")
    payload = brightness_command(args.backlight_percent, args.status_percent)
    frames = generate_multican_payload(PANEL, payload)
    print(
        f"Panel 0x{PANEL:04X}: symbols {args.backlight_percent}%, "
        f"status LEDs {args.status_percent}% (whole panel)",
        flush=True,
    )
    print(f"Logical command: {payload.hex().upper()}", flush=True)
    for frame in frames:
        print(f"  {CONTROLLER:08X}#{frame.hex().upper()}", flush=True)
    if not args.send:
        print("DRY RUN: no connection opened and no frames sent.")
        return
    with can.Bus(
        interface="waveshare",
        channel="can0",
        host=args.host,
        port=args.port,
        timeout=3.0,
        ignore_config=True,
    ) as bus:
        print(
            "Receive-only preflight: waiting up to 10 seconds for this panel.",
            flush=True,
        )
        if not observe(bus, 10):
            msg = "No broadcast from panel 0x1F3E observed; no commands sent."
            raise SystemExit(msg)
        for frame in frames:
            bus.send(
                can.Message(arbitration_id=CONTROLLER, is_extended_id=True, data=frame),
                timeout=3.0,
            )
            time.sleep(0.02)
        print(f"SENT {len(frames)} frames. No automatic brightness reset.", flush=True)
        observe(bus, 2)


if __name__ == "__main__":
    main()
