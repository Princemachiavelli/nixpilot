# Ahead-of-time compiled ARM64 dcache_flush helper + import hook for tinygrad's
# ops_qcom.KGSLIface.map(), avoiding shipping a ~1.45 GB runtime clang/LLVM toolchain just to
# JIT-compile a 4-line `dc cvac` + `dsb sy` loop on every dmonitoringmodeld startup.
#
# A Python module for python.withPackages: its .pth file installs the hook when Python starts.
{
  stdenv,
  buildPackages,
  python312,
}:
python312.pkgs.toPythonModule (
  stdenv.mkDerivation {
    name = "nixpilot-qcom-dcache-flush";
    strictDeps = true;
    dontUnpack = true;
    allowedReferences = [ ];
    nativeBuildInputs = [ buildPackages.python312 ];
    buildPhase = ''
      cat > dcache_flush.c <<'EOF'
      #include <stdint.h>

      void dcache_flush(uint64_t buf, int n) {
        for (int i = 0; i < n; i++) {
          __asm__ volatile("dc cvac, %0" :: "r"(buf + (uint64_t)i * 64u) : "memory");
        }
        __asm__ volatile("dsb sy" ::: "memory");
      }
      EOF
      $CC -O2 -fPIC -shared -nostdlib -Wl,-soname,libdcache_flush.so dcache_flush.c -o libdcache_flush.so
    '';
    installPhase = ''
      site=$out/${python312.sitePackages}
      mkdir -p $site
      cp libdcache_flush.so $site/libnixpilot_dcache_flush.so
      echo "import nixpilot_dcache_flush" > $site/nixpilot-dcache-flush.pth
      cat > $site/nixpilot_dcache_flush.py <<'EOF'
      import ctypes
      import importlib.abc
      import importlib.util
      import os
      import sys

      _lib_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "libnixpilot_dcache_flush.so")
      if os.path.isfile(_lib_path):
        _dcache_fn = None

        def _aot_dcache_flush():
          global _dcache_fn
          if _dcache_fn is None:
            _lib = ctypes.CDLL(_lib_path)
            _fn = _lib.dcache_flush
            _fn.argtypes = [ctypes.c_uint64, ctypes.c_int]
            _fn.restype = None
            _dcache_fn = _fn
          return _dcache_fn

        class _OpsQcomLoader(importlib.abc.Loader):
          def __init__(self, inner):
            self._inner = inner

          def create_module(self, spec):
            return self._inner.create_module(spec)

          def exec_module(self, module):
            self._inner.exec_module(module)
            module.dcache_flush = _aot_dcache_flush

        class _OpsQcomFinder(importlib.abc.MetaPathFinder):
          _in_hook = False

          def find_spec(self, fullname, path, target=None):
            if fullname != "tinygrad.runtime.ops_qcom" or self._in_hook:
              return None
            self._in_hook = True
            try:
              spec = importlib.util.find_spec(fullname)
            finally:
              self._in_hook = False
            if spec is not None and spec.loader is not None:
              spec.loader = _OpsQcomLoader(spec.loader)
            return spec

        sys.meta_path.insert(0, _OpsQcomFinder())
      EOF
      python3 -m compileall -q -f -s "$out" --invalidation-mode checked-hash "$site"
    '';

    meta = {
      description = "Ahead-of-time compiled ARM64 dcache_flush helper for tinygrad KGSL";
      platforms = [ "aarch64-linux" ];
    };
  }
)
