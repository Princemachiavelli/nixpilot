# postFixup of a Python package that pip does not install (pip also compiles): .pyc files with the hash of the
# source. Without them, each process compiles the modules at each start (the Nix store is read-only).
# python: the interpreter of the host platform.
python: ''
  ${python.pythonOnBuildForHost.interpreter} -m compileall -q -f -j "$NIX_BUILD_CORES" \
    --invalidation-mode checked-hash "$out/${python.sitePackages}"
''
