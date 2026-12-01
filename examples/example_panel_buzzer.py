"""Print or send one finite buzzer action to M-DOT-4 0x1F3E.

Dry run, without connecting:
    python examples/example_panel_buzzer.py beep

Play a short notification through the public controller API:
    python examples/example_panel_buzzer.py beep --send --host 172.31.11.67

Choose a tone and duration, or send an explicit stop:
    python examples/example_panel_buzzer.py beep --tone 20 --seconds 1
    python examples/example_panel_buzzer.py stop

Add --send --host HOST to transmit. Playback always has a native finite limit.
No persistent settings are written. A successful send is not an audible ACK.
"""

from __future__ import annotations

import argparse
import asyncio

from aioampio import AmpioBridge

PANEL = 0x1F3E
BUZZER = "00001f3e_buzzer"


async def run(args: argparse.Namespace) -> None:
    """Use the real resource, validation, and CAN encoder in both modes."""
    api = AmpioBridge(
        {
            "devices": [
                {
                    "can_id": PANEL,
                    "model": 8,
                    "name": "Study M-DOT-4",
                    "panel_buzzers": [{"id": "buzzer", "name": "Study buzzer"}],
                }
            ]
        },
        interface="waveshare",
        channel="can0",
        host=args.host,
        port=args.port,
    )
    await api.initialize()

    async def print_frame(can_id: int, data: bytes) -> None:
        print(f"DRY RUN {can_id:08X}#{data.hex().upper()}", flush=True)

    if not args.send:
        api.send = print_frame
    try:
        if args.send:
            print(
                "Receive-only preflight: waiting up to 10 seconds for 0x1F3E.",
                flush=True,
            )
            await api.start()
            async with asyncio.timeout(10):
                await api.wait_connected()
                while api.module_metrics[PANEL].last_rx_age_s is None:
                    await asyncio.sleep(0.05)
        if args.action == "stop":
            await api.panel_buzzers.stop(BUZZER)
        else:
            await api.panel_buzzers.beep(BUZZER, tone=args.tone, seconds=args.seconds)
            if args.seconds > 2.55:
                # Renewal needs this connection until playback finishes.
                while api.panel_buzzers[BUZZER].is_on is True:
                    await asyncio.sleep(0.05)
        if args.send:
            print(
                f"Submitted {args.action}: {api.module_metrics[PANEL].tx_total} CAN frames.",
                flush=True,
            )
        else:
            print("DRY RUN complete: no connection opened.")
    finally:
        await api.stop()


def main() -> None:
    """Default to printing frames; require an explicit flag for transmission."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["beep", "stop"])
    parser.add_argument("--tone", type=int, default=6)
    parser.add_argument("--seconds", type=float, default=0.2)
    parser.add_argument("--send", action="store_true")
    parser.add_argument("--host")
    parser.add_argument("--port", type=int, default=20001)
    args = parser.parse_args()
    if args.send and not args.host:
        parser.error("--send requires --host")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
