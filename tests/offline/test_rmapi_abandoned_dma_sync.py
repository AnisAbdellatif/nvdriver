"""An abandoned DMA map (pages left mapped after an L2 flush timeout) outlives its GPU's removal; a later alias sync
must not reach dma_sync_* on the removed (or rebound) device. Compiles the real nv_rs_rmapi_gpu_dev_live and
nv_rs_dma_sync_range from rmapi_node.c against a small host fixture."""

from pathlib import Path
import re
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
SOURCE = (ROOT / "kernel-open/nvidia/rmapi_node.c").read_text()


def function(signature):
    return re.search(rf"(?m)^{re.escape(signature)}[\s\S]*?\n\}}\n", SOURCE).group()


FIXTURE = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>

typedef uint64_t u64;
typedef uint32_t u32;
typedef u64 dma_addr_t;
#define U64_MAX UINT64_MAX
#define PAGE_SHIFT 12
#define PAGE_SIZE (1ull << PAGE_SHIFT)
#define PAGE_MASK (~(PAGE_SIZE - 1))
#define NV_RS_RMAPI_MAX_GPUS 4
enum dma_data_direction { DMA_BIDIRECTIONAL };
struct device { int unused; };
struct scatterlist { int unused; };
struct sg_table { int unused; };
#define for_each_sgtable_dma_sg(sgt, sg, i) for ((i) = 0, (sg) = NULL; 0;)
#define sg_dma_len(sg) 0
#define sg_dma_address(sg) 0
#define DEFINE_SPINLOCK(name) bool name
#define spin_lock_irqsave(lock, flags) do { (flags) = 0; assert(!*(lock)); *(lock) = true; } while (0)
#define spin_unlock_irqrestore(lock, flags) do { (void)(flags); assert(*(lock)); *(lock) = false; } while (0)

struct nv_rs_rmapi_gpu_node { bool live; u32 gpu_id; struct device *dev; };
static struct nv_rs_rmapi_gpu_node nv_rs_rmapi_gpu_nodes[NV_RS_RMAPI_MAX_GPUS];
static DEFINE_SPINLOCK(nv_rs_rmapi_gpu_dev_lock);

struct nv_rs_rmapi_dma_map {
    struct device *dev; u32 gpu_id; bool contiguous; u64 count; struct sg_table sgt; bool sg_mapped;
    u64 map_bytes; bool coherent; bool abandoned; u64 *encoded;
    enum dma_data_direction dir;
};
struct nv_rs_dma_sync_ctx { u64 offset; u64 length; u32 gpu_id; bool filter_gpu; enum dma_data_direction dir; };

static int syncs;
static void dma_sync_single_for_device(struct device *d, dma_addr_t a, size_t n, enum dma_data_direction r)
{ (void)d; (void)a; (void)n; (void)r; syncs++; }
static void dma_sync_single_for_cpu(struct device *d, dma_addr_t a, size_t n, enum dma_data_direction r)
{ (void)d; (void)a; (void)n; (void)r; syncs++; }

@LIVE@
@SYNC@

int main(void)
{
    struct device gpu, other;
    u64 encoded[1] = { 0x1001 };
    struct nv_rs_rmapi_dma_map dm = { .dev = &gpu, .gpu_id = 7, .count = 1, .encoded = encoded };
    struct nv_rs_dma_sync_ctx ctx = { .offset = 0, .length = 64 };

    nv_rs_rmapi_gpu_nodes[1] = (struct nv_rs_rmapi_gpu_node){ true, 7, &gpu };
    nv_rs_dma_sync_range(&dm, &ctx, false);
    assert(syncs == 1);                         /* live map: synced */
    dm.abandoned = true;
    nv_rs_dma_sync_range(&dm, &ctx, true);
    assert(syncs == 2);                         /* abandoned, GPU still bound: synced */
    nv_rs_rmapi_gpu_nodes[1] = (struct nv_rs_rmapi_gpu_node){ false, 7, NULL };
    nv_rs_dma_sync_range(&dm, &ctx, false);
    assert(syncs == 2);                         /* abandoned, GPU removed: skipped */
    nv_rs_rmapi_gpu_nodes[1] = (struct nv_rs_rmapi_gpu_node){ true, 7, &other };
    nv_rs_dma_sync_range(&dm, &ctx, false);
    assert(syncs == 2);                         /* abandoned, gpu_id now another device: skipped */
    dm.abandoned = false;
    nv_rs_dma_sync_range(&dm, &ctx, false);
    assert(syncs == 3);                         /* not abandoned: unchanged behaviour */
    assert(!nv_rs_rmapi_gpu_dev_lock);
    return 0;
}
"""


def run():
    source = FIXTURE.replace("@LIVE@", function("static bool nv_rs_rmapi_gpu_dev_live(")).replace(
        "@SYNC@", function("static void nv_rs_dma_sync_range(struct nv_rs_rmapi_dma_map *dm,")
    )
    with tempfile.TemporaryDirectory() as tmp:
        c, exe = Path(tmp) / "fixture.c", Path(tmp) / "fixture"
        c.write_text(source)
        subprocess.run(["cc", "-std=gnu11", "-Wall", "-Werror", "-Wno-unused-but-set-variable", "-o", exe, c], check=True)
        subprocess.run([exe], check=True)


class AbandonedDmaSyncTest(unittest.TestCase):
    def test_abandoned_map_is_not_synced_after_gpu_removal(self):
        run()


if __name__ == "__main__":
    run()
    print("abandoned DMA sync liveness: ok")
