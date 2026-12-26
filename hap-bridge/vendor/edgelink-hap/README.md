# edgelink-hap

A fork of [ewilken/hap-rs](https://github.com/ewilken/hap-rs) — a Rust implementation of
the Apple HomeKit Accessory Protocol (HAP) — maintained for
[EdgeLinkd](https://github.com/oldrev/edgelinkd).

The crate is published as `edgelink-hap`; the Rust library name remains `hap`, so code
written against upstream hap-rs needs no import changes:

```toml
[dependencies]
hap = { package = "edgelink-hap", version = "0.1" }
```

## Changes over upstream

The fork adds the runtime features a Node-RED-style bridge needs. Every change is kept as
an upstream-ready patch series in [`patches/`](patches/) and documented in
[`PATCHES.md`](PATCHES.md):

* runtime `add_service` / `remove_service` on accessories;
* a type-erased characteristic change callback;
* a `Send`-safe accessory pointer;
* graceful server shutdown;
* the `get_if_addrs` → `if-addrs` dependency fix.

It also depends on [edgelink-libmdns](../libmdns), a libmdns fork with a teardown fix.

## License

Dual licensed under Apache-2.0 and MIT, matching upstream. See `LICENSE-APACHE` and
`LICENSE-MIT`.
