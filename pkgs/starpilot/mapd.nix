# StarPilot's map service (mapd_repo, pfeiferj/mapd, Go) for the device, in place of the committed binary of the
# prebuilt branch: the build of openpilot/starpilot/maps/package_shadow.py. A static linux-arm64 binary
# (cgo for gomsgq, the msgq client, linked static: call it from pkgsStatic; netgo,osusergo, -trimpath, -s -w) with
# the source stamps, and its manifest.json in the same form.
# The runtime starts it only if the manifest and the binary match (shadow_lifecycle.py, preflight): sourceDigest
# of mapd_repo in the installed tree, upstreamRevision of upstream-sync.json, the SHA-256 of the binary, the
# stamps in the binary, goVersion. goVersion is nixpkgs' Go; the version checks of the tree follow it
# (stack.nix: `goVersion`).
#
# src: the openpilot tree (mapd_repo, upstream-sync.json, artifact.py); rev: its commit (sourceRevision).
{
  lib,
  buildGoModule,
  buildPackages,
  pkg-config,
  zlib,
  src,
  rev,
}:
let
  pin = lib.findFirst (
    d: d.path == "mapd_repo"
  ) null (lib.importJSON "${src.src or src}/upstream-sync.json").dependencies;
in
buildGoModule (finalAttrs: {
  pname = "starpilot-mapd";
  version = lib.substring 0 8 pin.commit;
  src = "${src}/mapd_repo";
  vendorHash = "sha256-kD3qf7MEXt2FzhN4uxHJbh1rxWCON1rALcWREmI8S7k=";

  # the main package only (package_shadow.py: go build .)
  subPackages = [ "." ];
  tags = [
    "netgo"
    "osusergo"
  ];
  ldflags = [
    "-s"
    "-w"
    "-X main.sourceRevision=${rev}"
    "-X main.upstreamRevision=${pin.commit}"
  ];
  # zlib: datadog/czlib (cgo, pkg-config)
  nativeBuildInputs = [
    pkg-config
    buildPackages.python3
  ];
  buildInputs = [ zlib ];

  # sourceDigest: StarPilot's own function (standard library only), over the source as the tree has it
  preBuild = ''
    digest=$(python3 -c 'import importlib.util as u, sys; s = u.spec_from_file_location("a", sys.argv[1]); m = u.module_from_spec(s); s.loader.exec_module(m); print(m.source_digest(__import__("pathlib").Path(sys.argv[2])))' \
      ${src}/openpilot/starpilot/maps/artifact.py ${src}/mapd_repo)
    ldflags="$ldflags -X main.sourceDigest=$digest"
    echo "$digest" > "$NIX_BUILD_TOP/source-digest"
  '';
  doCheck = false;

  # the binary as package_shadow.py names it, and the manifest (sorted keys, compact, newline)
  postInstall = ''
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
  '';

  passthru.goVersion = "go${finalAttrs.passthru.go.version}";
  meta.mainProgram = "mapd";
})
