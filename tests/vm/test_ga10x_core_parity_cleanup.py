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
                        if path == "/sys/power/pm_test":  # the mode reads back as the last value written
                            files[path] = f"[{v}]"
                        return len(v)
                return W()
            return io.StringIO(files[path])

        with mock.patch.object(m, "open", fake_open, create=True), \
             mock.patch.object(m, "has_9p_root_or_repo", lambda: False), \
             mock.patch.object(m, "post_resume_verify", lambda *a: "stub"), \
             mock.patch.object(m.time, "sleep", lambda *a: None), \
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
    with mock.patch.object(m, "pm_test_selected", lambda: "none"):  # mode cleared by someone else before the suspend
        e, w = run({})
    must(type(e) is RuntimeError and "no longer" in str(e), e)
    must(("/sys/power/state", "freeze") not in w and ("/sys/power/pm_test", "none") in w, w)  # no suspend, restored
    # rtcwake lane: the mode must still be 'none' right before rtcwake runs (stubbed, never executed)
    calls = []
    with mock.patch.object(m, "pm_test_selected", lambda: "devices"), \
         mock.patch.object(m.shutil, "which", lambda n: "/bin/true"), \
         mock.patch.object(m.subprocess, "run", lambda *a, **k: calls.append(a)), \
         mock.patch.object(m, "pm_tmp_dir", lambda *a, **k: None), \
         mock.patch.object(m, "has_9p_root_or_repo", lambda: False), \
         mock.patch.object(m.os.path, "exists", lambda p: p in ("/sys/power/state", "/sys/power/pm_test", "/bin/true")), \
         mock.patch.object(m, "open", lambda p, *a, **k: io.StringIO("freeze mem" if p.endswith("state") else "[none] devices"), create=True):
        try:
            m.pm_cycle("freeze", None, None)
        except RuntimeError as e:
            must("right before the suspend request" in str(e), e)
        else:
            raise AssertionError("rtcwake lane ran with a changed pm_test")
    must(not calls, "rtcwake was started")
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
    import argparse, atexit, subprocess, tempfile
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
    # staging tree: deletion rights come from an owner file of THIS process, never from env markers
    reg = []
    orig = atexit.register
    m.atexit.register = lambda *a: reg.append(a)
    base = tempfile.TemporaryDirectory()
    try:
        for k in ("GA10X_PM_TMPDIR", "GA10X_PM_TMPDIR_OWNED"):
            os.environ.pop(k, None)
        # normal path: created here, owner file matches, removal registered (also after "re-exec": same pid/starttime)
        dst = os.path.join(base.name, "ours")
        os.mkdir(dst, 0o700)
        os.chmod(dst, 0o700)  # a setgid TMPDIR would add a mode bit
        m.write_owner(dst)
        os.environ["GA10X_PM_TMPDIR"] = dst
        n = len(reg)
        must(not m.own_staging_tree_if_top_level(argparse.Namespace(mode="ipc")) and len(reg) == n, "a --child worker registered removal")
        must(m.own_staging_tree_if_top_level(argparse.Namespace(mode=None)) and len(reg) == n + 1, "owner did not register removal")
        open(os.path.join(dst, "f"), "w").write("x")
        m.remove_owned_staging_tree(dst)
        must(not os.path.exists(dst), "owned tree not removed")
        # stale env marker pointing at an unrelated directory with a file: survives
        keep = os.path.join(base.name, "keep")
        os.mkdir(keep, 0o700)
        open(os.path.join(keep, "precious"), "w").write("x")
        os.environ["GA10X_PM_TMPDIR"] = keep
        os.environ["GA10X_PM_TMPDIR_OWNED"] = "1"
        n = len(reg)
        must(not m.own_staging_tree_after_reexec() and len(reg) == n, "env marker alone granted deletion")
        m.remove_owned_staging_tree(keep)
        must(os.path.exists(os.path.join(keep, "precious")), "unrelated directory was deleted")
        # another incarnation's owner file (other pid): survives
        other = os.path.join(base.name, "other")
        os.mkdir(other, 0o700)
        os.chmod(other, 0o700)  # a setgid TMPDIR would add a mode bit
        open(os.path.join(other, m.OWNER_FILE), "w").write(f"{os.getpid() + 1} {m.proc_starttime()} {os.geteuid()}\n")
        os.environ["GA10X_PM_TMPDIR"] = other
        must(not m.own_staging_tree_after_reexec(), "foreign owner file accepted")
        m.remove_owned_staging_tree(other)
        must(os.path.isdir(other), "foreign tree deleted")
        # same pid but other start time (pid reuse): survives
        open(os.path.join(other, m.OWNER_FILE), "w").write(f"{os.getpid()} 1 {os.geteuid()}\n")
        must(not m.owns_staging_tree(other), "stale start time accepted")
        # start time differs between processes and is a plain number (not just self-consistent)
        ch = subprocess.Popen(["sleep", "5"])
        try:
            t = m.proc_starttime(ch.pid)
            must(t.isdigit() and int(t) > 0, "starttime parse")  # two processes may share a tick
        finally:
            ch.kill(); ch.wait()
        # .owner must be a regular file, not a symlink to a MATCHING one (the record is valid, only the symlink is wrong)
        m.write_owner(other)
        must(m.owns_staging_tree(other), "matching regular owner file rejected")
        os.rename(os.path.join(other, m.OWNER_FILE), os.path.join(other, "real"))
        os.symlink(os.path.join(other, "real"), os.path.join(other, m.OWNER_FILE))
        must(not m.owns_staging_tree(other), "symlinked .owner accepted")
        os.unlink(os.path.join(other, m.OWNER_FILE))
        os.rename(os.path.join(other, "real"), os.path.join(other, m.OWNER_FILE))
        # not 0700 / a symlink: survives
        open(os.path.join(other, m.OWNER_FILE), "w").write(f"{os.getpid()} {m.proc_starttime()} {os.geteuid()}\n")
        os.chmod(other, 0o755)
        must(not m.owns_staging_tree(other), "0755 tree accepted")
        os.chmod(other, 0o700)
        must(m.owns_staging_tree(other), "valid owner file rejected")
        link = os.path.join(base.name, "link")
        os.symlink(other, link)
        must(not m.owns_staging_tree(link), "symlink accepted")
        # an explicit directory without an owner file is never deleted
        plain = os.path.join(base.name, "plain")
        os.mkdir(plain, 0o700)
        os.environ["GA10X_PM_TMPDIR"] = plain
        must(not m.own_staging_tree_after_reexec(), "explicit dir registered for removal")
        from unittest import mock
        # a relative GA10X_PM_TMPDIR is refused before anything is copied or run
        os.environ["GA10X_PM_TMPDIR"] = "relative/dir"
        try:
            m.pm_tmp_dir()
        except RuntimeError as e:
            must("absolute" in str(e), "relative path message")
        else:
            raise AssertionError("relative GA10X_PM_TMPDIR accepted")
        del os.environ["GA10X_PM_TMPDIR"]
        # a removal that leaves the tree behind is an error, and the exit hook turns it into exit status 1
        os.environ.pop("GA10X_PM_TMPDIR", None)
        stuck = os.path.join(base.name, "stuck")
        os.mkdir(stuck, 0o700)
        os.chmod(stuck, 0o700)  # a setgid TMPDIR would add a mode bit
        m.write_owner(stuck)
        exits = []
        with mock.patch.object(m.shutil, "rmtree", lambda *a, **k: None), mock.patch.object(m.os, "_exit", exits.append):
            try:
                m.remove_owned_staging_tree(stuck)
            except OSError:
                pass
            else:
                raise AssertionError("failed removal not reported")
            m.cleanup_staging_at_exit(stuck)
        must(exits == [1], "exit hook did not fail the run")
        m.cleanup_staging_at_exit(stuck)  # real removal succeeds quietly
        must(not os.path.exists(stuck), "owned tree not removed")
        # an owner-file write failure removes the just-created directory and fails
        made = []
        real_mkdtemp = tempfile.mkdtemp
        def spy(*a, **k):
            made.append(real_mkdtemp(*a, **k))
            return made[-1]
        with mock.patch.object(m.tempfile, "mkdtemp", spy), mock.patch.object(m, "write_owner", side_effect=OSError("disk full")):
            try:
                m.pm_tmp_dir(create=True)
            except RuntimeError:
                pass
            else:
                raise AssertionError("owner write failure not reported")
        must(len(made) == 1 and not os.path.exists(made[0]), "half-made staging dir left behind")
    finally:
        m.atexit.register = orig
        for k in ("GA10X_PM_TMPDIR", "GA10X_PM_TMPDIR_OWNED"):
            os.environ.pop(k, None)
        base.cleanup()
        tmp.cleanup()


