{ pkgs, lib, python, components, opPython }:
let
  applyPatches = name: comp: pkgs.applyPatches {
    name = "${name}-src";
    inherit (comp) src patches;
  };

  shortRev = src: lib.substring 0 8 (src.rev or "dirty");

in
{
  mkStack = psName: ps:
    let
      comps = removeAttrs ps [ "fork" ];
      srcs = lib.mapAttrs (n: c: applyPatches "${n}-${psName}" c) comps;
      opendbc-src = srcs.opendbc;
      panda-src = srcs.panda;

      submodules = lib.filterAttrs (n: _: components.${n}.path != null) comps;
      forked = lib.attrNames (lib.filterAttrs (_: c: c.modified) submodules);
      repoName = n: lib.last (lib.splitString "/" components.${n}.repo);
      fork = assert lib.assertMsg (forked == [ ] || ps.fork != null)
        "patchset ${psName} changes ${toString forked}, set `fork` to the GitHub owner of the forks"; ps.fork;
      forkUrl = n: "https://github.com/${fork}/${repoName n}.git";

      # openpilot without submodules, .gitmodules points the changed submodules to the forks
      openpilot-tree = pkgs.runCommand "openpilot-tree-${psName}" { nativeBuildInputs = [ pkgs.git ]; } ''
        cp -r ${srcs.openpilot} $out
        chmod -R u+w $out
        ${lib.concatMapStrings (n: ''
          git config -f $out/.gitmodules submodule.${components.${n}.submodule}.url ${forkUrl n}
        '') forked}
      '';

      # openpilot with all submodules, the input for builds
      openpilot-src = pkgs.runCommand "openpilot-src-${psName}" { } ''
        cp -r ${openpilot-tree} $out
        chmod -R u+w $out
        ${lib.concatMapStrings (n: ''
          rm -rf $out/${components.${n}.path}
          cp -r ${srcs.${n}} $out/${components.${n}.path}
          chmod -R u+w $out/${components.${n}.path}
        '') (lib.attrNames submodules)}
      '';

      # Data for nix/deploy.sh
      manifest = pkgs.writeText "deploy-${psName}.json" (builtins.toJSON {
        patchset = psName;
        branch = psName;
        openpilot = {
          tree = openpilot-tree;
          rev = comps.openpilot.src.rev;
          upstream = "https://github.com/${components.openpilot.repo}.git";
          fork = if fork == null then null else "github.com/${fork}/openpilot";
        };
        submodules = lib.mapAttrsToList
          (n: c: {
            name = n;
            inherit (components.${n}) path;
            rev = c.src.rev;
            inherit (c) modified;
            tree = if c.modified then srcs.${n} else null;
            upstream = "https://github.com/${components.${n}.repo}.git";
            fork = if c.modified then "github.com/${fork}/${repoName n}" else null;
          })
          submodules;
      });

      # Copy opendbc to a writable dir, tests write build products next to the sources
      opendbcTest = name: script: pkgs.stdenv.mkDerivation {
        name = "opendbc-${name}-${psName}";
        src = opendbc-src;
        nativeBuildInputs = [ python pkgs.gcovr pkgs.cppcheck ];
        # libsafety is built with -O0 -Werror, fortify warns without optimization
        hardeningDisable = [ "fortify" ];
        dontConfigure = true;
        dontBuild = true;
        doCheck = true;
        checkPhase = ''
          runHook preCheck
          export PYTHONPATH=$PWD HOME=$TMPDIR
          ${script}
          runHook postCheck
        '';
        installPhase = "touch $out";
      };
    in
    {
      name = psName;
      inherit opendbc-src panda-src openpilot-tree openpilot-src;

      # openpilot built on the PC (x86_64), like a developer checkout after `scons`.
      # Models are not compiled: they are LFS pointers here and modeld skips them without libLLVM.
      # upstream uses clang on the PC too, the flags in SConstruct are clang flags
      openpilot-host = { minimal ? true }: pkgs.clangStdenv.mkDerivation {
        name = "openpilot-host-${psName}${lib.optionalString minimal "-minimal"}";
        src = openpilot-src;
        # scons on the same Python as opPython, its setup hook gives the build phase
        # arm-none-eabi-gcc: the same nixpkgs version as panda-fw
        nativeBuildInputs = [ opPython.pkgs.scons opPython pkgs.git pkgs.gcc-arm-embedded ];
        # system libraries that SConstruct allows (allowed_system_libs)
        buildInputs = [ pkgs.libGL pkgs.libdrm pkgs.libgbm ];
        # match the upstream compiler flags, the Nix wrapper adds fortify and format checks
        hardeningDisable = [ "all" ];

        postPatch = ''
          patchShebangs .
          substituteInPlace SConstruct --replace-fail "'/tmp/scons_cache'" "os.environ['TMPDIR'] + '/scons_cache'"
          # No .git in the sandbox, use the pinned revs for the panda version string
          substituteInPlace panda/SConscript --replace-fail \
            'git = subprocess.check_output(["git", "rev-parse", "--short=8", "HEAD"], encoding='"'"'utf8'"'"').strip()' \
            'git = "${shortRev ps.panda.src}-${shortRev ps.opendbc.src}-${psName}"'
        '';

        enableParallelBuilding = true;
        dontAddPrefix = true;
        sconsFlags = [
          # glibc 2.44 sets _XOPEN_SOURCE 800, Python 3.12 pyconfig.h sets 700. Ubuntu's glibc
          # sets the same value as Python, so upstream does not see this warning.
          "--ccflags=-Wno-macro-redefined"
        ] ++ lib.optional minimal "--minimal";
        # SConstruct and the Python tools it runs (sys.executable) import the build packages
        preBuild = ''
          export HOME=$TMPDIR
          export PYTHONPATH=${opPython}/${opPython.sitePackages}
        '';

        installPhase = ''
          runHook preInstall
          rm -rf .sconsign.dblite
          cp -r . $out
          runHook postInstall
        '';
        dontFixup = true;
      };

      deploy = pkgs.writeShellApplication {
        name = "deploy-${psName}";
        runtimeInputs = [ pkgs.git pkgs.jq pkgs.openssh pkgs.coreutils ];
        text = ''exec bash ${./deploy.sh} ${manifest} "$@"'';
      };

      # Panda safety unit tests for all brands (libsafety is built with -DALLOW_DEBUG).
      # Same gates as opendbc/safety/tests/test.sh: a UBSan run, then a coverage run with 100% line and branch coverage.
      opendbc-safety-tests = opendbcTest "safety-tests" ''
        SAFETY_COVERAGE=0 python -m unittest discover -s opendbc/safety/tests -t .
        rm -f opendbc/safety/tests/libsafety/*.gcda opendbc/safety/tests/libsafety/*.gcno
        SAFETY_COVERAGE=1 python -m unittest discover -s opendbc/safety/tests -t .
        (cd opendbc/safety/tests && gcovr -r .. -d --fail-under-line=100 --fail-under-branch=100 --txt-metric branch -e '^libsafety')
      '';

      # MISRA C:2012 check of the safety code, same cppcheck options as opendbc/safety/tests/misra/test_misra.sh
      opendbc-misra = opendbcTest "misra" ''
        report=$(cppcheck --inline-suppr -I . -I "$(cc -print-file-name=include)" \
          --suppress=missingIncludeSystem --suppress='*:*include/*' \
          --suppressions-list=opendbc/safety/tests/misra/suppressions.txt \
          --error-exitcode=2 --check-level=exhaustive --safety --platform=arm32-wchar_t4 \
          -D__GNUC__=9 '-D__has_include_next(x)=0' '-D__has_feature(x)=0' '-D__building_module(x)=0' \
          '-D__has_extension(x)=0' '-D__has_builtin(x)=0' '-D__has_attribute(x)=0' \
          --std=c11 --enable=all --enable=unusedFunction --addon=misra \
          opendbc/safety/tests/misra/main.c 2>&1) || { echo "$report"; exit 1; }
        echo "$report"
        # cppcheck does not set the exit code for all MISRA findings
        if echo "$report" | grep -q -e "misra violation" -e "error" -e "style: "; then
          echo "MISRA violations found"
          exit 1
        fi
      '';

      # Car port tests that do not need network access
      opendbc-car-tests = opendbcTest "car-tests" ''
        python -m unittest -v \
          opendbc.car.subaru.tests.test_subaru \
          opendbc.car.tests.test_car_interfaces \
          opendbc.car.tests.test_fw_fingerprint \
          opendbc.car.tests.test_can_fingerprint \
          opendbc.car.tests.test_platform_configs \
          opendbc.car.tests.test_lateral_limits \
          opendbc.car.tests.test_vehicle_model \
          opendbc.car.tests.test_docs
      '';

      # STM32H7 panda firmware with the safety code of this patchset's opendbc.
      # Signed with the public debug key and built with -DALLOW_DEBUG, like an on-device dev build.
      # arm-none-eabi-gcc from nixpkgs (newer than comma's 13.2.1, see TODO.md). The check runs panda's
      # tests/test_build.py: release has no debug features, only the bootstub writes flash.
      panda-fw = pkgs.clangStdenv.mkDerivation {
        name = "panda-fw-${psName}";
        src = panda-src;
        nativeBuildInputs = [ pkgs.scons pkgs.gcc-arm-embedded pkgs.git python ];

        postPatch = ''
          patchShebangs board/crypto/sign.py
          # No .git in the sandbox, use the pinned revs for the version string
          substituteInPlace SConscript --replace-fail \
            'git = subprocess.check_output(["git", "rev-parse", "--short=8", "HEAD"], encoding='"'"'utf8'"'"').strip()' \
            'git = "${shortRev ps.panda.src}-${shortRev ps.opendbc.src}-${psName}"'
        '';

        enableParallelBuilding = true;
        dontAddPrefix = true;
        # SConscript imports opendbc for the safety headers
        preBuild = "export PYTHONPATH=${opendbc-src}";

        doCheck = true;
        checkPhase = ''
          runHook preCheck
          # test_build.py copies the files of `git ls-files`. board/obj/.placeholder is tracked upstream but ignored.
          git init -q && git add -A && git add -f board/obj/.placeholder
          python -m unittest -v tests/test_build.py
          runHook postCheck
        '';

        installPhase = ''
          runHook preInstall
          mkdir -p $out
          cp board/obj/*.bin board/obj/*.bin.signed board/obj/version $out/
          runHook postInstall
        '';
      };
    };
}
