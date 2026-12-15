#!/usr/bin/env python3
"""Host test: nvidia_rs_drm module exit must turn heads off before disconnecting KMS callbacks.

nv_rs_drm_exit() used to call nv_kms.set_drm_callbacks(NULL) first and only then
drm_dev_unplug() + drm_atomic_helper_shutdown() via nv_rs_drm_destroy_device(). The
shutdown commit (and the fbdev framebuffer removal done by drm_dev_unplug()) waits for
vblank/flip_done on every active CRTC, but nv_rs_drm_cb_vblank() is no longer called once
the callbacks are gone. On silicon (RTX 5070 Ti, GB203, two active heads) that cost a
drm_atomic_helper_wait_for_vblanks WARN plus "flip_done timed out" per CRTC and ~27 s per
rmmod; with heads shut down first, nvidia_rs_drm exit took 81 ms.
"""
import re
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "kernel-open/nvidia-drm/nvidia_rs_drm.c"
MODESET = Path(__file__).resolve().parents[2] / "kernel-open/nvidia-modeset/nvidia_rs_modeset.c"


def function_body(src, name):
    m = re.search(rf"\n(?:static )?(?:void|int) (?:__exit |__init )?{name}\(void\)\n\{{(.*?)\n\}}", src, re.S)
    return m.group(1) if m else None


