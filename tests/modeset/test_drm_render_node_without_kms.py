"""nv_rs_drm_register_gpu() when the KMS open fails: modeset=0 keeps its render node, modeset=1 is refused."""
import pathlib
import subprocess
import tempfile
import unittest

SOURCE = pathlib.Path(__file__).resolve().parents[2] / "kernel-open/nvidia-drm/nvidia_rs_drm.c"

HARNESS = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
typedef uint32_t u32;
#define GFP_KERNEL 0
#define kzalloc(n, f) calloc(1, n)
#define kfree free
#define mutex_lock(m) ((void)(m))
#define mutex_unlock(m) ((void)(m))
#define INIT_LIST_HEAD(l) ((void)(l))
#define list_for_each_entry(p, h, m) for ((p) = NULL; (p); )
#define list_add_tail(l, h) ((void)(l))
#define pr_info(...) ((void)0)
#define IS_ERR(p) ((uintptr_t)(p) >= (uintptr_t)-4095)
#define PTR_ERR(p) ((int)(intptr_t)(p))
#define PCI_DEVFN(s, f) (((s) << 3) | (f))
struct bus { int x; };
static struct bus pci_bus_type;
struct device { struct bus *bus; };
struct pci_dev { struct device dev; int refs; };
struct platform_device { struct device dev; };
struct list_head { int x; };
struct nv_rs_kms_device { int x; };
struct drm_device { void *dev_private; struct device *parent; };
struct caps { void *os_device_ptr; u32 display_present; };
struct nv_rs_drm_device {
    struct list_head link; u32 gpu_id, num_heads, num_connectors; struct nv_rs_kms_device *kms_dev;
    struct caps caps; struct pci_dev *pdev; struct platform_device *plat_dev; struct drm_device *dev;
};
static int nv_rs_drm_reg_lock, nv_rs_drm_list_lock, nv_rs_drm_devices;
static bool nv_rs_drm_exiting, modeset, fbdev;
static struct { const char *name; } nv_rs_drm_driver;
static struct pci_dev gpu = { .dev = { .bus = &pci_bus_type } };
static struct nv_rs_kms_device kms;
static struct drm_device drm;
static int open_rc, alloc_rc, kms_opens, registered;
static bool gpu_present = true;

static int open_dev(u32 id, struct nv_rs_kms_device **out)
{
    (void)id;
    if (open_rc)
        return open_rc;
    kms_opens++;
    *out = &kms;
    return 0;
}
static void close_dev(struct nv_rs_kms_device *d) { if (d) kms_opens--; }
static int get_caps(struct nv_rs_kms_device *d, struct caps *c)
{
    assert(d);
    c->os_device_ptr = &gpu.dev;
    return 0;
}
static struct {
    int (*open_device)(u32, struct nv_rs_kms_device **);
    int (*open_unbound_device)(u32, struct nv_rs_kms_device **);
    int (*get_gpu_caps)(struct nv_rs_kms_device *, struct caps *);
    void (*close_device)(struct nv_rs_kms_device *);
} nv_kms = { open_dev, open_dev, get_caps, close_dev };
static struct pci_dev *to_pci_dev(struct device *d) { (void)d; return &gpu; }
static struct pci_dev *pci_dev_get(struct pci_dev *p) { p->refs++; return p; }
static void pci_dev_put(struct pci_dev *p) { p->refs--; }
static struct pci_dev *pci_get_domain_bus_and_slot(int domain, unsigned bus, unsigned devfn)
{
    assert(domain == 1 && bus == 0x41U && devfn == 2U << 3);
    return gpu_present ? pci_dev_get(&gpu) : NULL;
}
static struct platform_device *platform_device_register_simple(const char *n, int i, void *r, int c)
{
    (void)n; (void)i; (void)r; (void)c;
    abort();
}
static void platform_device_unregister(struct platform_device *p) { (void)p; abort(); }
static struct drm_device *drm_dev_alloc(const void *drv, struct device *parent)
{
    (void)drv;
    drm.parent = parent;
    return alloc_rc ? (struct drm_device *)(intptr_t)alloc_rc : &drm;
}
static int nv_rs_setup_kms_objects(struct nv_rs_drm_device *d) { assert(d->kms_dev); return 0; }
static void nv_rs_drm_remove_conflicting_fb(struct pci_dev *p) { (void)p; }
static int drm_dev_register(struct drm_device *d, int f) { (void)d; (void)f; registered++; return 0; }
static void drm_dev_get(struct drm_device *d) { (void)d; }
static void drm_dev_put(struct drm_device *d) { (void)d; }
static void nv_rs_drm_setup_fbdev(struct drm_device *d) { (void)d; }
@FUNCTION@
#define GPU_ID 0x00014102U
int main(void)
{
    struct nv_rs_drm_device *d;

    /* A failed session or Core (-EIO): no render node only where the display is wanted. */
    open_rc = -EIO;
    modeset = true;
    assert(nv_rs_drm_register_gpu(GPU_ID, NULL) == -EIO && registered == 0 && gpu.refs == 0);
    modeset = false;
    assert(nv_rs_drm_register_gpu(GPU_ID, NULL) == 0 && registered == 1 && gpu.refs == 1);
    d = drm.dev_private;
    assert(d->kms_dev == NULL && d->pdev == &gpu && drm.parent == &gpu.dev && kms_opens == 0);
    free(d);
    gpu.refs = registered = 0;
    /* A failure after that gives the PCI reference back. */
    alloc_rc = -ENOMEM;
    assert(nv_rs_drm_register_gpu(GPU_ID, NULL) == -ENOMEM && gpu.refs == 0 && registered == 0);
    alloc_rc = 0;
    /* No such PCI device, a removed GPU, or one whose old device is still open: refused. */
    gpu_present = false;
    assert(nv_rs_drm_register_gpu(GPU_ID, NULL) == -EIO && registered == 0);
    gpu_present = true;
    open_rc = -ENODEV;
    assert(nv_rs_drm_register_gpu(GPU_ID, NULL) == -ENODEV && registered == 0 && gpu.refs == 0);
    open_rc = -EBUSY;
    assert(nv_rs_drm_register_gpu(GPU_ID, NULL) == -EBUSY && registered == 0 && gpu.refs == 0);
    /* An open that works is used in both modes. */
    open_rc = 0;
    for (int m = 0; m < 2; m++) {
        modeset = m;
        assert(nv_rs_drm_register_gpu(GPU_ID, NULL) == 0 && registered == m + 1 && kms_opens == m + 1);
        d = drm.dev_private;
        assert(d->kms_dev == &kms && d->pdev == &gpu && gpu.refs == m + 1);
        free(d);
    }
    return 0;
}
"""


class RenderNodeWithoutKms(unittest.TestCase):
    def test_register(self):
        source = SOURCE.read_text()
        start = source.index("static int nv_rs_drm_register_gpu(u32 gpu_id, struct pci_dev *fallback_pdev)\n{")
        function = source[start:source.index("\n}", start) + 2]
        with tempfile.TemporaryDirectory() as tmp:
            src, exe = pathlib.Path(tmp, "t.c"), pathlib.Path(tmp, "t")
            src.write_text(HARNESS.replace("@FUNCTION@", function))
            subprocess.run(["cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wno-unused-variable",
                            "-Wno-unused-function", "-fsanitize=address,undefined", "-o", exe, src], check=True)
            subprocess.run([exe], check=True)


if __name__ == "__main__":
    unittest.main()
