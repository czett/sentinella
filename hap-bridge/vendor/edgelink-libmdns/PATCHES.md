# Local patches to the vendored `libmdns`

Vendored from <https://github.com/librespot-org/libmdns> 0.6.3 (MIT), pulled in through the
vendored `hap-rs` crate. It is a workspace crate named `edgelink-libmdns` (the Rust library
name stays `libmdns`) and is published to crates.io under that name, so downstream users get
the fix without a `[patch.crates-io]` entry.

The fix is also available as a patch against the crates.io release in
[`patches/`](patches/):

| Patch | Contents |
|---|---|
| `0001` | `CommandSender::send` ignores a command sent to an already stopped responder. |

## Why

libmdns panics (`expect("responder died")`) when a command is sent to a responder task that
has already stopped. That happens during normal HAP server teardown: dropping a `Service`
sends a goodbye packet, and dropping the `Shutdown` handle sends a shutdown command, both of
which can race a responder task that is already gone — for example when an EdgeLinkd flow is
redeployed. The failure is now ignored; a goodbye that cannot be delivered has no observable
consequence.

## Upstreaming

Apply `patches/0001-*.patch` to a fork of libmdns (or propose it upstream). The fork is
already published as [`edgelink-libmdns`](https://crates.io/crates/edgelink-libmdns) and is a
path dependency of the vendored `hap-rs`; if upstream merges the fix, switch that dependency
back to `libmdns` 0.6.3.
