# Changelog

## 2.12.0 — 2026-12-07

- Add experimental `bridge.virtual_devices` snapshots and bounded addressed
  command subscriptions, using the existing transport and the Designer virtual
  CAN range. Encode FE06/FE07 temperatures and FE0F input/output states.
- Decode researched direct and F22 ON/OFF/toggle requests only for explicitly
  writable outputs. Require ordered fragments and valid checksums, isolate
  concurrent senders, bound reassembly memory, and clear session state.
- Keep virtual requests separate from state feedback and filter unrelated
  physical broadcasts while receiving controller-addressed virtual commands.
  Physical virtual-device acceptance remains pending.

## 2.11.1 — 2026-12-06

- Automatically select the older `09 00` buzzer command for M-DOT-15 modules
  with protocol below 22. Preserve the existing format for protocol >=22,
  unknown protocol and other M-DOT models; no user format setting is needed.
- Preserve optional device `protocol` metadata in validated configurations and
  runtime devices for consumers of discovery data.
- Apply the vendor legacy 100 ms duration convention with nonzero finite ticks,
  bounded renewal, silent-tone replacement and cancellation on disconnect.
- Record user-confirmed audible M-DOT-15 PCB-2/software-10032/protocol-11
  playback; exact hardware timing and early-stop behavior remain unverified.

## 2.11.0 — 2026-12-05

- Add `bridge.native_events.subscribe()` and `send()`, public `NativeEvent` and
  `encode_native_event()`, independent of resource-state caching and deduplication.
- Decode classic FE2B pulses and valued FE2B/FE8B broadcasts with a LE16 number
  and optional U8 value. Emit modern FE2B for valued transmission.
- Receive from unconfigured senders while subscribed, retaining software filtering
  of unrelated resource states and restoring device filters after unsubscribe.
- Validate number/value/source bounds before sending once through the existing
  transport. Do not invent receipts or replay commands after reconnect.
- Cover original classic sender vectors and offline virtual CAN roundtrips.
  Record user-confirmed classic transmission to panel buzzers and Designer-to-HA
  valued reception through the real Ampio server. Value-dependent behavior of
  compatible modules remains experimental and requires separate acceptance.
- Document legacy low-byte matching: event 290 can activate an event-34 rule,
  irrespective of the additional value.

## 2.10.0 — 2026-12-05

- Decode the six-byte legacy METEO rain broadcast (`meteo.1`) from the vendor
  U034.dll PCB-1 condition profile: FE26 full-frame bit 24, active high.
  Reject malformed lengths and the separate eight-byte radio RDS layout.

- Add model identifiers for M-RDN-5 (38) and legacy M-METEO (34).
- Add an explicit positive finite `multiplier` for numeric sensors, preserving
  the raw decoded payload and unscaled consumers. Include default V and km/h
  units for voltage and wind-speed classes. Replay observed RDN and METEO frames
  without physical transmission. Nonzero weather measurements and physical
  rain/fault transitions remain model-specific hardware acceptance work.

## 2.9.0 — 2026-12-05

- Bundle the read-only discovery API as `DiscoveryScanner` and `DiscoveryOptions`.
  Identify CAN addresses, module names, PCB/protocol revisions, and supported
  function counts through the existing transport without the standalone CLI.
- Include legacy and F22 metadata decoding, bounded requests, and regression
  fixtures. Exclude configuration writes, flash transfers, and native conditions.
- Allow explicitly configured wired binary inputs to use the existing button
  gesture controller, retaining physical press/release snapshots and local
  long/double-press recognition. Preserve model-specific M-DOT field limits.
- Keep the library independent of Home Assistant. HA 2026.12 event names and
  optional Satel motion event companions are integration-level features.

## 2.8.0

- Add a bundled `ampio_mqtt` python-can backend for the native Ampio MQTT
  hardware bridge. Include broker authentication, verified TLS, configurable
  receive/send topics, unique clean sessions and a bounded receive queue.
- Own MQTT frame encoding/decoding and the Paho dependency in the standalone
  library. Register the backend for published packages and source checkouts;
  export `MqttBus` and `validate_mqtt_topic` for consumers.
- Reuse the standard resource controllers, metrics and reconnect loop. Require
  successful receive subscription, ignore retained/malformed hardware records,
  publish non-retained QoS 1 commands, and never replay failed-session writes.
- Test the real client against an independent loopback MQTT peer, including
  rejected login/subscription, acknowledgment failure, TLS and reconnects.
  Physical MQTT gateway acceptance remains pending.

## 2.7.0

- Add M-DOT-2 (model 33), M-DOT-6 (model 32) and M-DOT-9 (model 11) to the
  touch, RGB symbol/status light and module-wide buzzer APIs. Enforce each
  model's physical field limit: 2, 6 and 9 respectively. Test all five panel
  models with synthetic broadcasts, gestures, terminal masks, feedback and
  invalid field bounds; physical acceptance of the new models remains pending.
