#[allow(dead_code, unused_imports)]
pub mod car_capnp {
  include!(concat!(env!("OUT_DIR"), "/car_capnp.rs"));
}
#[allow(dead_code, unused_imports)]
pub mod custom_capnp {
  include!(concat!(env!("OUT_DIR"), "/custom_capnp.rs"));
}
#[allow(dead_code, unused_imports)]
pub mod deprecated_capnp {
  include!(concat!(env!("OUT_DIR"), "/deprecated_capnp.rs"));
}
#[allow(dead_code, unused_imports)]
pub mod log_capnp {
  include!(concat!(env!("OUT_DIR"), "/log_capnp.rs"));
}
