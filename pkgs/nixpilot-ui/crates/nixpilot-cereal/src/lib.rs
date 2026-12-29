//! Cap'n Proto bindings that `build.rs` generates: no lints for them.

#[allow(dead_code, unused_imports, clippy::all, clippy::undocumented_unsafe_blocks)]
pub mod car_capnp {
  include!(concat!(env!("OUT_DIR"), "/car_capnp.rs"));
}
#[allow(dead_code, unused_imports, clippy::all, clippy::undocumented_unsafe_blocks)]
pub mod custom_capnp {
  include!(concat!(env!("OUT_DIR"), "/custom_capnp.rs"));
}
#[allow(dead_code, unused_imports, clippy::all, clippy::undocumented_unsafe_blocks)]
pub mod deprecated_capnp {
  include!(concat!(env!("OUT_DIR"), "/deprecated_capnp.rs"));
}
#[allow(dead_code, unused_imports, clippy::all, clippy::undocumented_unsafe_blocks)]
pub mod log_capnp {
  include!(concat!(env!("OUT_DIR"), "/log_capnp.rs"));
}