- Add M-DOT-15LCD / M-DOT-15 (CAN model 27, `DeviceType.MDOT15`) with
  fifteen touch inputs, independently addressed symbol/status RGB lights and
  one module-wide buzzer. Preserve M-DOT-4's four-field limit.
- Cover synthetic input/status decoding across all fifteen fields, field-10
  gestures, high-field LED masks, status power indices, buzzer commands and
  invalid configuration. M-DOT-15 physical acceptance remains pending.

## 2.6.0

- Add explicitly configured M-DOT-4 symbol and status RGB light resources.
  Address each surface and field independently; implement relative brightness
  by scaling its RGB channels. Keep global symbol/status brightness as an
  explicit separate operation and follow status output power feedback without
  inventing RGB or brightness readback. Preserve touch inputs and ordinary lights.
- Add one module-wide buzzer resource with tones 1-32, real-second durations,
  and explicit OFF. Use the simple command audibly confirmed on panel `0x1F3E`:
  each duration byte counts 10 ms and caps a native tone at 2.55 seconds.
  Renew finite commands for longer playback, cancel renewals on replacement,
  stop, removal, or disconnect, and mark partial failures unknown. Exclude the
  native sequence format that was silent in physical tests.
- Serialize complete LED and buzzer transactions through the same destination
  lock. Initialization and reconnect send no panel output commands. Keep
  commanded state distinct from hardware feedback.
- Include complete touch-panel configuration, LED mirroring and brightness
  examples, Designer captures, and human acceptance results. Validate RGB colors
  and relative brightness on field 2, one-second timing, continuous ten-second
  buzzer playback, and a 1-32 tone sweep. Some tones were quiet or inaudible;
  no instrumented timing or uniform-volume claim is made. Other panel models
  remain unsupported.

## 2.5.0

- Add explicit read-only M-DOT-4 touch-button resources and a
  `bridge.touch_buttons` controller. Emit press/release, configurable local
  long-press and double-press events with independent timing, event snapshots,
  and sequence numbers. Require a fresh baseline after connection gaps and
  cancel pending gestures during shutdown or resource deletion. Preserve a
  user-operated receive-only capture from panel `0x1F3E` as a regression
  fixture, including all four inputs, a hold, and a double tap. Other panel
  models remain outside the initial supported set.
  Direct live controller validation on the same panel also confirmed
  press/release, double-press, and a long-press event while the input was held.

## 2.4.0

- Pace Satel alarm command fragments with a 10 ms inter-frame gap and serialize
  complete alarm transactions. This restores zone arming/disarming on the
  validated Waveshare path without changing PIN encoding or zone masks. Other
  multiframe command paths retain their existing timing.

- Add independent `light_groups.members_visible`, defaulting to true, so
  Home Assistant can hide active group members without disabling their states
  or direct controls.

- Add the boolean `light_groups.members_enabled` option, defaulting to true,
  and carry it on group resources so Home Assistant can register individual
  members as disabled by default while retaining their feedback.

- Add validated M-RT setpoint commands and modes 0-3, configured heating-topic
  addressing, finite temperature guardrails, serialized transactions, and
  reported mode state. Other modules and off/block remain read-only. Default
  application limits are 7-35 degrees Celsius and can be configured per zone.

- Decode heating-zone current and target temperatures as full 16-bit
  little-endian values with the 1000 offset. For example, `c7 04` now reports
  22.3 degrees Celsius instead of 19.9. Decode temperature differences as
  unsigned bytes before applying their offset.

## 2.3.0

- Support native masked on/off light groups on MREL8S (model 4), outputs 1–8.
  Validate binary members, reject intermediate brightness, and aggregate relay
  feedback without exposing dimming. Preserve MLED group behavior.

## 2.2.0

- Add device-level `light_groups` for native MLED masked output control.
  Resolve existing member resources into one validated 16-bit mask and send
  one frame for on, off, or a common brightness level.
- Aggregate actual individual-light feedback into group state and brightness,
  including overlapping groups and partially known states, while preserving
  individual command paths, feedback subscriptions, and resource identities.
- Validate missing/duplicate members, physical output bounds, supported models,
  and generated resource-ID collisions before connecting to a CAN gateway.

## 2.1.0

- Add `AmpioBridge.subscribe_reconnects(callback)` for synchronous retry-count
  change notifications on the bridge event loop, before retry backoff begins.
  The returned unsubscribe is idempotent; subscriber errors do not interrupt
  transport recovery. No Home Assistant dependency is introduced.

## 2.0.2

- Raise public `AmpioTransmissionError` (a `ConnectionError` subclass) when a
  frame cannot be sent because the transport is unavailable or a write fails.
  Commands stop at the failed frame instead of reporting success and sending
  later fragments. Successful sends still do not prove delivery to the module.
