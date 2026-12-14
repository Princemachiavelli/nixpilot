{
  description = "openpilot stack (opendbc, panda) built from selectable forks and patchsets";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

    # Pins match the submodules of commaai/openpilot master 4f3eb3f (2026-12-10).
    # Update all pins together with scripts/sync-pins.
    opendbc = {
      url = "github:commaai/opendbc/66b4002800e30b0ca28f91f73e7dd872da147c76";
      flake = false;
    };
    panda = {
      url = "github:commaai/panda/2ac5253ddb7f7533b7f082796cb7016ef71fdd1e";
      flake = false;
    };
  };

  outputs = { self, nixpkgs, ... }@inputs:
    let
      system = "x86_64-linux";
      pkgs = nixpkgs.legacyPackages.${system};
      lib = nixpkgs.lib;

      # opendbc requires Python < 3.13 (pycapnp)
      python = pkgs.python312.withPackages (ps: with ps; [
        cffi
        numpy
        pycapnp
        pycryptodome
        tqdm
        zstandard
      ]);

      stack = import ./nix/stack.nix { inherit pkgs lib python; };
      patchsets = import ./patchsets { inherit inputs lib pkgs; };

      # One attrset of derivations for each patchset
      built = lib.mapAttrs (name: ps: stack.mkStack name ps) patchsets;

      # Flatten to "<component>-<patchset>" for nix build/flake check
      flatten = sel: lib.concatMapAttrs
        (psName: b: lib.mapAttrs' (n: v: lib.nameValuePair "${n}-${psName}" v) (sel b))
        built;
    in
    {
      inherit patchsets;

      packages.${system} = flatten (b: { inherit (b) opendbc-src panda-fw; }) // {
        default = built.ascent-2023.panda-fw;
      };

      checks.${system} = flatten (b: { inherit (b) opendbc-safety-tests opendbc-misra opendbc-car-tests panda-fw; });

      devShells.${system}.default = pkgs.mkShell {
        # opendbc builds libsafety with -O0 -Werror, fortify warns without optimization
        hardeningDisable = [ "fortify" ];
        packages = [
          python
          pkgs.scons
          pkgs.gcc-arm-embedded
          pkgs.cppcheck
          pkgs.gcovr
          pkgs.ruff
          pkgs.codespell
          pkgs.git-lfs
          pkgs.uv
        ];
        shellHook = ''
          # Use the nix python, do not let uv download one
          export UV_PYTHON_PREFERENCE=only-system
          export UV_PYTHON=${python}/bin/python
        '';
      };
    };
}
