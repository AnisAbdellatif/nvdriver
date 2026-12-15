# PR #1010 reviewer findings: REA evidence against 580.178.04

Binary: `nv-kernel.o_binary` 580.178.04, sha256 `5269a23ffba19a17...` (`target/stock-580-kmods/nvidia/`).
Tags: [A] static analysis of the 580.178.04 binary (objdump/REA); [S] open-gpu-kernel-modules 580.95.05 source, used
only as a guide to name what the binary does.

## F7: `GspSystemInfo.clPdbProperties` IO_COHERENT bit

- [A] `_nv019483rm` (0x7fa00) is `clSyncWithGsp`: it is called once, from `_nv054780rm+0x224`, with
  `rdi = OBJSYS(_nv029075rm)->+0x208` (OBJCL) and `rsi = r15+0x20` (GspSystemInfo). It tests 38 OBJCL property bytes
  in order and sets bits 0..37 of `pGSI+0x70` one by one (`setne`/`or $imm`/`bts $n`), then copies
  `+0xb4 -> +0x78`, `+0xa8 -> +0x8a` (FHBBusInfo), `+0xd8 -> +0x94` (chipsetIDInfo).
- [A] bit 32 (`cmpb $0x0,0x6a(%rdi); bts $0x20,%rax`) is OBJCL byte `0x6a`.
- [S] chipset.c `clSyncWithGsp_IMPL` lists 38 `CL_SYNC_PDB` entries; the 33rd (index 32) is
  `PDB_PROP_CL_IS_CHIPSET_IO_COHERENT`. Bit 0 is `PDB_PROP_CL_PCIE_CONFIG_ACCESSIBLE` (byte `0x48`).
- [A] `_nv019439rm` (0x7ed90) is `clConstruct_IMPL`: `EnteredRecoverySinceErrorsLastChecked(+0x80)=0`,
  `pPcieConfigSpaceBase(+0xc0)=NULL`, `movb $0x1,0x6a(%rdi)` -> IO_COHERENT is TRUE by construction.
- [S] the only FALSE setter is `Nvidia_T210_setupFunc` (chipset_info.c:940, Tegra SoC). [A] the other
  `movb $0x0,0x6a(...)` in the binary (`_nv037440rm+0xe2`) writes `OBJSYS+0x210`, not OBJCL (`+0x208`).
- Result: nvdriver's `(1 << 0) | (1 << 32)` at `GspSystemInfo+0x70` matches stock on an x86 PCIe host. Match.
- Not covered: the other 36 bits depend on the chipset table (`chipset_info.c` setup functions, ASPM/ASLM/LTR
  properties); nvdriver leaves them 0, as before this PR.

## F5: L2 cache-op poll timeout units

- [A] `_nv041574rm` (v3 `kmemsysCacheOp`, 0x4c5900) zeroes a 24-byte timeout at `rbp+0x8`, calls kbus vfunc
  `+0x398` (pre-flush), then `_nv059509rm(pGpu+0x1e08, &timeout, 0, 0)` once and passes the same `&timeout` (`r9`)
  to every poller call (`call *0x128(%r14)` = `_nv041587rm`).
- [A] `_nv041587rm` (0x4c5660) loop: read status; done if bit 31 clear or the 31-bit distance > `0x8c`; then
  `cmp $0x65,%r13d; je error` where `r13d` is the return of the previous iteration's
  `_nv059505rm(pGpu+0x1e08, pTimeout, 0xcf)`; between reads `_nv049819rm` (spin/yield). On `0x65` it logs via
  `_nv047869rm` with the iteration count (`rbp+0x14`).
- [S] `0x65` is `NV_ERR_TIMEOUT`; `_nv059509rm`/`_nv059505rm` are `timeoutSet`/`gpuCheckTimeout`
  (gpu_timeout.c); `timeoutSet(pTD, &t, 0 = GPU_TIMEOUT_DEFAULT, 0)` arms `pTD->defaultus`, which
  `osGetTimeoutParams` (arch/nvalloc/unix/src/os.c) sets to 4 s in graphics mode, 30 s in compute mode, flag
  `GPU_TIMEOUT_FLAGS_OSTIMER`.
- Result: stock's limit is wall-clock time (one deadline for the whole cache op), not a read count. Fixed:
  `flush_l2_sysmem_tu102`/`flush_l2_sysmem_gh100` take an `expired()` check; `Ga10xMem::flush_l2_sysmem` builds it
  from one `now_ns()` deadline of `L2_CACHE_OP_TIMEOUT_US` = 4 s (graphics-mode default) and pauses 1 us between
  reads. Compute mode (30 s) is not modelled.

