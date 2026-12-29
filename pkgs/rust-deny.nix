# `rust-deny craneLib args`: cargo-deny for one crane package: advisories, licenses, bans and sources (../deny.toml).
# Offline: the advisory database is the `advisory-db` flake input.
{
  cargo-deny,
  advisory-db,
}:
craneLib:
{
  pname,
  version,
  src,
  cargoVendorDir ? craneLib.vendorCargoDeps { inherit src; },
  ...
}:
craneLib.mkCargoDerivation {
  inherit
    pname
    version
    src
    cargoVendorDir
    ;
  pnameSuffix = "-deny";
  cargoArtifacts = null;
  doInstallCargoArtifacts = false;
  nativeBuildInputs = [ cargo-deny ];
  # cargo-deny makes the name of the directory from the URL of the database. If a new version
  # changes that, the check fails: it does not find a database. It reads the age of the database
  # from FETCH_HEAD, but here flake.lock controls the age.
  buildPhaseCargoCommand = ''
    db="$CARGO_HOME/advisory-dbs/advisory-db-3157b0e258782691"
    mkdir -p "$db/.git"
    cp -r --no-preserve=mode ${advisory-db}/. "$db/"
    touch "$db/.git/FETCH_HEAD"
    cargo deny --offline --config ${../deny.toml} check
  '';
  installPhaseCommand = "touch $out";
}
