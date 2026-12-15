#!/usr/bin/env python3
"""The modeset probe can open a GPU in the kernel before PCI probe attaches the owner. Such an open must hold an RTD3
usage reference from owner attach until close. Compiles the real open/attach/close functions from rmapi_node.c.
State exercised: the open's own usage reference only; the runtime worker, which keeps an opened GPU in D0, is stubbed."""

from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = (ROOT / "kernel-open/nvidia/rmapi_node.c").read_text()
NAMES = [
    "static struct device *nv_rs_rmapi_pm_device(struct nv_rs_rmapi_gpu_node *node)\n{",
    "static int nv_rs_rmapi_pm_get(struct device *dev, struct nv_rs_gpu_owner *owner)\n{",
    "static void nv_rs_rmapi_pm_put(struct device *dev)\n{",
    "static void nv_rs_rmapi_pm_adopt_kernel_opens(struct nv_rs_rmapi_gpu_node *node)\n{",
    "int nv_rs_rmapi_node_gpu_runtime(struct pci_dev *pdev, struct nv_rs_gpu_owner *owner)\n{",
    "int nv_rs_rmapi_kernel_open_gpu(u32 gpu_id)\n{",
    "void nv_rs_rmapi_kernel_close_gpu(u32 gpu_id)\n{",
]


def function(signature):
    return re.search(rf"(?m)^{re.escape(signature)}[\s\S]*?\n\}}\n", SOURCE).group()