def nvml_hwmon_staging_cases():
    import tempfile
    MiB = 1 << 20
    # NVML v2 (readings differ on whether used contains reserved: either reading is accepted); stock idle capture
    must(m.memory_v2_consistent(32768 * MiB, 274 * MiB, 0, 32495 * MiB), "stock idle values rejected")
    must(not m.memory_v2_consistent(32768 * MiB, 274 * MiB, 4096 * MiB, 32495 * MiB), "over-reported used accepted")
    must(not m.memory_v2_consistent(0, 0, 0, 0), "zero total accepted")
    # the other reading (used contains reserved): 274 reserved inside 274 used, free 32494
    must(m.memory_v2_consistent(32768 * MiB, 274 * MiB, 274 * MiB, 32494 * MiB), "used-includes-reserved reading rejected")
    must(not m.memory_v2_consistent(32768 * MiB, 274 * MiB, 4096 * MiB, 32494 * MiB), "over-reported used (reading 2) accepted")
    must(not m.memory_v2_consistent(32768 * MiB, 40000 * MiB, 0, 32768 * MiB), "reserved above total accepted")
    # neither reading: free too small, or free not reduced by reserved (round-11 bug of the first either-sum form)
    must(not m.memory_v2_consistent(32768 * MiB, 274 * MiB, 0, 0), "free=0 accepted")
    must(not m.memory_v2_consistent(32768 * MiB, 274 * MiB, 0, 32768 * MiB), "free not reduced by reserved accepted")
    must(not m.memory_v2_consistent(32768 * MiB, 274 * MiB, 100 * MiB, 32768 * MiB), "used below reserved, sum too big accepted")
    # CUmemAllocationProp is 32 bytes (allocFlags is 8)
    must(ctypes.sizeof(m.CuMemAllocationProp) == 32 and ctypes.sizeof(m.CuMemAllocFlags) == 8, "alloc prop layout")
    # a foreign `ready` tree is refused before any suspend/resume, 9p or not
    with tempfile.TemporaryDirectory() as t:
        os.chmod(t, 0o700)
        open(os.path.join(t, "ready"), "w").write("1")
        old_env = {k: os.environ.get(k) for k in ("GA10X_PM_TMPDIR", "GA10X_RAM_STAGED")}
        os.environ["GA10X_PM_TMPDIR"] = t
        os.environ.pop("GA10X_RAM_STAGED", None)
        old_run = m.subprocess.run

        def no_run(*a, **k):  # a regressed guard must fail the test, never suspend the host
            raise AssertionError(f"subprocess.run reached: {a}")
        m.subprocess.run = no_run
        try:
            for fn in (lambda: m.pm_cycle("mem", None, {}), lambda: m.post_resume_verify(None, {})):
                try:
                    fn()
                except RuntimeError as e:
                    must("earlier run" in str(e), e)
                else:
                    raise AssertionError("foreign staged tree used")
            m.write_owner(t)
            m.refuse_foreign_staged_tree()  # own tree passes
        finally:
            m.subprocess.run = old_run
            for k, v in old_env.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    # ProcView: `mount` missing -> RuntimeError and no leaked directory
    made, o_isfile, o_run, o_mk = [], m.os.path.isfile, m.subprocess.run, m.tempfile.mkdtemp
    m.os.path.isfile = lambda p: False
    m.tempfile.mkdtemp = lambda **k: made.append(o_mk(**k)) or made[-1]
    def nomount(*a, **k):
        raise FileNotFoundError("mount")
    m.subprocess.run = nomount
    try:
        try:
            m.ProcView().__enter__()
        except RuntimeError as e:
            must("fresh proc mount failed" in str(e), e)
        else:
            raise AssertionError("ProcView entered without mount")
        must(len(made) == 1 and not os.path.exists(made[0]), made)
    finally:
        m.os.path.isfile, m.subprocess.run, m.tempfile.mkdtemp = o_isfile, o_run, o_mk
    # a requested lane that only skipped is not a pass
    import argparse
    ns = lambda pm, pw: argparse.Namespace(test_pm_suspend=pm, allow_power_limit_test=pw)
    skipped = [("pm_devices", "SKIP", False), ("pm_freeze", "SKIP", False), ("nvml_power_limit_roundtrip", "SKIP", False)]
    must(m.unrun_requested(skipped, ns(False, False)) == [], "unrequested lanes flagged")
    must(len(m.unrun_requested(skipped, ns(True, True))) == 2, m.unrun_requested(skipped, ns(True, True)))
    must(m.unrun_requested(skipped[:1] + [("pm_mem", "PASS", False), ("nvml_power_limit_roundtrip", "PASS", False)], ns(True, True)) == [], "ran lanes flagged")
    must(m.unrun_requested([("pm_devices", "PASS", False), ("pm_freeze", "SKIP", False), ("pm_mem", "SKIP", False)], ns(True, False)),
         "pm_devices alone accepted as a suspend")
    os.environ["GA10X_ALLOW_POWER_LIMIT_TEST"] = "1"
    try:
        must(m.unrun_requested(skipped, ns(False, False)) == ["nvml_power_limit_roundtrip_requested_not_run"], "env opt-in not seen")
    finally:
        os.environ.pop("GA10X_ALLOW_POWER_LIMIT_TEST", None)
    # rows that did not do the check are SKIP, with the reason
    class FakeNv:
        h = 0
        def __init__(self, lim=None, enf=None): self.lim, self.enf = lim, enf
        def uint(self, name, *pre, required=True):
            return {"nvmlDeviceGetPowerUsage": 100000, "nvmlDeviceGetPowerManagementLimit": self.lim,
                    "nvmlDeviceGetEnforcedPowerLimit": self.enf}[name]
        def call(self, name, h, mn, mx):
            mn._obj.value, mx._obj.value = 100000, 300000
    os.environ.pop("GA10X_ALLOW_POWER_LIMIT_TEST", None)
    for nvf in (FakeNv(), FakeNv(lim=200000)):
        try:
            m.check_nvml_power(nvf, {})
        except m.Skip as e:
            must("no set/readback round trip" in str(e), e)
        else:
            raise AssertionError("power row passed without a round trip")
    cu = FakeCU(); g = FakeG(cu); g.d2h = lambda p, n: (5).to_bytes(4, "little") * (n // 4)
    try:
        m.check_graph(g)
    except m.Skip as e:
        must("cuGraphExecUpdate" in str(e) and len(g.allocated) == 2 and sorted(g.freed) == sorted(g.allocated), (e, g.freed))
    else:
        raise AssertionError("graph row passed without the update")
    # managed: data compare ok but advise/prefetch NOT_SUPPORTED -> Skip; a wrong value still FAILs
    class ManCU(FakeCU):
        bufs = []
        def raw(self, name, *a):
            if name == "cuMemAllocManaged":
                b = (ctypes.c_uint32 * 65536)(); self.bufs.append(b)
                a[0]._obj.value = ctypes.addressof(b)
                self.calls.append(name)
                return 0
            return super().raw(name, *a)
    class ManG(FakeG):
        corrupt = False
        def launch(self, name, grid, blk, st, *p):
            n = 65536
            if name == "vec_add":
                A, B, C = (ctypes.c_float * n).from_address(p[0].value), (ctypes.c_float * n).from_address(p[1].value), (ctypes.c_float * n).from_address(p[2].value)
                for i in range(n):
                    C[i] = A[i] + B[i]
                if self.corrupt:
                    C[40000] = -1.0
            elif name == "inc_u32":
                for i in range(n):
                    (ctypes.c_uint32 * n).from_address(p[0].value)[i] += 1
    cu = ManCU({"cuMemAdvise": 801, "cuMemPrefetchAsync": 801}); g = ManG(cu)
    try:
        m.check_managed(g)
    except m.Skip as e:
        must("not exercised" in str(e), e)
    else:
        raise AssertionError("managed row passed with NOT_SUPPORTED advise/prefetch")
    cu = ManCU({"cuMemAdvise": 801}); g = ManG(cu); g.corrupt = True
    try:
        m.check_managed(g)
    except RuntimeError as e:
        must("mismatch at 40000" in str(e), e)
    else:
        raise AssertionError("corrupt managed data passed")
    # async allocator unsupported: clean skip, but a teardown failure under it fails
    for fail, want in (({"cuMemAllocAsync": 801}, m.Skip), ({"cuMemAllocAsync": 801, "cuStreamDestroy_v2": 1}, RuntimeError)):
        cu = FakeCU(fail); cu.has = lambda name: True; g = FakeG(cu)
        try:
            m.check_async_alloc(g)
        except Exception as e:
            must(type(e) is want, (fail, type(e), e))
        else:
            raise AssertionError("async row passed")
    cu = FakeCU({"cuGraphDestroy": 1}); g = FakeG(cu); g.d2h = lambda p, n: (5).to_bytes(4, "little") * (n // 4)  # cleanup failure under the Skip must still fail
    try:
        m.check_graph(g)
    except m.Skip:
        raise AssertionError("cleanup failure hidden by Skip") from None
    except RuntimeError as e:
        must("cleanup failed" in str(e), e)
    else:
        raise AssertionError("graph cleanup failure passed")
    # hwmon applies to the nvdriver arm only: stock is a SKIP, not a FAIL
    must(not m.nvdriver_loaded("/nonexistent-pci-drivers"), "nvidia_rs reported loaded")
    # the Rust-arm guest bind-mounts /sys/module with only nvidia and nvidia_uvm (run_vfio_guest.py): the marker is the
    # PCI driver directory, so the Rust arm still runs the hwmon check; a stock arm (driver `nvidia`) skips it
    with tempfile.TemporaryDirectory() as t:
        for sub in ("sys_module/nvidia", "sys_module/nvidia_uvm", "pci_drivers/nvidia_rs"):
            os.makedirs(os.path.join(t, sub))
        must(m.nvdriver_loaded(os.path.join(t, "pci_drivers")), "Rust arm not detected")
        must(not m.nvdriver_loaded(os.path.join(t, "sys_module")), "stub /sys/module taken for a driver list")
        os.makedirs(os.path.join(t, "stock/nvidia"))
        must(not m.nvdriver_loaded(os.path.join(t, "stock")), "stock arm detected as nvdriver")
    orig = m.nvdriver_loaded
    m.nvdriver_loaded = lambda root="/sys/module": False
    try:
        try:
            m.check_hwmon_if_nvdriver(None, {})
        except m.Skip:
            pass
        else:
            raise AssertionError("stock driver did not skip the nvdriver hwmon check")
    finally:
        m.nvdriver_loaded = orig
    # staging: a library a staged binary needs (busybox: libresolv.so.2) is copied; one found nowhere is reported
    with tempfile.TemporaryDirectory() as t:
        dst, libs = os.path.join(t, "dst"), os.path.join(t, "libs")
        os.mkdir(dst)
        os.mkdir(libs)
        for so in ("libresolv.so.2", "libc.so.6", "libdeep.so.1"):
            open(os.path.join(libs, so), "w").write(so)
        deps = {"busybox": ["libresolv.so.2", "libc.so.6", "ld-linux-x86-64.so.2"],
                os.path.join(dst, "libresolv.so.2"): ["libdeep.so.1"]}
        miss = m.stage_needed(["busybox"], dst, [libs], needed=lambda p: deps.get(p, []))
        must(miss == [] and all(os.path.exists(os.path.join(dst, f)) for f in ("libresolv.so.2", "libc.so.6", "libdeep.so.1")),
             (miss, os.listdir(dst)))
        os.unlink(os.path.join(libs, "libc.so.6"))
        os.unlink(os.path.join(dst, "libc.so.6"))
        miss = m.stage_needed(["busybox"], dst, [libs], needed=lambda p: deps.get(p, []))
        must(miss == ["libc.so.6"], miss)
    # a `ready` marker left in an explicit GA10X_PM_TMPDIR by an earlier run is not trusted; the staged run itself trusts it
    class Stop(Exception):
        pass
    with tempfile.TemporaryDirectory() as t:
        os.chmod(t, 0o700)
        open(os.path.join(t, "ready"), "w").write("1")
        old_env = {k: os.environ.get(k) for k in ("GA10X_PM_TMPDIR", "GA10X_RAM_STAGED")}
        old_copy = m.shutil.copy2
        os.environ["GA10X_PM_TMPDIR"] = t
        os.environ.pop("GA10X_RAM_STAGED", None)

        def boom(*a, **k):
            raise Stop()
        m.shutil.copy2 = boom
        try:
            try:
                m.stage_pm_tmp()
            except RuntimeError as e:
                must("earlier run" in str(e), e)
            else:
                raise AssertionError("stale ready tree reused")
            os.environ["GA10X_RAM_STAGED"] = "1"
            must(m.stage_pm_tmp() == t and os.path.exists(os.path.join(t, "ready")), "staged run re-staged itself")
        finally:
            m.shutil.copy2 = old_copy
            for k, v in old_env.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    # readelf is run with LC_ALL=C: a fake readelf that prints the English text only under that locale
    with tempfile.TemporaryDirectory() as t:
        fake = os.path.join(t, "readelf")
        open(fake, "w").write('#!/bin/sh\n[ "$LC_ALL" = C ] && echo " 0x1 (NEEDED)  Shared library: [libx.so.1]"\nexit 0\n')
        os.chmod(fake, 0o755)
        old = os.environ.get("PATH", "")
        os.environ["PATH"] = t + os.pathsep + old
        os.environ["LC_ALL"] = "de_DE.UTF-8"
        try:
            must(m.needed_sonames("/bin/sh") == ["libx.so.1"], "readelf not run with LC_ALL=C")
        finally:
            os.environ["PATH"] = old
            os.environ.pop("LC_ALL", None)
    # readelf really is the source of the list (this interpreter always needs libc)
    must(any(n.startswith("libc.so") for n in m.needed_sonames(os.path.realpath(__import__("sys").executable))
             + m.needed_sonames("/bin/sh")), "readelf -d parse found no libc")


def main():
    for k in [k for k in os.environ if k.startswith("GA10X_")] + ["LC_ALL"]:
        os.environ.pop(k, None)  # the cases must not depend on the caller's environment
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
    nvml_hwmon_staging_cases()
    print("ga10x_core_parity cleanup: ok")


if __name__ == "__main__":
    main()
