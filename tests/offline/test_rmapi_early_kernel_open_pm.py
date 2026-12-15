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
    "static u64 nv_rs_rmapi_attachment(int minor)\n{",
    "int nv_rs_rmapi_kernel_open_gpu(u32 gpu_id, u64 *attachment)\n{",
    "void nv_rs_rmapi_kernel_close_gpu(u64 attachment)\n{",
    "static int nv_rs_rmapi_gpu_open_index(int gpu, struct inode *inode, struct file *file)\n{",
    "static int nv_rs_rmapi_release(struct inode *inode, struct file *file)\n{",
]


def function(signature):
    return re.search(rf"(?m)^{re.escape(signature)}[\s\S]*?\n\}}\n", SOURCE).group()


FIXTURE = r"""
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#define EIO 5
#define ENOMEM 12
#define EPROTO 71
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
    atomic_t runtime_start_users, pm_refs;
    unsigned generation; bool is_platform;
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

struct inode { int unused; };
struct file { void *private_data; };
struct nv_rs_rmapi_file {
    u64 owner; int gpu; unsigned generation; struct file *control, *userd_control; struct device *pm_dev;
    int userd_link, rcu;
};
struct nv_rs_file_map_record { void *alloc_ptr; bool is_io; };
static int nv_rs_rmapi_userd_revoke_lock, nv_rs_rmapi_userd_lock, nv_rs_rmapi_alloc_lock;
#define GFP_KERNEL 0
#define kfree(p) free(p)
#define kfree_rcu(p, field) free(p)
#define kvfree(p) free(p)
#define fput(f) ((void)(f))
#define list_del_init(l) ((void)(l))
#define nonseekable_open(i, f) ((void)(i), (void)(f), 0)
static bool nv_rs_rmapi_driver_version_supported(void) { return true; }
static struct nv_rs_rmapi_file *nv_rs_rmapi_context(struct file *f, int gpu)
{
    struct nv_rs_rmapi_file *c = calloc(1, sizeof(*c));
    (void)f;
    c->gpu = gpu;
    return c;
}
static void nv_rs_rmapi_close(void *s, u64 o) { (void)s; (void)o; }
static bool nv_rs_gpu_slot_is_live_gen(u32 m, u32 g)
{ return nv_rs_rmapi_gpu_nodes[m].live && nv_rs_rmapi_gpu_nodes[m].generation == g; }
static bool nv_rs_file_map_take(u64 o, struct nv_rs_file_map_record *r) { (void)o; (void)r; return false; }
static void nv_rs_rmapi_alloc_put(void *a) { (void)a; }
static void nv_rs_rmapi_dyn_bar1_release_file(struct nv_rs_rmapi_file *c) { (void)c; }
static void nv_rs_rmapi_plat_io_release_file(struct file *f) { (void)f; }
static void nv_rs_rmapi_fast_nonstall_purge_owner(u64 o) { (void)o; }
static void nv_rs_rmapi_trim_page_pools_on_client_close(void) {}

@FUNCTIONS@

/* what nv_rs_rmapi_node_gpu_remove_dev does with the references (its text is checked below) */
static void remove_gpu(struct nv_rs_rmapi_gpu_node *node)
{
    struct device *dev = &node->pdev->dev;
    struct nv_rs_gpu_owner *owner = node->owner;
    int refs = node->pm_refs;

    node->live = false;
    node->pdev = NULL;
    node->owner = NULL;
    node->pm_refs = 0;
    node->generation++;
    while (owner && refs-- > 0)
        dev->usage--;
}

/* Opens that outlive an unbind: the same device is bound again, and their late closes must neither
 * release a reference of the new attachment nor keep one of their own. */
static void rebind(u32 mode)
{
    struct pci_bus bus = { 1 };
    struct pci_dev gpu = { .bus = &bus };
    struct nv_rs_pci pci = { .dev = &gpu.dev };
    struct nv_rs_gpu_owner owner = { mode, &pci };
    struct nv_rs_rmapi_gpu_node *node = &nv_rs_rmapi_gpu_nodes[1];
    struct file old_file = { 0 }, new_file = { 0 };
    int held = mode ? 1 : 0;
    u64 old_at = 0, at = 0;

    *node = (struct nv_rs_rmapi_gpu_node){ .live = true, .pdev = &gpu, .owner = &owner };
    assert(!nv_rs_rmapi_kernel_open_gpu(0x100, &old_at));
    assert(!nv_rs_rmapi_gpu_open_index(1, NULL, &old_file));
    assert(gpu.dev.usage == 2 * held && node->pm_refs == 2 * held);
    remove_gpu(node);
    assert(gpu.dev.usage == 0);                     /* neither keeps the unbound device awake */
    node->live = true;
    node->pdev = &gpu;
    node->owner = &owner;
    assert(!nv_rs_rmapi_kernel_open_gpu(0x100, &at));
    assert(!nv_rs_rmapi_gpu_open_index(1, NULL, &new_file));
    assert(at != old_at && gpu.dev.usage == 2 * held);
    nv_rs_rmapi_kernel_close_gpu(old_at);
    assert(!nv_rs_rmapi_release(NULL, &old_file));
    assert(gpu.dev.usage == 2 * held && node->pm_refs == 2 * held);
    nv_rs_rmapi_kernel_close_gpu(at);
    assert(gpu.dev.usage == held);
    assert(!nv_rs_rmapi_release(NULL, &new_file));
    assert(gpu.dev.usage == 0 && gpu.dev.refs == 0 && pci.refs == 0 && node->pm_refs == 0);
}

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
    u64 at = 0;

    *node = (struct nv_rs_rmapi_gpu_node){ .live = true, .pdev = &gpu };
    assert(!nv_rs_rmapi_kernel_open_gpu(0x100, &at));    /* stays open over the attach */
    assert(!nv_rs_rmapi_kernel_open_gpu(0x100, &at));    /* closed before the attach */
    nv_rs_rmapi_kernel_close_gpu(at);
    assert(gpu.dev.usage == 0);
    assert(!nv_rs_rmapi_node_gpu_runtime(&gpu, &owner));
    assert(gpu.dev.usage == held);                  /* RTD3 on: the early open now holds D0 */
    assert(!nv_rs_rmapi_kernel_open_gpu(0x100, &at));
    assert(gpu.dev.usage == 2 * held);
    nv_rs_rmapi_kernel_close_gpu(at);
    nv_rs_rmapi_kernel_close_gpu(at);
    assert(gpu.dev.usage == 0 && node->pm_refs == 0 && gpu.dev.refs == 0);
    nv_rs_rmapi_kernel_close_gpu(at);            /* an extra close never underflows */
    assert(gpu.dev.usage == 0 && node->runtime_start_users == 0);

    /* a failed resume, or a removed PCI owner, fails the open and leaks no reference */
    pci.fail = -EIO;
    assert(nv_rs_rmapi_kernel_open_gpu(0x100, &at) == (mode ? -EIO : 0));
    if (!mode)
        nv_rs_rmapi_kernel_close_gpu(at);
    owner.pci = NULL;
    assert(nv_rs_rmapi_kernel_open_gpu(0x100, &at) == (mode ? -ENODEV : 0));
    if (!mode)
        nv_rs_rmapi_kernel_close_gpu(at);
    assert(gpu.dev.usage == 0 && gpu.dev.refs == 0 && pci.refs == 0);
    assert(node->pm_refs == 0 && node->runtime_start_users == 0);

    /* the owner is attached between the two lookups of one open: it succeeds and holds D0 */
    owner.pci = &pci;
    pci.fail = 0;
    *node = (struct nv_rs_rmapi_gpu_node){ .live = true, .pdev = &gpu };
    attach_gpu = &gpu;
    attach_owner = &owner;
    assert(!nv_rs_rmapi_kernel_open_gpu(0x100, &at));
    assert(node->owner == &owner && gpu.dev.usage == held);
    nv_rs_rmapi_kernel_close_gpu(at);
    assert(gpu.dev.usage == 0 && gpu.dev.refs == 0 && pci.refs == 0);
    assert(node->pm_refs == 0 && node->runtime_start_users == 0);
}

int main(void) { run(0); run(1); run(2); rebind(0); rebind(1); rebind(2); return 0; }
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

    def test_removal_drops_the_references_of_every_open(self):
        removal = function("static void nv_rs_rmapi_node_gpu_remove_dev(u32 domain, u8 bus, u8 slot, struct pci_dev *pdev)\n{")
        self.assertIn("pm_refs = atomic_xchg(&nv_rs_rmapi_gpu_nodes[minor].pm_refs, 0);", removal)
        self.assertRegex(removal, r"while \(owner && pm_refs-- > 0\)\n\s+pm_runtime_put_noidle\(dev\);")


if __name__ == "__main__":
    run()
    print("early in-kernel open RTD3 reference: ok")
