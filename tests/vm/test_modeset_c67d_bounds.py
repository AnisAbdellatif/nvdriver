"""Record C67D core usage and cursor method payloads without a display device."""

import ctypes
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[2] / "kernel-open/nvidia-modeset/nvidia_rs_modeset.c"

MOCK = r"""
#include <stdint.h>
#include <stdbool.h>
typedef uint32_t u32;
typedef uint64_t u64;
struct nv_rs_kms_device { struct { u32 core_channel_class; } caps; u32 core_pb, core_put; };
struct memory { bool is_vidmem; u64 vram_offset; u32 rm_ctxdma_handle; };
struct nv_rs_kms_head_commit { struct memory *cursor_mem; u32 cursor_w; u32 fb_width; };
static u32 payload[0x3000 / 4];
static void nvdisp_pb_push1(u32 *pb, u32 *put, u32 method, u32 word) {
    (void)pb; (void)put;
    payload[method / 4] = word;
}
"""


def function(source, prefix):
    start = source.index(prefix)
    return source[start:source.index("\n}", start) + 2]


class CoreBoundsTests(unittest.TestCase):
    def test_recorded_method_payloads(self):
        source = SOURCE.read_text()
        defines = "\n".join(line for line in source.splitlines() if line.startswith("#define NVDISP_"))
        cursor = function(source, "static void kms_hw_push_cursor_core(")
        detach = function(source, "static bool kms_hw_detach_head_core(struct nv_rs_kms_device *dev, u32 head)\n{")
        commit = function(source, "static int kms_hw_commit_head(")
        # Keep the actual selection and method calls. Other methods in the commit
        # depend on the display channel and do not affect these payloads.
        calls = re.findall(r"nvdisp_pb_push1\(.*?\);", detach + "\n" + commit, re.S)
        selected = [call for call in calls if any(method in call for method in (
            "NVDISP_CORE_WIN_FMT_BOUNDS_OFF", "NVDISP_CORE_WIN_USAGE_BOUNDS_OFF",
            "NVDISP_HEAD_SET_USAGE_BOUNDS", "NVDISP_HEAD_SET_CTRL_CURSOR"))]
        self.assertEqual(len(selected), 4)
        selects = "\n".join(line for line in commit.splitlines()
                            if "bool is_c57d_plus =" in line or "u32 max_px =" in line)
        helper = function(source, "static u32 kms_c67d_max_px(")
        wrapper = r"""
u32 run(unsigned int core, unsigned int width, unsigned int cursor_width, unsigned int method, unsigned int fb_width) {
    struct nv_rs_kms_device device = {{core}, 0, 0}, *dev = &device;
    struct { u32 hdisplay; } mode = {width}, *m = &mode;
    struct memory mem = {true, 0x10000, 0x1234};
    struct nv_rs_kms_head_commit commit_val = {cursor_width ? &mem : 0, cursor_width, fb_width}, *commit = &commit_val;
    u32 hbase = 0x2000, win = 0;
    (void)m;
""" + selects + "\n" + "\n".join(selected) + r"""
    if (method == 0) {
        kms_hw_push_cursor_core(dev, hbase, commit);
        method = hbase + NVDISP_HEAD_SET_CTRL_CURSOR;
    }
    return payload[method / 4];
}
"""
        disabled = "static u32 nvdisp_cursor_ctrl_disabled("
        program = "\n".join((MOCK, defines, function(source, "static inline bool nvdisp_core_is_c9_plus("),
                             function(source, "static u32 nvdisp_cursor_size_code("), helper,
                             function(source, disabled) if disabled in source else "", cursor, wrapper))
        with tempfile.TemporaryDirectory() as tmp:
            lib = Path(tmp) / "record.so"
            subprocess.run(["cc", "-shared", "-fPIC", "-Wall", "-Werror", "-x", "c",
                            "-", "-o", lib], input=program, text=True, check=True)
            run = ctypes.CDLL(str(lib)).run
            run.argtypes = [ctypes.c_uint32] * 5
            run.restype = ctypes.c_uint32
            for core in (0xc67d, 0xc77d):
                for width in (640, 1920, 3840, 16384):
                    for method, expected in [(0x1004, 0x0e), (0x1010, 0x10110000 | (width + 22)),
                                             (0x2030, 0x1014), (0x209c, 0xcf), (0, 0xcf)]:
                        with self.subTest(core=hex(core), width=width, method=method):
                            self.assertEqual(run(core, width, 0, method, width), expected)
                for size, index in [(32, 0), (64, 1), (128, 2), (256, 3)]:
                    with self.subTest(core=hex(core), size=size):
                        self.assertEqual(run(core, 1920, size, 0, 1920), 0x800000cf | (index << 8))
            # fb_width is independent of hdisplay: the larger drives the bound, and it clamps at 0x7fff.
            for core in (0xc67d, 0xc77d):
                for hdisplay, fb_width in [(1920, 3840), (3840, 1920), (1920, 0x7ff0), (0x7ff0, 1920), (1920, 0xffff)]:
                    with self.subTest(core=hex(core), hdisplay=hdisplay, fb_width=fb_width):
                        want = min(0x7fff, max(hdisplay, fb_width) + 22)
                        self.assertEqual(run(core, hdisplay, 0, 0x1010, fb_width), 0x10110000 | want)
            # Stock nvEvoGetHeadSetControlCursorValueC3(NULL) is ENABLE_DISABLE | FORMAT_A8R8G8B8 on C37D too.
            for method, expected in [(0x1004, 0x3ffff), (0x1010, 0x120000),
                                     (0x2030, 4), (0x209c, 0xcf), (0, 0xcf)]:
                self.assertEqual(run(0xc37d, 1920, 0, method, 1920), expected)



