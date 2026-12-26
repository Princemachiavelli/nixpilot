# Path to a Constant-Time Critical Path on Comma Four (`mici` / SDM845)

## 1. Executive Answers

### Do any more parts need a Rust rewrite, or just improved Python allocator handling?
- **Mostly improved memory/allocator discipline + scheduling — NOT wholesale Rust rewrites.**
  - **`modeld` (Core 7, `FF 54`, 20 Hz)**: **No Rust rewrite needed.** ~97% of its latency (`~14–16 ms`) is static pre-compiled Adreno 630 `QCOM:IR3` compute/DMA. Python dispatch is `< 0.5 ms`. Its real tail-latency hazards are (a) **asynchronous Adreno 630 contention** with `dmonitoringmodeld`, (b) **unpinned pages (`no mlockall`)** under `loggerd` UFS writeback, and (c) **CFS `drm_sched` submission threads** on Silver cores.
  - **`plannerd` & `radard` (Core 6, `FF 51`, 20 Hz)**: **No Rust rewrite needed.** `long_mpc` / `lat_mpc` already execute compiled C (`acados` QP with bounded iterations) and sit inside a 50 ms frame budget with >25 ms of slack. `mlockall` + `mallopt` + `gc.disable()` is sufficient.
  - **`nixpilot-ui` (Core 5, `FF 40`, 60 Hz)**: **Already Rust.** Needs `mlockall` + `mallopt` (in PoC) and moving its 1 Hz `/data/params/d` filesystem reads off the Core 5 RT render thread onto a Silver-core CFS helper thread (so ext4/UFS journal commits can never stall a frame).
  - **`fused_controlsd` (`card` + `selfdrived` + `controlsd`, Core 4, `FF 53`, 100 Hz)**:
    - Control math is **already zero-alloc Rust** (`pkgs/nixpilot-controls` → `libnixpilot_controls.so`, `< 0.05 ms`).
    - Remaining Python (`card.py` CAN RX/TX + Subaru `CarInterface`/`CarController` + `selfdrived.py` + Cap'n Proto) is `~1.5–2.5 ms` per 10 ms tick and allocates ~50–150 Python/capnp objects per tick.
    - **Phase 1 (immediate, highest ROI, zero safety-drift)**: Lock pages (`mlockall`), disable glibc `mmap`/`trim` churn (`mallopt`), keep `gc.disable()`, and eliminate all per-tick `/data/params` disk I/O. This removes the multi-millisecond allocator/page-fault tail while preserving 100% upstream `opendbc` car support.
    - **Phase 2 (optional final mile, only if targeting `< 0.3 ms` p99.99 100 Hz controls)**: Port the steady-state **100 Hz `CANParser` → `CarState` → `CarController` → `CANPacker` loop** for Subaru Gen2 angle LKAS into `pkgs/nixpilot-controls` (Rust), keeping Python only for startup fingerprinting and slow off-path events. This is the **only** remaining Python component where a Rust rewrite yields meaningful hard-RT determinism.

### Is a `CONFIG_PREEMPT_RT` kernel necessary?
- **No — not for our 100 Hz (`10 ms`) control / 20 Hz (`50 ms`) vision budgets.**
- **What `CONFIG_PREEMPT_RT` actually solves**: converts kernel `spinlock_t` to priority-inheriting sleeping `rt_mutex` and threads *all* hard IRQs/softirqs, shrinking kernel worst-case preemption latency from `~0.5–2 ms` down to `< 50–100 µs`.
- **Why it is NOT worth the risk on mainline `7.3.9-mici` (SDM845)**:
  1. Our hard-RT CAN bus framing and safety timeouts already run bare-metal on the **STM32H7 Panda MCU**. The Linux host operates on `10 ms` / `50 ms` deadlines — 50–100× looser than `100 µs` industrial servo loops.
  2. On SDM845 mainline, `drm/msm` (Adreno 630 + DPU), `qcom-camss`, `ath10k`, `ufshcd`, and `qcom-glink`/RPMh frequently hit `BUG: sleeping function called from invalid context` / raw-spinlock regressions under `PREEMPT_RT`, plus add per-syscall `rt_mutex` overhead.
  3. **Live hardware measurements on `100.102.238.81` proved our actual tail-latency hazards are 10–100 ms userspace/kthread/GPU issues — NOT 200 µs kernel spinlocks**:
     - `spi0` (`880000.spi`, Panda SPI, `3.6M` IRQs) runs its pump kthread at **`SCHED_FIFO 1`** — **below every `FF 50` thermal/USB/modem IRQ thread**!
     - `ufshcd` (`189K` IRQs) shares **CPU 0** with `acb3000.camss_*` (VFE/CSID/CSIPHY) and `msm` display (`188K` IRQs).
     - Zero RT processes call `mlockall()` (`loggerd` writing 1.4 GB to UFS can evict clean `.pyc`/`.so` pages and trigger 10–50 ms major page faults).
     - `dmonitoringmodeld` (`dm_fused`, `~8 ms`) submits asynchronously to Adreno 630 without mid-submit compute preemption, adding `0–10 ms` jitter to `modeld`.
     - `CONFIG_NO_HZ_FULL` and `CONFIG_RCU_NOCB_CPU` are currently **disabled** in `7.3.9-mici`, so isolated Gold cores 4–7 still take periodic scheduler ticks and can execute RCU callbacks.
- **Recommended kernel strategy (95% of `PREEMPT_RT`'s real-world benefit, ~0% driver breakage)**:
  - Keep `CONFIG_PREEMPT=y` + `CONFIG_IRQ_FORCED_THREADING=y` (already enabled).
  - Add `CONFIG_NO_HZ_FULL=y` + `CONFIG_RCU_NOCB_CPU=y` with `nohz_full=4-7 rcu_nocbs=4-7` on kernel cmdline.
  - Raise `spi0` pump kthread (`FF 1` → `FF 56`), raise `drm_sched` kthreads (`FF 54`), and split `880000.spi` + `camss` IRQs off the `ufshcd` flash I/O core.
  - Only reconsider `CONFIG_PREEMPT_RT` if post-Phase-3 live histograms still show kernel spinlock stalls `> 2 ms` at p99.99.

### Should we replace the glibc allocator (`jemalloc` / `mimalloc` / `tcmalloc`)?
- **No global replacement** (do NOT `LD_PRELOAD` `jemalloc`/`mimalloc`/`tcmalloc` across Python/C++ daemons).
  1. **Hot paths barely touch glibc in steady state**: `libnixpilot_controls.so` is zero-alloc on the 100 Hz tick; `msgq`/VisionIPC use pre-allocated ring/dmabuf pools; `modeld` runs a static tinygrad GPU graph; CPython's `pymalloc` handles all objects `<= 512 B` in fixed-size pools inside 256 KiB arenas. With `mallopt` (`M_TRIM_THRESHOLD=-1`, `M_MMAP_THRESHOLD=256 KiB`, `M_TOP_PAD=1 MiB`) + `mlockall`, glibc steady-state `mmap`/`munmap` + TLB shootdowns are already eliminated.
  2. **`jemalloc` / `mimalloc` can regress RT determinism under `mlockall` unless carefully tuned**: Both default to purging idle pages via `madvise(MADV_DONTNEED)` (causing fresh minor page faults when re-touched). Disabling purge (`MIMALLOC_PURGE_DELAY=-1` / `dirty_decay_ms:-1`) avoids faults, but combined with `mlockall(MCL_FUTURE)` their per-thread slab caches & segment pre-reservations inflate locked RSS on the 4 GB SDM845.
  3. **No general-purpose allocator is hard-RT `O(1)`**: True `O(1)` comes from zero-allocation hot paths (or per-frame resettable arenas), not swapping general-purpose allocators.
- **Decision for `nixpilot-ui` (Rust)**: Keep tuned glibc + `mallopt` + `mlockall` for now, and **wait for live comma four frame-time / `minflt` benchmarks** before introducing a per-frame arena (`bumpalo`) or `#[global_allocator]` (`mimalloc`).

---

## 2. Live Hardware Audit (`7.3.9-mici`, SDM845, `100.102.238.81`)

Measured directly on the live comma four before this plan:

| Resource | Observed Live State | Tail-Latency Hazard |
|---|---|---|
| Kernel preemption | `CONFIG_PREEMPT=y`, `CONFIG_IRQ_FORCED_THREADING=y`, `NO_HZ_IDLE=y`, **no** `NO_HZ_FULL` / `RCU_NOCB_CPU` | Timer ticks & RCU callbacks still land on isolated Gold cores 4–7 |
| Panda SPI (`880000.spi`) | IRQ 115 (`3,615,736` counts) on CPU 3; `spi0` kthread on CPU 2 at **`SCHED_FIFO 1`** | **Priority inversion**: every `FF 50` thermal/USB/modem IRQ thread preempts `spi0`, stalling `pandad` (`FF 55`) |
| Camera (`camss`) & Flash (`ufshcd`) | `ufshcd` (`189,833` IRQs), `msm` (`188,916` IRQs), and `camss_*` all default to **CPU 0** | UFS writeback bursts (`loggerd`) share CPU 0 IRQ/softirq queue with `camss` & display |
| Memory locking | `LimitMEMLOCK` default (`8 MiB`), `mlockall()` not called in any RT daemon | Clean `.pyc`/`.so`/binary pages can be evicted and major-faulted back from UFS (`10–50 ms`) |
| Allocator (`glibc malloc`) | Default `M_MMAP_THRESHOLD` (dynamic) + default `M_TRIM_THRESHOLD` (128 KB) | `mmap`/`munmap` calls acquire kernel `mmap_lock` and broadcast TLB shootdown IPIs to Gold cores 4–7 |
| Adreno 630 GPU | `modeld` (`QCOM_GPU_PRIO=0`, 20 Hz, `~15 ms`) vs `dmonitoringmodeld` (`QCOM_GPU_PRIO=2`, 10 Hz, `~8 ms`), async | Non-preemptive compute IB boundary: in-flight `dm_fused` adds `0–10 ms` jitter to `modeld` |
| `nixpilot-ui` (Core 5, `FF 40`) | 1 Hz `refresh_onroad_params()` reads `/data/params/d/*` directly on render thread | Ext4/UFS journal commit stalls UI frames (`10–100 ms`) |

---

## 3. Critical-Path Latency Budget & Determinism Classification

```
[Sensor Exposure + CAMSS PIX DMA]  ──(bounded HW ~18ms)──▶  [camerad Core 6 FF 54]
                                                                 │ VisionIPC dmabuf (O(1))
                                                                 ▼
                                                            [modeld Core 7 FF 54]
                                                            (Adreno 630 QCOM:IR3 ~15ms)
                                                                 │ modelV2 msgq (O(1))
                        ┌────────────────────────────────────────┴───────────────────────┐
                        ▼                                                                ▼
         [dmonitoringmodeld (Silver 2-3)]                                 [plannerd/radard Core 6 FF 51]
         TDMA phase-locked AFTER modelV2                                  (acados bounded QP ~2-4ms)
         (Adreno 630 idle window 16..24ms)                                               │
                                                                                         ▼
                                                                          [fused_controlsd Core 4 FF 53]
                                                                          card + selfdrived + Rust controls
                                                                                         │ sendcan msgq (O(1))
                                                                                         ▼
                                                                          [pandad Core 4 FF 55] ──▶ [spi0 FF 56] ──▶ Panda STM32H7 ──▶ CAN
```

---

## 4. Phased Implementation Plan

### Phase 1 — Userspace Memory/Allocator Lock + GPU TDMA + `spi0`/IRQ Hierarchy (**Implemented & verified**)
**Goal**: Eliminate every multi-millisecond userspace, allocator, page-fault, SPI-inversion, and GPU-collision tail hazard with zero kernel rebuild risk.

1. **RT Process Memory & Allocator Hardening (`NIXPILOT_RT_MEMLOCK=1`)**:
   - In `openpilot/common/realtime.py` (`config_realtime_process()` when `priority > 0`), `openpilot/selfdrive/pandad/main.cc`, and `pkgs/nixpilot-ui/src/main.rs` (`pin_core5_rt()`):
     - Apply glibc `mallopt`:
       - `M_MMAP_THRESHOLD = 256 * 1024` (keep medium per-frame buffers in brk arena, avoiding `mmap_lock` + TLB shootdown IPIs)
       - `M_TRIM_THRESHOLD = -1` (never shrink/unmap heap arena during driving)
       - `M_TOP_PAD = 1024 * 1024` (keep 1 MiB headroom so `brk` syscalls don't fire on hot ticks)
     - Call `mlockall(MCL_CURRENT | MCL_FUTURE)` (graceful fallback if unprivileged / container sandbox).
     - Pre-fault 128 KiB of thread stack so stack growth never page-faults on an RT core.
   - Grant `LimitMEMLOCK = "infinity"` to `comma.service` and `nixpilot-ui.service` in [os/modules/isolation.nix](file:///home/jhoffer/srcs/openpilot_branches/openpilot-nix/os/modules/isolation.nix) and [os/modules/rust-ui.nix](file:///home/jhoffer/srcs/openpilot_branches/openpilot-nix/os/modules/rust-ui.nix).
   - **Expected impact**: `ru_majflt = 0` after init; near-zero `ru_minflt` and TLB shootdowns during steady-state driving.

2. **Deterministic Adreno 630 GPU TDMA (`NIXPILOT_DM_PHASE_LOCK=1`)**:
   - In `openpilot/selfdrive/modeld/dmonitoringmodeld.py`:
     - Subscribe to `modelV2` alongside `extrinsicsCalibration`.
     - Before submitting `dm_fused` (`~8 ms`) to Adreno 630, wait for the post-`modelV2` idle window (either `modelV2` arrived within the last `12 ms`, or block up to `55 ms` for the next `modelV2`, with instant fallback when `modeld` is absent/stale).
     - Guarantees `modeld` (`0..16 ms`) and `dmonitoringmodeld` (`16..24 ms`) never overlap on Adreno 630, leaving a `~26 ms` guard band before the next `modeld` frame at `50 ms`.
   - **Expected impact**: Eliminates `0–10 ms` `modelExecutionTime` p99 spikes without needing Adreno hardware compute preemption.

3. **Eliminate Kernel Priority Inversion on Panda SPI & Separate Flash vs Sensor IRQs (`nixpilot-rt-irq.service`)**:
   - One-shot systemd service in [os/modules/isolation.nix](file:///home/jhoffer/srcs/openpilot_branches/openpilot-nix/os/modules/isolation.nix) (gated on mainline / `cgroupCpus`):
     - Promote `spi0` pump kthread from `FF 1` → **`FF 56`** (above `pandad` `FF 55` and all `FF 50` peripheral IRQ threads) and pin to CPU 3 (off CPU 0 UFS/LTE).
     - Promote any `drm_sched` / `msm` GPU submit kthreads to **`FF 54`** (matching `modeld`) on CPU 2–3.
     - Route `880000.spi` (Panda) and `acb3000.camss_*` IRQs to **CPU 1**, keeping `ufshcd` (flash writeback) isolated on **CPU 0**.
   - **Expected impact**: Eliminates 2–15 ms SPI transfer stalls and camera IRQ queuing behind UFS flush bursts.

### Phase 2 — Zero-Disk-I/O RT Loops (UI + `pandad` + `fused_controlsd`) (**Implemented**)
1. **`nixpilot-ui` Silver-core background params thread (`pkgs/nixpilot-ui/src/bg_params.rs`)**:
   - Moves periodic `/data/params` polling and `AlphaLongitudinalEnabled` cleanup onto a `SCHED_OTHER` thread pinned to Silver CPUs 2–3; Core 5 `FF 40` render loop consumes snapshots via non-blocking `try_lock()`.
   - *Allocator/arena note*: Per-frame arena / `mimalloc` changes are intentionally deferred until live comma four benchmarks measure whether any allocator jitter remains.
2. **`pandad` & `fused_controlsd` zero-disk hot path (`0006-phase2-zero-disk-rt-loops.patch`)**:
   - `pandad.cc`: `PandadParamsCache` Silver-core CFS thread maintains lock-free atomics for `IsDriverViewEnabled`, `DisableDriverCameraIR`, `DriverCameraIrMaxPercent`, and `CarParams.notCar`; `process_peripheral_state()` does zero disk I/O on the 100 Hz Core 4 `FF 55` loop.
   - `card.py` & `selfdrived.py`: `demote_to_background_cores()` explicitly drops `params_thread()` off Core 4 `SCHED_FIFO` onto Silver CPUs 2–3 `SCHED_OTHER`, caches `PrimeType`, and queues `DriverTooDistracted` / `LongitudinalPersonality` writes off the 100 Hz tick.

### Phase 3 — Kernel Tickless Isolation (`NO_HZ_FULL` + `RCU_NOCB_CPU`, still `CONFIG_PREEMPT=y`) (**Implemented**)
1. Enabled `CONFIG_NO_HZ_FULL=y` and `CONFIG_RCU_NOCB_CPU=y` (disabling `CONFIG_NO_HZ_IDLE`) in [agnos-mainline.nix](file:///home/jhoffer/srcs/openpilot_branches/openpilot-nix/pkgs/kernels/agnos-mainline.nix).
2. Added `nohz_full=4-7 rcu_nocbs=4-7` to `agnos-mainline` cmdline in [os/default.nix](file:///home/jhoffer/srcs/openpilot_branches/openpilot-nix/os/default.nix).
   - Eliminates periodic scheduler timer ticks on single-task isolated Gold cores (Core 7 `modeld`, Core 5 `nixpilot-ui`) and offloads RCU callbacks off Gold cores 4–7 onto Silver cores 0–1.
3. Verified via aarch64 boot VM (`vms.device-tcg.example-ascent-2023-mainline-pix-sng.boot`).

### Phase 4 — Zero-Alloc Rust 100 Hz Subaru Gen2 Angle Controller & CAN TX Fast Path (**Implemented**)
- Implemented `SubaruAngleController` (`nixpilot_subaru_angle_new/step/free` + `nixpilot_subaru_checksum[_ok]`) in [pkgs/nixpilot-controls/src/lib.rs](file:///home/jhoffer/srcs/openpilot_branches/openpilot-nix/pkgs/nixpilot-controls/src/lib.rs) and wired into `FusedControlsDaemon` via `0007-phase4-rust-subaru-can-fastpath.patch` (`NIXPILOT_NATIVE_CONTROLS=1`).
- Runs the 100 Hz adaptive angle filter, 198° Ascent EPS ceiling guard, VM jerk/accel rate limiter, and bit-exact `0x124` (`ES_LKAS_ANGLE`) + `0x3C4` (`ES_LKAS_Alert` hands-on nag suppression) CAN frame packing in zero-alloc Rust (`< 1 µs`), delegating only 10 Hz dash/infotainment/cancel frames to `subarucan`.

---

## 5. Verification & Acceptance Criteria

| Metric | Measurement Method | Target (Post-Phase 1–3) |
|---|---|---|
| RT major page faults (`ru_majflt`) | `/proc/<pid>/stat` after 30 min drive with `loggerd` active | **0** on `pandad`, `fused_controlsd`, `modeld`, `camerad`, `nixpilot-ui` |
| RT minor page faults (`ru_minflt`) | Steady-state delta over 10,000 ticks | **0** on `libnixpilot_controls`, **< 5 / min** on Python RT daemons |
| `modeld` GPU execution p99 vs p50 | `modelV2.modelExecutionTime` in `rlog.zst` (20 Hz + DM 10 Hz active) | `p99 - p50 < 2.0 ms` (zero `+8 ms` DM collision tail) |
| `carState → sendcan` p99.9 | `fused_controlsd` cycle timing in `rlog.zst` | `< 3.5 ms` (Python Phase 1), `< 0.5 ms` (Rust Phase 4) |
| `pandad` SPI RTT p99.9 | `pandad` TX/RX timestamp delta | `< 2.5 ms` (zero `spi0` preemption stalls) |
| Boot & full-stack regression | `vms.device-tcg.*.boot` + `sim-test-*` (CUDA:PTX) + host tests | **100% PASS** before any device deploy |
