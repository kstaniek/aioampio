# aioampio

An asyncio library for Ampio devices using python-can. Requires Python 3.12 or newer; Python 3.12, 3.13, and 3.14 are tested in CI.

## Library boundary

`aioampio` is a standalone asyncio library. It owns CAN transport, Ampio frame
encoding and decoding, resource models, state notifications, and commands.
It must run without Home Assistant installed and must not import Home Assistant
or depend on its event bus, registries, entities, or configuration entries.

Consumer integrations adapt the public library API to their own lifecycle and
state model. Home Assistant entities, service mappings, fixtures, and compatibility
tests belong in `hacs-ampio`, not in this package. Library tests use synthetic CAN
frames and callbacks; `tests/test_library_boundary.py` additionally blocks Home
Assistant imports in a fresh interpreter while initializing the library.

## Version 2

### Native installation-wide events (2.11.0)

Subscribe to actual incoming event occurrences independently of cached resource
states. Repeated identical frames are delivered repeatedly; subscribing does not
replay a previous event. The callback runs on the bridge event loop and should
return quickly. Both synchronous and asynchronous callbacks are supported.

```python
remove = bridge.native_events.subscribe(lambda event: print(
    event.number, event.value, event.source_can_id, event.sequence
))
await bridge.native_events.send(34)       # Classic numbered pulse
await bridge.native_events.send(290, 0)  # Ampio 2.0, including value zero
remove()                                # Idempotent unsubscribe
```

Classic and valued events share the same number space. Some legacy conditions
compare only the low byte and ignore the value: event 290 can therefore activate
a rule for event 34. This behavior was confirmed on the user's buzzer test and
does not validate Ampio 2.0 value support. Check the actual rules before choosing
numbers for a physical test.

Numbers are 0–65535, values are 0–255. Omit the value for a classic event.
`NativeEvent` also contains `protocol`, `received_at`, and `frame_type`.
An event is not a state topic and is never placed in `StateStore`. Listening opens
CAN filters to receive unknown senders; ordinary unknown-device states remain
filtered when a configured device whitelist exists. Unsubscribing restores the
whitelist. Callbacks persist across transport reconnects without cached replay.

Transmission uses the existing transport and raises `AmpioTransmissionError`
when it cannot send. It never simulates receipt or queues a command for a future
connection. The default source is controller ID `0x0F000000`; override it with
`source_can_id=` only when you have chosen an appropriate 29-bit sender ID.
Do not use the vendor's internal `0xFFFFFFFF` local-MAC sentinel as a CAN ID.