FIXTURE = r"""
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#define EIO 5
#define ENODEV 19
#define ENOENT 2
#define NV_RS_RMAPI_MAX_GPUS 4
#define mutex_lock(l) ((void)(l))
#define mutex_unlock(l) test_unlock(l)
static void test_unlock(void *lock);
#define spin_lock_irqsave(l, f) ((void)(l), (f) = 0)
#define spin_unlock_irqrestore(l, f) ((void)(l), (void)(f))
#define atomic_read(a) (*(a))
#define atomic_set(a, v) (*(a) = (v))
#define atomic_inc(a) (++*(a))
#define atomic_dec_and_test(a) (--*(a) == 0)
#define wake_up_all(q) ((void)(q))
#define pci_domain_nr(b) 0
#define PCI_SLOT(d) (d)
typedef uint64_t u64; typedef uint32_t u32; typedef uint8_t u8; typedef int atomic_t;
struct device { int refs, usage; };
struct pci_bus { u8 number; };
struct pci_dev { struct device dev; struct pci_bus *bus; unsigned devfn; };
struct nv_rs_pci { struct device *dev; int refs, fail; };
struct nv_rs_gpu_owner { u32 mode; struct nv_rs_pci *pci; };
struct nv_rs_rmapi_gpu_node {
    bool live; struct pci_dev *pdev; struct nv_rs_gpu_owner *owner;
    atomic_t runtime_start_users, pm_kernel_refs;
};
static struct nv_rs_rmapi_gpu_node nv_rs_rmapi_gpu_nodes[NV_RS_RMAPI_MAX_GPUS];
static int nv_rs_rmapi_lock, nv_rs_rmapi_gpu_dev_lock, nv_rs_rmapi_owner_wq;
static void *nv_rs_rmapi_state = &nv_rs_rmapi_lock;
static bool atomic_add_unless(atomic_t *a, int n, int u) { if (*a == u) return false; *a += n; return true; }
static struct device *get_device(struct device *d) { d->refs++; return d; }
static void put_device(struct device *d) { d->refs--; }
static struct nv_rs_pci *nv_rs_gpu_owner_pci_get(struct nv_rs_gpu_owner *o) { if (o->pci) o->pci->refs++; return o->pci; }
static void nv_rs_pci_put(struct nv_rs_pci *p) { p->refs--; }
/* the checked get with error recovery (pci_adapter.c); takes no reference when it fails */
static int nv_rs_pci_power_get(struct nv_rs_pci *p) { if (p->fail) return p->fail; p->dev->usage++; return 0; }
static void pm_runtime_get_noresume(struct device *d) { d->usage++; }
static void pm_runtime_mark_last_busy(struct device *d) { (void)d; }
static void pm_runtime_put_autosuspend(struct device *d) { d->usage--; }
static void *nv_rs_gpu_owner_state(struct nv_rs_gpu_owner *o) { return o; }
static u32 nv_rs_gpu_pm_rtd3_mode(void *s) { return ((struct nv_rs_gpu_owner *)s)->mode; }
static bool nv_rs_runtime_engines(void) { return true; }
static int nv_rs_gpu_owner_runtime_start(struct nv_rs_gpu_owner *o) { (void)o; return 0; }
static int nv_rs_rmapi_gpu_minor(void *s, u32 d, u8 b, u8 l) { (void)s; (void)d; (void)b; (void)l; return 1; }
static int nv_rs_rmapi_gpu_open(void *s, u32 m) { (void)s; (void)m; return 0; }
static void nv_rs_rmapi_gpu_release(void *s, u32 m) { (void)s; (void)m; }
static void nv_rs_rmapi_read_attach_registers(struct nv_rs_rmapi_gpu_node *n, u32 m) { (void)n; (void)m; }

@FUNCTIONS@

/* the owner attach that a probe on another CPU does as soon as the first lookup drops the lock */
static struct pci_dev *attach_gpu;
static struct nv_rs_gpu_owner *attach_owner;
static void test_unlock(void *lock)
{
    struct pci_dev *gpu = attach_gpu;

    (void)lock;
    attach_gpu = NULL;
    if (gpu)
        assert(!nv_rs_rmapi_node_gpu_runtime(gpu, attach_owner));
}

static void run(u32 mode)
{
    struct pci_bus bus = { 1 };
    struct pci_dev gpu = { .bus = &bus };
    struct nv_rs_pci pci = { .dev = &gpu.dev };
    struct nv_rs_gpu_owner owner = { mode, &pci };
    struct nv_rs_rmapi_gpu_node *node = &nv_rs_rmapi_gpu_nodes[1];
    int held = mode ? 1 : 0;

    *node = (struct nv_rs_rmapi_gpu_node){ .live = true, .pdev = &gpu };
    assert(!nv_rs_rmapi_kernel_open_gpu(0x100));    /* stays open over the attach */
    assert(!nv_rs_rmapi_kernel_open_gpu(0x100));    /* closed before the attach */
    nv_rs_rmapi_kernel_close_gpu(0x100);
    assert(gpu.dev.usage == 0);
    assert(!nv_rs_rmapi_node_gpu_runtime(&gpu, &owner));
    assert(gpu.dev.usage == held);                  /* RTD3 on: the early open now holds D0 */
    assert(!nv_rs_rmapi_kernel_open_gpu(0x100));
    assert(gpu.dev.usage == 2 * held);
    nv_rs_rmapi_kernel_close_gpu(0x100);
    nv_rs_rmapi_kernel_close_gpu(0x100);
    assert(gpu.dev.usage == 0 && node->pm_kernel_refs == 0 && gpu.dev.refs == 0);
    nv_rs_rmapi_kernel_close_gpu(0x100);            /* an extra close never underflows */
    assert(gpu.dev.usage == 0 && node->runtime_start_users == 0);

    /* a failed resume, or a removed PCI owner, fails the open and leaks no reference */
    pci.fail = -EIO;
    assert(nv_rs_rmapi_kernel_open_gpu(0x100) == (mode ? -EIO : 0));
    if (!mode)
        nv_rs_rmapi_kernel_close_gpu(0x100);
    owner.pci = NULL;
    assert(nv_rs_rmapi_kernel_open_gpu(0x100) == (mode ? -ENODEV : 0));
    if (!mode)
        nv_rs_rmapi_kernel_close_gpu(0x100);
    assert(gpu.dev.usage == 0 && gpu.dev.refs == 0 && pci.refs == 0);
    assert(node->pm_kernel_refs == 0 && node->runtime_start_users == 0);

    /* the owner is attached between the two lookups of one open: it succeeds and holds D0 */
    owner.pci = &pci;
    pci.fail = 0;
    *node = (struct nv_rs_rmapi_gpu_node){ .live = true, .pdev = &gpu };
    attach_gpu = &gpu;
    attach_owner = &owner;
    assert(!nv_rs_rmapi_kernel_open_gpu(0x100));
    assert(node->owner == &owner && gpu.dev.usage == held);
    nv_rs_rmapi_kernel_close_gpu(0x100);
    assert(gpu.dev.usage == 0 && gpu.dev.refs == 0 && pci.refs == 0);
    assert(node->pm_kernel_refs == 0 && node->runtime_start_users == 0);
}

int main(void) { run(0); run(1); run(2); return 0; }
"""


def run():
    source = FIXTURE.replace("@FUNCTIONS@", "\n".join(function(n) for n in NAMES))
    with tempfile.TemporaryDirectory() as tmp:
        c, exe = Path(tmp) / "fixture.c", Path(tmp) / "fixture"
        c.write_text(source)
        subprocess.run(["cc", "-std=gnu11", "-Wall", "-Werror", "-o", exe, c], check=True)
        subprocess.run([exe], check=True)


class EarlyKernelOpenPmTest(unittest.TestCase):
    def test_early_open_holds_a_usage_reference_after_attach(self):
        run()


if __name__ == "__main__":
    run()
    print("early in-kernel open RTD3 reference: ok")
