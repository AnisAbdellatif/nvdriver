# Field report: RTX 4070 Laptop (AD106M, 8 GiB), Ubuntu kernel 7.0.0-48 — Ada claims in `40-series-notes.md` / `PARITY_AND_UNLOCKS.md` re-checked
Status: **core bring-up, CUDA, NVENC/NVDEC, cold-open speed-up and clock offsets reproduced; several headline claims
NOT reproduced against this host's stock baseline** (see "Not reproduced" and "Divergences"). Written 2026-12-09 against
`master` `31338120`. Evidence tags: `[O]` observed on live silicon, `[A]` static analysis. Host identifiers redacted.

## Environment
- **GPU:** NVIDIA GeForce RTX 4070 Laptop (`AD106M`, `10de:2860`, `PMC_BOOT_0 = 196000a1`), 8 GiB GDDR6, ASUS laptop,
  VBIOS `95.06.1E.00.89`, 80 W power cap. Hybrid: `amdgpu` (Ryzen 9 7940HS iGPU) drives the desktop; the dGPU is compute
  plus the HDMI-A-1 output. The GPU and its audio function are alone in their IOMMU group.
- **OS:** Ubuntu, kernel `7.0.0-48-generic`, Rust `1.100.0`, `x86_64-unknown-none`.
- **nvdriver:** `master` `31338120`, `make modules`; firmware `580.178.04/gsp_ga10x.bin`, FWSEC OK.
- **Stock baseline:** `nvidia-open` **`595.112.07`** (kernel modules and host userspace). The notes' baseline is
  `580.196.07`, so every "vs stock" figure below is against a *newer* stock driver than the doc used.
- **Method:** disposable VFIO VM (`tools/vm/run_vfio_guest.py`, `--driver rust|stock`) for parameter/clock/unlock/perf
  experiments; bare metal (host-bound `nvidia_rs`, `runtime_engines=1`) for CUDA suite, NVML, Vulkan/EGL/KMS.
  CUDA 12 userspace pieces (cuBLAS, cuFFT, cuRAND, NVRTC, `ptxas`) came from pip wheels in a throwaway venv.
  Host taint stayed `12288` throughout; no oops, no Xid, no reboot.

## Reproduced `[O]`
| Claim | Result on 4070 Laptop |
|---|---|
| GSP-RM boot on Ada, CUDA smoke | boots, 8/8 smoke checks (VM and bare metal) |
| CUDA parity suite | 77-check suite passes on both drivers; **81 JSON keys, 37 `_ok` true, only `total_mem` differs**; `cublas_sgemm_digest 0x9ae69dc5`, `cublas_tensor_digest 0xea699dc5` (same as the RTX 4060 record) |
| CUDA 12 workload matrix | 11/11 `WORKLOAD_PASS` on stock and on `nvidia_rs` |
| C hardware tests | `mt_stress`, `rc_recovery` (`fault_sync_rc=700` on both), soak/SIGKILL/Xid31, `dynamic_scale` (640 bufs/48 managed/48 ctx), `rm_dynamic_scale` (3200 bufs/72 ctx): all pass, digests equal stock. `dmabuf_export` passes on `nvidia_rs` only (stock cannot, by design) |
| NVENC/NVDEC parity | 1080p×300 h264/hevc/av1: NVDEC framemd5 identical to stock, encoded sizes identical; bitstream hash `2ac2fa856679b2ed` equal |
| cuBLAS 4096³ | SGEMM 11.8–12.0 TFLOPS both; FP16→FP32 41.2–41.3 TFLOPS both |
| Cold CUDA process | `nvidia_rs` ~250–320 ms vs stock ~2100–2200 ms incl. Python start (**~7–9×**; stock re-inits GSP per process). The doc's 9.8× is the same order of magnitude, not an identical measurement |
| NVENC/NVDEC throughput (VM) | `nvidia_rs` encode ~102/224/227 fps, decode ~170–182 fps vs stock ~95 and ~85 fps; stock pays the per-process GSP init |
| Clock offsets (`disable_cuda_p2=1`) | `+100/+500`: GPC 2400, mem 8250, triad 236.4 GB/s. `+180/+1500`: 2490/8750 MHz, **+9.8%** triad, 62 °C. `+200/+2000`: 2505/9000 MHz, **+12.8%** triad, ≤60 °C |
| Triad / PCIe / launch latency | triad ~229 GB/s both at default; PCIe H2D/D2H ~13.4/13.2 GB/s both; launch submit ~2.4–3 µs, sync RTT ~6.2–6.7 µs both |
| Vulkan | `vulkan_smoke` PASS (Vulkan 1.4.329, device `0x2860`, transfer + compute); EGL/GBM GL, GLES and core renderer = `NVIDIA GeForce RTX 4070 Laptop GPU/PCIe/SSE2` |
| Display | `desktop_drm_smoke` 17/19 incl. `atomic_modeset_vblank`; HDMI-A-1 connected, 27 modes (EDID 256 B) |

