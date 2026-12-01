"""Manually check status and symbol LEDs on M-DOT-4 0x1F3E, field 2.

Print frames without connecting:
    python examples/example_panel_led.py red

Send one color and leave it visible for human confirmation:
    python examples/example_panel_led.py red --send --host 172.31.11.67

Test the symbol backlight, without enabling or changing the status indicator:
    python examples/example_panel_led.py red --target backlight

Backlight defaults to the RGB layout confirmed on this panel for red, green,
blue, white, and off after the user set brightness through a condition.
--backlight-format rgbw and --backlight-function 2 retain experimental variants.
white-led requires backlight with an explicit RGBW format and is unverified.
The RGBW red retry left the symbol white. Commands are runtime changes only.
They do not save panel configuration or restore its previous color.
Designer rules can override the result. A successful send is not a panel ACK.
"""

from __future__ import annotations

import argparse
import time

import can

from aioampio.codec.helper import generate_multican_payload

PANEL = 0x1F3E
OUTPUT = 2
CONTROLLER = 0x0F000000
COLORS = {
    "red": (255, 0, 0),
    "green": (0, 255, 0),
    "blue": (0, 0, 255),
    "white": (255, 255, 255),
}


def commands(
    color: str,
    target: str = "status",
    backlight_function: int = 1,
    backlight_format: str | None = None,
    brightness: int = 255,
) -> list[bytes]:
    """Select only field 2 on the requested LED surface."""
    if (
        not isinstance(brightness, int)
        or isinstance(brightness, bool)
        or not 0 <= brightness <= 255
    ):
        msg = "Brightness must be an integer in 0..255"
        raise ValueError(msg)
    if backlight_format is None:
        backlight_format = "rgb" if target == "backlight" else "rgbw"
    if backlight_function not in (1, 2):
        msg = "backlight_function must be 1 or 2"
        raise ValueError(msg)
    if backlight_format not in ("rgb", "rgbw"):
        msg = "backlight_format must be rgb or rgbw"
        raise ValueError(msg)
    if backlight_format == "rgb" and (target != "backlight" or color == "white-led"):
        msg = "RGB-only format requires backlight and has no separate white channel"
        raise ValueError(msg)
    mask = (1 << (OUTPUT - 1)).to_bytes(3, "little")
    if target == "backlight":
        if color == "off":
            rgbw = (0, 0, 0, 0)
        elif color == "white-led":
            rgbw = (0, 0, 0, 255)
        else:
            rgbw = (*COLORS[color], 0)
        channels = tuple(
            round(value * brightness / 255)
            for value in (rgbw[:3] if backlight_format == "rgb" else rgbw)
        )
        return [
            bytes.fromhex("0c070350") + bytes((backlight_function, *channels)) + mask
        ]
    if target != "status" or color == "white-led":
        msg = "white-led requires backlight; target must be status or backlight"
        raise ValueError(msg)
    if color == "off":
        return [bytes((0x30, 0xF9, 0, OUTPUT - 1))]
    return [
        bytes((0x30, 0xF9, 255, OUTPUT - 1)),
        bytes.fromhex("0c07036001")
        + bytes(round(value * brightness / 255) for value in COLORS[color])
        + mask,
    ]


def observe(bus: can.BusABC, seconds: float) -> bool:
    """Print received frames from this panel, without transmitting queries."""
    seen = False
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        message = bus.recv(timeout=min(0.2, deadline - time.monotonic()))
        if (
            message is not None
            and message.is_extended_id
            and not message.is_remote_frame
            and not message.is_error_frame
            and message.arbitration_id & 0xFFFF == PANEL
        ):
            seen = True
            print(
                f"RX {message.arbitration_id:08X}#{message.data.hex().upper()}",
                flush=True,
            )
    return seen


def main() -> None:
    """Run one bounded manual check, with dry-run as the default."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("color", choices=[*COLORS, "white-led", "off"])
    parser.add_argument("--target", choices=["status", "backlight"], default="status")
    parser.add_argument(
        "--brightness",
        type=int,
        default=255,
        help="Per-field level 0..255, applied by scaling RGB channels",
    )
    parser.add_argument("--backlight-function", type=int, choices=[1, 2], default=1)
    parser.add_argument(
        "--backlight-format",
        choices=["rgb", "rgbw"],
        help="Backlight layout (default: verified RGB for this panel)",
    )
    parser.add_argument("--send", action="store_true", help="Send the printed frames")
    parser.add_argument("--host", help="Waveshare gateway host")
    parser.add_argument("--port", type=int, default=20001)
    args = parser.parse_args()
    if args.send and not args.host:
        parser.error("--send requires --host")
    if not 0 <= args.brightness <= 255:
        parser.error("--brightness must be in 0..255")
    if args.color == "white-led" and args.target != "backlight":
        parser.error("white-led requires --target backlight")
    if args.color == "white-led" and args.backlight_format != "rgbw":
        parser.error("white-led requires explicit --backlight-format rgbw")
    if args.backlight_function != 1 and args.target != "backlight":
        parser.error("--backlight-function requires --target backlight")
    if args.backlight_format == "rgb" and (
        args.target != "backlight" or args.color == "white-led"
    ):
        parser.error(
            "RGB-only format requires backlight and has no separate white channel"
        )

    payloads = commands(
        args.color,
        args.target,
        args.backlight_function,
        args.backlight_format,
        args.brightness,
    )
    print(
        f"Panel 0x{PANEL:04X}, {args.target} field {OUTPUT}: {args.color}",
        flush=True,
    )
    for payload in payloads:
        print(f"Logical command: {payload.hex().upper()}", flush=True)
        for frame in generate_multican_payload(PANEL, payload):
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
        sent = 0
        for payload in payloads:
            for frame in generate_multican_payload(PANEL, payload):
                bus.send(
                    can.Message(
                        arbitration_id=CONTROLLER, is_extended_id=True, data=frame
                    ),
                    timeout=3.0,
                )
                sent += 1
                time.sleep(0.02)
            time.sleep(0.1)
        print(
            f"SENT {sent} frames. Waiting for visual confirmation; no automatic reset.",
            flush=True,
        )
        observe(bus, 2)


if __name__ == "__main__":
    main()
