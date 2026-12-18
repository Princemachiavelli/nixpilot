# Standalone pfeiferj/mapd v2 (Go, static aarch64 or host x86_64) for upstream commaai/openpilot.
#
# Built from the vendored mapd_repo in inputs.starpilot, patched for:
#   1. upstream commaai/msgq ABI (NUM_READERS = 25, sizeof(msgq_header_t) = 624 bytes),
#      whereas StarPilot's fork bumped NUM_READERS to 64.
#   2. MAPD_BASE_PATH environment variable so mapd reads pre-fetched Nix offline OSM tiles
#      directly from /nix/store (read-only) without runtime downloads or /data copies.
#   3. MAPD_DEFAULTS_PATH environment variable so NixOS supplies default MapdSettings directly
#      from /nix/store (avoiding /data/params/d/MapdSettings which upstream manager.py clears).
{
  buildGoModule,
  pkg-config,
  zlib,
  src,
}:
buildGoModule {
  pname = "nixpilot-mapd";
  version = "2.3.1";
  src = "${src}/mapd_repo";
  vendorHash = "sha256-18ATLHyCIIsaxnHWI3+qFeAOz5JrdZa/h9g77+eOgXk=";

  subPackages = [ "." ];
  tags = [
    "netgo"
    "osusergo"
  ];
  ldflags = [
    "-s"
    "-w"
  ];

  nativeBuildInputs = [ pkg-config ];
  buildInputs = [ zlib ];

  postPatch = ''
    # Match upstream commaai/msgq NUM_READERS = 25 (header size 624 bytes)
    substituteInPlace third_party/gomsgq/msgq.go \
      --replace-fail 'const NUM_READERS = 64' 'const NUM_READERS = 25'

    # Allow read-only Nix store offline tile directory via MAPD_BASE_PATH
    substituteInPlace params/params.go \
      --replace-fail 'func GetBaseOpPath() string {' $'func GetBaseOpPath() string {\n\tif p := os.Getenv("MAPD_BASE_PATH"); p != "" {\n\t\treturn p\n\t}' \
      --replace-fail 'func GetBasePath() string {' $'func GetBasePath() string {\n\tif p := os.Getenv("MAPD_BASE_PATH"); p != "" {\n\t\treturn p\n\t}'

    # Allow NixOS-supplied default settings JSON via MAPD_DEFAULTS_PATH (immutable /nix/store path)
    substituteInPlace settings/settings.go \
      --replace-fail '	// overwrite default values with custom defaults' $'\tif p := os.Getenv("MAPD_DEFAULTS_PATH"); p != "" {\n\t\tif b, err := os.ReadFile(p); err == nil {\n\t\t\tif err := json.Unmarshal(b, s); err != nil {\n\t\t\t\tslog.Warn("failed to load MAPD_DEFAULTS_PATH", "path", p, "error", err)\n\t\t\t}\n\t\t} else {\n\t\t\tslog.Warn("failed to read MAPD_DEFAULTS_PATH", "path", p, "error", err)\n\t\t}\n\t}\n\t// overwrite default values with custom defaults'
  '';

  doCheck = false;

  postInstall = ''
    bin=$(find $out/bin -type f | head -n 1)
    if [ "$(basename "$bin")" != "mapd" ]; then
      mv "$bin" "$out/bin/mapd"
    fi
  '';

  meta.mainProgram = "mapd";
}
