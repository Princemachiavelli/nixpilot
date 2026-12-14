{ pkgs, lib, python }:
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
      opendbc-src = applyPatches "opendbc-${psName}" ps.opendbc;
      panda-src = applyPatches "panda-${psName}" ps.panda;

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
      inherit opendbc-src panda-src;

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
      panda-fw = pkgs.stdenv.mkDerivation {
        name = "panda-fw-${psName}";
        src = panda-src;
        nativeBuildInputs = [ python pkgs.scons pkgs.gcc-arm-embedded ];

        postPatch = ''
          patchShebangs board/crypto/sign.py
          # No .git in the sandbox, use the pinned revs for the version string
          substituteInPlace SConscript --replace-fail \
            'git = subprocess.check_output(["git", "rev-parse", "--short=8", "HEAD"], encoding='"'"'utf8'"'"').strip()' \
            'git = "${shortRev ps.panda.src}-${shortRev ps.opendbc.src}-${psName}"'
        '';

        buildPhase = ''
          runHook preBuild
          export PYTHONPATH=${opendbc-src}
          scons -j$NIX_BUILD_CORES
          runHook postBuild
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
