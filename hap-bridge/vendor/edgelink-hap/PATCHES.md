# Local patches to the vendored `hap-rs`

Vendored from <https://github.com/ewilken/hap-rs> @ `acf45bdb` (2023-04-13,
crates.io `0.1.0-pre.15`). Upstream is Apache-2.0/MIT dual licensed; both license files are
kept alongside `README.upstream.md`.

The fork is published as [`edgelink-hap`](https://crates.io/crates/edgelink-hap); the Rust
library name stays `hap`, so dependents declare it as
`hap = { package = "edgelink-hap", version = "0.1" }`. It depends on the published
[`edgelink-libmdns`](../libmdns) fork (same `libmdns` library name).

Upstream has not been released since 2022 and its git history stops in April 2023. The
changes below are therefore kept both as this vendored copy **and** as an upstream-ready
patch series in [`patches/`](patches/), so they can be moved to a fork (or proposed
upstream) without re-deriving them.

## Pull requests

Patches `0001`–`0005` are proposed upstream as one PR per concern (each is an independent
commit); `0006` and `0007` are not proposed yet:

| PR | Patch |
|---|---|
| [#94](https://github.com/ewilken/hap-rs/pull/94) | `0001` build: `if-addrs` |
| [#95](https://github.com/ewilken/hap-rs/pull/95) | `0002` runtime service add/remove |
| [#96](https://github.com/ewilken/hap-rs/pull/96) | `0003` type-erased change callback |
| [#97](https://github.com/ewilken/hap-rs/pull/97) | `0004` Send-safe accessory pointer |
| [#98](https://github.com/ewilken/hap-rs/pull/98) | `0005` graceful shutdown |

The PR branches live on the [`sezabart/hap-rs` fork](https://github.com/sezabart/hap-rs)
(`edgelinkd/pr-1` … `edgelinkd/pr-5`). If upstream merges them, the corresponding entries
below can be dropped and the vendored copy rebased onto upstream `main`.

## Patch series

The checked-in patches are formatted with upstream's `rustfmt.toml` (nightly) for the files
they touch, so they pass upstream's style gate; generated files are emitted by the codegen and
are in rustfmt's ignore list there. This vendored tree is formatted with EdgeLinkd's
`rustfmt.toml`, so applying the series to upstream produces the same code with slightly
different formatting. Note that pristine upstream does not pass today's nightly
`cargo fmt --check` (toolchain drift since 2023); the PRs deliberately leave untouched files
alone.

Apply the series to a pristine checkout of the pinned commit:

```console
git clone https://github.com/ewilken/hap-rs
cd hap-rs
git checkout acf45bdb00e23c81b67b3d5116c113335dc83f16
git am /path/to/edgelink-nodes-homekit/hap-rs/patches/*.patch
```

| Patch | Contents |
|---|---|
| `0001` build | `get_if_addrs` → `if-addrs`. Upstream's `get_if_addrs` and `libmdns`'s `if-addrs` dependency both link the native `ifaddrs` library, which cargo rejects (`links` conflict). Only the `Config::get_local_ip` call site is adapted. |
| `0002` runtime services | `HapAccessory::add_service`/`remove_service` with default implementations that reject the operation (`Error::ServiceNotSupported`). A Node-RED bridge attaches/detaches services while its HAP server is running. |
| `0003` change callback | `HapCharacteristic::set_on_change(ChangeCallback)` (type-erased `(old, new)` callback), implemented by `Characteristic<T>` via its typed `OnUpdateFn` slot, plus the codegen template and the generated wrappers forwarding to the wrapped characteristic. |
| `0004` Send-safe pointer | `pointer::Accessory` uses `tokio::sync::Mutex` instead of `futures::lock::Mutex`: the futures guard is `!Send`, so a future that awaits an accessory lock while holding it cannot be spawned on a multi-threaded executor. Also exposes the `pointer` module. |
| `0005` shutdown | `Server::stop()`: retracts the mDNS service while its responder task is still alive (libmdns panics if the service is dropped afterwards — fixed in our vendored `libmdns` too), wakes the HTTP accept loop and closes the listener, and makes `run_handle` complete. Requires tokio's `macros` + `sync` features. |
| `0006` HomePod category | The code generator adds category 25 (HomePod), which Apple's `system.json` lacks, so `AccessoryCategory` covers 1–36 like hap-nodejs. Regenerating changes only `src/accessory/category.rs`. |
| `0007` configuration number | `IpServer::bump_configuration_number()`: increments `c#` (wrapping 65535 → 1), saves it and re-announces the mDNS TXT records. `add_accessory` used to increment it without announcing it, and `remove_accessory` without saving it; both now use the new method. A server that adds or removes services on a published accessory calls it too. |

The vendored `Cargo.toml` additionally drops upstream's `[workspace]` and
`[build-dependencies]` sections (the generator has its own manifest) so the crate can be a member of the
`edgelink-nodes-homekit` workspace; `codegen/Cargo.toml` gets an empty `[workspace]` table so
the generator stays a standalone package inside that workspace.

## Regenerating the generated code

`codegen/` is upstream's generator (it reads `codegen/gen/system.json` and writes `src/`
plus `examples/` relative to the working directory). Because the `set_on_change` forwarding
lives in the generator template, regeneration keeps it:

```console
cd hap-rs
cargo run --manifest-path codegen/Cargo.toml
cd .. && cargo fmt --all      # normalises the generated output
```

The generator rewrites `examples/` too, which is why they are vendored. Running the
generator against the pinned `system.json` must reproduce the checked-in `src/` exactly
(verified: generated + `cargo fmt` is byte-identical to this tree).

## Upstreaming and the submodule path

This crate lives in the `edgelink-nodes-homekit` repository, next to the HomeKit nodes that
need it, because the patches are not upstream yet; the published `edgelink-hap` crate is built
from this tree. When upstreaming or forking:

1. Apply `patches/*.patch` to upstream (or fork it) and keep the branch pinned.
2. Switch the dependency to a submodule of that fork:

   ```console
   git submodule add https://github.com/<org>/hap-rs hap-rs
   git -C hap-rs checkout <pinned-sha>
   ```

   The dependency `hap = { package = "edgelink-hap", path = "..." }` and the workspace member
   entry keep working unchanged; only the published version has to be bumped when the fork
   changes.
3. Do **not** point a submodule at upstream `main`: patches 1–7 are required by the HomeKit
   nodes.

The vendored copy is formatted with the repository's `rustfmt.toml` (`cargo fmt --all`), so
an upstream refresh also shows formatting churn. That diff is mechanical and can be ignored
when re-applying the patches.
