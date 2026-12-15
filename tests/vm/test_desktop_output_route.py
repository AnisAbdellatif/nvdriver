"""Exercise the desktop DRM probe on a two-CRTC topology with a disconnected first port."""

from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = r'''
#include <assert.h>
#include <stdarg.h>
#include <sys/ioctl.h>
static int mock_ioctl(int fd, unsigned long op, ...);
#define ioctl mock_ioctl
#define main desktop_smoke_main
#include "tools/desktop_drm_smoke.c"
#undef main

static int all_disconnected, active_encoder, grow_modes = 1, both_connected;
static uint32_t atomic_plane;
static int mock_ioctl(int fd, unsigned long op, ...) {
    va_list ap;
    va_start(ap, op);
    void *arg = va_arg(ap, void *);
    va_end(ap);
    (void)fd;
    if (op == DRM_IOCTL_MODE_GETRESOURCES) {
        struct drm_mode_card_res *q = arg;
        uint32_t crtcs[] = {41, 79}, conns[] = {23, 55};
        if (q->count_crtcs >= 2 && q->crtc_id_ptr) memcpy((void *)(uintptr_t)q->crtc_id_ptr, crtcs, sizeof(crtcs));
        if (q->count_connectors >= 2 && q->connector_id_ptr) memcpy((void *)(uintptr_t)q->connector_id_ptr, conns, sizeof(conns));
        q->count_crtcs = q->count_connectors = 2; q->count_encoders = 1;
    } else if (op == DRM_IOCTL_MODE_GETCONNECTOR) {
        struct drm_mode_get_connector *q = arg;
        int connected = (q->connector_id == 55 || (both_connected && q->connector_id == 23)) && !all_disconnected;
        q->connection = connected ? 1 : 2;
        q->connector_type = DRM_MODE_CONNECTOR_DisplayPort; q->connector_type_id = (both_connected && q->connector_id == 55) ? 2 : 1;
        if (connected && q->count_modes >= 80 && q->modes_ptr) {
            struct drm_mode_modeinfo *m = (void *)(uintptr_t)q->modes_ptr;
            m[0].hdisplay = 1920; m[0].vdisplay = 1080;
        }
        if (connected && q->count_encoders && q->encoders_ptr)
            *(uint32_t *)(uintptr_t)q->encoders_ptr = 81;
        if (connected && !q->modes_ptr && grow_modes) {
            q->count_modes = 65;
            grow_modes = 0;
        } else {
            q->count_modes = connected ? 80 : 0;
        }
        q->count_encoders = connected;
        q->encoder_id = connected && active_encoder ? 81 : 0;
    } else if (op == DRM_IOCTL_MODE_GETENCODER) {
        struct drm_mode_get_encoder *q = arg;
        assert(q->encoder_id == 81);
        q->possible_crtcs = active_encoder ? 3 : 2; q->crtc_id = active_encoder ? 79 : 0;
    } else if (op == DRM_IOCTL_MODE_GETPLANERESOURCES) {
        struct drm_mode_get_plane_res *q = arg;
        uint32_t planes[] = {21, 33};
        if (q->count_planes >= 2 && q->plane_id_ptr) memcpy((void *)(uintptr_t)q->plane_id_ptr, planes, sizeof(planes));
        q->count_planes = 2;
    } else if (op == DRM_IOCTL_MODE_GETPLANE) {
        struct drm_mode_get_plane *q = arg;
        q->possible_crtcs = q->plane_id == 33 ? 2 : 1;
    } else if (op == DRM_IOCTL_MODE_OBJ_GETPROPERTIES) {
        struct drm_mode_obj_get_properties *q = arg;
        if (q->obj_type != DRM_MODE_OBJECT_PLANE) { q->count_props = 0; return 0; }
        if (q->count_props >= 1 && q->props_ptr) {
            *(uint32_t *)(uintptr_t)q->props_ptr = q->obj_id + 100;
            *(uint64_t *)(uintptr_t)q->prop_values_ptr = DRM_PLANE_TYPE_PRIMARY;
        }
        q->count_props = 1;
    } else if (op == DRM_IOCTL_MODE_GETPROPERTY) {
        struct drm_mode_get_property *q = arg;
        strcpy(q->name, "type");
        atomic_plane = q->prop_id - 100;
    } else if (op == NVKMS_IOCTL_IOWR) {
        struct nv_rs_nvkms_ioctl_params *q = arg;
        uint8_t *b = (uint8_t *)(uintptr_t)q->address;
        uint32_t h;
        memcpy(&h, b + 8, 4);          /* connector handle (cmd 3) or display ID (cmd 6) */
        if (q->cmd == 3) { uint32_t dpy = 0x100 + h; memcpy(b + 12, &dpy, 4); }
        else if (q->cmd == 6) b[0x818 + 0x084] = (h == 0x101 || h == 0x103);   /* handles 1 and 3 are connected */
        else abort();
    } else {
        abort();
    }
    return 0;
}

int main(void) {
    for (active_encoder = 0; active_encoder < 2; active_encoder++) {
        struct smoke_result result = {0};
        assert(check_resources_and_connector(-1, &result, NULL));
        assert(result.resources && result.connector && result.count_modes == 80);
        assert(result.first_connector_id == 55 && result.first_crtc_id == 79);
        assert(result.first_mode.hdisplay == 1920);
        atomic_plane = 0;
        (void)check_atomic_modeset_vblank(-1, &result);
        assert(atomic_plane == 33);
    }
    /* connector filter: matching name selects 55, a non-matching name selects nothing */
    {
        struct smoke_result named = {0}, other = {0};
        grow_modes = 1;
        assert(check_resources_and_connector(-1, &named, "DP-1") && named.first_connector_id == 55);
        assert(!strcmp(named.connector_name, "DP-1"));
        grow_modes = 1;
        assert(!check_resources_and_connector(-1, &other, "HDMI-A-1") && !other.connector);
    }
    /* both ports connected as DisplayPort (type IDs 1 and 2, connectors 23 and 55): the name decides, not the order */
    {
        struct smoke_result first = {0}, dp1 = {0}, dp2 = {0}, dp3 = {0};
        both_connected = 1;
        grow_modes = 1;
        assert(check_resources_and_connector(-1, &first, NULL) && first.first_connector_id == 23);
        grow_modes = 1;
        assert(check_resources_and_connector(-1, &dp1, "DP-1") && dp1.first_connector_id == 23 && !strcmp(dp1.connector_name, "DP-1"));
        grow_modes = 1;
        assert(check_resources_and_connector(-1, &dp2, "DP-2") && dp2.first_connector_id == 55 && !strcmp(dp2.connector_name, "DP-2"));
        grow_modes = 1;
        assert(!check_resources_and_connector(-1, &dp3, "DP-3") && !dp3.connector);
        both_connected = 0;
        grow_modes = 1;
    }
    /* NVKMS connector choice: first connected, or exactly the verified display ID of a --connector run */
    assert(nvkms_first_connected_conn(3, 1, 1, 3, 0) == 1);
    assert(nvkms_first_connected_conn(3, 1, 1, 3, 0x103) == 3);
    assert(nvkms_first_connected_conn(3, 1, 1, 3, 0x102) == 0);   /* that display is not connected */
    assert(nvkms_first_connected_conn(3, 1, 1, 3, 0x999) == 0);   /* no such display: never another connector */
    /* permission target: only an ID resolved from DRM, never a literal fallback */
    {
        struct smoke_result d = {0};
        d.dpy_id = 0x10;
        assert(permission_dpy_id(&d, 0, NULL) == 0x10);      /* unfiltered, no route: first resolvable connector */
        assert(permission_dpy_id(&d, 1, "") == 0x10);
        assert(permission_dpy_id(&d, 0, "DP-1") == 0);        /* filtered without a verified route */
        assert(permission_dpy_id(&d, 1, "DP-1") == 0);        /* filtered, ID does not round-trip */
        d.dpy_conn_roundtrip = 1;
        assert(permission_dpy_id(&d, 1, "DP-1") == 0x10);
        assert(permission_dpy_id(&d, 0, "DP-1") == 0);
        d.dpy_id = 0;
        assert(permission_dpy_id(&d, 1, NULL) == 0);          /* nothing resolved: skip, no ID 1 */
        assert(check_drm_permissions(-1, "/nonexistent", 0) == 0);
    }
    all_disconnected = 1;
    struct smoke_result empty = {0};
    assert(!check_resources_and_connector(-1, &empty, NULL));
    assert(empty.resources && !empty.connector && empty.first_crtc_id == 41);
}
'''


class DesktopOutputRouteTests(unittest.TestCase):
    def test_selects_connected_encoder_crtc_and_primary_plane(self):
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp) / "probe"
            subprocess.run(["cc", "-Wall", "-Wextra", "-Werror", "-x", "c", "-", "-o", probe],
                           input=FIXTURE, text=True, cwd=ROOT, check=True)
            subprocess.run([probe], cwd=tmp, check=True)


if __name__ == "__main__":
    unittest.main()
