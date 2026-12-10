#!/usr/bin/env python3
"""Source-level pins for the nvidia-modeset/nvidia-drm teardown ownership contract (PR 1009 review F1-F5).

Each test fails on the pre-fix code. They pin structure only; failure injection is covered by the
VM guest runs.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
M = (ROOT / "kernel-open/nvidia-modeset/nvidia_rs_modeset.c").read_text()
D = (ROOT / "kernel-open/nvidia-drm/nvidia_rs_drm.c").read_text()
ABI = (ROOT / "kernel-open/nvidia-modeset/nv_rs_kms_abi.h").read_text()


def body(src, name):
    m = re.search(r"\n(?:static )?[\w \*]+\b%s\([^;{]*\)\n\{.*?\n\}\n" % re.escape(name), src, re.S)
    assert m, name
    return m.group(0)


class ModesetOwnership(unittest.TestCase):
    def test_f5_retired_only_after_root_free(self):
        b = body(M, "kms_quiesce_scanout")
        self.assertLess(b.index("kms_rm_free(dev->h_client"), b.index("dev->retired = true"))

    def test_f4_surfaces_freed_after_root(self):
        close = body(M, "kms_close_device")
        self.assertNotIn("kms_free_memory_entry", close)
        rel = body(M, "kms_release_dev_backing")
        self.assertIn("kms_free_memory_entry(dev, entry)", rel)
        self.assertIn("if (kms_rm_free(", body(M, "kms_free_memory_entry"))

    def test_f4_failed_handle_free_retains_entry(self):
        b = body(M, "kms_free_memory")
        self.assertIn("if (!kms_free_memory_entry(dev, entry))", b)
        self.assertIn("list_add_tail(&entry->link, &dev->mem_list)", b)

    def test_f2_detach_callbacks_exported_and_shared(self):
        self.assertIn("detach_callbacks", ABI)
        self.assertIn("out_ops->detach_callbacks", M)
        self.assertIn("kms_detach_callbacks(dev);", body(M, "kms_close_device"))

    def test_f3_primary_addr_zero_rejected_before_hw(self):
        b = body(M, "kms_hw_commit_head")
        self.assertNotIn("out_cursor_imm", b)
        self.assertLess(b.index("return -EINVAL"), b.index("nvdisp_pb_make_room(win_ctrl, &dev->win_pb[head], &dev->win_put[head], 256U)"))

    def test_f3_cursor_fast_path_waits_idle(self):
        b = body(M, "kms_hw_commit_head")
        i = b.index("Fast Core update for cursor")
        self.assertIn("nvdisp_pb_wait_idle(core_ctrl, dev->core_put)", b[i:i + 3500])

    def test_f6_min_frame_idle_programmed_once(self):
        # Stock (nvkms-evo3.c:1492) writes it once per raster programming.
        self.assertEqual(body(M, "kms_hw_commit_head").count("NVDISP_HEAD_SET_MIN_FRAME_IDLE"), 1)
        self.assertEqual(M.count("#define NVDISP_HEAD_SET_MIN_FRAME_IDLE"), 1)


class DrmOwnership(unittest.TestCase):
    def test_f1_abandoned_root_free_keeps_pins(self):
        b = body(D, "nv_rs_drm_quiesce_crtcs")
        self.assertIn("if (nv_dev->scanout_abandoned)", b)
        self.assertIn("nv_dev->scanout_abandoned = true", b)
        tail = b[b.index("scanout_abandoned = true"):]
        self.assertNotIn("nv_rs_crtc_swap_active_fbs_locked", tail.split("return")[0])

    def test_f1_abandoned_devices_leave_retry_list(self):
        self.assertIn("force || nv_dev->scanout_abandoned", body(D, "nv_rs_drm_teardown_run"))

    def test_f2_every_leak_arm_detaches_callbacks(self):
        self.assertIn("nv_kms.detach_callbacks", body(D, "nv_rs_drm_leak_device"))
        self.assertIn("nv_rs_drm_leak_device(nv_dev)", body(D, "nv_rs_drm_teardown_run"))
        self.assertIn("nv_rs_drm_leak_device(found)", body(D, "nv_rs_drm_cb_gpu_remove"))

    def test_f3_active_crtc_requires_primary(self):
        self.assertIn("drm_plane_mask(crtc->primary)", body(D, "nv_rs_crtc_atomic_check"))


if __name__ == "__main__":
    unittest.main()
