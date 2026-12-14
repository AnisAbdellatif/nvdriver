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


def pm_cycle_cases():
    """pm_cycle('devices'): a failed suspend write FAILs (not SKIP); a failed pm_test restore always raises."""
    import builtins, io
    from unittest import mock

    def run(fail_paths):
        files = {"/sys/power/state": "freeze mem", "/sys/power/pm_test": "[none] devices"}
        writes = []

        def fake_open(path, mode="r", *a, **k):
            if path in fail_paths and "w" in mode and (fail_paths[path] is True or len(writes) >= fail_paths[path]):
                raise OSError(5, "fake EIO")
            if "w" in mode:
                class W(io.StringIO):
                    def write(s, v):
                        writes.append((path, v))
                        return len(v)
                return W()
            return io.StringIO(files[path])

        with mock.patch.object(m, "open", fake_open, create=True), \
             mock.patch.object(m, "has_9p_root_or_repo", lambda: False), \
             mock.patch.object(m.os, "access", lambda *a: True), \
             mock.patch.object(m.os.path, "exists", lambda p: p in files):
            try:
                m.pm_cycle("devices", None, None)
            except BaseException as e:
                return e, writes
        return None, writes

    e, w = run({"/sys/power/state": True})
    assert type(e) is RuntimeError and "suspend failed" in str(e), e
    assert ("/sys/power/pm_test", "none") in w, w  # restored
    e, w = run({"/sys/power/pm_test": 1})  # second pm_test write (restore) fails
    assert type(e) is RuntimeError and "failed to restore" in str(e), e
    e, w = run({"/sys/power/pm_test": True})
    assert isinstance(e, m.Skip), e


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

    pm_cycle_cases()
    print("ga10x_core_parity cleanup: ok")


if __name__ == "__main__":
    main()
