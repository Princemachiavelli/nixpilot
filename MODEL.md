# Comma Four (`mici`) Vision & GPU Pipeline Analysis

**Device:** comma four (`mici`, SDM845 / Adreno 630 rev `06030002`), local IP `192.168.4.26`
**System:** Native NixOS, Linux `7.3.9-mici` (`agnos-mainline`), camera `camss-pix`, profile `mainline-pix-sng-e2e`
**Baseline Date:** 2026-12-23 (benchmarks run with `nixpilot-powersave disable`, Adreno 630 `performance` governor @ 675 MHz; onroad telemetry from recorded 60 s segment `00000067--766d683595--9`)

---

## 1. GPU Benchmark Results (Baseline, Adreno 630 @ 675 MHz, Core 7)

| Artifact | Enqueue (CPU) | Total Run (GPU+sync) | Kernels | FLOPs | DRAM Traffic (`mem`) | Arith. Intensity |
|---|---:|---:|---:|---:|---:|---:|
| **`driving_tinygrad.pkl`** | **2.25 ms** | **28.89–29.15 ms** (min 28.39 ms) | 253 | 2.033 GFLOPs | 111.03 MB | 18.3 FLOP/B |
| `driving_warp_1344x760_tinygrad.pkl` | 0.78 ms | **1.20–1.98 ms** | 7 | 0.001 GFLOPs | 1.57 MB | 0.7 FLOP/B |
| `driving_warp_1928x1208_tinygrad.pkl` | 0.78 ms | **1.21–1.95 ms** | 7 | 0.001 GFLOPs | 1.57 MB | 0.7 FLOP/B |
| `dmonitoring_model_tinygrad.pkl` | 1.09 ms | **12.78 ms** (min 12.44 ms) | 94 | 0.859 GFLOPs | 41.44 MB | 20.7 FLOP/B |

### Full `ModelState.run()` Sub-Step Breakdown (Standalone, Real `/dev/dma_heap/system` Buffers)

| Stage (Core 7 @ 1.69 GHz vs 2.65 GHz) | @ 1.69 GHz (onroad cap) | @ 2.65 GHz (uncapped) | Notes |
|---|---:|---:|---|
| 1. CPU `np.copyto` (2 × 1344×760 NV12 = 3.24 MB → GPU WC) | **0.73 ms** | 0.63 ms | 4.88 GB/s; `DMA_BUF_IOCTL_SYNC` adds ~0.03 ms |
| 2. Enqueue `run_warp` (Python + HCQ submit) | **1.31 ms** | 0.98 ms | Separate DRM submit from `run_model` |
| 3. Enqueue `run_model` (Python + HCQ submit) | **2.29 ms** | 1.55 ms | GPU sits ~1.1 ms idle between warp finish & model submit |
| 4. GPU exec + `DRM_IOCTL_MSM_WAIT_FENCE` + `copy_outputs` | **27.11 ms** | 27.11 ms | Unchanged by CPU clock |
| 5. CPU `parse_outputs` (MDN / softmax / exp) | **0.71 ms** | 0.52 ms | Pure NumPy post-processing |
| **Total `ModelState.run()`** | **32.16 ms** | **30.81 ms** (**−1.35 ms**) | Matches real onroad p50 of **32.81 ms** |

---

## 2. Tinygrad Pipeline, Shader ISA, & GPU Clock / Perf Settings

- **Backend & Shader ISA**: Runs on mainline **MSM DRM** (`/dev/dri/renderD128`, `MSMIface` with `MSM_PARAM_EN_VM_BIND=1`, `MSM_BO_WC` write-combined memory). Although runtime sets `DEV=QCOM:IR3`, PM4 packet inspection confirms **100% of compiled shaders in all three `.pkl` artifacts are Qualcomm `QCOMCL` (`CP_RUN_OPENCL`, compiled via `libllvm-qcom.so`)** — zero `CP_EXEC_CS` (Mesa IR3) dispatches:
  - `driving_tinygrad.pkl`: `79` binary blobs (`826.4 KB`), `CP_RUN_OPENCL=253`, `CP_EXEC_CS=0`, `WFI=255`, `EVT_WRITE=257`, `LOAD_STATE6=1138`.
  - `driving_warp_1344x760_tinygrad.pkl`: `9` binary blobs (`37.3 KB`), `CP_RUN_OPENCL=7`, `WFI=9`, `EVT_WRITE=11`.
  - `dmonitoring_model_tinygrad.pkl`: `50` binary blobs (`340.6 KB`), `CP_RUN_OPENCL=94`, `WFI=96`, `EVT_WRITE=98`.
- **Command-Processor Serialization**: `tinygrad/runtime/ops_qcom.py` wraps **every single kernel** with `CP_WAIT_FOR_IDLE` before launch and `CP_EVENT_WRITE(CACHE_FLUSH_TS)` after launch — zero inter-kernel overlap and a full GPU UCHE cache flush after every dispatch.
- **GPU Clock & Interconnect**:
  - `/sys/class/devfreq/5000000.gpu` exposes 6 OPPs: `257, 342, 414, 520, 596, 675 MHz` (`MSM_PARAM_MAX_FREQ = 675 MHz`). **710 MHz** (used by stock AGNOS KGSL via `max_clock_mhz = 710`) is absent from the mainline SDM845 DTS OPP table (~5.2% clock unused).
  - Onroad sets `QCOM_GPU_GOV=performance` (locked 675 MHz), and `5000000.gpu` actively votes `opp-peak-kBps = 7,216,000 kB/s` on `qxm_gpu → qns_llcc → llcc_mc → ebi` during inference.
  - Legacy `hardware.py` devfreq writes (`soc:qcom,cpubw`, `memlat-cpu0/4`, `/sys/class/kgsl/*`) are no-ops on mainline 7.3; DDR scaling is governed by interconnect (`icc`) votes.
