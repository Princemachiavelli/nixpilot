# Upstream candidates

Problems found in nixpkgs (and other upstreams) while building this flake, with the local workaround. Each entry
is a candidate for an upstream issue or pull request. Remove the local workaround when the fix is upstream.

## nixpkgs

| Package / module | Problem | Local workaround | Upstream fix |
|---|---|---|---|
| `bluez-alsa` | Does not cross-compile: `configure: error: gdbus-codegen not found` (pkgsCross.aarch64-multiplatform). `gdbus-codegen` must come from the build platform. Also `systemdLibs` is in `nativeBuildInputs`: it is a library of the host platform. | `bluez-alsa` in `overlays/default.nix` | `buildPackages.glib` in `nativeBuildInputs`, `systemdLibs` in `buildInputs`. |
| `bluez-alsa` | 4.3.1; upstream has 5.0.0 (StarPilot requires 5.0.0). For 5.0.0: the code generator moved to `src/dbus/dbus-codegen.py` (the `patchShebangs` of `postPatch` must follow, with `--build`), and the D-Bus interface XML goes to the `interfaces_dir` of dbus-1 (`/etc`) unless `--with-dbus-iface-xml` is set. | `bluez-alsa` in `overlays/default.nix` | Version update with these two changes. |
| `bluez-alsa` | `systemdSupport = false` does not configure: `lib.withFeatureAs false` makes `--without-systemdsystemunitdir` (and the two user options), and configure requires an argument. | systemd support stays on (`nix/starpilot/bundles.nix`) | Pass these flags only with `systemdSupport`. |
| `frp` | A cross build compiles Node.js for the target: the dashboard (`dashboard.nix`, platform-independent web assets) is called with `callPackage`, so it uses the Node.js of the host platform. | `frp` in `overlays/default.nix` (the dashboard of `buildPackages.frp`) | `buildPackages.callPackage ./dashboard.nix { }`. |
| `libsndfile` | `env.NIX_CFLAGS_LINK = "-logg -lvorbis"` on every platform (the comment says "Needed on Darwin"): a build without the external libraries (`--disable-external-libs`, a smaller closure) does not configure ("C compiler cannot create executables"). | `nix/starpilot/bundles.nix` | Set it only on Darwin. |
| `casadi` | With `pythonSupport`, it does not cross-compile: the host Python is in `nativeBuildInputs` (CMake cannot run it). Also, it builds every solver interface, and `libamplsolver` is broken for aarch64 cross. | `nix/casadi.nix` (build Python, host headers, no solver plugins) | Build Python in `nativeBuildInputs`, `Python3_INCLUDE_DIR` of the host; options for the solver interfaces. |
| `blasfeo` | Its assembly files have no `.note.GNU-stack`, so the linker marks `libblasfeo.so` with an executable stack. glibc 2.41 and newer refuse to `dlopen` it (Python modules). Seen in acados's vendored BLASFEO; check the nixpkgs package. | `-z noexecstack` in `nix/acados.nix` | `.section .note.GNU-stack` in the assembly, or `-z noexecstack`. |
| CMake `FindPython`, cross | CMake 4 (policy CMP0190) does not search a Python interpreter when cross-compiling without `Python_CROSSCOMPILING_EMULATOR`. Python packages built with CMake (scikit-build-core, nanobind) fail for aarch64 cross. | `libdatachannel-py` in `nix/python/default.nix` (`env` as the emulator, the build Python, host headers) | Set the emulator (or `Python_EXECUTABLE` and `Python_INCLUDE_DIR`) in the Python cross setup hooks. |
| `acados` | Not packaged (comma's MPC solver; `blasfeo`, `hpipm` are). | `nix/acados.nix` | New package. |
| `gcc-arm-embedded` | Arm's prebuilt toolchain. `pkgsCross.arm-embedded` builds the same compiler from source. | `gcc-arm-embedded` in `overlays/default.nix` | A source-built alternative under this name. |
| `ffmpeg` | With `withPixelutils = false` (for example `withHeadlessDeps = false`, a small build), the check phase fails: `libavutil/tests/pixelutils.c` does not compile. | `withPixelutils = true` in `nix/comma-deps.nix` | Skip that test without pixelutils. |
| `imgui` | 1.91.4; upstream has 1.92 (a changed font API, which cabana and jotpluggler use). `implot` of nixpkgs builds against this `imgui`. | `nix/imgui.nix` (comma's commits of both) | Version update of both. |
| `glfw` | The comment "Static linking isn't supported" and `BUILD_SHARED_LIBS` forced on: a static build works (the dlopen paths of the Nix libraries are absolute). | `nix/imgui.nix` | An option for a static build. |
| `python3Packages.nanobind` | 2.13; upstream has 3.x (openpilot compiles the 3.x sources). | `nix/python/default.nix` | Version update. |
| `python3Packages`: `inputs`, `libdatachannel-py`; `bootstrap-icons` | Not packaged. | `nix/python/default.nix`, `nix/comma-deps.nix` | New packages. |
| `json11` | Not packaged (Dropbox json11, archived; openpilot uses it). | `nix/json11.nix` | New package. |
| `hev-socks5-tunnel` | Not packaged. | (step 1: own derivation) | New package. |
| `linuxManualConfig` (old kernels) | For Linux 4.9: the `scripts_gdb` build target does not exist; `DTC_FLAGS=-@` fails (old dtc); the randstruct seed patch is for 5.19+ but is applied to every version; the `postInstall` of module signing expects `modules.cer`, which 4.9 does not make. | `agnosKernel` in `overlays/default.nix` | Make these depend on the kernel version. |
| `makeLinuxHeaders` | Uses `make headers`, which exists only in Linux 5.3+. | `agnosKernelHeaders` in `overlays/default.nix` (`headers_install`) | Use `headers_install` for older versions. |
| NixOS `systemd` modules | The user units list (`nixos/modules/system/boot/systemd/user.nix`) and `upstreamSystemWants` have no option to leave out units that an older systemd (257) does not have. | inert placeholder units in `olderSystemd` (`overlays/default.nix`) | An option or a check against the package's unit files. |
| NixOS `qemu-vm.nix` | Sets `services.xserver.videoDrivers` with `mkVMOverride` (priority 10): a VM with a passed-through GPU (VFIO) cannot use the `nvidia` driver without `mkOverride 9`. | `nix/gpu/vm.nix` | Do not force the video driver when the VM has a VFIO device, or document it. |

## Other upstreams

| Project | Problem | Local workaround |
|---|---|---|
| systemd 258 | Removed the fallback for kernels without `pidfd_open` (below Linux 5.4): every process reference fails. | `overlays/systemd258-pidfd-fallback.patch` |
| systemd 257 | With current kernel headers, `EFSBADCRC` and `EFSCORRUPTED` are aliases: the errno table sets an entry twice (`-Werror=override-init`). The man pages do not build with the current lxml. | `olderSystemd` in `overlays/default.nix` |
| tinygrad | The `DISK` to `CUDA` copy of `load_pickle` sometimes writes wrong bytes (about 30 KB of 68 MB). | `nix/model_runner.py` loads the weights with numpy |
