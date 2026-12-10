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


    def test_exit_drains_deferred_teardowns(self):
        body = function_body(self.src, "nv_rs_drm_exit") or ""
        self.assertIn("cancel_delayed_work_sync(&nv_rs_drm_teardown_work)", body)
        self.assertIn("nv_rs_drm_teardown_run(true)", body)


class KmsSessionRetirement(unittest.TestCase):
    """A session retained after a failed quiesce must not be handed to a new opener."""

    @classmethod
    def setUpClass(cls):
        cls.src = MODESET.read_text()

    def test_open_skips_retired_sessions(self):
        m = re.search(r"\nstatic int kms_open_device\(.*?\n\}", self.src, re.S)
        self.assertIsNotNone(m)
        self.assertRegex(m.group(0), r"existing->refcount > 0 &&\s*!existing->retired")

    def test_quiesce_marks_session_retired_under_lock(self):
        m = re.search(r"\nstatic int kms_quiesce_scanout\(.*?\n\}", self.src, re.S)
        self.assertIsNotNone(m)
        self.assertRegex(m.group(0), r"mutex_lock\(&nv_rs_kms_lock\);\s*dev->retired = true;")

    def test_retired_is_a_device_field(self):
        self.assertRegex(self.src, r"bool retired;")


if __name__ == "__main__":
    unittest.main()