The classic FE2B four-byte encoding is confirmed by original vendor firmware.
Current Designer condition compilation establishes a LE16 event number and U8
value at byte 4 for Ampio 2.0; the decoder accepts FE2B and legacy FE8B. The
classic transmit path with controller ID `0x0F000000` was confirmed on physical
panel buzzers. Valued event 34 with value 1 was received from Designer through
the real server. Value-dependent behavior in a compatible module remains
experimental; offline tests are not hardware acceptance.
HA configuration, entities, actions and automation examples are documented in
[hacs-ampio native events](https://github.com/kstaniek/hacs-ampio/blob/main/docs/native-events.md).

### Read-only module discovery (2.9.0 candidate)

`DiscoveryScanner` and `DiscoveryOptions` are public APIs for explicitly scanning
an independently owned python-can bus. The runtime package includes identity,
legacy name/Info3 and F22 metadata/function-count decoding. It does not require
the separate `ampio-discovery` CLI checkout or Home Assistant. Native condition
and flash transfers are excluded from this API. The caller owns transport setup,
serialization with other scanners, cancellation and bus shutdown; HA additionally
enforces an outgoing metadata request allowlist. Scanner defaults are bounded;
`conditions=True` is rejected. Unknown models, protocol values, raw observations,
and ambiguous metadata remain visible in the returned inventory.

```python
from aioampio import DiscoveryOptions, DiscoveryScanner

inventory = DiscoveryScanner(bus, DiscoveryOptions(rounds=2)).run().to_dict()
```

This is synchronous I/O and belongs in a worker for asynchronous consumers. The
67 metadata-discovery tests use a virtual bus and recorded decoder vectors, and
never connect to physical hardware. See `aioampio/discovery/PROVENANCE.md` for the
source snapshot used for the metadata-only port.

### Wired binary-input button events (2.9.0 candidate)

The local input-event extension permits `touch_buttons` on existing physical
binary inputs of other known device models, including MROL (model 3). The public
controller and event payload stay the same as for M-DOT. Configure exactly one
`binout.1..24` or `bin.1..144` input per resource; these limits describe decoded
state banks, not a module's physical input count. Keep the actual module mapping.
M-DOT retains its model-specific field limits and `binout` bindings. Output
feedback (`binout.25+`), flags, analog states, compound mappings, duplicate event
inputs, and resource-ID collisions are rejected.

```yaml
devices:
  - can_id: 0x196a
    model: 3
    name: Blinds module
    touch_buttons:
      - id: input1
        name: Bathroom button
        states: [binout.1]
        long_press_ms: 800
        double_press_ms: 400
```

The existing receive-only recognizer emits `press`, `release`, `long_press`, and
`double_press` from boolean state transitions. Input broadcasts must be enabled;
no command is sent to change a module mode. `INPUT_BUTTON_STATE_LIMITS` in
`aioampio.models.config` advertises this validation capability to local consumers.
This change is prepared for 2.9.0 and is not included in the published 2.8.0 package. Synthetic MROL frame
replays cover both decoded banks and all gesture types; physical wired-button
acceptance remains pending.

### Touch panels (2.5.0)

Configure each physical touch field explicitly under `touch_buttons`. These
are read-only input resources in `bridge.touch_buttons`; they do not send CAN
commands. The existing `FE 0F` decoder supplies `binout.1`, `binout.2`, etc.

```yaml
devices:
  - can_id: 0x1f3e # Replace with your panel's actual CAN ID.
    model: 8       # M-DOT-4
    name: Study panel
    touch_buttons:
      - id: button1
        name: Study button 1
        states: [binout.1]
        long_press_ms: 800
        double_press_ms: 400
      - id: button4
        name: Study button 4
        states: [binout.4]
```

| CAN model | DeviceType | Physical fields |
| --- | --- | --- |
| 33 | MDOT2 | 2 (since 2.7.0) |
| 8 | MDOT4 | 4 |
| 32 | MDOT6 | 6 (since 2.7.0) |
| 11 | MDOT9 | 9 (since 2.7.0) |
| 27 | MDOT15 | 15 (since 2.7.0) |

Model IDs follow [Ampio's device catalog](https://github.com/ampio-com/node-red-contrib-ampio/blob/master/ampioin/db/devtypes.json).
The initial supported model is M-DOT-4. On 2026-12-01, a receive-only capture
from the user's panel at `0x1F3E` confirmed inputs 1-4, a 2.908-second hold,
and a double tap with a 140 ms release-to-press gap. The fixture in
`tests/fixtures/mdot4_touch_inputs.json` preserves the raw frames and relative
arrival times; its regression test replays them through the decoder and
gesture controller. The first 824 ms interaction also exceeds the default
800 ms long-press threshold. PCB and firmware versions were not recorded;
this evidence does not establish acceptance for other firmware or models.
The running controller was also checked directly against the same panel:
button 1 emitted two press/release pairs followed by `double_press` (214 ms
between the first release and second press), then `press`, `long_press` after
802 ms while still held, and `release`. The receive-only monitor rejected any
attempt to transmit through the bridge and was closed after validation.
Input broadcasts must be enabled on the panel. Other models can be added
after checking their CAN type, physical field count, and input mapping.
Display widgets, RFID, gestures from M-DOT-GEST,
and panel backlight or buzzer commands are outside this API.

```python
from aioampio.controllers.events import EventType
from aioampio.models.touch_button import TouchButton


def on_button(event: EventType, button: TouchButton) -> None:
    print(button.id, button.event_type, button.event_sequence, button.pressed)


unsubscribe = bridge.touch_buttons.subscribe(
    on_button,
    id_filter="00001f3e_button1",
    event_filter=EventType.BUTTON_EVENT,
)
# Call unsubscribe() when your consumer is unloaded.
```

Each `BUTTON_EVENT` callback receives a separate resource snapshot. Its
`event_type` is a `TouchButtonEvent` string enum: `press`, `release`,
`long_press`, or `double_press`. `event_sequence` increases for every gesture,
including repeated actions of the same type. `RESOURCE_UPDATED` reports
changes to the input's `pressed` state; filter on `BUTTON_EVENT` when acting
on gestures. Resource IDs, owner lookup, area metadata, and subscription
filters follow the other controllers.

Press and release events are immediate. A long press fires once while held,
after `long_press_ms` (default 800 ms), followed by release when the button is
released. A double press fires on completion of two short taps whose intervening
release-to-press gap is at most `double_press_ms` (default 400 ms). Both taps
also emit their ordinary press/release events. A long press cannot form half
of a double press; three rapid taps produce one double and one unpaired tap.
Timing uses the local event loop's monotonic clock and reflects frame arrival
times, so gateway buffering and missing transitions can affect recognition.
These are locally derived gestures, separate from rules configured in Ampio
Designer. The library does not emit a delayed single-click event.

The first input report after initialization or reconnect establishes a baseline
and emits no gesture. A button already held at that point must be released
before a new press can be recognized. Disconnect, stop, deletion, and controller
close cancel pending holds; click sequences do not span sessions. Unchanged
periodic broadcasts do not repeat actions. Initial state is unknown (`None`).

Exactly one `binout` state in the model's physical input range is required per
resource. Duplicate touch inputs, resource-ID collisions, unsupported models,
and invalid timing values fail configuration validation. Ordinary binary
sensors may observe the same input under a different ID.

Home Assistant consumers can adapt `BUTTON_EVENT` to an event entity with
these four event types. That adapter belongs in `hacs-ampio`; this library
does not import Home Assistant or automatically create its entities.

#### M-DOT-2, M-DOT-6 and M-DOT-9 (2.7.0)

Models 33 (`MDOT2`), 32 (`MDOT6`) and 11 (`MDOT9`) use the same explicitly
configured touch, panel-light and buzzer APIs as M-DOT-4 and M-DOT-15.
Their physical field limits are 2, 6 and 9 respectively. A touch input uses
`binout.N`; each field can expose independent `backlight` and `status` RGB
resources, and each module can expose one buzzer. All four gesture types
(press, release, long press and double press) are available.
See [`examples/touch_panels.yaml`](examples/touch_panels.yaml) for each model's
last physical field. LCD content is outside these APIs.

Model IDs follow the Ampio catalog linked above. Field counts and physical
features follow the [M-DOT-2](https://help.ampio.com/en/modules/m-dot-2/),
[M-DOT-6](https://help.ampio.com/en/modules/m-dot-6/) and
[M-DOT-9](https://help.ampio.com/en/modules/m-dot-9/) manuals.
Automated tests cover all configured inputs, independent status feedback,
gestures, terminal-field LED masks, power indices, buzzer commands and field
bounds for all five supported models. These use synthetic frames and mocked
transmission; physical acceptance on M-DOT-2/6/9 remains pending.

#### M-DOT-15 / M-DOT-15LCD (2.7.0)

Model 27 is `DeviceType.MDOT15`. It supports explicitly configured touch
inputs `binout.1` through `binout.15`, two independent RGB light surfaces per
field, and one module-wide buzzer through the existing panel APIs. Use the
same gesture thresholds as M-DOT-4. Field 10 uses `binout.10`, LED mask
`0x000200` and status power index 9; status feedback is `binout.34`.
Field 15 uses mask `0x004000`, status index 14 and feedback `binout.39`.
Fields 0 and 16 are rejected before connecting. M-DOT-4 remains limited to
its four physical fields. See [`examples/mdot15.yaml`](examples/mdot15.yaml).

Ampio's [device catalog](https://github.com/ampio-com/node-red-contrib-ampio/blob/master/ampioin/db/devtypes.json)
identifies model 27 as M-DOT-15LCD. The
[M-DOT-15 manual](https://help.ampio.com/en/modules/m-dot-15/) documents fifteen
touch fields, RGB symbol backlights, status LEDs and a buzzer. This extension
uses the existing M-DOT command formats and input/output bit mapping.
Tests cover synthetic broadcasts, gestures, high-field masks and encoded
commands; no M-DOT-15 hardware capture or physical LED/buzzer acceptance has
been performed. The physical evidence below applies to M-DOT-4 only.
LCD display content is outside this extension.

#### Panel RGB light resources (2.6.0)

Version 2.6.0 adds `bridge.panel_lights` for M-DOT-4 (model 8).
Each field can expose two independent resources: its `backlight` symbol and
its `status` indicator. The complete eight-light configuration is in
[`examples/touch_panel.yaml`](examples/touch_panel.yaml), beside the existing
read-only touch-button inputs.

```yaml
panel_lights:
  - id: symbol2
    name: Study symbol 2
    field: 2
    surface: backlight
  - id: status2
    name: Study status 2
    field: 2
    surface: status
```

```python
await bridge.panel_lights.set_state(
    "00001f3e_symbol2", on=True, rgb_color=(255, 255, 255), brightness=64
)
await bridge.panel_lights.set_state("00001f3e_status2", on=False)
# Explicit global control, separate from all per-field light commands:
await bridge.panel_lights.set_panel_brightness("00001f3e", 100, 100)
```

Per-field brightness is 0..255 and scales only that field's RGB channels.
Keep the two global panel brightness gains at 100% for the full range.
Per-field commands never change those gains. A lower global gain or a local
brightness condition affects the physical result. Off/on retains the last
nonzero requested color and relative brightness. Initialization and reconnect
send no LED commands.

RGB and relative brightness are requested state, published only after the
complete transmission succeeds. They are not verified panel readback. A failed
or cancelled partial transmission marks on/off unknown and does not remember
an unsubmitted color. Session boundaries also mark on/off unknown while retaining
requested color. Status on/off additionally follows `binout.25` through
`binout.28`; touch inputs `binout.1` through `binout.4` are kept separate.
No color or brightness broadcast was observed in the saved panel captures.
This does not rule out additional broadcast settings in the configurator.

The companion hacs-ampio 0.11.0 integration exposes these resources as RGB lights with
brightness and assumed state, independently of its existing RGBW light path.
Its `examples/panel_led_mirror.yaml` uses ordinary HA automation to copy another
lamp's on/off and brightness into a green status indicator. Replace its source
and target entity IDs. Avoid competing native rules for the same panel LEDs.
Use aioampio 2.6.0 with hacs-ampio 0.11.0 or newer. Restart Home Assistant
fully after updating the integration and its runtime dependency.

#### Panel buzzer (2.6.0)

Configure one module-wide buzzer under an M-DOT-4 (model 8), independently of
its touch fields and lights:

```yaml
panel_buzzers:
  - id: buzzer
    name: Study buzzer
```

```python
await bridge.panel_buzzers.beep("00001f3e_buzzer")  # tone 6, 200 ms
await bridge.panel_buzzers.beep("00001f3e_buzzer", tone=20, seconds=1)
await bridge.panel_buzzers.beep("00001f3e_buzzer", seconds=10)
await bridge.panel_buzzers.stop("00001f3e_buzzer")
```

`beep` accepts tones 1..32 and 0.01..655.35 **real seconds**, rounded to the
nearest 10 ms. The simple native payload is `0C 07 03 70 01 tone duration_u8`;
the duration byte counts 10 ms ticks and caps one command at **2.55 s**.
Zero duration is rejected. Longer playback renews a finite 2.55 s command every
2.5 s and sends `0C 07 03 70 00 06 00` near the requested end. `stop`, a new
play command, resource replacement/removal, and disconnect cancel old renewals.
After disconnect, the last submitted native tone expires within 2.55 s; no
playback is resumed automatically. Long playback needs the host connection and
is approximate under event-loop or CAN congestion. The 655.35 s limit is the
API's maximum total duration, not a single-frame duration.

For **M-DOT-15 (model 27)**, the library automatically selects the older
`09 00 tone duration_u8` command when the module's protocol is **below 22**.
Protocol 22 and newer use the action-test format described above. No buzzer
format option is needed. The device's optional `protocol` metadata is supplied
by discovery/the host application, alongside PCB and software version, and is
preserved in configuration round-trips. Unknown protocol (`None` or omitted)
retains the existing action-test behavior; PCB/software values are not used to
guess a protocol. Other M-DOT models retain their existing format.

The legacy duration follows the vendor editor's **100 ms** convention and rounds
upward after the API's 10 ms quantization, so a positive request below 100 ms
sends one nonzero tick. One native command is limited to **25.5 s**; longer
requests renew finite commands every 25 s. `stop()` submits a finite silent-tone
replacement `09 00 00 01`. No command requests a zero-duration latch, and
disconnect cancels renewal without sending or replaying anything. After
disconnect, the last legacy command can remain active for up to 25.5 s under
the vendor time convention.

Audible legacy playback was confirmed on **M-DOT-15, PCB 2, software 10032,
protocol 11, CAN 0x21E1**, using tone 6 and raw duration 20. Exact timing, other
tones, and early cancellation by the silent replacement were not independently
measured on that hardware. Automated tests cover encoding, protocol selection
and lifecycle; they do not extend physical acceptance to other revisions.
This adds no legacy symbol/status RGB command.

All buzzer and panel-light commands share a destination lock so their
multiframe fragments cannot interleave. No stored touch-press sound settings
are changed. Runtime volume control is not exposed because this format has no
verified amplitude field. Native sequence commands were silent in two tests on
this panel and are excluded from the API.

`is_on` is **assumed playback**, not readback. It starts unknown, becomes on
after successful initial transmission, and turns off at the estimated native
end or after the long-playback OFF submission. A failed/cancelled partial
transfer, failed renewal, or session boundary makes it unknown. Startup and
reconnect send no sound commands. Native panel conditions can override playback.
Do not use this estimated state as confirmation of an audible alarm.

The user audibly confirmed simple tone-6 playback, approximately one second for
duration byte 100, and continuous 10-second playback using finite refreshes.
Designer displayed **25.5 s** for byte 255, but hardware calibration established
**10 ms per tick**, not the display's apparent 100 ms. The API uses real time.
The captured Designer frames are in
[`tests/fixtures/mdot4_buzzer_designer.json`](tests/fixtures/mdot4_buzzer_designer.json);
audible observations and failed sequence experiments are in
[`tests/fixtures/mdot4_buzzer_manual_results.json`](tests/fixtures/mdot4_buzzer_manual_results.json).
These are human timing observations, not instrumented audio measurements.
Other panel models remain unsupported here.

Ampio documents event-driven buzzers in its
[M-DOT tutorial](https://help.ampio.com/en/installer-tutorials/buzzer-notifications-in-m-dot-modules/).
The initial raw-frame reference was the original author's
[M-DOT-9 research](https://github.com/pszypowicz/ampio-mqtt/blob/main/docs/panel-writes.md#panel-buzzer);
this M-DOT-4 implementation is qualified by the local capture and audible tests.

The companion hacs-ampio 0.11.0 integration maps this resource to a `siren` entity with
on/off, tone, and duration. It defaults to a 200 ms notification; HA's standard
`duration` field uses whole seconds (1..655). Install aioampio 2.6.0 and
hacs-ampio 0.11.0 or newer, then restart Home Assistant fully.

[`examples/example_panel_buzzer.py`](examples/example_panel_buzzer.py) prints
frames without connecting by default. `--send --host HOST` waits for a fresh
broadcast from panel `0x1F3E`, then transmits only the selected buzzer action.
The example waits for long playback to finish before closing the connection:

```sh
python examples/example_panel_buzzer.py beep
python examples/example_panel_buzzer.py beep --seconds 10 --send --host 172.31.11.67
python examples/example_panel_buzzer.py stop --send --host 172.31.11.67
```

#### Manual status LED check

On 2026-12-01, the user visually confirmed red, green, blue, white, and off
on the status indicator for output 2 of M-DOT-4 `0x1F3E`. Each command was
sent separately through the Waveshare gateway. The final off command was
also followed by a panel broadcast changing from `FE0F000000030000` to
`FE0F000000010000`. The test ended with the indicator off.

The logical commands used were:

| Operation | Payload |
| --- | --- |
| Enable output 2 before each color | `30 F9 FF 01` |
| Red | `0C 07 03 60 01 FF 00 00 02 00 00` |
| Green | `0C 07 03 60 01 00 FF 00 02 00 00` |
| Blue | `0C 07 03 60 01 00 00 FF 02 00 00` |
| White | `0C 07 03 60 01 FF FF FF 02 00 00` |
| Disable output 2 | `30 F9 00 01` |

The output index in `30 F9` is zero-based. The color action uses RGB bytes
and a three-byte little-endian field mask. `02 00 00` selects field 2 only.
`generate_multican_payload()` wraps these commands for destination `0x1F3E`,
and the resulting frames use extended arbitration ID `0x0F000000`.

Run `python examples/example_panel_led.py red` to inspect frames without
opening a connection. Add `--send --host <gateway-host>` to send one test.
The script targets only this panel and output. It waits for a panel broadcast
before sending, then closes the connection without resetting the indicator.
Replace `red` with `green`, `blue`, `white`, or `off` for the other checks.

This verifies the status indicator on this specific panel. PCB and firmware
versions were not recorded. Other fields and models, restart persistence,
and long-term interaction with Designer rules were not tested. Color has no
verified readback in aioampio. These raw commands remain separate from the
read-only `touch_buttons` API.

#### Verified symbol backlight control

On 2026-12-01, the user visually confirmed red, green, blue, white, and off
for symbol 2 of M-DOT-4 `0x1F3E`. This panel takes RGB without a W byte:

```text
0C 07 03 50 01 RR GG BB MASK
```

`MASK` is three bytes, little-endian. `02 00 00` selects field 2 only.
The status indicator uses a separate action, `60`, as documented above.

| Symbol 2 operation | Verified logical payload |
| --- | --- |
| Red | `0C 07 03 50 01 FF 00 00 02 00 00` |
| Green | `0C 07 03 50 01 00 FF 00 02 00 00` |
| Blue | `0C 07 03 50 01 00 00 FF 02 00 00` |
| White | `0C 07 03 50 01 FF FF FF 02 00 00` |
| Off | `0C 07 03 50 01 00 00 00 02 00 00` |

The user reported that green remained steadily visible. That observation does
not establish a measured hold time or restart persistence. The final off was
visually confirmed, and symbol 2 was left off. The user then confirmed that
symbols 1, 3, and 4 remained white, establishing field selection in this test.
Those fields were not commanded. PCB and firmware versions were not recorded,
so this evidence does not qualify other boards, firmware, or models.

The user enabled field 2's backlight-active setting and added a condition
setting symbol and status brightness to 100%. The panel was initially dark.
After all symbols were visibly white, the RGBW red command
`0C 07 03 50 01 FF 00 00 00 02 00 00` left symbol 2 white. The RGB-only command
then turned it red, and the remaining tests above succeeded. Earlier attempts
while the panel was dark were inconclusive. The runtime command for brightness
itself was not identified during the color tests; the subsequent capture is
described below. No brightness or persistent configuration changes were sent
by the color test script.

The manual script defaults to the verified RGB layout for `--target backlight`:

```sh
python examples/example_panel_led.py red --target backlight
python examples/example_panel_led.py red --target backlight --send --host <gateway-host>
```

The first command only prints frames. Replace `red` with `green`, `blue`,
`white`, or `off`. The script remains restricted to panel `0x1F3E`, field 2.
It wraps logical payloads with `generate_multican_payload()` and transmits on
extended arbitration ID `0x0F000000`. `--backlight-format rgbw` and
`--backlight-function 2` retain experimental alternatives. `white-led` requires
explicit RGBW format and has not been accepted on this panel.

The raw manual-test payloads and visual confirmations are recorded in
`tests/fixtures/mdot4_led_manual_results.json`. These are user observations and
commands sent by the test script, not an automated hardware test or color
readback. `touch_buttons` remains a read-only input API.

#### Verified panel brightness control

M-DOT-4 `0x1F3E` accepts runtime brightness independently of its saved conditions:

```text
0C 07 03 B0 BACKLIGHT_PERCENT STATUS_PERCENT
```

The first byte sets symbol backlighting, and the second sets status-indicator
brightness. Values are decimal percentages from 0 to 100, encoded as bytes
(`14` hex = 20%, `64` hex = 100%). The action affects the entire panel and has
no field mask. Colors and output on/off are separate controls.

| Direct logical payload | User-confirmed physical observation |
| --- | --- |
| `0C 07 03 B0 14 14` | White symbols 1, 3, and 4 dimmed; symbol 2 stayed off |
| `0C 07 03 B0 64 14` | Symbols 1, 3, and 4 returned to full brightness; symbol 2 stayed off |
| `0C 07 03 B0 64 64` | No visible difference perceived in the blue status indicator after changing the second byte from 20 to 100 |
| `0C 07 03 B0 64 00` | The enabled blue status indicator went dark; the reported output bit remained on (`FE0F000000020000`) |

Changing only the first byte identified symbol brightness. Setting only the
second byte to zero identified status brightness. Intermediate status brightness
levels have not been visually qualified. PCB and firmware remain unknown, and
restart persistence has not been tested. Existing module conditions can reapply
their own values.

Run from the repository root, with symbol percentage first and status percentage
second:

```sh
python -m examples.example_panel_brightness 20 100
python -m examples.example_panel_brightness 20 100 --send --host <gateway-host>
python -m examples.example_panel_brightness 100 100 --send --host <gateway-host>
```

The first command is a dry-run. Both arguments are required integers in 0..100.
The script is restricted to this panel, checks for received broadcasts before
sending, and does not save a condition or modify persistent configuration.
It uses `generate_multican_payload()` and extended arbitration ID `0x0F000000`.

The configurator's Test execution is preserved in
`tests/fixtures/mdot4_panel_brightness.json`: 22 complete logical commands,
each consisting of four addressed CAN fragments. Nine assert/release pairs
contained `64 64`, and two contained `00 64`. Press sends trigger state `03`;
release sends `00`. The script reproduces the asserted action. The fixture
separately records the direct script tests and user visual confirmations.
After the tests, `0C 07 03 B0 64 64` restored both brightness values to 100%.
The test status indicator 2 was switched off with `30 F9 00 01`, followed by
the panel report `FE0F000000000000`. No capture monitors remain running.

#### Configuration capture evidence

A receive-only capture recorded the user's configurator saving white backlighting
and blue status indicators to `0x1F3E`. The frames and panel reply are preserved
in `tests/fixtures/mdot4_panel_configuration.json`. All 66 transfer indices
(`0x00` through `0x41`) were present. Command `0x0C` carried a `00 00` transfer
header, 128 parameter bytes, and a `57 BE` footer. The panel replied `0F 00`,
followed by the configurator's `0C FF` command. The reply semantics are unknown.

Parameter offsets 1-3 contain `FF FF FF`, and offsets 4-6 contain `00 00 FF`.
These are candidate RGB color fields consistent with the requested settings
and the [older-board layout notes](https://github.com/pszypowicz/ampio-mqtt/blob/dcd3a81bd46dd857221dc69d809ab7e79c22b6bf/docs/description-records.md).
Backlight activity and brightness offsets remain unverified. The initial
[RGBW action format](https://github.com/pszypowicz/ampio-mqtt/blob/dcd3a81bd46dd857221dc69d809ab7e79c22b6bf/docs/panel-writes.md)
from that implementation was insufficient for the tested panel's runtime color
control, as shown by the RGBW/RGB comparison above.

`tests/fixtures/mdot4_panel_configuration_followup.json` records another save
at 11:30:54 Europe/Warsaw. Only offsets 22 and 23 changed, from `00 00` to
`01 64` (decimal 1 and 100). The footer changed to `58 23`. Both footers match
the unsigned sum of their 128 parameter bytes modulo 65536, encoded big-endian.
Broader protocol applicability remains unverified. The user reported adding a
condition setting symbol and status brightness to 100%, but that does not map
these two offsets to particular fields or prove when the condition executed.

The same capture observed external output commands `15 01 NN` / `15 00 NN`
and fragmented `30 F9 01 NN` / `30 F9 00 NN` for indices 0 and 1, followed by
matching `FE 0F` output bits. Their visible effects were not confirmed. They
are not evidence of symbol brightness control. All capture monitors are stopped.

### Native MLED light groups (2.2.0)

Add `light_groups` alongside a model-17 device's ordinary `lights`:

```yaml
light_groups:
  - id: sofa
    name: MLED Sofa
    members: [light11, light12, light13, light14, light15, light16]
    area: Salon
```

Members must be existing non-RGBW dimmable lights on that module, with distinct
command outputs in 1–16. Local and already qualified member IDs are accepted.
The group is an additional resource in `bridge.lights`, with an ID such as
`00001e5f_light_group_sofa` and resolved `members`. Existing member IDs and
commands are preserved. Unsupported models, missing or duplicate members,
nested groups, output bounds, and resource-ID collisions fail validation.

`await bridge.lights.set_state(group_id, on=True, brightness=128)` sends exactly
one `0x14` frame with a little-endian mask (0xFC00 for outputs 11–16). Plain
library on uses 255 and off uses 0; consumers may remember their own shared
brightness setpoint. Group commands do not fan out or generate optimistic state.

Received member resource updates synchronously recompute containing groups,
including overlapping memberships. Group power is on if any member is known
on, off if all are known off, and otherwise unknown. Brightness is the rounded
mean of known levels of on members, zero when known off, and otherwise unknown.
The library retains individual feedback routing and emits group resource
updates only when aggregate state changes. It imports no Home Assistant APIs.

Exact frame tests, invalid configuration cases, overlapping feedback, deletion,
cleanup, and failure behavior are covered by `tests/test_light_groups.py`.
The command format was also accepted on MLED module 7775 (PCB 8, firmware 11701)
on 2026-11-26: Kitchen mask 0x03FF and Sofa mask 0xFC00 passed on, off, and
brightness 128 with per-output RX feedback and user visual checks.

Version 2 changes the constructor, metrics, and alarm-state APIs. See the
migration guide below when upgrading from 1.0.x. Home Assistant users should
upgrade through hacs-ampio 0.2.0 or newer, which adapts these APIs and provides
passive module availability monitoring.

```sh
python -m pip install aioampio==2.0.0
```

## Connect to a gateway

Load an Ampio YAML configuration, initialize the resources, and then start the connection. Always stop the bridge in a finally block.

```python
import asyncio
from pathlib import Path

import yaml

from aioampio import AmpioBridge
from aioampio.bridge_config import BridgeConfig


async def main():
    config = yaml.safe_load(
        await asyncio.to_thread(Path("config.yaml").read_text, encoding="utf-8")
    )
    bridge = AmpioBridge(
        config,
        interface="waveshare",
        channel="can0",
        host="192.0.2.1",
        port=20001,
        bridge_config=BridgeConfig(),
    )
    try:
        await bridge.initialize()
        await bridge.start()
        if not await bridge.wait_connected(timeout=10):
            raise TimeoutError("Ampio gateway did not connect")
        await asyncio.Event().wait()
    finally:
        await bridge.stop()


asyncio.run(main())
```

For SocketCAN, use interface="socketcan" and channel="can0" without network arguments. For in-process tests, use interface="virtual" and a shared channel name. Backend-specific keyword arguments are forwarded to python-can.

CAN reception uses python-can's notifier thread. Decoding, state updates, and callbacks run on the asyncio event loop. RX workers yield between bounded batches. Blocking bus construction, transmission, and teardown run in executor threads.

Configure the aioampio logger to control library messages. Bridge and controller loggers are its children, for example aioampio.can0 and aioampio.can0.light. Replace old aioampio[can0] logging overrides with aioampio or aioampio.can0.

## Native Ampio MQTT transport (2.8.0)

The library includes a `python-can` backend named `ampio_mqtt`. It connects
straight to the Ampio MQTT hardware bridge and uses the same controllers,
configuration, decoder, traffic metrics and reconnect loop as direct CAN.
No Home Assistant dependency or integration-side backend registration is needed.

```python
import os
from aioampio import AmpioBridge

bridge = AmpioBridge(
    configuration,
    interface="ampio_mqtt",
    channel="hw/in",
    host="ampio.local",
    port=1883,
    username=os.environ.get("AMPIO_MQTT_USERNAME", ""),
    password=os.environ.get("AMPIO_MQTT_PASSWORD", ""),
    tls=False,
    send_topic="hw/out",
    ignore_config=True,
)
try:
    await bridge.initialize()
    await bridge.start()
    if not await bridge.wait_connected(timeout=10):
        raise TimeoutError("Ampio MQTT connection failed")
    # Use the normal resource controllers here.
finally:
    await bridge.stop()
```

The broker account needs read access to the receive topic and write access to
`hw/out` (or its configured replacement). Ampio accounts restricted to the
object API may not have hardware-topic access. Topics must be distinct,
explicit MQTT topics without wildcards. `validate_mqtt_topic()` is exported
for consumers that validate settings before opening a connection.
Set `tls=True` and the broker's TLS port (commonly `8883`) to verify its
certificate and hostname against the system trust store. Each session uses
a fresh unique client ID and a clean MQTT 3.1.1 session.

The native bridge uses ASCII hexadecimal records. Receive records contain
`length:u8 + CAN ID:be32 + data`, where length is four plus the data length.
Transmit records contain `02 + (80 | DLC) + CAN ID:be32 + data`. These are
physical extended CAN frames; the normal controllers already perform Ampio
addressing and fragmentation. The backend does not wrap frames again through
`ampio/to/<target>/raw`. See the
[hardware bridge evidence](https://github.com/kstaniek/rust-ampio-discovery/blob/main/docs/mqtt.md).

A connection is ready only after the broker accepts the login and receive
subscription. Startup and reconnect publish no device commands. Live receive
frames feed the standard decoder; retained records, non-CAN hardware messages,
and malformed frames are ignored. Receive overflow ends the session rather
than hiding a lost input transition. Network and broker operations run outside
the caller's asyncio event loop.

Commands use QoS 1, are never retained, and wait for broker acknowledgment.
That acknowledgment establishes broker receipt only, not CAN delivery or
physical module acceptance. A failed or unacknowledged write ends the session;
aioampio reconnects with a new client and does not replay pending commands.
The loopback broker tests cover encoding, authentication and subscription
rejection, acknowledged and uncertain writes, retained-message exclusion,
TLS rejection, reconnect and cleanup. Physical MQTT gateway acceptance is pending.

## Command line

The CLI validates configuration or starts a receive-only bridge. It does not send actuator commands.

```sh
# Validate YAML without opening a CAN connection.
aioampio --config config.yaml --validate

# Use a Waveshare gateway.
aioampio --config config.yaml --host 192.0.2.1 --port 20001

# Use another python-can backend.
aioampio --config config.yaml --interface socketcan --channel vcan0

# Use a virtual bus for local testing.
aioampio --config config.yaml --interface virtual --channel test
```

Waveshare is the default interface and requires a host. Its default remote port is 20001. Other backends receive host and port only when supplied, preserving their own defaults. Press Ctrl+C to stop and clean up the bridge.

## Migrating from 1.0.x

### Constructor

Replace positional host and port arguments:

```python
# Version 1
bridge = AmpioBridge(config, "192.0.2.1", 20001)

# Version 2
bridge = AmpioBridge(
    config, interface="waveshare", channel="can0", host="192.0.2.1", port=20001
)
```

Use BridgeConfig for connection timeouts, watchdogs, worker counts, and queue limits. These settings are separate from backend-specific keyword arguments.

### Metrics

The metrics property returns a BridgeMetrics snapshot. Request a new snapshot when reading current counters.

```python
snapshot = bridge.metrics
print(snapshot.connected, snapshot.rx_total, snapshot.connection_state)

# For dictionary consumers, replace bridge.metrics["rx_total"] with:
print(bridge.get_metrics_dict()["rx_total"])
```

### Module traffic

`bridge.module_metrics` returns a new dictionary keyed by configured module CAN
IDs. Its frozen `ModuleMetrics` snapshots expose `rx_total`, `tx_total`,
`last_rx_age_s`, and `last_rx_at`. Read snapshots on the bridge event loop; consumers do not
receive a callback for every frame and choose their own publishing interval.
This API contains no Home Assistant dependencies or availability policy.

```python
for can_id, module in bridge.module_metrics.items():
    print(f"{can_id:08x}", module.rx_total, module.tx_total, module.last_rx_age_s)
```

RX counts structurally valid frames at reader ingress, before queue drops,
decoding, and state deduplication. Only configured source IDs count. TX counts
successful bridge sends addressed to a configured module, including each
multi-frame fragment. Failed or dropped sends do not count; cancellation still
accounts for an executor send that actually completes. A successful send is not
an acknowledgement from the destination and does not refresh RX age.

Counters live for the bridge instance and survive reconnects. Each connection
session clears RX ages, so `None` means no fresh frame from that module in this
session. Ages use a monotonic clock and are independent of wall-clock changes.
`last_rx_at` is an aware UTC reception timestamp retained across reconnects,
including while RX ages reset to `None`. It starts as `None` before the first
frame. Global `bridge.metrics.last_rx_at` covers all reader ingress and is
serialized as an ISO 8601 string in `to_dict()`.

Silence no longer triggers reconnects with default `BridgeConfig` settings:
`idle_reconnect_s`, `rx_gap_reconnect_s`, and `max_no_rx_after_connect_s` now
all default to `None`. An unpowered module or broken CAN bus is not evidence
of a broken TCP connection. Applications can implement passive availability
checks using per-module RX ages. Reported notifier/socket errors, closed
transport descriptors, failed workers, and explicit reconnect requests still
recover the connection. Legacy silence reconnect timers remain available only
when explicitly configured.

### Alarm command delivery

The alarm controller in 2.4.0 serializes arm/disarm transactions and sends
fragments with a 10 ms gap. A zone-3 test on M-CON-232-s module `00001ecc` found
that a sub-millisecond nine-frame burst produced no reply, while the identical
payload with 10 ms gaps returned `OK` and started arming. PIN encoding, the
zone mask, and the command destination are unchanged. Other multiframe
controllers keep their existing timing. Synthetic tests cover pacing,
concurrent transactions, and aborting on transmission failure.

### Alarm state

Replace alarm.state access with alarm.get_state(). It returns the armed, arming, arming_10s, breached, and alarm flags. Each flag can be None until its first update.

```python
state = alarm.get_state()
armed = state["armed"]
```

## Development

### Native masked light groups

Add `light_groups` beside a device's ordinary `lights`. MLED (model 17) supports
non-RGBW dimmable members on outputs 1–16. Version 2.3.0 adds MREL8S (model 4)
binary members on outputs 1–8:

```yaml
light_groups:
  - id: garaz
    name: Garaż
    area: Garaż
    members: [light3, light5, light6]
```

Members reference existing local light IDs on the same module. Their numeric
suffix selects the physical output, independent of feedback offsets such as
`binout.27`. This example uses mask `0x0034`. Each on/off action sends one
`0x14` frame with value 255/0. Relay groups reject intermediate brightness;
MLED groups also accept a shared brightness level. Individual controls remain.
Group power follows member feedback: any on, all off, otherwise unknown.
Relay groups have no brightness state. Group IDs remain stable across renames.

The `members_enabled` option added in 2.4.0 defaults to `true`. Set
`members_enabled: false` on a group to let Home Assistant initially register its
individual members as disabled. All member resources and feedback subscriptions
remain active in this library, so native group feedback and commands still work.
The library exposes the setting on the group resource; Home Assistant applies
the registry default and preserves existing user choices. If groups overlap,
HA defaults a member to disabled when any containing group sets this to false.
The independent `members_visible` option also defaults to `true`. Setting it to
`false` lets Home Assistant hide members while keeping them enabled. This is
recommended for members that should retain state, history and direct controls
but be omitted from automatic dashboards and area/device/label targets. For
example, use `members_enabled: true` with `members_visible: false`. Both defaults
preserve saved registry choices; overlapping groups use `false` if any containing
group requests it. Use YAML booleans; strings such as `"false"` are rejected.

### Test suite

```sh
python -m pip install -e . pytest==8.4.2 pytest-asyncio==1.2.0 pytest-cov==7.0.0
pytest tests/
```

The full suite runs against virtual CAN or mocked buses and does not send commands to physical devices. CI runs the suite on Python 3.12, 3.13, and 3.14. A separate Python 3.13 lint job runs the repository pre-commit hooks; both tests and lint must pass before PyPI publication.

## Command errors

Version 2.0.2 exports `AmpioTransmissionError` from `aioampio`. It subclasses
`ConnectionError` and is raised by `AmpioBridge.send()` and controller commands
when the transport rejects a frame or a CAN write fails. Callers should catch
this error and report or handle the failed command. Multi-frame commands stop
at the first failed frame; already submitted frames cannot be rolled back.
Successful submission means the transport accepted the frame, not that the
module received or executed it. Versions through 2.0.1 log these failures but do not propagate this exception.

## Reconnect notifications (2.1.0)

`bridge.subscribe_reconnects(callback)` returns an idempotent unsubscribe function.
The synchronous callback receives the new integer count on the bridge event loop
as soon as a retry cycle is recorded, before backoff starts. Keep callbacks short
and nonblocking. Subscriber exceptions are logged without interrupting transport
recovery. Subscribe does not emit an initial value; read
`bridge.metrics.reconnects` for the current count. The initial connection is not
counted; failed retry cycles are counted. The counter lasts for the bridge
instance, including stop/start, and starts at zero for a new instance.

## RDN and legacy METEO support

Version 2.10.0 accepts model 38 (M-RDN-5) and model 34 (legacy M-METEO).
Their ordinary read-only resources use existing broadcast decoders. RDN voltage
channels 1–7 bind to `s16b.1`–`s16b.7` with `multiplier: 0.1`; its nine diagnostic
signals use `binout.1`–`binout.9`. The multiplier applies to that numeric sensor
only and leaves other consumers and the raw payload unchanged. A missing value
remains unknown. Voltage and wind-speed classes default to V and km/h.

The observed legacy METEO broadcasts temperature, illuminance and wind speed on
`s16b10000.1`–`s16b10000.3`. Its six-byte FE26 frame exposes rain as `meteo.1`
(binary sensor, `moisture` class). The vendor U034.dll PCB-1 profile places rain
at full-frame bit 24, active high. The decoder rejects the eight-byte radio RDS
layout that reuses the same subtype. The dry frame and synthetic transitions
are tested; a physical wet/dry transition is still pending. Modern M-METEO
Modbus registers do not establish this older CAN board's capabilities; no extra
humidity or pressure channels are inferred. No control commands are added.


## Experimental virtual CAN devices (2.12.0)

Version 2.12.0 exposes `bridge.virtual_devices` independently of
Home Assistant. Configure virtual channel counts and publish complete snapshots
through the bridge's existing transport. Configuration alone sends no frames.

```python
from aioampio import VirtualDevice

# Use an initialized, connected bridge and an address not used by another producer.
bridge.virtual_devices.configure([
    VirtualDevice(
        can_id=0x11001000,
        inputs=1,
        outputs=1,
        temperatures=1,
        writable_outputs=(1,),  # One-based; empty by default.
    )
])

# A synchronous callback should enqueue work in its consumer, then return.
unsubscribe = bridge.virtual_devices.subscribe(command_queue.put_nowait)
await bridge.virtual_devices.publish_temperatures(0x11001000, [22.6])
await bridge.virtual_devices.publish_binary(0x11001000, [False], [True])

# Unsubscribe and remove definitions before disposing the consumer.
unsubscribe()
bridge.virtual_devices.configure([])
```

Virtual addresses use the inspected Designer's `0x11001000–0x11001FFF` range.
The descriptor supports up to 24 inputs, 24 outputs and six temperatures.
FE06/FE07 carry temperatures in Celsius with 0.1-degree resolution; FE0F packs
24 input and 24 output bits separately. Reject missing or invalid values in the
consumer instead of replacing unknown readings with zero.

Incoming commands are explicit requests, not state confirmations. Only declared
writable outputs receive researched ON/OFF/toggle commands. Direct indexed,
16-bit masked and F22 forms are bounded and validated; unknown actions, invalid
checksums, out-of-order fragments and masks touching read-only slots are rejected.
No command or snapshot is replayed by this API after reconnect. The consumer
must publish actual device state separately.

Register the corresponding capabilities in Ampio Designer to use this virtual
address in its project. This API does not write server administration profiles,
host native rules, or configure an LCD. Multi-channel temperature registration,
physical LCD rendering and incoming-control acceptance remain separate hardware
tests. This API was introduced in 2.12.0.