## F2: invalidate form of the UVM TLB flush on GA10x

- Callers of `rmapi_node::flush_gpu_tlb{,_checked,_completed}` (the UVM entry point that reaches
  `gsp_route::ga10x_flush`/`ga10x_flush_all` on GSP GPUs): `uvm_node.rs` unmaps (semaphore pool, sked reflected,
  external ranges), page-tree teardown and `uvm_interface_ffi.rs` page-directory switches (old root retired).
  These are PTE downgrades in RM terms (`gvaspaceInvalidateTlb(..., PTE_DOWNGRADE)` on unmap/root change).
- [A] stock `kgmmuInvalidateTlb_GM107` + `kgmmuSetTlbInvalidateMembarWarParameters_TU102` set `SYS_MEMBAR_TRUE`
  (bit 6) and `ACK_GLOBALLY` (bit 7) for a downgrade (already modelled by `mmu_invalidate_reg_val`, master).
- [A] the GV100 arm of the same nvdriver entry point (`flush_tlb_for_root_checked`) writes `0x800000c3`
  (TRIGGER|ALL_VA|ALL_PDB|SYS_MEMBAR|ACK_GLOBALLY, `_nv040663rm` order) for every UVM flush, and Pascal sets
  `sys_membar: true, ack_type: 1` - i.e. always the downgrade form.
- Result: the GA10x arm issued the upgrade form. Fixed: `ga10x_flush`/`ga10x_flush_all` use
  `tlb_invalidate_downgrade(0)` (`VfTlbInvalidate::AllPdbsDowngrade`). For a map-only caller this is a superset
  (extra membar + global ack), the same as the GV100/Pascal arms.

## F9: SYS_COH / SYS_NONCOH choice for client sysmem mappings

- [A] `_nv026096rm` (0x44da20 region; `dmaAllocMapping`, named in analysis/closed-driver-580) resolves
  `pLocals->cpuCacheSnoop` (`+0x50`) from `pMemDesc+0x84`: `1` (DISABLE) -> 0 (`0x44e2c8`), `2` (ENABLE) -> 1
  (`0x44dce0`), `0` (DEFER_TO_MAP) -> `(flags >> 4) & 1` (`0x44dc70`, NVOS46 `CACHE_SNOOP`), else `0x40`
  (`NV_ERR_INVALID_STATE`). `gpuCacheSnoop` (`+0x54`) comes from `pMemDesc+0x80` the same way.
- [A] sysmem aperture (`+0x74`): P2P set -> error; `memdescGetFlag(pAdjustedMemDesc, 0x800000000)`
  (`MEMDESC_FLAGS_ALLOC_SKED_REFLECTED`) -> 3 (`SYS_NONCOH`, `0x44f2be`); else if
  `pMemoryManager+0x42f` (`bPlatformFullyCoherent`) -> `3 + (gpuCacheSnoop != 0)` (`0x44f601`); else
  `3 + (cpuCacheSnoop != 0)` (`0x44fadb`): 4 = `SYS_COH`, 3 = `SYS_NONCOH`.
- [S] `memdescSetCpuCacheSnoop` is called only in `kernel_fifo_gh100.c`; a sysmem memdesc is zero-initialised, so
  `cpuCacheSnoop` is `DEFER_TO_MAP` and the NVOS46 flag decides.
- nvdriver (`resolve_sysmem_coherent` + `map_dma_ga10x`): flag set -> `SYS_COH` (match); flag clear on an
  uncached/WC allocation whose kernel mapping is UC -> `SYS_NONCOH` (match). Divergence, safe direction: flag clear
  on a CPU-cached allocation, on pages whose kernel mapping is not UC (`nv_rs_rmapi_os_pages_kernel_uc`), and on
  shared/RUSD pages -> `SYS_COH`, where stock picks `SYS_NONCOH`. Stock's no-snoop choice relies on the client
  having asked for it; nvdriver keeps snooping where a no-snoop read could see stale CPU-cache data. SKED-reflected
  sysmem is refused before this point (`map_direct`). Pinned user pages (OS descriptors)
  are always mapped `SYS_COH`.

## F8: RC journal record layout in `rpc_rc_triggered` and log volume

