# Developer shell for working on openpilot, opendbc, panda firmware, and nixpilot itself.
{
  perSystem =
    {
      pkgs,
      python,
      config,
      ...
    }:
    {
      devShells.default = pkgs.mkShell {
        # opendbc builds libsafety with -O0 -Werror, fortify warns without optimization
        hardeningDisable = [ "fortify" ];
        packages = [
          python
          config.treefmt.build.wrapper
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
