# KiCad 11 and its Python interface (kicad-python), both from the development branches: there is no release
# of them yet. The KiCad commit is the one of the macOS nightly build of 2026-12-30. Its API is the same as in
# the commit that kicad-python uses (its submodule). Update both together. When nixpkgs has KiCad 11, remove this file and use pkgs.kicad-small.
pkgs:
let
  inherit (pkgs) lib;
  gitlab =
    repo: rev: hash:
    pkgs.fetchFromGitLab {
      group = "kicad";
      owner = lib.head (lib.splitString "/" repo);
      repo = lib.last (lib.splitString "/" repo);
      inherit rev hash;
    };
  source = pkgs.fetchFromGitHub {
    owner = "KiCad";
    repo = "kicad-source-mirror"; # downloads of this size from GitLab stop too early
    rev = "6fac02a4f9f7bebb25805bec68ca643362fea6a5"; # 2026-12-30, after 11.0.0-rc1
    hash = "sha256-LZG9PVOMhm09EElcM3FpkeaS6wyTUP2fcxqyAnzJO5M=";
  };
  kicad =
    (pkgs.kicad-unstable-small.override {
      withI18n = false;
      # nixpkgs expects a source without a version ("unknown"). This one has "11.0.0-rc1".
      callPackage =
        path: args:
        (pkgs.callPackage path args).overrideAttrs (old: {
          # KiCad makes new projects writable now. The patch goes into the wrong function.
          patches = lib.filter (p: baseNameOf p != "writable.patch") old.patches;
          postPatch = "";
          doInstallCheck = false; # the tests of KiCad itself
          cmakeFlags = old.cmakeFlags ++ [ "-DKICAD_BUILD_QA_TESTS=OFF" ];
        });
      srcs = {
        kicad = source;
        # The libraries: tag 11.0.0-rc1
        symbols =
          gitlab "libraries/kicad-symbols" "63659d9742145fe38f5a04081971d3ca3944c313"
            "sha256-GwTyd7WJ1H8SjB7SgYGDPOS6Att2QkP3xg1g+0PxgfA=";
        footprints =
          gitlab "libraries/kicad-footprints" "eccfd9e53926f0d28096f0b80a9e49ecb21f19f5"
            "sha256-ZE4um4MPC8rYaOJ9YDtH3bJ9RHKJaNJiMvmNAuOgOGI=";
        templates =
          gitlab "libraries/kicad-templates" "3ed4538b0f965d821df63a5fffc4441e723cfe7f"
            "sha256-LYrHmyEzPqwy28Q+9UU5qAoga/co+x042P1JjOxPQn8=";
      };
    }).overrideAttrs
      (old: {
        makeWrapperArgs = map (lib.replaceStrings [ " KICAD10_" ] [ " KICAD11_" ]) old.makeWrapperArgs;
      });
  # The package of nixpkgs (0.5.0) with the newer source
  kicad-python = pkgs.python3Packages.kicad-python.overridePythonAttrs (old: {
    version = "0.10.1.dev0";
    src = pkgs.applyPatches {
      name = "kicad-python-source";
      src =
        gitlab "code/kicad-python" "ffa2e9e7faedc7c1bc3feacd973769ac9443db93" # 2026-12-29
          "sha256-j80ab+vqvoYO804GOJKLu9DrLWi6uh20jy2OE1Vvc/8=";
      postPatch = ''
        rm -rf kicad
        cp -r ${source} kicad
        chmod -R u+w kicad
        # protoc comes from nixpkgs
        sed -i '/protoc-wheel-0/d' pyproject.toml
      '';
    };
    dependencies = old.dependencies ++ [
      pkgs.python3Packages.jsonschema
      pkgs.python3Packages.zstandard
    ];
    pythonRelaxDeps = true;
  });
in
{
  inherit kicad kicad-python;
}