- Keep the error contract independent of Home Assistant and retain existing
  successful-send accounting, cancellation handling, and reconnect behavior.

## 2.0.0

- Promote the validated version 2 bridge and resource-model refactor to stable.
- Require explicit CAN interface/channel constructor arguments; expose structured
  `BridgeMetrics` and alarm `get_state()`. See the README migration guide.
- Serialize lifecycle transitions, preserve per-topic event order, await resource
  updates, and bound RX work so bursts do not starve the event loop.
- Keep blocking transport construction, sends and teardown off the event loop.
- Add immutable per-module RX/TX totals, monotonic RX ages and UTC last-frame
  timestamps; preserve counters across transport reconnects.
- Account for successful executor sends even when their callers are cancelled.
- Disable silence-triggered reconnect timers by default. A silent module or broken
  CAN bus does not prove a transport failure. Reported notifier/socket failures,
  closed descriptors and failed RX workers still recover the connection. Legacy
  silence reconnect timers remain available when explicitly configured.
- Keep the library standalone, with no Home Assistant dependency.

Acceptance used a packaged beta on Python 3.12–3.14 and HA 2026.11/development
Core. A temporary receive-only proxy confirmed module timeout and recovery
without gateway reconnects, plus independent EOF recovery. A guarded RGBW test on
module 00001879 confirmed command feedback and matching global/module TX counters,
then restored its original state. The Python implementation is unchanged from
2.0.0b4.

## 2.0.0b3 (pre-release)

- Await controller state updates within state-store notifications instead of
  creating a task for every topic change. Awaiting a state update now also
  completes the resource update and synchronous subscriber notification.
- Yield while transferring ready CAN frames and while dispatching decoded
  messages from a single frame. Both stages share the receive worker limits:
  16 items or 10 ms, checked between items.
- Add regressions for resource update completion, transport backlog fairness,
  and frames that decode into many topic updates.

The library remains independent of Home Assistant. Physical command acceptance
and the stable 2.0.0 release are deferred; this beta is for development testing.

## 2.0.0b2 (pre-release)

- Preserve per-topic notification order with asynchronous subscribers, including
  callback feedback and cancellation; allow unrelated topics to notify concurrently.
- Keep brightness and RGB channel values as integers so received values can be
  reused safely in commands; reject non-finite numeric values and invalid positions.
- Validate optional watchdog timeouts and handle a valid zero connection timestamp.
- Use one frame processor for bridge decoding, ignore CAN error frames, and remove
  the unused duplicate connection manager.
- Add standalone watchdog, state-store, model, wire-command, and frame regression
  tests. Enforce that the library initializes without Home Assistant imports.

Home Assistant adapters and compatibility tests remain in `hacs-ampio`. This
beta retains the version 2 API changes described below; stable integrations
should continue to use the 1.0.x library.

## 2.0.0b1 (pre-release)

- Serialize start and stop, allow restarting a stopped instance, and preserve valid connection state during reconnect and setup failures.
- Carry forward cancellation-safe bus creation and bounded RX batches from the 1.0.x maintenance releases.
- Reconnect after an RX worker reaches the configured consecutive-error limit.
- Coordinate sends and off-loop teardown through a shared bus lock, including cancelled sends and stop calls.
- Accept the first RGB update when a light has an empty initial state.
- Preserve validated resource defaults and restore mandatory test/lint gates before PyPI publication.

- Update the CLI to use interface/channel arguments, preserve backend network defaults, and clean up on cancellation or initialization failure.
- Declare the CLI YAML dependency and include the typing marker in distributions.
- Keep bridge and controller loggers under the aioampio namespace so integration logging settings apply.

Breaking changes: the constructor now requires interface/channel, metrics returns BridgeMetrics, and alarm state uses get_state(). See the migration guide in README.md. This beta is intended for development testing; stable Home Assistant installations should retain aioampio 1.0.x.

## 1.0.2

- Yield receive workers between bounded batches of queued CAN frames, allowing
  other asyncio tasks and shutdown requests to run during bursts. Workers yield
  after 16 frames or 10 ms of batch time, checked between frames, without dropping
  or reordering frames.

## 1.0.1

- Preserve validated configuration defaults when creating resources. Lights and
  switches without an explicit `on` capability now initialize successfully.
- Create CAN connections in a worker thread, avoiding blocking configuration-file
  reads and socket connection setup on the asyncio event loop.
- Close connections that finish opening after setup has been cancelled, including
  when the bridge is stopped during connection setup.
- Add regression coverage for configuration defaults, constructor compatibility,
  worker-thread connection setup, cancellation, and repeated start/stop cycles.
- Run the full test suite on Python 3.12, 3.13, and 3.14 before publishing to PyPI.

The public `AmpioBridge(cfg, host, port, ...)` API and resource models remain
compatible with 1.0.0. This maintenance release does not include the broader bridge
refactor.