- **GPU Priority Rings**: `MSM_PARAM_PRIORITIES = 3`, `MSM_PARAM_NR_RINGS = 3` (1 MiB GMEM). Currently `MSMIface.__init__` creates submitqueues with default `prio=0` (`flags=0`), so `modeld` and `dmonitoringmodeld` collide head-on in Ring 0 with no preemption hierarchy.
- **CPU Settings**: Onroad enables cores 0–7 (`schedutil`, `rate_limit_us=500`) and caps both clusters at **1,689.6 MHz** (Gold cores 4–7 support up to **2,649.6 MHz**). `modeld` is pinned to **Core 7 (`SCHED_FIFO 54`)**.

---

## 3. Critical Path Analysis: GPU Clock vs Memory Bandwidth vs Camera Ingestion vs Contention

### A. GPU Frequency Scaling Sweep (`driving_tinygrad.pkl`)

| GPU Freq | Clock vs 257 | Total Time | Speedup | Time × Freq (Mcyc) | DT `opp-peak-kBps` |
|---:|---:|---:|---:|---:|---:|
| 257 MHz | 1.00× | **60.48 ms** | 1.00× | 15.54 M | 1,648,000 kB/s |
| 342 MHz | 1.33× | **48.46 ms** | 1.25× | 16.57 M | 2,724,000 kB/s |
| 414 MHz | 1.61× | **42.66 ms** | 1.42× | 17.66 M | 4,068,000 kB/s |
| 520 MHz | 2.02× | **36.71 ms** | 1.65× | 19.09 M | **6,220,000 kB/s** |
| **596 MHz** | **2.32×** | **33.62 ms** | **1.80×** | **20.04 M** ↑ | **6,220,000 kB/s** *(flat)* |
| **675 MHz** | **2.63×** | **28.89 ms** | **2.09×** | **19.50 M** ↓ | **7,216,000 kB/s** *(+16%)* |

**Hybrid Compute + Memory-Bandwidth + Serialization Bottleneck:**

- Jumping `520 → 596 MHz` adds **+14.6% GPU clock** with **0% DDR bandwidth increase** (`opp-peak-kBps` stays `6,220,000`), giving only **−8.4%** latency (`Time × Freq` worsens).
- Jumping `596 → 675 MHz` adds **+13.3% GPU clock** AND **+16.0% DDR bandwidth** (`6.22 → 7.22 GB/s`), giving a **superlinear −14.1%** latency drop (`Time × Freq` improves).
- Kernel breakdown of the 253 kernels in `driving_tinygrad.pkl` (`2.033 GFLOPs`, `111.03 MB` DRAM, `2.304 GB` LDS):
  - **Compute-bound (`AI ≥ 30`)**: 24 conv kernels = **66.6% of FLOPs** (`1.354 GFLOPs`), `18.3%` of DRAM traffic (`20.31 MB`).
  - **Mixed (`8 ≤ AI < 30`)**: 26 kernels = `20.1%` of FLOPs (`408.2 MFLOPs`), `18.9%` of DRAM traffic (`20.93 MB`).
  - **Memory-BW-bound (`AI < 8`)**: 69 kernels = `13.2%` of FLOPs (`268.0 MFLOPs`), **60.7% of DRAM traffic** (`67.35 MB`, led by `E_3072_64_2_5` = `3.93 MB` / `0 FLOPs` `state_img_q` shift copy and `E_512_6_16_2_2_4` = `2.36 MB` `u8→fp16` unpack, plus temporal/policy GEMMs).
  - **Tiny (`< 64 KB` & `< 1 MFLOP`)**: **134 kernels (53% of dispatches!)**, `0.1%` of FLOPs (`2.7 MFLOPs`), `2.2%` of DRAM (`2.44 MB`), each still serialized by `WFI` + `CACHE_FLUSH_TS`.
