# Unified pfeiferj/mapd v2 (Go, static aarch64 or host x86_64) builder.
#
# Supports two build modes sharing one source pin and Go vendor hash:
#   - mode = "standalone" (default): patched for upstream commaai/msgq ABI (NUM_READERS = 25),
#     optional read-only /nix/store offline tiles (MAPD_BASE_PATH), and NixOS default settings
#     JSON (MAPD_DEFAULTS_PATH). Installs $out/bin/mapd.
#   - mode = "starpilot": builds StarPilot's shadow provider binary with sourceRevision /
#     upstreamRevision / sourceDigest ldflags stamps and $out/provider/{mapd,manifest.json}
#     matching openpilot/starpilot/maps/package_shadow.py.
{
  lib,
  buildGoModule,
  buildPackages,
  pkg-config,
  zlib,
  src,
  mode ? "standalone",
  rev ? null,
}:
assert lib.assertMsg (lib.elem mode [
  "standalone"
  "starpilot"
]) "pkgs/mapd: unknown mode '${mode}' (expected 'standalone' or 'starpilot')";
assert lib.assertMsg (
  mode != "starpilot" || rev != null
) "pkgs/mapd: rev is required when mode = \"starpilot\"";
let
  isStarpilot = mode == "starpilot";
  pin =
    if isStarpilot then
      lib.findFirst (
        d: d.path == "mapd_repo"
      ) null (lib.importJSON "${src.src or src}/upstream-sync.json").dependencies
    else
      null;
in
buildGoModule (finalAttrs: {
  pname = if isStarpilot then "starpilot-mapd" else "nixpilot-mapd";
  version = if isStarpilot then lib.substring 0 8 pin.commit else "2.3.1";
  src = "${src}/mapd_repo";
  vendorHash = "sha256-kD3qf7MEXt2FzhN4uxHJbh1rxWCON1rALcWREmI8S7k=";
  overrideModAttrs = _: {
    postPatch = "";
    preBuild = "";
  };

  subPackages = [ "." ];
  tags = [
    "netgo"
    "osusergo"
  ];
  ldflags = [
    "-s"
    "-w"
  ]
  ++ lib.optionals isStarpilot [
    "-X main.sourceRevision=${rev}"
    "-X main.upstreamRevision=${pin.commit}"
  ];

  # zlib: datadog/czlib (cgo, pkg-config)
  nativeBuildInputs = [ pkg-config ] ++ lib.optional isStarpilot buildPackages.python3;
  buildInputs = [ zlib ];

  postPatch = lib.optionalString (!isStarpilot) ''
    # Match upstream commaai/msgq NUM_READERS = 25 (header size 624 bytes)
    substituteInPlace third_party/gomsgq/msgq.go \
      --replace-fail 'const NUM_READERS = 64' 'const NUM_READERS = 25'

    # Allow optional read-only Nix store offline tile directory via MAPD_BASE_PATH
    substituteInPlace params/params.go \
      --replace-fail 'func GetBaseOpPath() string {' $'func GetBaseOpPath() string {\n\tif p := os.Getenv("MAPD_BASE_PATH"); p != "" {\n\t\treturn p\n\t}' \
      --replace-fail 'func GetBasePath() string {' $'func GetBasePath() string {\n\tif p := os.Getenv("MAPD_BASE_PATH"); p != "" {\n\t\treturn p\n\t}'

    # Allow NixOS-supplied default settings JSON via MAPD_DEFAULTS_PATH (immutable /nix/store path)
    substituteInPlace settings/settings.go \
      --replace-fail '	// overwrite default values with custom defaults' $'\tif p := os.Getenv("MAPD_DEFAULTS_PATH"); p != "" {\n\t\tif b, err := os.ReadFile(p); err == nil {\n\t\t\tif err := json.Unmarshal(b, s); err != nil {\n\t\t\t\tslog.Warn("failed to load MAPD_DEFAULTS_PATH", "path", p, "error", err)\n\t\t\t}\n\t\t} else {\n\t\t\tslog.Warn("failed to read MAPD_DEFAULTS_PATH", "path", p, "error", err)\n\t\t}\n\t}\n\t// overwrite default values with custom defaults'
  '';

  # sourceDigest: StarPilot's own function (standard library only), over the source as the tree has it.
  # In standalone mode, `overrideModAttrs` clears `postPatch` so both modes share one vendorHash,
  # which leaves `vendor/github.com/pfeiferj/gomsgq/msgq.go` at StarPilot's NUM_READERS = 64
  # (1560-byte header). Patch the vendored copy here before `go build -mod=vendor` compiles it so
  # standalone mapd matches upstream commaai/msgq (NUM_READERS = 25, 624-byte header).
  preBuild =
    if isStarpilot then
      ''
        digest=$(python3 -c 'import importlib.util as u, sys; s = u.spec_from_file_location("a", sys.argv[1]); m = u.module_from_spec(s); s.loader.exec_module(m); print(m.source_digest(__import__("pathlib").Path(sys.argv[2])))' \
          ${src}/openpilot/starpilot/maps/artifact.py ${src}/mapd_repo)
        ldflags="$ldflags -X main.sourceDigest=$digest"
        echo "$digest" > "$NIX_BUILD_TOP/source-digest"
      ''
    else
      ''
        substituteInPlace vendor/github.com/pfeiferj/gomsgq/msgq.go \
          --replace-fail 'const NUM_READERS = 64' 'const NUM_READERS = 25'
      '';

  doCheck = false;

  postInstall =
    if isStarpilot then
      ''
        bin=$(find $out/bin -type f | head -1)
        mkdir -p $out/provider
        mv "$bin" $out/provider/mapd
        rm -rf $out/bin
        python3 - $out/provider ${rev} "$(< "$NIX_BUILD_TOP/source-digest")" ${pin.commit} go${finalAttrs.passthru.go.version} <<'EOF'
        import hashlib, json, sys
        out, commit, digest, revision, go = sys.argv[1:]
        data = open(f"{out}/mapd", "rb").read()
        assert data[:4] == b"\x7fELF" and data[18:20] == (183).to_bytes(2, "little"), "not an arm64 ELF"
        for stamp in (commit, revision, digest):
          assert stamp.encode() in data, f"binary is missing the stamp {stamp}"
        manifest = {"schemaVersion": 1, "sourceRevision": commit, "sourceDigest": digest, "upstreamRevision": revision,
                    "goVersion": go, "target": "linux-arm64-static", "binarySha256": hashlib.sha256(data).hexdigest()}
        open(f"{out}/manifest.json", "w").write(json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n")
        EOF
      ''
    else
      ''
        bin=$(find $out/bin -type f | head -n 1)
        if [ "$(basename "$bin")" != "mapd" ]; then
          mv "$bin" "$out/bin/mapd"
        fi
      '';

  passthru.goVersion = "go${finalAttrs.passthru.go.version}";
  meta.mainProgram = "mapd";
})
