#!/usr/bin/env python3
"""Host test: ga10x_core_parity checks release CUDA resources on every error path (fake libcuda)."""
import ctypes, importlib.util, os

spec = importlib.util.spec_from_file_location(
    "ga10x", os.path.join(os.path.dirname(__file__), "..", "..", "tools", "vm", "ga10x_core_parity.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def must(cond, msg=""):
    """assert that survives python -O (validate_all.sh may inherit PYTHONOPTIMIZE)"""
    if not cond:
        raise AssertionError(msg)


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
        self.dev, self.freed, self.allocated = ctypes.c_int(0), [], []

    def alloc(self, n):
        self.allocated.append(0x1000 + len(self.allocated))  # distinct handle per allocation
        return self.allocated[-1]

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
        must(text in str(e), (text, str(e)))
        return
    raise AssertionError(f"expected failure containing {text!r}")


def pm_cycle_cases():
    """pm_cycle('devices'): a failed suspend write FAILs (not SKIP); a failed pm_test restore always raises."""
    import io
    from unittest import mock

    def run(fail_paths):
        files = {"/sys/power/state": "freeze mem", "/sys/power/pm_test": "[none] devices"}
        writes = []

        def fake_open(path, mode="r", *a, **k):
            spec = fail_paths.get(path)
            fail = spec is not None and "w" in mode and len(writes) >= spec[1]
            if fail and spec[0] == "open":
                raise OSError(5, "fake EIO on open")
            if "w" in mode:
                class W(io.StringIO):
                    def write(s, v):
                        if fail:  # the open succeeded; the write itself fails
                            raise OSError(5, "fake EIO on write")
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

    e, w = run({"/sys/power/state": ("write", 0)})
    must(type(e) is RuntimeError and "suspend failed" in str(e), e)
    must(("/sys/power/pm_test", "none") in w, w)  # restored
    e, w = run({"/sys/power/pm_test": ("write", 1)})  # second pm_test write (restore) fails after open succeeds
    must(type(e) is RuntimeError and "failed to restore" in str(e), e)
    e, w = run({"/sys/power/pm_test": ("open", 0)})
    must(isinstance(e, m.Skip), e)
    e, w = run({"/sys/power/pm_test": ("write", 0)})  # open ok, write fails: still unavailable -> SKIP
    must(isinstance(e, m.Skip), e)


def binding_cases():
    import tempfile
    # CUDA ordinal 0 and NVML index 0 must be the same GPU (case/domain-width insensitive)
    m.require_same_gpu({"busid": "00000000:B3:00.0"}, "0000:b3:00.0")
    for st, cuda in (({"busid": "00000000:b3:00.0"}, "0000:b4:00.0"), ({}, "0000:b3:00.0")):
        try:
            m.require_same_gpu(st, cuda)
        except RuntimeError:
            pass
        else:
            raise AssertionError(f"different GPU accepted: {st} {cuda}")
    # an inherited staging dir must be ours and not group/world-writable
    d = tempfile.mkdtemp()
    os.environ["GA10X_PM_TMPDIR"] = d
    try:
        os.chmod(d, 0o700)
        must(m.pm_tmp_dir() == d, "private dir refused")
        os.chmod(d, 0o777)
        try:
            m.pm_tmp_dir()
        except RuntimeError:
            pass
        else:
            raise AssertionError("world-writable GA10X_PM_TMPDIR accepted")
    finally:
        del os.environ["GA10X_PM_TMPDIR"]
        os.rmdir(d)


def hwmon_and_staging_cases():
    import argparse, atexit, tempfile
    # hwmon: two nvdriver nodes, the one bound to the tested BDF must be chosen; unknown BDF finds nothing
    tmp = tempfile.TemporaryDirectory()
    root = tmp.name
    for i, bdf in enumerate(("0000:01:00.0", "0000:b3:00.0")):
        hw = os.path.join(root, f"hwmon{i}")
        os.makedirs(os.path.join(root, "pci", bdf))
        os.mkdir(hw)
        open(os.path.join(hw, "name"), "w").write("nvdriver\n")
        os.symlink(os.path.join(root, "pci", bdf), os.path.join(hw, "device"))
    must(m.find_hwmon("00000000:B3:00.0", root) == os.path.join(root, "hwmon1"), "wrong hwmon for b3")
    must(m.find_hwmon("0000:01:00.0", root) == os.path.join(root, "hwmon0"), "wrong hwmon for 01")
    must(m.find_hwmon("0000:99:00.0", root) is None, "hwmon found for an absent device")
    must(m.find_hwmon("", root) == os.path.join(root, "hwmon0"), "unbound lookup")
    # staging tree: only the re-exec'd owner registers removal
    reg = []
    orig = atexit.register
    m.atexit.register = lambda *a: reg.append(a)
    try:
        os.environ.pop("GA10X_PM_TMPDIR_OWNED", None)
        os.environ["GA10X_PM_TMPDIR"] = "/tmp/x-staged"
        must(not m.own_staging_tree_after_reexec() and not reg, "removal registered for a user-supplied dir")
        os.environ["GA10X_PM_TMPDIR_OWNED"] = "1"
        must(m.own_staging_tree_after_reexec() and reg and reg[0][1] == "/tmp/x-staged", "owner did not register removal")
        n = len(reg)
        must(not m.own_staging_tree_if_top_level(argparse.Namespace(mode="ipc")) and len(reg) == n, "a --child worker registered removal")
        must(m.own_staging_tree_if_top_level(argparse.Namespace(mode=None)) and len(reg) == n + 1, "top-level run did not register removal")
    finally:
        m.atexit.register = orig
        os.environ.pop("GA10X_PM_TMPDIR_OWNED", None)
        os.environ.pop("GA10X_PM_TMPDIR", None)
        tmp.cleanup()


def main():
    # graph: launch fails after BeginCapture -> capture ended, stream/buffers released, original error kept
    cu = FakeCU(); g = FakeG(cu, launch_fails=True)
    expect(m.check_graph, g, "launch boom")
    must(cu.calls.count("cuStreamEndCapture") == 1 and "cuStreamDestroy_v2" in cu.calls
         and len(g.allocated) == 2 and sorted(g.freed) == sorted(g.allocated), (cu.calls, g.allocated, g.freed))

    # vmm: reserve fails -> handle released, nothing unmapped
    cu = FakeCU({"cuMemAddressReserve": 2}); g = FakeG(cu)
    expect(m.check_vmm, g, "cuMemAddressReserve")
    must("cuMemRelease" in cu.calls and "cuMemUnmap" not in cu.calls, cu.calls)

    # cleanup failure must not pass silently
    cu = FakeCU({"cuMemRelease": 1}); g = FakeG(cu)
    try:
        m.check_vmm(g)
    except Exception as e:
        must("cuMemRelease" in str(e), e)
    else:
        raise AssertionError("expected failure")
    # fp64 / vec_add: launch fails -> every buffer freed
    for fn in (m.check_fp64_int32_shfl, m.check_vec_add):
        cu = FakeCU(); g = FakeG(cu, launch_fails=True)
        expect(fn, g, "launch boom")
        must(g.allocated and sorted(g.freed) == sorted(g.allocated), (fn.__name__, g.allocated, g.freed))

    # graph: second alloc fails -> first buffer still freed
    cu = FakeCU(); g = FakeG(cu)
    orig_alloc = g.alloc

    def flaky(n):
        if g.allocated:
            raise RuntimeError("alloc boom")
        return orig_alloc(n)
    g.alloc = flaky
    expect(m.check_graph, g, "alloc boom")
    must(len(g.allocated) == 1 and g.freed == g.allocated, (g.allocated, g.freed))

    # IPC handles must be exactly 64 bytes
    try:
        m.ipc_handle_from_bytes(b"\x01" * 8)
    except ValueError:
        pass
    else:
        raise AssertionError("short IPC handle accepted")

    pm_cycle_cases()
    binding_cases()
    hwmon_and_staging_cases()
    print("ga10x_core_parity cleanup: ok")


if __name__ == "__main__":
    main()
