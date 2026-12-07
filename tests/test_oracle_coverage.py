#!/usr/bin/env python3
"""Unit tests for tools/oracle_coverage.py."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import oracle_coverage as oc  # noqa: E402


SAMPLE_OBJDUMP = """
0000000000001000 <_nv012345rm>:
    1000:	85 ff                	test   %edi,%edi
    1002:	74 08                	je     100c <_nv012345rm+0xc>
    1004:	b8 01 00 00 00       	mov    $0x1,%eax
    1009:	c3                   	ret
    100c:	b8 56 00 00 00       	mov    $0x56,%eax
    1011:	c3                   	ret
"""


class OracleCoverageTests(unittest.TestCase):
    def test_executed_functions_keeps_overlaps_but_excludes_end_addresses(self) -> None:
        functions = [(30, 2, "gap"), (10, 10, "outer"), (12, 4, "inner"), (20, 0, "point")]
        self.assertEqual(oc.executed_functions(functions, {13, 20, 32}), ["inner", "outer", "point"])
        self.assertEqual(oc.executed_functions(functions, set()), [])

    def test_parse_and_compute_basic_block_coverage(self) -> None:
        fns = oc.parse_objdump_functions(SAMPLE_OBJDUMP, base_addr=0x10000000)
        self.assertIn("_nv012345rm", fns)
        insns = fns["_nv012345rm"]
        self.assertEqual(len(insns), 6)

        blocks = oc.build_basic_blocks(insns)
        # 3 blocks: [1000..1002], [1004..1009], [100c..1011]
        self.assertEqual(len(blocks), 3)

        # Simulate executing only the non-zero path (skipping 0x1000100c..0x10001011).
        executed = {0x10001000, 0x10001002, 0x10001004, 0x10001009}
        cov = oc.compute_function_coverage("_nv012345rm", insns, executed)
        self.assertEqual(cov["total_insns"], 6)
        self.assertEqual(cov["covered_insns"], 4)
        self.assertEqual(cov["total_bbs"], 3)
        self.assertEqual(cov["covered_bbs"], 2)
        self.assertEqual(len(cov["uncovered_blocks"]), 1)
        self.assertEqual(cov["uncovered_blocks"][0]["start"], "0x1000100c")


if __name__ == "__main__":
    unittest.main()