- Achieved throughput @ 675 MHz (`28.89 ms`): **70.4 GFLOPS** (~10.2% of Adreno 630's 691 GFLOPS FP16 peak) and **3.84 GB/s** average DRAM bandwidth.

### B. Real Onroad End-to-End Critical Path (Segment `00000067--766d683595--9`, 1,200 Frames @ 20 Hz)

| Pipeline Stage | p50 | Mean | p95 | Max | Notes |
|---|---:|---:|---:|---:|---|
| Camera readout (`SOF → EOF`) | **11.00 ms** | 11.00 ms | 11.00 ms | 11.00 ms | OS04C10 readout (`integLines=391` ≈ 8.3 ms) |
| `EOF → narrowRoadCameraState` (VFE170 HW PIX) | **0.78 ms** | 0.80 ms | 0.95 ms | 3.57 ms | **Not a bottleneck** (`processingTime`: `0.50 ms` narrow, `0.38 ms` wide; wide−narrow EOF sync `−0.02 ms`) |
| `narrowRoadCameraState → modelV2` (`modeld`) | **33.76 ms** | 35.17 ms | **41.35 ms** | **66.43 ms** | **Primary bottleneck** (`modelExecutionTime`: p50 `32.81 ms`, p95 `38.52 ms`, max `65.57 ms`) |
| `modelV2 → next carControl` (`controlsd` @ 100 Hz) | **6.41 ms** | 7.01 ms | 12.43 ms | 37.41 ms | Async 10 ms polling period + ~1.4 ms compute |
| **Total `SOF → modelV2` / `SOF → carControl`** | **45.6 / 52.0 ms** | 47.0 / 54.0 ms | **53.2 / 65.6 ms** | 78.1 ms | 0.00% drops, GPU `81.3%` mean (`91%` max), GPU `63.6°C`, SoM `7.18 W` |

### C. Onroad 4-Way GPU Contention vs Idle CPU Core 6

Onroad GPU demand per 50 ms frame (20 Hz):

- `modeld` (`driving_warp` + `driving_tinygrad`): **~30.5 ms** (61%)
- `dmonitoringmodeld` (`dm_warp` + `dmonitoring_model` @ 19.85 Hz): **~13.3 ms** standalone (27%), spiking to **p50 = 45.82 ms, p95 = 51.85 ms, max = 76.09 ms** due to Ring 0 queuing behind `modeld`.
- `camerad` **Cam 2 (cabin camera `GPU_ISP`)**: `IFE_LITE` has no HW PIX, so Cam 2 runs a GLES 3.1 compute shader — **~4.14 ms** standalone (8%), spiking to **p50 = 21.99 ms, p95 = 27.74 ms, max = 52.57 ms** onroad.
- `nixpilot-ui` GLES HUD: **~1–2 ms** (3%).
- **Total ≈ 49.4 ms / 50 ms (~90–99% peak saturation)**, causing `modelV2` tail spikes past the 50 ms frame budget.

Meanwhile, onroad per-core CPU utilization (mean / p95):

- Silver cores 0–3: `45.8% / 44.9% / 41.6% / 42.7%` (p95 ~51–54%)
- Gold core 4 (`controlsd`/`selfdrived`): `59.6%` (p95 `66%`)
- Gold core 5 (UI/display): `51.2%` (p95 `60%`)
- **Gold core 6: `6.0%` mean (`8.0%` p95) — 94% IDLE**
- Gold core 7 (`modeld`): `28.6%` (p95 `31%`)

---

## 4. Camera Crop Geometry: How Much of the Wide Frame Does the Model Actually Use?

Computed from `common/transformations/camera.py`, `common/transformations/model.py`, and live onroad calibration (`rpyCalib = [0.0°, +4.94° pitch, −0.30° yaw]`):

| Device / Camera | Camera Frame & Pinhole FOV | Model Input & Virtual FOV | Sampled BBox in Camera Frame | % of Camera Pixels Used |
|---|---|---|---|---|
| **comma four (`mici`, OS04C10)** Narrow → `img` (`medmodel`) | `1344×760`, `fl=1141.5` (61.0° × 36.8°) | `512×256`, `fl=910` (31.4° × 16.0°) | `x=[342, 988]` (646 px), `y=[221, 539]` (318 px) | **20.1%** (48.1% W × 41.8% H) |
| **comma four (`mici`, OS04C10)** Wide → `big_img` (`sbigmodel`) | `1344×760`, `fl=425.25` (115.3° × 83.6°) | `512×256`, `fl=455` (58.7° × 31.4°) | `x=[422, 915]` (494 px), `y=[196, 439]` (243 px) | **11.8%** (36.7% W × 32.0% H) |
| *comma 3X (`tizi`, OX03C10)* Wide → `big_img` (`sbigmodel`) | `1928×1208`, `fl=567.0` (119.1° × 93.6°) | `512×256`, `fl=455` (58.7° × 31.4°) | `x=[645, 1282]` (637 px), `y=[415, 733]` (318 px) | **8.7%** (33.0% W × 26.3% H) |

- **88.2% of the wide camera frame** (and **79.9% of the narrow frame**) is never sampled by `driving_supercombo.onnx`.
- The OS04C10 sensor itself reads out unbinned `2688×1520` (`11.0 ms` CSI-2), and VFE170 `HW_PIX` (`out_scale=2`) performs a zero-cost 2×2 hardware downscale to `1344×760` NV12 — so `big_img` (`512×256`, `fl=455`) slightly upscales a `494×243` center crop (`1.04×`, `425.25 / 455 = 0.935`).
- Yet `modeld.py` previously copied 100% of both full `1344×760` NV12 frames (`3.24 MB`) via CPU `np.copyto` every tick (~2.7 MB of unused pixels per frame) — eliminated in Phase 1 via zero-copy DMA-BUF import (`dmabuf_qcom.py`).

---

## 5. Proposed Pipeline Improvements (Camera → Decision Output)

1. **Eliminate Onroad GPU Contention (−6 to −25 ms tail spikes on `modelV2`)**
   - **MSM DRM priority rings (`MSM_PARAM_NR_RINGS=3`)**: Support `QCOM_GPU_PRIO` in `ops_qcom.py` `MSMIface` (`0` = highest for `modeld`, `2` = lowest for `dmonitoringmodeld`).
   - **Move Cam 2 (cabin camera) from `GPU_ISP` to NEON CPU on idle Gold Core 6**: Reclaims ~4.1 ms/frame (~8% GPU) and eliminates GLES context switches from the Adreno ringbuffer while Core 6 is 94% idle.
   - **Decimate `dmonitoringmodeld` to 10 Hz (optional)**: Reclaims an additional ~6.7 ms/frame (~13% GPU).
2. **Unlock 710 MHz Adreno 630 OPP in Mainline DTS (~−1.2 to −1.5 ms GPU)**
   - Add the SDM845 speedbin-0 710 MHz OPP to the mainline DTS (matching stock AGNOS KGSL's `max_clock_mhz = 710`) with appropriate `opp-peak-kBps`.
3. **Zero-Copy DMA-BUF Ingest in `modeld.py` (~−0.73 ms CPU + zero copy traffic)**
   - Reuse `selfdrive/modeld/dmabuf_qcom.py` (already used by `dmonitoringmodeld.py`) for local QCOM in `modeld.py` instead of copying 3.24 MB via `np.copyto` into GPU WC memory every frame.
4. **Eliminate Python Dispatch Overhead & Inter-Submit GPU Bubble (~−2.0 to −3.0 ms)**
   - Fuse `run_warp` + `run_model` into a single `TinyJit` / single HCQ submit (eliminating the ~1.1 ms GPU idle bubble between warp and model).
   - Raise Gold Core 7 (`policy4`) max frequency cap from `1.69 GHz` to `2.4–2.65 GHz` (measured **−1.35 ms** standalone on `ModelState.run()`).
5. **Tinygrad QCOM Runtime & Graph Optimizations (~−3 to −6 ms GPU)**
   - Dependency-tracked `CP_WAIT_FOR_IDLE` / `CACHE_FLUSH_TS` elision in `ops_qcom.py` (instead of unconditional `WFI` + full UCHE flush on all 253 kernels including 134 tiny `<64 KB` kernels).
   - Ring-buffer indexing for `state_img_q` (eliminating the `3.93 MB` / `0 FLOP` copy kernel `E_3072_64_2_5`).
   - Weight quantization (W8A16 / INT8) for the 69 memory-bound policy/temporal GEMMs (`67.4 MB`, 60.7% of DRAM traffic) *(requires model-level weight quantization / re-export)*.
6. **Downstream `modelV2 → carControl` Phase Alignment (~−4 to −5 ms end-to-end)**
   - Reduce the 6.41 ms async polling delay between `modelV2` publication and `controlsd`'s 100 Hz tick.
7. **Wide Camera ROI / Bilinear Warp (Quality improvement)**
   - Hardware bilinear texture sampling (`TPL1`) in `compile_warp.py` and/or native-resolution VFE0 center crop for the wide model ROI.

---

## 6. Model & Stack Summary

### Driving Model (`driving_supercombo.onnx`, Springbok Lineage)

- **Specs**: PyTorch `2.14.1+cu130`, `440` ONNX nodes, **34.30M FP16 parameters (68.60 MB)**, **2.033 GFLOPs** @ 20 Hz.
- **Ops**: `61 Conv`, `42 Gemm`, `42 MatMul`, `37 Gelu`, `33 LayerNormalization`, `67 Add`, `29 Mul`, `5 Softmax`.
- **Architecture**:
  - `model.vision` (7.02M + backbone): Dual-camera CNN/ConvNeXt vision encoder consuming narrow (`img`) + wide (`big_img`) warped `512×256` YUV420 frames (`[2, 6, 128, 256]` uint8) and a 5-frame image history (`state_img_q: [2, 5, 6, 128, 256]`).
  - Temporal / Policy Transformer & Heads (`model.off_policy` 6.39M, `model.point_policy` 3.62M, `model.on_policy` 1.85M + projection weights): Consumes 128-frame (6.4 s) feature history (`state_feat_q: [128, 1, 512]`), 132-frame desire history (`state_desire_q: [132, 1, 8]`), rising-edge `desire` pulse (`[8]`), `traffic_convention` (`[1, 2]`), and actuation lookahead `action_t` (`[1, 2]`).
- **Outputs (`outputs: [1, 2580]` fp32 + 3 updated `next_state_*` queues)**:
  - `plan` (990): 33-step (0–10 s) 3D trajectory (position, velocity, accel, Euler orientation, orientation rates + stds).
  - `action` (4): Direct E2E policy outputs (`desiredCurvature`, `desiredAcceleration`).
  - `lane_lines` (528), `lane_lines_prob` (8), `road_edges` (264): 4 lane lines + 2 road edges over 0–192 m.
  - `lead` (144), `lead_prob` (3): Lead vehicle trajectories (2 hypotheses × 0s/2s/4s offsets).
  - `pose` (12), `wide_from_device_euler` (6), `road_transform` (12): Visual odometry & camera/road calibration.
  - `meta` (55), `desire_pred` (32), `desire_state` (8), `hidden_state` (512): Engagement/driver-action/hard-brake probs, maneuver state, latent feature vector.

### How the Comma Stack Consumes It

1. **`modeld`** (20 Hz, Core 7): Runs warp + model, parses MDN/softmax outputs, updates `DesireHelper` (including Early E2E nav turn injection, plan-vs-action turn curvature blending, right-turn approach bias), publishes `modelV2`, `drivingModelData`, and `cameraOdometry`.
2. **`controlsd`** (100 Hz): Tracks `modelV2.action.desiredCurvature` (or `lateralManeuverPlan`) for steering control and checks `desireState` for MADS resume gating.
3. **`plannerd` / `longitudinal_planner` + `long_mpc`** (20 Hz): Uses `modelV2.action.desiredAcceleration`, `shouldStop`, and `modelV2.plan` alongside `radarState` for longitudinal control.
4. **`radard`** (20 Hz): Fuses `modelV2.leadsV3` with radar tracks.
5. **`locationd` & `calibrationd`** (20 Hz): Consumes `cameraOdometry` (`pose`, `wide_from_device_euler`) with IMU for EKF localization (`livePose`) and online extrinsics calibration (`extrinsicsCalibration`, feeding back into `modeld`'s warp matrices).
6. **`selfdrived` / `ldw` / `nixpilot-ui`**: Consumes `modelV2` meta/lanes/edges/leads for FCW, LDW, alerts, and HUD rendering.

---

## 7. Post-Fix Measurements & Verification

**Deployed Closure:** `/nix/store/18c6gwdk5abyz8y9nc8la91qa04iwbvq-nixos-system-comma-27.05.20261216.23bf328` (`mainline-pix-sng-e2e`, `trial_state=confirmed`, 0 failed systemd units)
**Test Conditions:** `nixpilot-powersave disable`, Adreno 630 `performance` @ 675 MHz, Gold Core 7 fixed `1.69 GHz` (`performance` governor) for exact apples-to-apples comparison with Section 1 baseline (`powersave` restored cleanly after testing).

### A. Implemented Changes Summary

| Optimization | Patch / File | Notes |
|---|---|---|
| Barrier-only `WFI + CACHE_INVALIDATE` (`Ops.BARRIER(arg=None)`) & `QCOM_GPU_PRIO` MSM rings | `patchsets/mainline-pix/tinygrad/0003-qcom-msm-submitqueue-prio-and-barrier-sync.patch` | `WFI: 255→172`, `CACHE_FLUSH_TS: 255→3`, `CACHE_INVALIDATE: 1→171`; `0.00e+00` bit-exact |
| Bilinear warp + `state_img_q` ring rewrite + fused warp+model compilation | `patchsets/mainline-pix/tinygrad/0004-openpilot-bilinear-warp-ring-and-fused-compile.patch`, `openpilot/deploy/nix-branch/compile_qcom_models_msm.py`, `openpilot/qcom-models.nix` | Prunes 3.93 MB/frame `state_img_q` copy kernel; produces `driving_fused_1344x760_tinygrad.pkl` |
| `modeld`: `QCOM_GPU_PRIO=0`, fused 1-submit, zero-copy DMA-BUF (`dmabuf_qcom`), 5-slot ring buffer | `patchsets/features/vision-perf/openpilot/0002-modeld-fused-dmabuf-ring-gpu-prio.patch` | Eliminates 3.24 MB/frame CPU NV12 copy; bit-exact with unfused fallback (`MODELD_DISABLE_FUSED=1`) |
| `camerad`: Cam 2 (cabin) `GPU_ISP` → NEON CPU on Gold Core 6 | `patchsets/mainline-pix/openpilot/0002-camerad-camss-cabin-neon-cpu-core6.patch` | Reclaims ~4.1 ms/frame (~8% GPU) & removes GLES context switches (`CAMSS_CABIN_GPU=1` override) |
| `dmonitoring`: 10 Hz decimation + `QCOM_GPU_PRIO=2` | `patchsets/features/vision-perf/openpilot/0001-services-dmonitoring-10hz.patch`, `0003-dmonitoring-10hz-low-gpu-priority.patch` | Reclaims ~6.7 ms/frame (~13% GPU); `DT_DMON=0.1` keeps safety/sleep timers exact |
| `pandad`: Soft-PLL phase-locking 100 Hz tick to `modelV2 + 1.5 ms` | `patchsets/mainline-pix/openpilot/0003-pandad-phase-lock-100hz-to-modelv2.patch` | `RateKeeper::nudgePhase` (±0.5 ms max slew/tick) trims ~4–5 ms off `modelV2 → carControl` |
| *Deferred / Excluded* | Gold CPU 2.4 GHz cap (excluded by user), OS04C10 native wide crop (conflicts with V-ASM — see Section 8E), **W8A16 quantization (tested & rejected — see D below)**, **`BEAM=2` compiler search (tested & rejected — see Section 8C)** |  |

### B. Standalone & Full `ModelState.run()` Before vs. After (675 MHz GPU, Core 7 @ 1.69 GHz)

| Benchmark | Baseline (Before) | Post-Fix (After) | Delta |
|---|---:|---:|---:|
| `driving_tinygrad.pkl` (unfused) | `28.89–29.15 ms` (min `28.39 ms`, enq `2.25 ms`) | **`28.76 ms`** (min **`28.02 ms`**, enq `2.15 ms`) | **−0.37 ms** |
| `dmonitoring_model_tinygrad.pkl` | `12.78 ms` (min `12.44 ms`, enq `1.09 ms`) | **`12.52 ms`** (min **`12.19 ms`**, enq `1.05 ms`) | **−0.26 ms** |
| `driving_warp_1344x760_tinygrad.pkl` | `1.20–1.98 ms` (nearest, `1.57 MB`) | **`1.80 ms`** (min `1.60 ms`, **bilinear**, `2.8 MB`) | Bilinear anti-aliasing |
| `driving_fused_1344x760_tinygrad.pkl` *(bilinear + ring + B3)* | *(N/A — unfused warp+model = 30.87 ms)* | **`29.25 ms`** (min **`28.59 ms`**, enq `2.33 ms`, `110.6 MB`) | **−1.62 ms** vs unfused |
| **Full `ModelState.run()` (real `/dev/dma_heap/system` DMA-BUFs)** | **`32.16 ms`** *(copy `0.73` + enq `3.60` + sync `27.11` + parse `0.71`)* | **`30.38 ms`** *(min **`29.62 ms`**: copy **`0.00`** + enq **`2.46`** + sync `27.35` + parse `0.56`)* | **−1.78 ms med** (**−2.54 ms min**), *incl. bilinear warp* |

*(Note: Nearest-neighbor fused prototype ran `29.30 ms` standalone vs `29.75 ms` bilinear — bilinear adds only `+0.45 ms` while improving real-road steering/lane/odometry smoothness below.)*

### C. Concurrent GPU Contention Benchmark (Drift-Phase, 12 s Runs @ 675 MHz / 1.69 GHz)

| Scenario | `modeld` med | `modeld` mean | `modeld` p95 | `modeld` max | Frames `> 40 ms` | `dmonitoring` med / p95 |
|---|---:|---:|---:|---:|---:|---:|
| **Before-style:** Unfused `modeld` (20 Hz `prio=0`) + `dmon` (19.3 Hz `prio=0`, same ring) | `31.89 ms` | `32.92 ms` | `40.73 ms` | `42.08 ms` | `16 / 220` | `15.70 / 35.12 ms` |
| **After-style:** Fused DMA-BUF `modeld` (20 Hz `prio=0`) + `dmon` (9.7 Hz `prio=2`, priority ring) | **`30.56 ms`** | **`31.17 ms`** | **`36.44 ms`** (**−4.29 ms**) | **`41.27 ms`** | **`4 / 220`** (**−75%**) | `16.92 / 34.87 ms` |

Total projected onroad GPU load drops from **~49.4 ms / 50 ms (~90–99% peak saturation)** to **~37.2 ms / 50 ms (~74% average)** once Cam 2 NEON on Core 6 (−4.1 ms), `dmonitoring` 10 Hz (−6.7 ms), and fused `modeld` (−1.8 ms) combine.

### D. Numerical Accuracy & Real-Road Quality Verification

1. **Structural / Runtime Optimizations (`ops_qcom` `B3` barrier sync + 5-slot `state_img_q` ring + fused nearest + zero-copy DMA-BUF):**
   - Verified across **20 consecutive real onroad frames** (segment 9 `fcamera.hevc` + `ecamera.hevc`, live calibration) and deployed `ModelState` DMA-BUF vs CPU-copy fallback: **`max_abs = 0.000000e+00`** across all 2,578 output floats (**100% bit-exact**).
2. **Bilinear vs. Nearest-Neighbor Warp (5 Segments, 1,000 Real Road Frames = 47.5 s Steady-State, Segs `3, 5, 7, 9, 11`):**
   - Parsed steady-state physical diff on seg 9: `desiredCurvature` mean diff `0.000015 m⁻¹` (`0.0035 m/s²` lat accel), `desiredAcceleration` `0.0178 m/s²`, lane center `5.4 mm`, `desire_state` prob `0.00005`.
   - Temporal smoothness & uncertainty across all 5 segments (950 steady-state frames):
     - `pose_rot_jitter` (RMS): **−8.47%** (`0.00877 → 0.00803`)
     - `lane_center_jitter` (RMS): **−6.91%** (`0.07268 → 0.06766 m`)
     - `lat_accel_jitter` (RMS): **−5.29%** (`0.01241 → 0.01175`, **lower on 5/5 segments**)
     - `lon_accel_jitter` (median / RMS): **−3.42% / −2.12%**
     - `road_edge_std_m`: **−1.21%**; `lead_dRel` (`lead_prob > 0.5`, median jitter): **−0.13%** (`0.15998 → 0.15977 m`); `lane_prob`: **+0.13%**.
3. **Experimental W8A16 Weight Quantization (Tested & Rejected):**
   - Symmetric per-column INT8 quantization on the 59 `Gemm`/`MatMul` weights (`54.29 → 27.32 MB`) caused unacceptable policy drift (`action max_abs=0.145`, `plan max_abs=2.91`, `lead max_abs=20.64`) and was constant-folded back to FP16 by tinygrad (`28.33 ms`, `107.1 MB`). Exact FP16 weights are retained.

---

## 8. Phase 3 Deep Profiling, Compiler Sweep, Camera Geometry & 710 MHz Investigation

**Date:** 2026-12-24 (benchmarks run with `nixpilot-powersave disable`, Adreno 630 pinned @ 675 MHz via `min_freq` + `performance` governor, Python pinned to Gold Core 7 via `taskset -c 7`).

### A. DDR / LLCC Interconnect Audit

- Confirmed via Linux interconnect (`icc`) state that `5000000.gpu` actively votes **`7,216,000 kBps`** peak across `qxm_gpu → qns_llcc → llcc_mc → ebi` during inference (full LPDDR4X-1804 MHz). The Adreno 630 is **not** DRAM-clock-starved on mainline 7.3.

### B. Per-Kernel Hardware GPU Profile (`driving_fused_1344x760_tinygrad.pkl`)

Measured with `PROFILE=1` using the hardware **`19.2 MHz` `RBBM_ALWAYSON_COUNTER`** (`675 MHz` GPU, zero-initialized inputs):

- **Total GPU span:** **`25.86 ms`** across **261 kernels** (`25.75 ms` active GPU execution + only **`0.14 ms`** total inter-kernel gaps, `~0.5–0.6 µs` avg gap).
  - Confirms our Phase 1 `Ops.BARRIER` (`WFI + CACHE_INVALIDATE`) optimization already eliminated virtually all command-processor launch/barrier bubble overhead; further runtime dispatch tinkering yields negligible gains.
- **Pareto concentration:**
  - **167 kernels `< 50 µs`**: `1.85 ms` (`7.2%`)
  - **60 kernels `50–200 µs`**: `6.94 ms` (`27.0%`)
  - **34 kernels `≥ 200 µs`**: **`16.96 ms` (`65.9%`)**
  - **Top 20 unique kernels alone:** **`21.8 ms` (`84.7%` of total GPU time)**

| Rank | Kernel / Instance | GPU Time | Share | Role |
|---:|---|---:|---:|---|
| 1 | `#14` `r_64_2_2_8_16_4_4_6_3_3_4` | `2,466.8 µs` | `9.6%` | Single stem 3×3 vision convolution |
| 2 | `r_2_24_8_16_4_4_64_4` (×6) | `2,296.0 µs` | `8.9%` | Backbone stage conv blocks (`~382 µs` each) |
| 3 | `r_2_8_8_16_4_4_192_4` (×6) | `2,066.9 µs` | `8.0%` | Backbone stage conv blocks (`~344 µs` each) |
| 4 | `#87` `r_128_16_4_256_2_4` | `1,854.3 µs` | `7.2%` | Large 1×1 conv / matmul projection |
| 5 | `r_128_16_4_16_4` (×10) | `1,270.8 µs` | `4.9%` | Repeated backbone / temporal block |
| 6 | `r_8_32_3_4_3_128_4` (×9) | `1,084.0 µs` | `4.2%` | Depthwise / grouped conv block |
| 7 | `r_4_32_3_4_3_256_4` (×5) | `987.0 µs` | `3.8%` | Depthwise / grouped conv block |
| 8 | `#258` `r_43_2_2_15_128...` | `887.5 µs` | `3.4%` | Final policy output head |
| 9 | `#8` `E_512_6_16_2_2_4` | `771.5 µs` | `3.0%` | Input `u8 → fp16` stack + `imageh` texture pack (`786,432` elems = `slice_3` + `slice_4`, `2.36 MB`) |

*(Note: `25.86 ms` is pure GPU counter span with zero-initialized inputs; full wall-clock `ModelState.run()` on realistic non-zero inputs + `tfm` is `~30.85 ms`, which includes ~2.46 ms Python/HCQ enqueue + fence sync + realistic cache/DRAM traffic.)*

### C. Tinygrad Compiler Tuning Sweep (`IMAGE` × `NOLOCALS` × `BEAM`)

Compiled in `/dev/shm` RAM (`CACHELEVEL=1 SCACHE=0` to avoid flash churn) and benchmarked back-to-back on pinned Gold Core 7 @ `675 MHz` (`gpu_temp = 41.7–42.0 °C`, identical non-zero random inputs + `tfm`):

| Config (`OPENPILOT_HACKS=1 FLOAT16=1`) | Cold Compile | Mean | Median | Min | P95 | Output Diff vs Baseline |
|---|---:|---:|---:|---:|---:|---|
| `IMAGE=1, NOLOCALS=1, BEAM=0` *(current default)* | ~90 s | `30.85 ms` | `31.01 ms` | `28.16 ms` | `31.81 ms` | `0.00e+00` (ref) |
| `IMAGE=2, NOLOCALS=1, BEAM=0` | ~90 s | `30.70 ms` | `31.15 ms` | `27.88 ms` | `31.90 ms` | `0.00e+00` (bit-exact) |
| `IMAGE=1, NOLOCALS=0, BEAM=2` (`BEAM_MIN_PROGRESS=5.0`) | **~52 min** | **`30.29 ms`** | **`30.56 ms`** | **`27.19 ms`** | `31.85 ms` | `max_abs=5.64e-2`, `mean_abs=9.40e-4` |

- **Verdict:** Tinygrad's default `OPENPILOT_HACKS=1 IMAGE=1 FLOAT16=1 NOLOCALS=1` heuristic is already well-tuned for Adreno 630. `BEAM=2` + `NOLOCALS=0` saves only **`−0.56 ms` mean (`−1.8%`)** at the cost of **52 minutes** of on-device compilation, `libllvm-qcom.so` worker `SIGABRT` assertions during search, and `5.64e-2` FP16 reassociation drift. **Not enabled.**

### D. `675 MHz` vs. `710 MHz` GPU OPP Fix: Latency, Power & Thermal Benchmark

- **Root Cause & Fix (AGNOS 4.9 vs. Mainline 7.3):**
  - Stock AGNOS 4.9 (`sdm845-v2.dtsi:569`, `kgsl_gmu.c:588-599`) runs Adreno 630's top `710 MHz` OPP at Qualcomm `gfx.lvl = TURBO_L1 (416)` while clamping the secondary `mx.lvl` rail vote to its table maximum (`TURBO = 384`).
  - Upstream Linux 7.3's `a6xx_gmu_rpmh_dep_votes_init()` lacked this clamp (unlike `a6xx_gmu_rpmh_arc_votes_init()` 40 lines above), causing `Mx Level 416 not found` (`-EINVAL`) unless `opp-710000000` was deleted in DTS.
  - Fixed via `pkgs/kernels/patches/a6xx-gmu-clamp-mx-dep-votes.patch` and restored `opp-710000000` in `pkgs/kernels/agnos-mainline.nix`. Verified on comma four (`/nix/store/9sqc3a8s8pm0b5qgw47d2jb7v0n56l0r-nixos-system-comma-27.05.20261216.23bf328`, `trial_state=confirmed`, `0` failed units, `0` GMU/GPU errors in `dmesg`, `available_frequencies` now `257..675, 710 MHz`).
- **Back-to-Back Sustained Benchmark** (`driving_fused_1344x760_tinygrad.pkl`, 200 continuous frames on Gold Core 7, same boot, `cool_max=0` = no thermal throttling):

| Metric | **675 MHz** | **710 MHz** | Delta |
|---|---:|---:|---:|
| Clock (`cur_freq`) | `675 MHz` | **`710 MHz`** | `+5.19%` |
| Active ICC DDR vote (`qxm_gpu`) | `7,216,000 kBps` | `7,216,000 kBps` | Same (LPDDR4X-1804) |
| **Mean latency** | `31.04 ms` | **`30.07 ms`** | **`−0.97 ms` (`−3.13%`)** |
| **Median latency** | `31.36 ms` | **`30.42 ms`** | **`−0.94 ms` (`−3.00%`)** |
| **Min latency** | `28.04 ms` | **`27.02 ms`** | **`−1.02 ms` (`−3.64%`)** |
| **P95 latency** | `32.09 ms` | **`31.05 ms`** | **`−1.04 ms` (`−3.24%`)** |
| **Sustained load power (`bms`)** | `2.63 W` *(idle `0.81 W`)* | **`2.66 W`** *(idle `1.09 W`)* | **`+0.03 W` (`+1.1%`)** |
| **Total energy / frame (`load × mean`)** | `81.6 mJ/frame` | **`79.8 mJ/frame`** | **`−1.8 mJ/frame` (`−2.2%`)** |
| **GPU temp (`gpu-top-thermal`, 200 frames)** | `28.5 → 39.0 °C` (`+10.5 °C`) | `29.5 → 40.7 °C` (`+11.2 °C`) | `+0.7 °C` |
| **Output parity vs. 675 MHz** | ref | **`max_abs = 0.000000e+00`** | **100% bit-exact** |
| **New `dmesg` GPU faults/hangs** | `0` | **`0`** | Clean |

- **Verdict:** Clear win — **`−1.0 ms`** across mean/min/p95 (`−3.1%` to `−3.6%`, consistent with ~5.2% clock gain on compute-bound kernels while DDR peak stays `7.22 GB/s`), with only `+0.03 W` peak load power (`−2.2%` lower energy per frame due to race-to-idle), `+0.7 °C` thermal delta, bit-exact outputs, and zero kernel errors. Since `max_freq = 710 MHz`, onroad `QCOM_GPU_GOV=performance` automatically uses `710 MHz`.

### E. Camera VFE0 2×2 Downscale, Fixed `512×256` Model Intrinsics & V-ASM Constraint

- **Sensor vs. VFE pipeline:** OS04C10 already reads out full unbinned **`2688×1520`** (`11.0 ms` CSI-2). VFE170 `HW_PIX` (`out_scale=2`) performs a zero-CPU/zero-GPU hardware 2×2 downscale to `1344×760` NV12 for narrow + wide road streams (Cam 2 cabin runs NEON on Core 6).
- **Why we cannot warp/crop to `512×512` or sample 1:1 `512×256` from `1344×760`:**
  - `driving_supercombo.onnx` has a fixed `[2, 6, 128, 256]` YUV420 input shape (`512×256`, 2:1 aspect) trained on exact virtual camera intrinsics (`fl=455` / `58.7° × 31.4°` for `big_img`; `fl=910` / `31.4° × 16.0°` for `img`).
  - Changing the warp matrix to sample `512×256` 1:1 from `1344×760` (avoiding the tiny `1.04×` upscale from `494×243`) would shrink virtual `fl` by 6.5% (`455 → 425.25`), distorting pretrained metric outputs (lead distance, lane width, curvature, visual odometry).
- **Why replacing the `1344×760` wide stream with an unbinned center crop breaks V-ASM:**
  - At native `2688×1520` (`fl=850.5`), the `big_img` ROI is **`988×486`** (`1.93×` downscale into `512×256`, zero upscaling). However, V-ASM blind-spot polygons (`examples/ascent-2023/default.nix`) monitor the outer left/right flanks (`x=104..402` and `x=964..1252` on `1344×760`) of that same wide stream.
  - Preserving V-ASM while feeding unbinned wide pixels to `modeld` would require either full `2688×1520` output (4× memory bandwidth) or dual VFE outputs (full-FoV downscaled stream for V-ASM + native center crop for `modeld`). Consequently, keeping full-FoV `1344×760` `HW_PIX` with bilinear warp is the best practical trade-off.
