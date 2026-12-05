# Metadata discovery provenance

Ported from the local `ampio-discovery` metadata scanner for distribution through
`aioampio`. The standalone CLI remains independent. This port excludes native
conditions, flash transfers, configuration writes and visualization. Only EF/FF
identification, legacy name/Info3 and F22 metadata/function-count queries remain.
The Home Assistant adapter independently enforces its complete outgoing allowlist.

Source snapshots (SHA-256):

- `scanner.py`: `14b200d777981426080d0c2933f13e0ed19cf7e225cda94f67472f6029861a3e`
- `protocol.py`: `8db3ba743ad41feb69d0e1ca9c6651066197e1da08eb936e4ab965cf8acfc333`