## Not reproduced against stock 595.112.07 `[O]`
- **NVENC session cap removal:** 12 concurrent 720p `h264_nvenc` streams ran **12/12 (twice) on stock 595 too**, so the
  "stock 8/12" baseline does not hold for this driver/card. `unlock_nvenc_sessions=1` is harmless, but the cap
  removal cannot be claimed as verified here.
- **`disable_cuda_p2` (+3%):** stock 595 did not downclock memory under CUDA load (stayed 8001 MHz P0), so there is no
  gain to measure. One P2 run showed P3/7000 MHz after the workload; not repeatable.
- **`unlock_ada_tensor=1`:** refused (`status=3`, `plm=0xffffff8f`: hardware-protected). FP32-accumulate tensor
  rate stays half of FP16-accumulate on both drivers (ratio 0.5; 42.5/84.9 TFLOPS cold, 36.3/72.8 hot, thermal/power
  variance). The smoke still passes afterwards.
- **`Zagitta/gpu-unlock`:** `0x2860` is not in its `recipes.c` PCI table (only `0x2803/2805/2882/28a0/28e0/28e1`), and
  its README says laptops lose the unlock when the dGPU powers down. Needs initramfs + cmdline + firmware download.
  **Not installed, not tested**; therefore no power cycle was needed or done.
- **Resizable BAR:** BAR1 is already 8 GiB; nothing to test.
- Offsets are **not clamped** at `+400/+4000` (see below).

## Divergences / rough edges found `[O]`
1. **`gpc_clk_offset_mhz=400 mem_clk_offset_mhz=4000`:** accepted, then GSP-RM MMU faults/RC triggers and CUDA context
   creation fails with **719**. The VM unloaded cleanly and a following default-parameter smoke passed. The
   "VBIOS-clamped" wording is not true for this card at that setting; stay at or below `+200/+2000` here.
2. **NVML on `nvidia_rs`:** `power.draw`, `clocks.max.sm`, `clocks.max.mem` return `[Invalid Argument]`; `nvidia-smi`
   shows `ERR!` in Fan/Pwr. Stock returns real values (19.66 W; max 3105/8001 MHz). Host and guest both. hwmon works
   (idle 48 °C, P8, 80 W cap; 2325 MHz / 8000 MHz under load).
3. **`vulkaninfo --summary` segfaults** on `nvidia_rs` in `libnvidia-eglcore.so.595.112.07` (called from
   `libEGL_nvidia`); stock 595 exits 0. strace (`SIGSEGV`, `SEGV_ACCERR`) shows the crash right after the last RM
   ioctl on the device fd and its `close`; root cause **not** identified (userspace-side access fault after an RM
   control result — needs REA of the control the 595 userspace issues). `vulkan_smoke` and EGL/GBM work.
4. **`desktop_drm_smoke`: 2 of 19 fail** (`crtc_crc32`, `modeset_ioctl`). The queried display reported
   `max_pclk_khz=1620000`, `edid_valid=0`, so the `modeset_ioctl` failure may be test/connector selection; inconclusive.
   dmesg also showed `nvidia_rs_drm: head 0 disable commit failed (-16)` and a GSP-RM `RC triggered ... type 0x20`
   around the run. HDMI-A-1: 4 connectors/27 modes on `nvidia_rs` vs 3/18 on stock.
5. **VRAM:** `nvidia_rs` 7621 MiB usable vs stock 7807 MiB (`total_mem` 7991984128 vs 8186822656), ~186 MiB less.
6. **D2D copy** is 225 GB/s on stock every run but intermittently 203–212 GB/s (6–9% lower) on `nvidia_rs`. Cause unknown.
7. Weston/KMS compositor not tested (not installed); gnome-shell keeps running on `amdgpu`.

## Caveats
Stock baseline is `595.112.07` (not `580.196.07`); the VM runs share one card sequentially so thermals differ run to run;
the whole-file mkv md5 differs (muxer metadata), parity was asserted on frame md5 and encoded size, not container bytes;
`fp16_fp16acc` GEMM figures were discarded as invalid. Nothing here exercised multi-GPU, P2P or sleep/resume.

Raw logs: `target/verify-4070m/results/` (local, not committed).