# Stock 580 nvEvo3PickOCsc0 (nvkms-evo3.c) emulated bit-exactly: float32 matrices, f32_mulAdd
# (one rounding), nvCscCoefConvertS514 = floor(x * 65536 + 2) clamped, & 0x1ffffc.
def _f32(x):
    from fractions import Fraction
    import math
    if x == 0:
        return Fraction(0)
    sign, a = (-1 if x < 0 else 1), abs(x)
    e = math.floor(math.log2(a))
    while Fraction(2) ** e > a:
        e -= 1
    while Fraction(2) ** (e + 1) <= a:
        e += 1
    q = a / Fraction(2) ** (e - 23)
    n = math.floor(q)
    r = q - n
    if r > Fraction(1, 2) or (r == Fraction(1, 2) and n % 2):
        n += 1
    return sign * n * Fraction(2) ** (e - 23)


def stock_ocsc0_words():
    from fractions import Fraction
    import math
    import struct

    def hexf(h):
        return Fraction(struct.unpack(">f", struct.pack(">I", h))[0])
    ycc709_to_rgb = [[0x3fc9930c, 0x3f800000, 0], [0xbeefadf3, 0x3f800000, 0xbe3fd1dd],
                     [0, 0x3f800000, 0x3fed844d]]
    rgb_to_ycc709 = [[0x3f000000, 0xbee88659, 0xbd3bcd36], [0x3e59b3d0, 0x3f371759, 0x3d93dd98],
                     [0xbdeaa3ad, 0xbec55715, 0x3f000000]]
    sat = [[1, 0, 0], [0, 1, 0], [0, 0, 1]]  # satCos = 1024 / 1024 (default DVC)

    def mul(a, b):
        c = [[Fraction(0)] * 4 for _ in range(3)]
        for i in range(3):
            for j in range(4):
                for k in range(3):
                    c[i][j] = _f32(Fraction(a[i][k]) * b[k][j] + c[i][j])
        return c
    m = [[Fraction(int(i == j)) for j in range(4)] for i in range(3)]
    m = mul([[hexf(v) for v in r] for r in rgb_to_ycc709], m)
    m = mul(sat, m)
    m = mul([[hexf(v) for v in r] for r in ycc709_to_rgb], m)
    half_lsb = _f32(Fraction(1, 2) / 1024)
    for i in range(3):  # output rounding fix (tf NONE, no client OLUT)
        m[i][3] = _f32(m[i][3] + half_lsb)

    def s514(x):
        y = math.floor(_f32(x * 65536 + 2))
        return max(-0x100000, min(0xfffff, y)) & 0x1ffffc
    return [s514(m[i][j]) for i in range(3) for j in range(4)]


