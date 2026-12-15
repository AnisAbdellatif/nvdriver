#!/usr/bin/env python3
"""Offline unit tests for tools/vm/vfio_parity_diff.py."""
from __future__ import annotations

import json
import os
import sys
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/vm"))

import vfio_parity_diff as vdiff  # noqa: E402


SAMPLE_SMI_XML = """<?xml version="1.0" ?>
<!DOCTYPE nvidia_smi_log SYSTEM "nvsmi_device_v12.dtd">
<nvidia_smi_log>
  <timestamp>Sun Dec 6 18:00:00 2026</timestamp>
  <driver_version>{driver_version}</driver_version>
  <cuda_version>12.9</cuda_version>
  <attached_gpus>1</attached_gpus>
  <gpu id="00000000:01:00.0">
    <product_name>NVIDIA GeForce RTX 4060 Laptop GPU</product_name>
    <vbios_version>95.07.31.00.85</vbios_version>
    <fb_memory_usage>
      <total>8188 MiB</total>
      <reserved>{reserved}</reserved>
      <used>12 MiB</used>
      <free>8000 MiB</free>
    </fb_memory_usage>
    <temperature>
      <gpu_temp>{temp}</gpu_temp>
    </temperature>
    <gpu_power_readings>
      <power_draw>{power}</power_draw>
      <current_power_limit>115.00 W</current_power_limit>
    </gpu_power_readings>
  </gpu>
</nvidia_smi_log>
"""