- [S] `_kgspRpcRCTriggered` (kernel_gsp.c 580.95.05) walks `rcJournalBuffer` in steps of
  `rcdbGetOcaRecordSizeWithHeader(RmRcDiagReport)` = `ALIGN_UP(sizeof(RmRcDiag_RECORD) + sizeof(RmRCCommonJournal_RECORD), 8)`;
  `RmRCCommonJournal_RECORD` is 40 B (Header 4, GPUTag 4, CPUTag 8, timeStamp 8, stateMask 8, pNext 8), `RmRcDiag_RECORD`
  is `idx u16 @0, timeStamp u32 @4, type u16 @8, flags u32 @12, count u16 @16, owner u32 @20, processId u32 @24,
  data[200] {offset, tag, value, attribute} @28` = 3228 B -> stride 3272.
- [A] `_nv053827rm` (`rcdbAddRcDiagRec`): stores `idx` as u16 at `+0`, rejects `count` (u16 `+0x10`) above `0xc8`
  (200), writes the timestamp at `+4`, and adds the record with size `0xc9c` (3228).
- [A] `_nv053849rm` (RC diag ring lookup): record `i` at `base + (i % n) * 0xcc8` (3272), reading `idx` u16 at
  `+0x28` (40 + 0), `flags` at `+0x34` (40 + 12), `owner` at `+0x3c` (40 + 20), `processId` at `+0x40` (40 + 24).
- Result: nvdriver's decode (common 40 B, type `+8`, flags `+12`, count `+16`, entries from `+28`, stride 3272) matches.
- [S] stock prints the entries only in DEBUG builds (`NV_PRINTF(LEVEL_INFO)` under `#if defined(DEBUG)`) and otherwise
  stores them (`rcdbAddRcDiagRecFromGsp`). Fixed: the per-record and per-entry lines (up to 4 x 201 per RC event) now
  go through `nv_rs_ga10x_error_ratelimited` (`dev_err_ratelimited`); the one-line RC summary is kept.

## Round 2, F1 and F4: L2 eviction of GPU-cached (`VOL = 0`) system memory at map and at unmap
Tags: [A] objdump of `nv-kernel.o_binary` 580.178.04, [S] open source of the same version.

| HAL slot (`_nv005925rm`) | selected for | function | result |
|---|---|---|---|
| `+0x1f0` `kmemsysNeedInvalidateGpuCacheOnMap` | GV100, Turing (mask word 0 `0xff000000`, word 1 `0x3ef`; decided at `0xbc7e9c`, `0xbc8ab0`) | `_nv041642rm` (`0x4c5280`) | `!vol && aperture in {PEER, NONCOH, COH}` |
| same | GA100 and later | `_nv041641rm` (`0xbc7750`) | 0 |
| `+0x1f8` `kmemsysNeedInvalidateGpuCacheOnUnmap` | Turing and earlier | `.text+0xbc8e50` | 0 |
| same | GA100, GA10x, AD, GH, GB (word 1 `0xf9f8fc00`, word 2 `0xfe6`) | `_nv041644rm` (`0x4c6500`, source name `_T194`) | `!vol && (PEER \|\| NONCOH \|\| (COH && !bPlatformFullyCoherent))` |

- [S] `virt_mem_allocator_gm107.c:2428`: the map side evicts before the PTE write. `:1482-1487`, `:1717`: the unmap
  side does `kmemsysCacheOp(FB_CACHE_SYSTEM_MEMORY, FB_CACHE_INVALIDATE)` after the PTE clear and TLB invalidate.
- [S] `nv_gpu_ops.c:4286-4294`: for UVM's external PTEs RM evicts at map and returns `bNeedL2InvalidateAtUnmap`
  from the unmap HAL; stock UVM then invalidates L2 itself at unmap (`uvm_map_external.c:1280`).
- nvdriver before: evicted at map only, in two of the five places that install such PTEs, and the UVM bridge returned
  `bNeedL2InvalidateAtUnmap = 0`. On GA10x the needed half (unmap) was missing.
- nvdriver now: every place that installs a `VOL = 0` system-memory PTE on a GSP GPU goes through
  `Ga10xMem::prepare_cached_sysmem_map`; every downgrade invalidate then evicts L2 after the TLB invalidate, and its
  failure is a failed unmap (pages kept). The bridge returns the stock flag.
- Differences from stock, all on the safe side: the map-side evict also runs on GA100 and later; the unmap-side evict
  is decided per GPU (any such PTE since boot), not per mapping, and also runs on Turing; after an L2 operation
  timed out, the next ones wait 10 ms instead of 4 s until one succeeds.
- Not covered here: the native (pre-GSP) GV100 RM path does not evict at map, although stock's mask includes GV100.
- Not run on hardware. Exercised by the kernel-unit register fixture (`ga10x_mem::tests`, `ga10x_objects::tests`).
