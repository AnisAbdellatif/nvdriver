#!/usr/bin/env python3
"""Host test: ga10x_core_parity checks release CUDA resources on every error path (fake libcuda)."""
import ctypes, importlib.util, os

spec = importlib.util.spec_from_file_location(
    "ga10x", os.path.join(os.path.dirname(__file__), "..", "..", "tools", "vm", "ga10x_core_parity.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class FakeCU:
    def __init__(self, fail=()):
        self.calls, self.fail = [], dict(fail)

    def has(self, name):
        return False

    def raw(self, name, *a):
        self.calls.append(name)
        if name in ("cuStreamCreate", "cuStreamEndCapture", "cuGraphInstantiateWithFlags") and name not in self.fail:
            next(x for x in a if hasattr(x, "_obj"))._obj.value = 1  # fake non-null handle
        return self.fail.get(name, 0)

    def call(self, name, *a):
        rc = self.raw(name, *a)
        if rc:
            raise m.CudaError(name, rc, "fake")
        return rc


class FakeG:
    def __init__(self, cu, launch_fails=False):
        self.cu, self.launch_fails = cu, launch_fails
        self.dev, self.freed = ctypes.c_int(0), []

    def alloc(self, n): return 1
    def free(self, p): self.freed.append(p)
    def h2d(self, *a): pass
    def sync(self): pass

    def d2h(self, p, n): return b"".join((i + 1).to_bytes(4, "little") for i in range(n // 4))

    def launch(self, *a):
        if self.launch_fails:
            raise RuntimeError("launch boom")


def expect(fn, g, text):
    try:
        fn(g)
    except Exception as e:
        assert text in str(e), (text, str(e))
        return
    raise AssertionError(f"expected failure containing {text!r}")


def main():
    # graph: launch fails after BeginCapture -> capture ended, stream/buffers released, original error kept
    cu = FakeCU(); g = FakeG(cu, launch_fails=True)
    expect(m.check_graph, g, "launch boom")
    assert cu.calls.count("cuStreamEndCapture") == 1 and "cuStreamDestroy_v2" in cu.calls and len(g.freed) == 2, cu.calls

    # vmm: reserve fails -> handle released, nothing unmapped
    cu = FakeCU({"cuMemAddressReserve": 2}); g = FakeG(cu)
    expect(m.check_vmm, g, "cuMemAddressReserve")
    assert "cuMemRelease" in cu.calls and "cuMemUnmap" not in cu.calls, cu.calls

    # cleanup failure must not pass silently
    cu = FakeCU({"cuMemRelease": 1}); g = FakeG(cu)
    try:
        m.check_vmm(g)
    except Exception as e:
        assert "cuMemRelease" in str(e), e
    else:
        raise AssertionError("expected failure")
    # fp64 / vec_add: launch fails -> every buffer freed
    for fn in (m.check_fp64_int32_shfl, m.check_vec_add):
        cu = FakeCU(); g = FakeG(cu, launch_fails=True)
        expect(fn, g, "launch boom")
        assert len(g.freed) >= 2, (fn.__name__, g.freed)

    print("ga10x_core_parity cleanup: ok")


if __name__ == "__main__":
    main()
