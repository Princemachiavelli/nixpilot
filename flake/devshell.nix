# Developer shell for working on openpilot, opendbc, panda firmware, and nixpilot itself.
{
  perSystem =
    {
      pkgs,
      npPkgs,
      python,
      config,
      ...
    }:
    {
      # Cruise switch interposer: board build, data checks and firmware simulation
      devShells.pcb = pkgs.mkShell {
        packages = import ../patchsets/vehicles/ascent-2023/hardware/cruise_switch_can/tools.nix pkgs ++ [
          (import ../patchsets/vehicles/ascent-2023/hardware/cruise_switch_can/atopile/package.nix pkgs)
          (import ../patchsets/vehicles/ascent-2023/hardware/cruise_switch_can/easyeda/package.nix pkgs)
        ];
      };
      devShells.default = pkgs.mkShell {
        # opendbc builds libsafety with -O0 -Werror, fortify warns without optimization
        hardeningDisable = [ "fortify" ];
        packages = [
          python
          config.treefmt.build.wrapper
          pkgs.scons
          npPkgs.gcc-arm-embedded
          pkgs.cppcheck
          pkgs.gcovr
          pkgs.ruff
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
