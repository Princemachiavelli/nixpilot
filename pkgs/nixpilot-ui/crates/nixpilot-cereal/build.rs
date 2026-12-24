use std::env;
use std::path::PathBuf;

fn main() {
  println!("cargo:rerun-if-env-changed=NIXPILOT_CAPNP_DIR");
  println!("cargo:rerun-if-env-changed=NIXPILOT_OPENPILOT_SRC");

  let root = env::var("NIXPILOT_CAPNP_DIR")
    .or_else(|_| env::var("NIXPILOT_OPENPILOT_SRC"))
    .map(PathBuf::from)
    .expect("NIXPILOT_CAPNP_DIR or NIXPILOT_OPENPILOT_SRC must point to Cap'n Proto schemas");

  let cereal_dir = if root.join("log.capnp").is_file() {
    root.clone()
  } else {
    root.join("openpilot/cereal")
  };
  let car_dir = if root.join("car.capnp").is_file() {
    root.clone()
  } else {
    root.join("opendbc_repo/opendbc/car")
  };

  for f in ["log.capnp", "custom.capnp", "deprecated.capnp"] {
    println!("cargo:rerun-if-changed={}", cereal_dir.join(f).display());
  }
  println!("cargo:rerun-if-changed={}", car_dir.join("car.capnp").display());

  capnpc::CompilerCommand::new()
    .import_path(&cereal_dir)
    .import_path(&car_dir)
    .src_prefix(&cereal_dir)
    .file(cereal_dir.join("log.capnp"))
    .file(cereal_dir.join("custom.capnp"))
    .file(cereal_dir.join("deprecated.capnp"))
    .run()
    .expect("capnpc failed on openpilot/cereal/*.capnp");

  capnpc::CompilerCommand::new()
    .import_path(&car_dir)
    .import_path(&cereal_dir)
    .src_prefix(&car_dir)
    .file(car_dir.join("car.capnp"))
    .run()
    .expect("capnpc failed on opendbc/car/car.capnp");
}