class VfioParityDiffTests(unittest.TestCase):
    def test_compare_artifacts_ignores_volatile_fields_and_passes(self) -> None:
        stock_log = "\n".join([
            "PASS nvml_identity RTX 4060",
            "PASS cuda_vec_add ok",
            vdiff.SMI_XML_START,
            SAMPLE_SMI_XML.format(driver_version="580.178.04", reserved="260 MiB", temp="41 C", power="12.50 W"),
            vdiff.SMI_XML_END,
            vdiff.HWMON_START,
            "nvidia:temp1_input=41000",
            "nvidia:power1_average=12500000",
            vdiff.HWMON_END,
        ])
        rust_log = "\n".join([
            "ga10x: GSP-RM up: ms after booter-load, result 2a 0 0 0",
            "PASS nvml_identity RTX 4060",
            "PASS cuda_vec_add ok",
            vdiff.SMI_XML_START,
            SAMPLE_SMI_XML.format(driver_version="580.178.04-rust", reserved="240 MiB", temp="44 C", power="11.20 W"),
            vdiff.SMI_XML_END,
            vdiff.HWMON_START,
            "nvdriver:temp1_input=44000",
            "nvdriver:power1_average=11200000",
            "nvdriver:gpc_clock_mhz=210",
            vdiff.HWMON_END,
        ])
        res = vdiff.compare_artifacts(
            {"passed": True, "elapsed_ms": 4200.0, "clean_unload": True},
            stock_log,
            {"passed": True, "elapsed_ms": 4050.0, "clean_unload": True},
            rust_log,
        )
        self.assertTrue(res["passed"])
        self.assertEqual(res["strict_diffs"], [])
        self.assertEqual(res["check_regressions"], [])
        self.assertEqual(res["rust"]["metrics"]["gsp_init_ms"], 42)
        self.assertEqual(res["perf_delta"]["elapsed_ms_diff"], -150.0)
        self.assertEqual(res["perf_delta"]["reserved_vram_mib_diff"], -20.0)
        self.assertEqual(res["hwmon_diff"]["extra_in_rust"], ["gpc_clock_mhz"])

    def test_compare_artifacts_fails_on_strict_smi_mismatch_or_check_regression(self) -> None:
        stock_log = "\n".join([
            "PASS cuda_graph ok",
            vdiff.SMI_XML_START,
            SAMPLE_SMI_XML.format(driver_version="580.178.04", reserved="260 MiB", temp="41 C", power="12.50 W"),
            vdiff.SMI_XML_END,
        ])
        rust_log = "\n".join([
            "FAIL cuda_graph error 700",
            vdiff.SMI_XML_START,
            SAMPLE_SMI_XML.format(driver_version="580.178.04", reserved="260 MiB", temp="41 C", power="12.50 W").replace(
                "115.00 W", "300.00 W"
            ),
            vdiff.SMI_XML_END,
        ])
        res = vdiff.compare_artifacts(
            {"passed": True, "elapsed_ms": 1000.0, "clean_unload": True},
            stock_log,
            {"passed": True, "elapsed_ms": 1000.0, "clean_unload": True},
            rust_log,
        )
        self.assertFalse(res["passed"])
        self.assertEqual(len(res["check_regressions"]), 1)
        self.assertEqual(res["check_regressions"][0]["check"], "cuda_graph")
        self.assertTrue(any("current_power_limit" in d["field"] for d in res["strict_diffs"]))

    def test_compare_only_cli_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            s_log = p / "s.log"
            r_log = p / "r.log"
            s_rep = p / "s.json"
            r_rep = p / "r.json"
            out = p / "diff.json"
            s_log.write_text(
                "PASS smoke ok\n"
                + _smi_block("1530 MHz")
                + f"{vdiff.HWMON_START}\nnvidia:power1_average=12500000\nnvidia:temp1_input=41000\n{vdiff.HWMON_END}\n"
            )
            r_log.write_text(
                "PASS smoke ok\n"
                + _smi_block("1380 MHz")
                + f"{vdiff.HWMON_START}\nnvdriver:power1_average=11200000\nnvdriver:temp1_input=41000\n{vdiff.HWMON_END}\n"
            )
            s_rep.write_text(json.dumps({"passed": True, "elapsed_ms": 100.0, "bdfs": ["0000:65:00.0"], "log": str(s_log)}))
            r_rep.write_text(json.dumps({"passed": True, "elapsed_ms": 90.0, "bdfs": ["0000:65:00.0"], "log": str(r_log)}))
            rc = vdiff.main([
                "--compare-only",
                "--stock-report", str(s_rep),
                "--rust-report", str(r_rep),
                "-o", str(out),
            ])
            self.assertEqual(rc, 0)
            rep = json.loads(out.read_text())
            self.assertTrue(rep["passed"])
            self.assertEqual(rep["bdfs"], ["0000:65:00.0"])
            self.assertEqual(
                rep["hwmon_diff"]["value_diffs"],
                [{"channel": "power1_average", "stock": "12500000", "rust": "11200000"}],
            )

    def test_multi_gpu_hwmon_preserves_identity(self) -> None:
        s_log = (
            "PASS smoke ok\n" + _smi_block("1530 MHz")
            + f"{vdiff.HWMON_START}\n"
            + "nvidia@0000:00:04.0:power1_average=12500000\n"
            + "nvidia@0000:00:05.0:power1_average=14000000\n"
            + f"{vdiff.HWMON_END}\n"
        )
        r_log = (
            "PASS smoke ok\n" + _smi_block("1530 MHz")
            + f"{vdiff.HWMON_START}\n"
            + "nvdriver@0000:00:04.0:power1_average=11200000\n"
            + "nvdriver@0000:00:05.0:power1_average=14000000\n"
            + f"{vdiff.HWMON_END}\n"
        )
        ok = {"passed": True, "elapsed_ms": 100.0}
        res = vdiff.compare_artifacts(ok, s_log, ok, r_log)
        self.assertTrue(res["passed"])
        self.assertEqual(
            res["hwmon_diff"]["value_diffs"],
            [{"channel": "0000:00:04.0/power1_average", "stock": "12500000", "rust": "11200000"}],
        )

    def test_partial_multi_gpu_hwmon_keeps_consistent_keys(self) -> None:
        s_log = (
            "PASS smoke ok\n" + _smi_block("1530 MHz")
            + f"{vdiff.HWMON_START}\n"
            + "nvidia@0000:00:04.0:power1_average=12500000\n"
            + "nvidia@0000:00:05.0:power1_average=14000000\n"
            + f"{vdiff.HWMON_END}\n"
        )
        r_log = (
            "PASS smoke ok\n" + _smi_block("1530 MHz")
            + f"{vdiff.HWMON_START}\n"
            + "nvdriver@0000:00:04.0:power1_average=11200000\n"
            + f"{vdiff.HWMON_END}\n"
        )
        ok = {"passed": True, "elapsed_ms": 100.0}
        res = vdiff.compare_artifacts(ok, s_log, ok, r_log)
        self.assertEqual(
            res["hwmon_diff"]["value_diffs"],
            [{"channel": "0000:00:04.0/power1_average", "stock": "12500000", "rust": "11200000"}],
        )
        self.assertEqual(res["hwmon_diff"]["missing_in_rust"], ["0000:00:05.0/power1_average"])
        self.assertEqual(res["hwmon_diff"]["extra_in_rust"], [])

        # When Rust emits no hwmon block at all, stock multi-GPU keys remain distinct.
        r_empty = "PASS smoke ok\n" + _smi_block("1530 MHz")
        res_empty = vdiff.compare_artifacts(ok, s_log, ok, r_empty)
        self.assertEqual(
            res_empty["hwmon_diff"]["missing_in_rust"],
            ["0000:00:04.0/power1_average", "0000:00:05.0/power1_average"],
        )

    def test_missing_smi_output_fails(self) -> None:
        ok = {"passed": True, "elapsed_ms": 100.0}
        for log in ("PASS smoke ok\n", "<nvidia_smi_log><attached_gpus>0</attached_gpus></nvidia_smi_log>",
                    "<nvidia_smi_log><broken></nvidia_smi_log>"):
            with self.subTest(log=log):
                res = vdiff.compare_artifacts(ok, log, ok, log)
                self.assertFalse(res["passed"])
                self.assertEqual(res["strict_diffs"], [{"field": "smi", "stock": False, "rust": False}])

    def test_compare_only_missing_log_is_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            rep = p / "r.json"
            rep.write_text(json.dumps({"passed": True, "log": str(p / "gone.log")}))
            with self.assertRaises(SystemExit):
                vdiff.main(["--compare-only", "--stock-report", str(rep), "--rust-report", str(rep), "-o", str(p / "o.json")])

    def test_missing_explicit_overrides_are_hard_errors(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            for flag in ("--romfile", "--stock-kmods-dir"):
                with mock.patch.object(vdiff, "run_vfio_arm") as arm, self.assertRaises(SystemExit):
                    vdiff.main([flag, str(Path(td) / "gone")])
                arm.assert_not_called()

    def test_diff_nested_unequal_lists_do_not_crash(self) -> None:
        strict, _ = vdiff.diff_nested({"a": [1, 2, 3]}, {"a": [1, 2]})
        self.assertIn("a.length", [d["field"] for d in strict])

    def test_compare_only_refuses_output_aliasing_input(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            log = p / "r.log"
            log.write_text("x")
            rep = p / "r.json"
            rep.write_text(json.dumps({"passed": True, "log": str(log)}))
            with self.assertRaises(SystemExit):
                vdiff.main(["--compare-only", "--stock-report", str(rep), "--rust-report", str(rep), "-o", str(rep)])
            self.assertIn("passed", rep.read_text())

    def test_live_mode_refuses_output_aliasing_run_artifacts(self) -> None:
        tag = "0000_b3_00_0"
        alias = vdiff.ROOT / f"reports/vfio-parity-run-{tag}-stock.json"
        with mock.patch.object(vdiff, "run_vfio_arm") as arm, self.assertRaises(SystemExit):
            vdiff.main(["-o", str(alias)])
        arm.assert_not_called()

    def test_probe_command_survives_trailing_semicolon_and_comment(self) -> None:
        for wl in ("true;", "true # note"):
            cmd = vdiff.build_guest_probe_command(wl)
            self.assertIn(f"\n{wl}\n)\nWL_RC=$?\n", cmd)
            with tempfile.TemporaryDirectory() as td:
                # Stub dmesg so the guest snippet never changes the host console log level.
                stub = Path(td) / "dmesg"
                stub.write_text("#!/bin/sh\nexit 0\n")
                stub.chmod(0o755)
                env = {**os.environ, "PATH": f"{td}:{os.environ['PATH']}"}
                r = subprocess.run(["sh", "-c", cmd.replace("nvidia-smi -q -x", "true")], capture_output=True, text=True, check=False, env=env)
            self.assertIn(vdiff.HWMON_END, r.stdout)

    def test_compare_only_refuses_different_gpu_reports(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "l.log").write_text("x")
            reps = []
            for n, bdf in (("a", "0000:01:00.0"), ("b", "0000:02:00.0")):
                f = p / f"{n}.json"
                f.write_text(json.dumps({"passed": True, "log": str(p / "l.log"), "bdfs": [bdf]}))
                reps.append(str(f))
            with self.assertRaises(SystemExit):
                vdiff.main(["--compare-only", "--stock-report", reps[0], "--rust-report", reps[1], "-o", str(p / "o.json")])

    def test_failed_check_is_sticky(self) -> None:
        log = "PASS x\nFAIL x\nPASS x\n"
        sts = sorted(c["status"] for c in vdiff.parse_workload_summary(log)["checks"].values())
        self.assertEqual(sts, ["FAIL", "PASS", "PASS"])

    def test_repeated_check_instances_are_compared_independently(self) -> None:
        stock = vdiff.parse_workload_summary("PASS c gpu0\nPASS c gpu1\n")["checks"]
        rust = vdiff.parse_workload_summary("SKIP c gpu0\nPASS c gpu1\n")["checks"]
        self.assertEqual((stock["c"]["status"], rust["c"]["status"]), ("PASS", "SKIP"))
        self.assertEqual(set(stock), {"c", "c#2"})

    def test_default_workload_refuses_several_bdfs(self) -> None:
        with mock.patch.object(vdiff, "run_vfio_arm") as arm, self.assertRaises(SystemExit):
            vdiff.main(["--bdf", "0000:01:00.0", "--bdf", "0000:02:00.0"])
        arm.assert_not_called()

    def test_compare_inputs_without_compare_only_are_rejected(self) -> None:
        with mock.patch.object(vdiff, "run_vfio_arm") as arm, self.assertRaises(SystemExit):
            vdiff.main(["--stock-report", "a.json"])
        arm.assert_not_called()

    def test_compare_only_explicit_bdf_must_match_capture(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "l.log").write_text("x")
            f = p / "a.json"
            f.write_text(json.dumps({"passed": True, "log": str(p / "l.log"), "bdfs": ["0000:01:00.0"]}))
            with self.assertRaises(SystemExit):
                vdiff.main(["--compare-only", "--bdf", "0000:09:00.0", "--stock-report", str(f), "--rust-report", str(f), "-o", str(p / "o.json")])

    def test_probe_restores_console_loglevel(self) -> None:
        cmd = vdiff.build_guest_probe_command("true")
        self.assertIn("PK=$(cut -f1 /proc/sys/kernel/printk", cmd)
        self.assertLess(cmd.index("dmesg -n 1"), cmd.index('dmesg -n "$PK"'))

    def test_compare_only_refuses_hard_linked_output(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "l.log").write_text("x")
            rep = p / "r.json"
            rep.write_text(json.dumps({"passed": True, "log": str(p / "l.log")}))
            os.link(rep, p / "out.json")
            with self.assertRaises(SystemExit):
                vdiff.main(["--compare-only", "--stock-report", str(rep), "--rust-report", str(rep), "-o", str(p / "out.json")])

    def test_workload_exit_does_not_skip_probes(self) -> None:
        cmd = vdiff.build_guest_probe_command("exit 7")
        with tempfile.TemporaryDirectory() as td:
            stub = Path(td) / "dmesg"
            stub.write_text("#!/bin/sh\nexit 0\n")
            stub.chmod(0o755)
            env = {**os.environ, "PATH": f"{td}:{os.environ['PATH']}"}
            r = subprocess.run(["sh", "-c", cmd.replace("nvidia-smi -q -x", "true")], capture_output=True, text=True, check=False, env=env)
        self.assertIn(vdiff.HWMON_END, r.stdout)
        self.assertEqual(r.returncode, 7)

    def test_live_mode_refuses_output_aliasing_romfile(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rom = Path(td) / "vbios.rom"
            rom.write_bytes(b"ROM")
            with mock.patch.object(vdiff, "run_vfio_arm") as arm, self.assertRaises(SystemExit):
                vdiff.main(["--romfile", str(rom), "-o", str(rom)])
            arm.assert_not_called()
            self.assertEqual(rom.read_bytes(), b"ROM")

    def test_foreign_existing_output_is_never_overwritten(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "l.log").write_text("x")
            rep = p / "a.json"
            rep.write_text(json.dumps({"passed": True, "log": str(p / "l.log"), "bdfs": ["0000:01:00.0"]}))
            (p / "l2.log").write_text("x")
            rep2 = p / "b.json"
            rep2.write_text(json.dumps({"passed": True, "log": str(p / "l2.log"), "bdfs": ["0000:01:00.0"]}))
            foreign = p / "nvidia.ko"
            foreign.write_bytes(b"MODULE")
            with self.assertRaises(SystemExit):
                vdiff.main(["--compare-only", "--stock-report", str(rep), "--rust-report", str(rep2), "-o", str(foreign)])
            self.assertEqual(foreign.read_bytes(), b"MODULE")
            # A diff report this tool wrote earlier may be replaced.
            out = p / "o.json"
            vdiff.main(["--compare-only", "--stock-report", str(rep), "--rust-report", str(rep2), "-o", str(out)])
            self.assertIn("vfio_parity_diff", out.read_text())
            vdiff.main(["--compare-only", "--stock-report", str(rep), "--rust-report", str(rep2), "-o", str(out)])

    def test_live_run_files_aliasing_the_rom_are_refused_before_any_unlink(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "reports").mkdir()
            rom = root / "reports/vfio-parity-run-0000_b3_00_0-stock.json"  # a ROM that happens to live at a run path
            rom.write_bytes(b"ROM")
            with mock.patch.object(vdiff, "ROOT", root), mock.patch.object(vdiff, "run_vfio_arm") as arm, \
                    self.assertRaises(SystemExit):
                vdiff.main(["--romfile", str(rom)])
            arm.assert_not_called()
            self.assertEqual(rom.read_bytes(), b"ROM")

    def test_volatile_type_and_class_changes_stay_strict(self) -> None:
        vol = {"gpu_temp"}
        for stock, rust in (("41 C", ["41 C", "42 C"]), ("41 C", "error 999")):
            strict, _ = vdiff.diff_nested({"gpu_temp": stock}, {"gpu_temp": rust}, volatile_fields=vol)
            self.assertTrue(strict, (stock, rust))
        strict, volv = vdiff.diff_nested({"gpu_temp": "41 C"}, {"gpu_temp": "44 C"}, volatile_fields=vol)
        self.assertEqual((strict, len(volv)), ([], 1))

    def test_volatile_sentinels_and_unit_changes_stay_strict(self) -> None:
        vol = {"x"}
        for stock, rust in (("Active", "N/A"), ("P0", "Unknown Error"), ("41 C", "41 W")):
            strict, _ = vdiff.diff_nested({"x": stock}, {"x": rust}, volatile_fields=vol)
            self.assertTrue(strict, (stock, rust))

    def test_compare_only_output_may_not_be_a_marked_input(self) -> None:
        rvg = vdiff._rvg()
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            logs = []
            for n in ("s", "r"):
                (p / f"{n}.log").write_text(f"# {rvg.OUTPUT_MARKER}\n")
                logs.append(p / f"{n}.log")
            reps = []
            for n, lg in zip(("s", "r"), logs, strict=True):
                f = p / f"{n}.json"
                f.write_text(json.dumps({"_nv_rs_output": rvg.OUTPUT_MARKER, "passed": True, "log": str(lg)}))
                reps.append(f)
            for target in (reps[0], logs[1]):
                with self.assertRaises(SystemExit):
                    vdiff.main(["--compare-only", "--stock-report", str(reps[0]), "--rust-report", str(reps[1]), "-o", str(target)])
                self.assertIn(rvg.OUTPUT_MARKER, target.read_text())

    def test_suite_summary_whitespace_variants_are_parsed(self) -> None:
        wl = vdiff.parse_workload_summary('{ "passed" : false }\n')
        self.assertTrue(wl["suite_failed"])

    def test_failed_suite_summary_cannot_be_hidden_by_a_later_one(self) -> None:
        bad = '{"passed": false, "n": 1}\n{"passed": true, "n": 2}\n'
        good = '{"passed": true, "n": 1}\n{"passed": true, "n": 2}\n'
        rep = {"passed": True}
        res = vdiff.compare_artifacts(rep, good, rep, bad)
        self.assertFalse(res["passed"])

    def test_explicit_stock_fail_invalidates_result(self) -> None:
        rep = {"passed": True}
        res = vdiff.compare_artifacts(rep, "FAIL c bad\n", rep, "PASS c ok\n")
        self.assertFalse(res["passed"])

    def test_compare_only_refuses_same_report_twice(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "l.log").write_text("x")
            rep = p / "r.json"
            rep.write_text(json.dumps({"passed": True, "log": str(p / "l.log")}))
            with self.assertRaises(SystemExit):
                vdiff.main(["--compare-only", "--stock-report", str(rep), "--rust-report", str(rep), "-o", str(p / "o.json")])

    def test_volatile_field_must_still_be_present_and_numeric(self) -> None:
        strict, _ = vdiff.diff_nested({"temperature": {"gpu_temp": "41 C"}}, {"temperature": {"gpu_temp": "N/A"}})
        self.assertTrue(strict)
        strict, _ = vdiff.diff_nested({"temperature": {"gpu_temp": "41 C"}}, {"temperature": {}})
        self.assertTrue(strict)
        strict, vol = vdiff.diff_nested({"temperature": {"gpu_temp": "41 C"}}, {"temperature": {"gpu_temp": "44 C"}})
        self.assertEqual((strict, len(vol)), ([], 1))

    def test_compare_only_refuses_same_log_for_both_arms(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "l.log").write_text("x")
            a, b = p / "a.json", p / "b.json"
            for f in (a, b):
                f.write_text(json.dumps({"passed": True, "log": str(p / "l.log")}))
            with self.assertRaises(SystemExit):
                vdiff.main(["--compare-only", "--stock-report", str(a), "--rust-report", str(b), "-o", str(p / "o.json")])

    def test_non_numeric_volatile_state_change_is_not_strict(self) -> None:
        strict, vol = vdiff.diff_nested({"clocks_event_reasons": {"x": "Active"}}, {"clocks_event_reasons": {"x": "Not Active"}},
                                        volatile_fields={"clocks_event_reasons"})
        self.assertEqual((strict, len(vol)), ([], 1))

    def test_null_suite_summary_fails(self) -> None:
        rep = {"passed": True}
        res = vdiff.compare_artifacts(rep, '{"passed": true}\n', rep, '{"passed": null}\n')
        self.assertFalse(res["passed"])

    def test_run_vfio_arm_ignores_stale_report(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rep = Path(td) / "r.json"
            log = Path(td) / "r.log"
            rep.write_text(json.dumps({"passed": True}))
            log.write_text("old")
            with mock.patch.object(vdiff.subprocess, "run", return_value=mock.Mock(returncode=1, stdout="", stderr="")):
                with self.assertRaises(RuntimeError):
                    vdiff.run_vfio_arm(
                        "stock", ["0000:b3:00.0"], "true", timeout=1, rombar_off=False, romfile=None,
                        stock_kmods_dir=None, acpi_pr3=False, with_companions=False, modparams="",
                        report_out=rep, log_out=log,
                    )
            self.assertFalse(rep.exists())
            self.assertFalse(log.exists())


def _smi_block(sm_clock: str) -> str:
    xml = SAMPLE_SMI_XML.format(driver_version="580.178.04", reserved="260 MiB", temp="41 C", power="12.50 W")
    xml = xml.replace("</gpu>", f"  <clocks><sm_clock>{sm_clock}</sm_clock></clocks>\n  </gpu>")
    return f"{vdiff.SMI_XML_START}\n{xml}\n{vdiff.SMI_XML_END}\n"


if __name__ == "__main__":
    unittest.main()