class DrmExitOrder(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.body = function_body(SRC.read_text(), "nv_rs_drm_exit")

    def test_exit_found(self):
        self.assertIsNotNone(self.body)

    def test_heads_shut_down_before_callbacks_disconnect(self):
        body = self.body or ""
        shutdown = body.find("drm_atomic_helper_shutdown(")
        disconnect = body.find("set_drm_callbacks(NULL)")
        self.assertNotEqual(disconnect, -1, "set_drm_callbacks(NULL) not found")
        self.assertNotEqual(shutdown, -1, "no drm_atomic_helper_shutdown() in nv_rs_drm_exit")
        self.assertLess(shutdown, disconnect,
                        "heads must be shut down while the vblank callback is still connected")

    def test_shutdown_not_under_list_lock(self):
        # nv_rs_drm_cb_vblank() takes nv_rs_drm_list_lock to deliver the vblanks the shutdown
        # commit waits for, so the shutdown itself must run with that lock dropped.
        body = self.body or ""
        shutdown = body.find("drm_atomic_helper_shutdown(")
        before = body[:shutdown]
        self.assertEqual(before.count("mutex_lock(&nv_rs_drm_list_lock)"),
                         before.count("mutex_unlock(&nv_rs_drm_list_lock)"))

    def test_devices_pinned_across_shutdown(self):
        body = self.body or ""
        self.assertIn("drm_dev_get(", body)
        self.assertIn("drm_dev_put(", body)


class DrmTeardownRetention(unittest.TestCase):
    """A timed-out Window update and a failed teardown disable must keep the fbs pinned."""

    @classmethod
    def setUpClass(cls):
        cls.src = SRC.read_text()

    def test_timeout_pins_every_kicked_off_fb(self):
        src = self.src
        # Both the flush failure arm and the deferred retry arm pin the fbs on -ETIMEDOUT,
        # and the old "move pending -> single in-flight slot" hand-off (which a newer flush
        # could bypass) is gone.
        self.assertEqual(src.count("nv_rs_crtc_hold_inflight_locked(nv_crtc,"), 3)
        self.assertNotIn("inflight_primary_fb", src)

    def test_gpu_remove_never_defers_hw_retry_after_pci_removal(self):
        # PCI access is retired as soon as the remove callback returns, so a failed
        # quiesce must keep the device and its fb pins (leak) rather than queue a
        # retry worker that would touch display MMIO on a dead BAR.
        m = re.search(r"\nstatic void nv_rs_drm_cb_gpu_remove\(.*?\n\}", self.src, re.S)
        self.assertIsNotNone(m)
        body = m.group(0)
        self.assertNotIn("nv_rs_drm_quiesce_or_defer", body)
        self.assertIn("nv_rs_drm_quiesce_crtcs(found)", body)
        # the list-ownership reference is dropped only when quiesce succeeded
        self.assertRegex(body, r"if \(done\) \{\s*drm_dev_put\(dev\);[^}]*\} else \{[^}]*pr_err")

    def test_inflight_nodes_reserved_before_kickoff(self):
        src = self.src
        # hold_inflight no longer allocates (no leak-on-ENOMEM path) and takes a spare.
        hold = re.search(r"\nstatic void nv_rs_crtc_hold_inflight_locked\(.*?\n\}", src, re.S)
        self.assertIsNotNone(hold)
        self.assertNotIn("kzalloc", hold.group(0))
        self.assertNotIn("pinning fb permanently", src)
        # every commit_head caller that can pin reserves first and only submits when it did.
        for fn in ("nv_rs_crtc_flip_retry_fn", "nv_rs_crtc_atomic_flush"):
            body = re.search(rf"\nstatic void {fn}\(.*?\n\}}", src, re.S).group(0)
            reserve = body.find("nv_rs_inflight_reserve(")
            commit = body.find("nv_kms.commit_head(")
            self.assertNotEqual(reserve, -1, fn)
            self.assertLess(reserve, commit, f"{fn}: reserve must precede kickoff")
            self.assertIn("nv_rs_inflight_unreserve(", body, fn)

    def test_every_post_reservation_failure_pins_not_only_etimedout(self):
        # A Core completion wait fails with -EBUSY AFTER the cursor was submitted.
        for fn in ("nv_rs_crtc_flip_retry_fn", "nv_rs_crtc_atomic_flush"):
            body = re.search(rf"\nstatic void {fn}\(.*?\n\}}", self.src, re.S).group(0)
            self.assertNotRegex(
                body, r"if \(rc == -ETIMEDOUT\) \{\s*nv_rs_crtc_hold_inflight_locked", fn)
            self.assertRegex(body, r"if \(reserved\) \{\s*nv_rs_crtc_hold_inflight_locked", fn)

    def test_primary_without_scanout_source_rejected_in_atomic_check(self):
        src = self.src
        self.assertIn("static bool nv_rs_fb_has_scanout_source(", src)
        chk = re.search(r"\nstatic int nv_rs_plane_atomic_check\(.*?\n\}", src, re.S).group(0)
        self.assertRegex(chk, r"DRM_PLANE_TYPE_PRIMARY &&\s*!nv_rs_fb_has_scanout_source\(")
        tail = chk[chk.index("nv_rs_fb_has_scanout_source("):]
        self.assertIn("return -EINVAL", tail)

    def test_no_unreachable_deferred_teardown_machinery(self):
        # The retry worker could never be scheduled (exit has exiting=true, gpu_remove handles its
        # own device), so it is gone; a failed quiesce keeps the device and its pins (leak).
        for gone in ("nv_rs_drm_teardown_work", "nv_rs_drm_teardown_run",
                     "nv_rs_drm_quiesce_or_defer", "teardown_link"):
            self.assertNotIn(gone, self.src)
        body = re.search(r"\nstatic void nv_rs_drm_destroy_device\(.*?\n\}", self.src, re.S).group(0)
        self.assertRegex(body, r"if \(nv_rs_drm_quiesce_crtcs\(nv_dev\)\) \{\s*drm_dev_put\(nv_dev->dev\);\s*\} else")
        self.assertIn("leaking drm device", body)

    def test_kms_ops_handoff_is_size_checked(self):
        self.assertIn("nv_rs_kms_get_ops(&nv_kms, sizeof(nv_kms))", self.src)


QUIESCE_HARNESS = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
typedef uint32_t u32;
#define NV_RS_KMS_MAX_HEADS 4U
static int locked;
static void *nv_rs_kms_lock;
#define mutex_lock(l) ((void)(l), locked++)
#define mutex_unlock(l) ((void)(l), locked--)
struct nv_rs_kms_head_state { bool hw_active, hw_detach_pending, hw_scanout_live, hw_dsc_enabled; u32 hw_max_px; };
struct nv_rs_kms_device { u32 h_client; bool gpu_removed; struct nv_rs_kms_head_state heads[NV_RS_KMS_MAX_HEADS]; };
static u32 detach_ok_mask, detach_calls, win_ok_mask = ~0U, win_calls;
static bool kms_hw_detach_head_window(struct nv_rs_kms_device *d, u32 h) {
    (void)d; assert(locked == 1); win_calls |= 1U << h; return (win_ok_mask >> h) & 1U;
}
static bool kms_hw_detach_head_core(struct nv_rs_kms_device *d, u32 h) {
    (void)d; assert(locked == 1); detach_calls |= 1U << h; return (detach_ok_mask >> h) & 1U;
}
%s
int main(void) {
    struct nv_rs_kms_device d = { .h_client = 0x55 };
    d.heads[0].hw_active = true; d.heads[0].hw_dsc_enabled = true; d.heads[0].hw_max_px = 9;
    d.heads[1].hw_detach_pending = true;
    d.heads[2].hw_scanout_live = true;
    /* Head 1 detach unconfirmed: -EBUSY, its state kept, others cleared, root untouched. */
    detach_ok_mask = 0x5U;
    assert(kms_quiesce_scanout(&d) == -16);
    assert(detach_calls == 0x7U && locked == 0);
    assert(!d.heads[0].hw_active && d.heads[0].hw_max_px == 0 && d.heads[0].hw_dsc_enabled);
    assert(d.heads[1].hw_detach_pending);
    assert(!d.heads[2].hw_scanout_live);
    assert(d.h_client == 0x55);
    /* Retry confirms head 1 and does not touch heads already quiesced. */
    detach_calls = 0; detach_ok_mask = 0x2U;
    assert(kms_quiesce_scanout(&d) == 0 && detach_calls == 0x2U && !d.heads[1].hw_detach_pending);
    assert(d.h_client == 0x55);
    /* A Window that does not drain keeps the head live and skips the Core detach. */
    d.heads[3].hw_scanout_live = true;
    detach_calls = win_calls = 0; detach_ok_mask = ~0U; win_ok_mask = ~0x8U;
    assert(kms_quiesce_scanout(&d) == -16 && win_calls == 0x8U && detach_calls == 0);
    assert(d.heads[3].hw_scanout_live);
    win_ok_mask = ~0U;
    assert(kms_quiesce_scanout(&d) == 0 && detach_calls == 0x8U && !d.heads[3].hw_scanout_live);
    /* A removed GPU's BAR is never touched. */
    d.heads[3].hw_scanout_live = true; d.gpu_removed = true;
    detach_calls = win_calls = 0;
    assert(kms_quiesce_scanout(&d) == -19 && !detach_calls && !win_calls && locked == 0);
    return 0;
}
"""


class KmsQuiesceScanout(unittest.TestCase):
    """DRM's last-resort quiesce only retries the Core head detach; close keeps the ordered teardown."""

    @classmethod
    def setUpClass(cls):
        cls.src = MODESET.read_text()

    def test_modeset_core_timeout_records_latched_dsc(self):
        m = re.search(r"\nstatic int kms_hw_commit_head\(.*?\n\}", self.src, re.S)
        self.assertIsNotNone(m)
        arm = re.search(r"NVDISP_CORE_UPDATE, 0x1U\);\s*nvdisp_pb_kickoff\(core_ctrl, dev->core_put\);\s*"
                        r"if \(!nvdisp_pb_wait_idle\(core_ctrl, dev->core_put\) \|\|\s*"
                        r"!kms_wait_core_idle_gsp\(dev\)\) \{(.*?)return -EBUSY;", m.group(0), re.S)
        self.assertIsNotNone(arm)
        # Core may scan compressed pixels: the next disable must see prev_dsc.
        self.assertIn("hs->hw_dsc_enabled = (hs->pending_dsc_plan.dsc_enabled != 0U);", arm.group(1))
        self.assertIn("hs->hw_dsc_plan = hs->pending_dsc_plan;", arm.group(1))

    def test_open_has_no_retired_filter(self):
        m = re.search(r"\nstatic int kms_open_device\(.*?\n\}", self.src, re.S)
        self.assertIsNotNone(m)
        self.assertNotIn("->retired", m.group(0))

    def test_quiesce_detaches_heads_and_frees_nothing(self):
        import subprocess
        import tempfile

        m = re.search(r"\nstatic int kms_quiesce_scanout\(.*?\n\}", self.src, re.S)
        self.assertIsNotNone(m)
        body = m.group(0)
        self.assertNotIn("kms_rm_free_status", body)
        harness = QUIESCE_HARNESS.replace("%s", "#define EBUSY 16\n#define ENODEV 19\n" + body)
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "quiesce_probe"
            subprocess.run(["cc", "-std=c11", "-Wall", "-Werror", "-x", "c", "-", "-o", str(exe)],
                           input=harness, text=True, check=True)
            subprocess.run([str(exe)], check=True)

def func(src, name):
    m = re.search(rf"\nstatic (?:int|void|bool) {name}\(.*?\n\}}", src, re.S)
    assert m, name
    return m.group(0)


REMOVE_HARNESS = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
typedef uint32_t u32;
#define NV_RS_KMS_MAX_HEADS 2
typedef struct { int v; } atomic_t;
#define atomic_set(a, x) ((a)->v = (x))
#define down_read(x) ((void)0)
#define up_read(x) ((void)0)
#define mutex_lock(x) (lock_log[lock_n++] = (x), locked++)
#define mutex_unlock(x) (locked--)
/* Sessions are marked holding nv_rs_kms_open_lock (outer, spans a close) and nv_rs_kms_lock. */
#define list_for_each_entry(pos, head, member) \
    for (u32 _i = 0; _i < 3U && ((pos) = &devs[_i], assert(locked == 2), 1); _i++)
struct nv_rs_kms_head { atomic_t vblank_enabled; int vblank_irq_slot; };
struct nv_rs_kms_device { u32 gpu_id; bool gpu_removed; struct nv_rs_kms_head heads[NV_RS_KMS_MAX_HEADS];
                          int hotplug_irq_slot; };
static struct nv_rs_kms_device devs[3] = {
    {1, false, {{{1}, 3}, {{1}, -1}}, 7}, {2, false, {{{1}, 4}, {{0}, -1}}, 8}, {1, false, {{{0}, -1}, {{1}, 5}}, -1}};
static int locked, lock_n, nv_rs_kms_lock, nv_rs_kms_open_lock, nv_rs_kms_devices, nv_rs_drm_lifecycle_rwsem, drm_removed;
static int *lock_log[16];
static u32 unreg[8], unreg_n;
/* Unregistering waits for in-flight callbacks: only the outer open_lock may be held. */
static void nv_rs_modeset_unregister_irq_callback(u32 slot) { assert(locked == 1); unreg[unreg_n++] = slot; }
static struct { void (*gpu_remove)(u32); } nv_rs_drm_cbs;
static bool nv_rs_drm_cbs_set = true;
static void drm_remove(u32 id) { (void)id; assert(!devs[0].gpu_removed); drm_removed++; }
%s
int main(void) {
    nv_rs_drm_cbs.gpu_remove = drm_remove;
    nv_rs_ms_cb_remove(1);
    assert(drm_removed == 1 && locked == 0);
    assert(lock_log[0] == &nv_rs_kms_open_lock && lock_log[1] == &nv_rs_kms_lock);
    for (int i = 2; i < lock_n; i++)
        assert(lock_log[i] == &nv_rs_kms_lock);
    assert(devs[0].gpu_removed && !devs[1].gpu_removed && devs[2].gpu_removed);
    /* Removed sessions give back every slot; the other GPU keeps its slots and vblank state. */
    assert(unreg_n == 3 && unreg[0] == 3 && unreg[1] == 7 && unreg[2] == 5);
    for (int d = 0; d < 3; d += 2) {
        assert(devs[d].hotplug_irq_slot == -1);
        for (int h = 0; h < NV_RS_KMS_MAX_HEADS; h++)
            assert(devs[d].heads[h].vblank_irq_slot == -1 && devs[d].heads[h].vblank_enabled.v == 0);
    }
    assert(devs[1].heads[0].vblank_irq_slot == 4 && devs[1].hotplug_irq_slot == 8 && devs[1].heads[0].vblank_enabled.v == 1);
    return 0;
}
"""


REMOVED_IOCTL_HARNESS = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
typedef uint32_t u32;
typedef uint8_t u8;
#define __user
#define READ_ONCE(x) (x)
#define NV_KMS_H_DISP_COMMON 0x73U
#define NV0073_CMD_SPECIFIC_SET_MONITOR_POWER 0x00730295U
struct nv_rs_modeset_file { int unused; };
struct nv_rs_kms_ioctl_params { uint64_t address; u32 size; };
struct nv_rs_kms_device { bool gpu_removed, hw_channels_ready; char *disp_bar0; u32 h_client; };
static struct nv_rs_kms_device dev;
static int locked, closes, reads, rm_calls, nv_rs_kms_lock;
static char bar0[16];
#define mutex_lock(m) ((void)(m), locked++)
#define mutex_unlock(m) ((void)(m), locked--)
static u32 readl(const char *a) { (void)a; reads++; return 0; }
static unsigned long copy_from_user(void *d, const void *s, unsigned long n) { memset(d, 0, n); (void)s; return 0; }
static unsigned long copy_to_user(void *d, const void *s, unsigned long n) { (void)d; (void)s; (void)n; return 0; }
static int nv_rs_nvkms_validate_check_lut_notifier(uint64_t a, u32 sz, u32 x, u32 y, u32 z) {
    (void)a; (void)sz; (void)x; (void)y; (void)z; return 0;
}
static bool nv_rs_modeset_has_disp_head(struct nv_rs_modeset_file *f, u32 a, u32 b, u32 c) {
    (void)f; (void)a; (void)b; (void)c; return true;
}
static bool nv_rs_modeset_get_device_info(struct nv_rs_modeset_file *f, u32 h, void *a, void *b, void *c,
                                          struct nv_rs_kms_device **out) {
    (void)f; (void)h; (void)a; (void)b; (void)c; *out = &dev; return true;
}
static void kms_close_device(struct nv_rs_kms_device *d) { assert(d == &dev && locked == 0); closes++; }
static u32 kms_rm_control(u32 c, u32 h, u32 cmd, void *p, u32 n) { (void)c; (void)h; (void)cmd; (void)p; (void)n; rm_calls++; return 0; }
%s
int main(void) {
    struct nv_rs_modeset_file f;
    struct nv_rs_kms_ioctl_params p = { .address = 0x1000, .size = 20 };
    dev = (struct nv_rs_kms_device){ .gpu_removed = true, .hw_channels_ready = true, .disp_bar0 = bar0, .h_client = 9 };
    assert(nv_rs_modeset_check_lut_notifier(&f, &p) == -ENODEV);
    assert(reads == 0 && closes == 1 && locked == 0);
    assert(kms_set_monitor_power_gsp(&dev, 1, false) == -ENODEV && rm_calls == 0);
    /* The same session before removal still reaches the hardware and RM. */
    dev.gpu_removed = false;
    assert(nv_rs_modeset_check_lut_notifier(&f, &p) == 0 && reads == 2 && closes == 2);
    assert(kms_set_monitor_power_gsp(&dev, 1, false) == 0 && rm_calls == 1);
    return 0;
}
"""


class GpuRemovalLeak(unittest.TestCase):
    """A session or DRM device leaked at GPU removal or module exit is never reused or called back."""

    @classmethod
    def setUpClass(cls):
        cls.src = MODESET.read_text()
        cls.drm = SRC.read_text()

    def test_remove_marks_every_session_of_the_gpu_after_drm(self):
        import subprocess
        import tempfile

        body = func(self.src, "nv_rs_ms_cb_remove")
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "remove_probe"
            subprocess.run(["cc", "-std=c11", "-Wall", "-Werror", "-Wno-unused-variable", "-x", "c", "-", "-o", str(exe)],
                           input=REMOVE_HARNESS.replace("%s", body), text=True, check=True)
            subprocess.run([str(exe)], check=True)

    def test_removed_session_is_not_reused_or_programmed(self):
        opened = func(self.src, "kms_open_device")
        self.assertEqual(opened.count("existing->refcount > 0 &&\n\t\t\t    !existing->gpu_removed"), 2)
        self.assertRegex(func(self.src, "kms_commit_head"),
                         r"if \(dev->gpu_removed\) \{\s*mutex_unlock\(&nv_rs_kms_lock\);\s*return -ENODEV;")
        self.assertIn("!live->gpu_removed", self.src)

    def test_nvkms_ioctls_on_a_removed_session_touch_no_hardware(self):
        # Every NVKMS ioctl that reaches display BAR0 checks the flag under nv_rs_kms_lock first.
        self.assertEqual(self.src.count("if (kms_dev->gpu_removed || !kms_dev->disp_bar0 || "
                                        "!kms_dev->hw_channels_ready"), 7)
        self.assertNotIn("if (!kms_dev->disp_bar0 ||", self.src)
        self.assertIn("if (!kms_dev->gpu_removed && kms_dev->disp_bar0 && kms_dev->cursor_ready[req.head] &&",
                      self.src)

    def test_removed_session_ioctl_and_rm_helpers_run_without_hardware(self):
        import subprocess
        import tempfile

        def fn(sig):
            start = self.src.index(sig)
            return self.src[start:self.src.index("\n}", start) + 2]

        body = "\n".join((fn("static long nv_rs_modeset_check_lut_notifier("),
                          fn("static int kms_set_monitor_power_gsp(struct nv_rs_kms_device *dev, u32 dpy_id, bool on)\n{")))
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "removed_ioctl"
            subprocess.run(["cc", "-std=gnu11", "-Wall", "-Werror", "-x", "c", "-", "-o", str(exe)],
                           input=REMOVED_IOCTL_HARNESS.replace("%s", body), text=True, check=True)
            subprocess.run([str(exe)], check=True)
        # The read-only RM helpers refuse a removed session before their first RM call.
        for sig, first_rm in (("static int kms_query_connectors(", "kms_rm_control("),
                              ("static int kms_get_edid(", "kms_rm_control(")):
            helper = fn(sig)
            self.assertLess(helper.index("if (READ_ONCE(dev->gpu_removed))\n\t\treturn -ENODEV;"),
                            helper.index(first_rm), sig)
        self.assertIn("if (READ_ONCE(dev->gpu_removed) || !dev->disp_bar0", fn("static int kms_get_crc32("))

    def test_close_of_a_removed_gpu_session_touches_no_hardware(self):
        close = func(self.src, "kms_close_device")
        arm = close[close.index("if (READ_ONCE(dev->gpu_removed)) {"):]
        arm = arm[:arm.index("\n\t\treturn;\n\t}") + 1]
        for gone in ("writel", "nvdisp_pb_", "kms_rm_free", "nv_rs_modeset_vram_free", "nv_rs_modeset_close_gpu",
                     "kms_dma_release", "kms_dp_retain_pending_cleanups", "kfree(dev)"):
            self.assertNotIn(gone, arm)
        self.assertIn("list_del_init(&dev->closing_link);", arm)
        self.assertIn("wake_up_all(&nv_rs_kms_close_wq);", arm)
        self.assertIn("mutex_unlock(&nv_rs_kms_open_lock);", arm)
        # Before any hardware access in close.
        self.assertLess(close.index("READ_ONCE(dev->gpu_removed)"), close.index("readl("))

    def test_leaked_drm_device_detaches_its_bar1_revokers(self):
        retire = func(self.drm, "nv_rs_gem_retire_bar1_revoker")
        order = [retire.index(x) for x in ("mem->bar1_revoked = true;", "g->bar1_revoker.revoke(&g->bar1_revoker);",
                                           "list_del_init(&g->bar1_revoker.link);")]
        self.assertEqual(order, sorted(order))
        for name in ("nv_rs_drm_destroy_device", "nv_rs_drm_cb_gpu_remove"):
            body = func(self.drm, name)
            self.assertLess(body.index("nv_rs_drm_retire_leaked_revokers("), body.index("leaking drm device"), name)


DRM_EXEC_HARNESS = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
typedef uint32_t u32;
#define NV_RS_KMS_MAX_HEADS 4
static int locked, cancels, schedules, revokes;
#define mutex_lock(m) (locked++)
#define mutex_unlock(m) (locked--)
#define cancel_delayed_work_sync(w) (assert(locked == 0), cancels++)
#define schedule_delayed_work(w, d) (assert(locked == 0 && (d) == 0), schedules++)
#define list_del_init(l) ((void)0)
#define container_of(p, t, m) ((t *)((char *)(p) - offsetof(t, m)))
struct list_head { struct list_head *next; };
struct nv_rs_kms_bar1_revoker { struct list_head link; void (*revoke)(struct nv_rs_kms_bar1_revoker *); };
struct nv_rs_kms_memory { int bar1_lock, bar1_revoke_lock; bool bar1_revoked; };
struct nv_rs_gem_object { struct nv_rs_kms_memory *kms_mem; struct nv_rs_kms_bar1_revoker bar1_revoker;
                          bool bar1_revoker_attached; };
struct drm_framebuffer { int unused; };
struct nv_rs_drm_fb { struct drm_framebuffer base; struct nv_rs_gem_object *nv_gem; };
#define to_nv_fb(fb) ((struct nv_rs_drm_fb *)(fb))
#define list_for_each_entry(pos, head, member) \
    for (pos = container_of((head)->next, __typeof__(*pos), member); &pos->member != (head); \
         pos = container_of(pos->member.next, __typeof__(*pos), member))
struct drm_plane_state { struct drm_framebuffer *fb; };
struct drm_plane { struct drm_plane_state *state; };
struct drm_device { struct drm_plane planes[3]; };
#define drm_for_each_plane(p, d) for ((p) = (d)->planes; (p) < (d)->planes + 3; (p)++)
struct nv_rs_inflight_fb { struct list_head link; struct drm_framebuffer *fb; };
struct nv_rs_drm_crtc { int pending_lock, flip_retry_work; bool has_pending_commit;
                        struct drm_framebuffer *active_primary_fb, *active_cursor_fb, *pending_primary_fb,
                                               *pending_cursor_fb;
                        struct list_head inflight_fbs; };
struct nv_rs_drm_device { u32 num_heads; bool hw_suspended; struct nv_rs_drm_crtc crtcs[NV_RS_KMS_MAX_HEADS];
                          struct drm_device *dev; };
static struct nv_rs_kms_memory mem;
static void revoke(struct nv_rs_kms_bar1_revoker *r) { (void)r; assert(mem.bar1_revoked && locked >= 1); revokes++; }
%s
int main(void) {
    struct nv_rs_drm_device d = { .num_heads = 3 };
    d.crtcs[1].has_pending_commit = true;
    nv_rs_drm_set_suspended(&d, true);
    assert(d.hw_suspended && cancels == 3 && schedules == 0 && locked == 0);
    nv_rs_drm_set_suspended(&d, false);
    assert(!d.hw_suspended && cancels == 3 && schedules == 1);

    struct nv_rs_gem_object g = { .kms_mem = &mem, .bar1_revoker = { .revoke = revoke }, .bar1_revoker_attached = true };
    struct nv_rs_drm_fb fb = { .nv_gem = &g };
    nv_rs_gem_retire_bar1_revoker(&fb.base);
    assert(revokes == 1 && !g.bar1_revoker_attached && mem.bar1_revoked && locked == 0);
    nv_rs_gem_retire_bar1_revoker(&fb.base);
    nv_rs_gem_retire_bar1_revoker(NULL);
    assert(revokes == 1);

    /* A leaked device: every pinned fb (active, pending, in flight, plane state) loses its revoker. */
    enum { N = 7 };
    static struct nv_rs_gem_object gs[N];
    static struct nv_rs_drm_fb fbs[N];
    for (int i = 0; i < N; i++) {
        gs[i] = (struct nv_rs_gem_object){ .kms_mem = &mem, .bar1_revoker = { .revoke = revoke },
                                           .bar1_revoker_attached = true };
        fbs[i].nv_gem = &gs[i];
    }
    struct nv_rs_drm_device leaked = { .num_heads = 2 };
    for (u32 i = 0; i < NV_RS_KMS_MAX_HEADS; i++)
        leaked.crtcs[i].inflight_fbs.next = &leaked.crtcs[i].inflight_fbs;
    struct nv_rs_inflight_fb in = { .link = { &leaked.crtcs[1].inflight_fbs }, .fb = &fbs[4].base };
    leaked.crtcs[1].inflight_fbs.next = &in.link;
    leaked.crtcs[0].active_primary_fb = &fbs[0].base;
    leaked.crtcs[0].active_cursor_fb = &fbs[1].base;
    leaked.crtcs[1].pending_primary_fb = &fbs[2].base;
    leaked.crtcs[1].pending_cursor_fb = &fbs[3].base;
    struct drm_plane_state ps0 = { .fb = &fbs[5].base }, ps1 = { .fb = &fbs[0].base }, ps2 = { .fb = NULL };
    struct drm_device ddev = { .planes = { { &ps0 }, { &ps1 }, { NULL } } };
    (void)ps2;
    leaked.dev = &ddev;
    nv_rs_drm_retire_leaked_revokers(&leaked);
    assert(revokes == 1 + 6 && locked == 0);
    for (int i = 0; i < 6; i++)
        assert(!gs[i].bar1_revoker_attached);
    assert(gs[6].bar1_revoker_attached);
    return 0;
}
"""


class DrmExecutedLifecycleHelpers(unittest.TestCase):
    def test_suspend_flag_and_revoker_retirement_run(self):
        import subprocess
        import tempfile

        drm = SRC.read_text()
        body = (func(drm, "nv_rs_drm_set_suspended") + "\n" + func(drm, "nv_rs_gem_retire_bar1_revoker") + "\n" +
                func(drm, "nv_rs_drm_retire_leaked_revokers"))
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "drm_helpers"
            subprocess.run(["cc", "-std=gnu11", "-Wall", "-Werror", "-x", "c", "-", "-o", str(exe)],
                           input=DRM_EXEC_HARNESS.replace("%s", body), text=True, check=True)
            subprocess.run([str(exe)], check=True)


class DrmSuspendStopsDeferredFlips(unittest.TestCase):
    def test_retry_work_never_commits_while_suspended(self):
        drm = SRC.read_text()
        retry = func(drm, "nv_rs_crtc_flip_retry_fn")
        self.assertLess(retry.index("nv_dev->hw_suspended"), retry.index("nv_kms.commit_head("))
        setter = func(drm, "nv_rs_drm_set_suspended")
        self.assertRegex(setter, r"mutex_lock\(&nv_crtc->pending_lock\);\s*nv_dev->hw_suspended = suspended;")
        self.assertRegex(setter, r"if \(suspended\)\s*cancel_delayed_work_sync\(&nv_crtc->flip_retry_work\);")
        self.assertRegex(setter, r"else if \(pending\)\s*schedule_delayed_work\(&nv_crtc->flip_retry_work, 0\);")
        self.assertIn("nv_rs_drm_set_suspended(nv_dev, true);", func(drm, "nv_rs_drm_cb_gpu_suspend"))
        self.assertIn("nv_rs_drm_set_suspended(nv_dev, false);", func(drm, "nv_rs_drm_cb_gpu_resume"))


class KmsCommitScanoutContract(unittest.TestCase):
    """rc 0 from kms_hw_commit_head must mean the old surface is no longer scanned."""

    @classmethod
    def setUpClass(cls):
        cls.src = MODESET.read_text()
        cls.commit = func(cls.src, "kms_hw_commit_head")

    def test_unscannable_blackwell_primary_rejected_before_any_submission(self):
        c = self.commit
        self.assertNotIn("out_cursor_imm", c)
        reject = c.find("if (paddr == 0ULL || (pvid && commit->primary_mem->vram_offset == 0ULL))")
        self.assertNotEqual(reject, -1)
        self.assertIn("return -EINVAL", c[reject:reject + 100])
        self.assertLess(reject, c.find("nvdisp_pb_make_room(win_ctrl, &dev->win_pb[head], &dev->win_put[head], 256U)"))
        self.assertLess(reject, c.find("/* 1. Full Core modeset"))

    def test_primary_without_ctxdma_rejected_before_c97e(self):
        c = self.commit
        reject = c.find("dev->caps.window_channel_class < 0xc97eU &&")
        self.assertNotEqual(reject, -1)
        self.assertRegex(c[reject:reject + 200],
                         r"\(!commit->primary_mem \|\| commit->primary_mem->rm_ctxdma_handle == 0U\)\)\s*return -EINVAL;")
        self.assertLess(reject, c.find("nvdisp_pb_make_room(win_ctrl, &dev->win_pb[head], &dev->win_put[head], 256U)"))
        self.assertLess(reject, c.find("/* 1. Full Core modeset"))

    def test_disable_and_quiesce_share_the_window_detach(self):
        w = func(self.src, "kms_hw_detach_head_window")
        self.assertIn("NVDISP_WIN_SET_CTX_DMA_ISO0, 0U", w)
        self.assertIn("NVDISP_WIN_SET_SURF_LO_ISO0, 0U", w)
        self.assertIn("return nvdisp_pb_wait_idle(win_ctrl", w)
        self.assertIn("win_idle = kms_hw_detach_head_window(dev, head);", self.commit)

    def test_active_crtc_without_primary_detaches_window(self):
        c = self.commit
        self.assertRegex(c, r"\} else if \(hs->hw_scanout_live && dev->win_ready\[head\]")
        branch = c[c.index("} else if (hs->hw_scanout_live"):c.index("/* 3. Update CursorImm")]
        self.assertIn("NVDISP_WIN_SET_SURF_LO_ISO0, 0U", branch)
        self.assertIn("NVDISP_WIN_SET_CTX_DMA_ISO0, 0U", branch)
        self.assertIn("return -ETIMEDOUT", branch)
        self.assertLess(branch.index("return -ETIMEDOUT"), branch.index("hw_scanout_live = false"))

    def test_scanout_live_tracks_kickoff_and_disable(self):
        c = self.commit
        flip = c[c.index("NVDISP_WIN_SET_CONTROL"):]
        self.assertLess(flip.index("nvdisp_pb_kickoff(win_ctrl"), flip.index("hw_scanout_live = true"))
        self.assertLess(flip.index("hw_scanout_live = true"), flip.index("win_try < 3U"))
        disable = c[:c.index("cur_handle_id = commit->cursor_mem")]
        self.assertIn("hs->hw_scanout_live = false;", disable)

    def test_cursor_only_update_waits_for_core_idle_before_caching(self):
        c = self.commit
        fast = c[c.index("} else if (cursor_changed) {"):c.index("hw_hdmi_pkt_tries < 3U")]
        wait = fast.index("nvdisp_pb_wait_idle(core_ctrl")
        self.assertIn("kms_wait_core_idle_gsp(dev)", fast)
        self.assertIn("return -EBUSY", fast)
        self.assertLess(wait, fast.index("hs->hw_cursor_handle_id = cur_handle_id"))


class KmsCloseOrdering(unittest.TestCase):
    """Nothing the display channels can fetch from is released before the root FREE succeeds."""

    @classmethod
    def setUpClass(cls):
        cls.src = MODESET.read_text()

    def test_root_free_precedes_resource_release(self):
        close = func(self.src, "kms_close_device")
        free = close.index("root_st = kms_rm_free_status(h_client, 0, h_client);")
        for later in ("kms_free_memory_entry(dev, entry)", "nv_rs_modeset_dma_free(&dev->core_pb)",
                      "nv_rs_modeset_close_gpu", "kfree(dev);"):
            self.assertLess(free, close.index(later), later)

    def test_failed_root_free_retains_what_channels_can_fetch(self):
        close = func(self.src, "kms_close_device")
        self.assertRegex(close, r"if \(root_freed\) \{\s*if \(dev->core_pb\.os_handle\)\s*nv_rs_modeset_dma_free")
        self.assertIn("list_add_tail(&ret->link, &nv_rs_retained_session_list);", close)
        mem = close[close.index("mutex_lock(&nv_rs_kms_lock);\n\tif (client_freed) {"):]
        self.assertLess(mem.index("kms_free_memory_entry(dev, entry)"), mem.index("} else if (!list_empty(&dev->mem_list)) {"))
        self.assertIn("leaking display memory", mem)
        self.assertNotIn("nv_rs_kms_pending_roots", self.src)


class KmsIdleQueryAndAbi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = MODESET.read_text()
        cls.hdr = (MODESET.parent / "nv_rs_kms_abi.h").read_text()

    def test_channel_state_query_failure_is_not_idle_like_stock(self):
        # Stock 580 nvEvoIsChannelIdleC3: GET_CHANNEL_INFO failure -> not idle.
        idle = func(self.src, "kms_wait_core_idle_gsp")
        self.assertRegex(idle, r"if \(st != 0\)\s*return false;")
        self.assertNotIn("0x56U", idle)
        self.assertIn("p.channel_state == NVC370_CHANNEL_STATE_IDLE", idle)

    def test_hdmi_packet_resends_are_bounded(self):
        self.assertIn("hs->hw_hdmi_pkt_tries < 3U", self.src)
        self.assertIn("hs->hw_hdmi_pkt_tries = 0;", self.src)

    def test_ops_struct_appends_quiesce_and_get_ops_checks_size(self):
        self.assertRegex(self.hdr, r"int \(\*quiesce_scanout\)\(struct nv_rs_kms_device \*dev\);\n\};")
        self.assertIn("int nv_rs_kms_get_ops(struct nv_rs_kms_ops *out_ops, size_t ops_size);", self.hdr)
        self.assertRegex(self.src, r"ops_size != sizeof\(\*out_ops\)")

    def test_hdmi_packet_failure_is_logged_on_both_send_sites(self):
        self.assertEqual(self.src.count("HDMI AVI/GCP"), 2)

class KmsCommitCacheContract(unittest.TestCase):
    def test_modeset_trigger_follows_the_programmed_bound_not_fb_width(self):
        c = func(MODESET.read_text(), "kms_hw_commit_head")
        self.assertNotIn("hw_fb_width", c)
        self.assertIn("hs->hw_max_px != kms_c67d_max_px(commit->fb_width, commit->mode.hdisplay)", c)
        self.assertIn("core_channel_class >= 0xc57dU &&", c[:c.index("cursor_changed =")])

    def test_unconfirmed_cursor_core_update_invalidates_the_cache(self):
        c = func(MODESET.read_text(), "kms_hw_commit_head")
        fast = c[c.index("} else if (cursor_changed)"):]
        fail = fast[fast.index("kms_wait_core_idle_gsp(dev)"):fast.index("hs->hw_cursor_handle_id = cur_handle_id")]
        self.assertIn("hs->hw_cursor_handle_id = ~0ULL", fail)
        self.assertIn("hs->hw_cursor_w = ~0U", fail)
        self.assertIn("return -EBUSY", fail)

    def test_c37e_composition_matches_stock_opaque_layer0(self):
        # Stock 580 UpdateCompositionC3, OPAQUE/OPAQUE, key disabled, depth 8 - layer 0.
        c = func(MODESET.read_text(), "kms_hw_commit_head")
        arm = c[c.index("window_channel_class >= 0xc57eU"):]
        arm = arm[arm.index("} else {"):arm.index("window_channel_class >= 0xc57eU", 1)]
        vals = re.findall(r"NVDISP_WIN_SET_COMP_(CTRL|ALPHA|FACTOR), (0x[0-9a-f]+)U", arm)
        self.assertEqual(vals, [("CTRL", "0x00000080"), ("ALPHA", "0x00000000"),
                                ("FACTOR", "0x00000011")])


if __name__ == "__main__":
    unittest.main()