RECORDER = r"""
#include <stdint.h>
#include <stdbool.h>
#include <string.h>
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
struct nv_rs_kms_device { struct { u32 core_channel_class; } caps; u32 core_pb, core_put; };
struct memory { bool is_vidmem; u64 vram_offset; u32 rm_ctxdma_handle; };
struct nv_rs_kms_head_commit { struct memory *cursor_mem; u32 cursor_w; };
u32 log_m[64], log_v[64], log_n;
static void nvdisp_pb_push1(u32 *pb, u32 *put, u32 method, u32 word) {
    (void)pb; (void)put;
    log_m[log_n] = method; log_v[log_n++] = word;
}
static int fls(unsigned int x) { return x ? 32 - __builtin_clz(x) : 0; }
"""


class ColourPipelineTests(unittest.TestCase):
    """Head/Window colour and cursor methods pinned to the stock 580 DRM flip and head setup."""

    @classmethod
    def setUpClass(cls):
        cls.src = SOURCE.read_text()
        defines = "\n".join(line for line in cls.src.splitlines()
                            if line.startswith(("#define NVDISP_", "#define NV_KMS_H_", "#define NV0073_OR_")))
        start = cls.src.index("static const u32 nvdisp_ocsc0_identity_rounded[12]")
        table = cls.src[start:cls.src.index("};", start) + 2]
        program = "\n".join((
            RECORDER, defines, table,
            function(cls.src, "static inline bool nvdisp_core_is_c9_plus("),
            function(cls.src, "static u32 nvdisp_cursor_size_code("),
            function(cls.src, "static u32 nvdisp_cursor_ctrl_disabled("),
            function(cls.src, "static void kms_hw_push_cursor_core("),
            function(cls.src, "static void kms_hw_push_output_lut_core("),
            function(cls.src, "static void nvdisp_fill_identity_lut("),
            function(cls.src, "static u32 nvdisp_dither_control("),
            r"""
void out_lut(u32 hbase) { struct nv_rs_kms_device d = {{0xc77d}, 0, 0}; log_n = 0; kms_hw_push_output_lut_core(&d, hbase); }
void cursor(u32 core, u32 w, u32 ctx) {
    struct nv_rs_kms_device d = {{core}, 0, 0};
    struct memory m = {false, 0, ctx};
    struct nv_rs_kms_head_commit c = {w ? &m : 0, w};
    log_n = 0; kms_hw_push_cursor_core(&d, 0x2000, &c);
}
void fill(u16 *lut) { nvdisp_fill_identity_lut(lut); }
u32 dither(u32 t, u32 a, u32 dp, u32 bpc) { return nvdisp_dither_control(t, a, dp != 0, bpc); }
""",
        ))
        cls.tmp = tempfile.TemporaryDirectory()
        lib = Path(cls.tmp.name) / "colour.so"
        subprocess.run(["cc", "-shared", "-fPIC", "-Wall", "-Werror", "-x", "c", "-", "-o", lib],
                       input=program, text=True, check=True)
        cls.lib = ctypes.CDLL(str(lib))
        cls.lib.dither.restype = ctypes.c_uint32

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def log(self):
        n = ctypes.c_uint32.in_dll(self.lib, "log_n").value
        m = (ctypes.c_uint32 * 64).in_dll(self.lib, "log_m")
        v = (ctypes.c_uint32 * 64).in_dll(self.lib, "log_v")
        return [(m[i], v[i]) for i in range(n)]

    def define(self, name):
        return int(re.search(rf"#define {name}\s+(0x[0-9a-fA-F]+|\d+)U", self.src).group(1), 0)

    def test_output_lut_sequence_matches_evosetoutputlutc5(self):
        words = stock_ocsc0_words()
        self.assertEqual(words, [0x10000, 0, 0, 0x20, 0, 0x10000, 0, 0x20, 0, 0, 0x10000, 0x20])
        self.lib.out_lut(0x2400)
        lut_ctx = self.define("NV_KMS_H_LUT_CTX")
        want = [(0x2400 + 0x244 + 4 * i, w) for i, w in enumerate(words)]
        want += [(0x2400 + 0x280, 0x00040508), (0x2400 + 0x288, lut_ctx),
                 (0x2400 + 0x28c, 0x2100 >> 8), (0x2400 + 0x284, 0xffffffff), (0x2400 + 0x240, 1)]
        self.assertEqual(self.log(), want)

    def test_lut_control_is_direct10_1029_entries_no_interpolation(self):
        ctrl = self.define("NVDISP_LUT_CONTROL_DIRECT10")
        # INTERPOLATE 0:0 = 0, MIRROR 1:1 = 0, MODE 3:2 = DIRECT10 (2), SIZE 18:8 = 4 + 1025.
        self.assertEqual(ctrl, (2 << 2) | (1029 << 8))
        self.assertEqual(self.define("NVDISP_LUT_OUTPUT_OFFSET"), 0x2100)  # align(1029 * 8, 0x100)
        # sizeof(NVEvoLutDataRec) is padded to its 0x100 alignment, then rounded up to 64.
        self.assertEqual(self.define("NVDISP_LUT_BYTES"), (((0x2100 + 1029 * 8 + 0xff) & ~0xff) + 63) & ~63)

    def test_identity_lut_contents_match_stock(self):
        import struct
        size = self.define("NVDISP_LUT_BYTES")
        buf = (ctypes.c_uint16 * (size // 2))(*([0xdead] * (size // 2)))
        self.lib.fill(buf)
        base, out = list(buf[:1029 * 4]), list(buf[0x2100 // 2:0x2100 // 2 + 1029 * 4])
        for name, lut, value in (("base", base, lambda i: struct.unpack("<H", struct.pack("<e", i / 1024))[0]),
                                 ("output", out, lambda i: i << 6)):
            with self.subTest(lut=name):
                self.assertEqual(lut[:16], [0] * 16)  # VSS header entries untouched
                for i in range(1024):
                    self.assertEqual(lut[(4 + i) * 4:(4 + i) * 4 + 3], [value(i)] * 3, i)
                self.assertEqual(lut[(4 + 1024) * 4:(4 + 1025) * 4], lut[(4 + 1023) * 4:(4 + 1024) * 4])
        self.assertEqual(base[(4 + 1) * 4], 0x1400)  # fp16(1 / 1024)
        self.assertEqual(base[(4 + 1023) * 4], 0x3bfe)

    def test_dither_follows_nvchoosedithering_and_evosetditherc3(self):
        off, b6, b8, b10 = 3, 0, 1, 2
        dyn_err, static_err, dyn2, static2, temporal, unknown = 0, 1, 2, 3, 4, 0xffffffff
        cases = [
            # (rm type, rm algo, uses DP, bpc) -> HEAD_SET_DITHER_CONTROL
            ((off, unknown, 0, 8), 0x200),    # RM says off: DISABLE | MODE DYNAMIC_2X2
            ((b8, dyn_err, 0, 8), 0x211),     # ENABLE | TO_8_BITS | DYNAMIC_2X2 (ERR_ACC has no mode)
            ((b8, static_err, 0, 10), 0x211),
            ((b6, temporal, 0, 8), 0x401),
            ((b8, static2, 0, 8), 0x311),
            ((b10, dyn2, 0, 10), 0x200),      # 10-bit type has no depth: written as DISABLE
            ((off, unknown, 1, 8), 0x211),    # DP at <= 8 bpc always dithers
            ((off, unknown, 1, 6), 0x201),
            ((off, temporal, 1, 10), 0x200),
            ((b8, temporal, 1, 10), 0x411),
        ]
        for args, want in cases:
            with self.subTest(args=args):
                self.assertEqual(self.lib.dither(*args), want)

    def test_cursor_sequence_matches_evosetcursorimagec3(self):
        for core in (0xc57d, 0xc67d, 0xc77d):
            for w, ctx, ctrl in ((64, 0x1234, 0x800001cf), (0, 0, 0xcf), (64, 0, 0xcf)):
                with self.subTest(core=hex(core), w=w, ctx=ctx):
                    self.lib.cursor(core, w, ctx)
                    h = ctx if w else 0
                    self.assertEqual(self.log(), [(0x2098, 0), (0x2088, h), (0x208c, h), (0x2090, 0),
                                                  (0x2094, 0), (0x209c, ctrl), (0x20a0, 0x72ff)])

    def test_window_flip_binds_the_ilut_and_programs_composition_c3(self):
        c = function(self.src, "static int kms_hw_commit_head(")
        arm = c[c.index("window_channel_class >= 0xc57eU && !dev->identity_lut_ready"):c.index("u32 fi;")]
        self.assertIn("NVDISP_WIN_SET_COMP_CTRL, 0x00010000U", arm[:arm.index("} else {")])
        lut = arm[arm.index("} else {"):]
        self.assertRegex(lut, r"if \(!fp16\)\s*nvdisp_pb_push1\([^;]*NVDISP_WIN_SET_ILUT_CONTROL,\s*NVDISP_LUT_CONTROL_DIRECT10\);")
        self.assertRegex(lut, r"NVDISP_WIN_SET_CTX_DMA_ILUT,\s*fp16 \? 0U : NV_KMS_H_LUT_CTX\);")
        self.assertIn("NVDISP_WIN_SET_OFFSET_ILUT, 0U);", lut)
        self.assertEqual(re.findall(r"NVDISP_WIN_SET_COMP_(CTRL|ALPHA|FACTOR), (0x[0-9a-f]+)U", lut),
                         [("CTRL", "0x00000080"), ("ALPHA", "0x00000000"), ("FACTOR", "0x00000011")])
        self.assertLess(lut.index("NVDISP_WIN_SET_OFFSET_ILUT"), lut.index("NVDISP_WIN_SET_COMP_CTRL"))
        for off, name in ((0x440, "ILUT_CONTROL"), (0x444, "CTX_DMA_ILUT"), (0x448, "OFFSET_ILUT")):
            self.assertEqual(self.define(f"NVDISP_WIN_SET_{name}"), off)

    def test_head_method_bases_follow_the_class_stride(self):
        # C97D+ heads are 0x800 apart: no head base may be built with a fixed 0x400 stride.
        self.assertIsNone(re.search(r"0x2000U \+ [^;]*\* 0x400U", self.src))
        self.assertIn("(nvdisp_core_is_c9_plus(kms_dev) ? 0x800U : 0x400U), &c);", self.src)

    def test_unload_never_frees_retained_lut_vram(self):
        start = self.src.index("parking the buffers of retained client")
        park = self.src[start:self.src.index("kfree(s);", start)]
        self.assertIn("s->lut_vram_token", park)
        self.assertNotIn("nv_rs_modeset_vram_free", park)

    def test_head_modeset_uses_output_lut_only_with_a_lut_surface(self):
        c = function(self.src, "static int kms_hw_commit_head(")
        self.assertRegex(c, r"if \(dev->identity_lut_ready\) \{\s*kms_hw_push_output_lut_core\(dev, hbase\);")
        self.assertIn("nvdisp_dither_control(dither_type, dither_algo,", c)
        alloc = function(self.src, "static void kms_alloc_identity_lut(")
        self.assertIn("nvdisp_core_is_c9_plus(dev)", alloc)
        # The VRAM token is owned by the device from the RM registration on: no free after it.
        reg = alloc.index("dev->identity_lut_vram_token = va.token;")
        self.assertNotIn("nv_rs_modeset_vram_free", alloc[reg:alloc.index("free_vram:")])
        self.assertLess(alloc.index("nv_rs_modeset_gsp_register_mem("), reg)


if __name__ == "__main__":
    unittest.main()
