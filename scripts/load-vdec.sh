#!/usr/bin/env bash
set -u

KO_PATH="/usr/local/lib/domophone/vdec/meson-vdec.ko"
EXPECTED_SHA256="e729dd81dc103f04011be75ba285afef92816550908681b3cbbb9b5c6f4ce054"
EXPECTED_BUILDID="42087c05b3e1247f0fc915f56a65073fc4ec3e15"
ENV_OUT="/run/domophone-vdec.env"

write_env() {
    local val="$1"
    local reason="$2"
    printf 'DOMOPHONE_HW_DECODER_ENABLED=%s\n' "$val" > "${ENV_OUT}.tmp"
    mv -f "${ENV_OUT}.tmp" "${ENV_OUT}"
    echo "domophone-vdec: DOMOPHONE_HW_DECODER_ENABLED=${val} (${reason})"
}

get_loaded_buildid() {
    local note="/sys/module/meson_vdec/notes/.note.gnu.build-id"
    [ -r "$note" ] || return 1
    od -An -tx1 -v "$note" | tr -d ' \n' | tail -c 40
}

if [ ! -f "$KO_PATH" ]; then
    write_env 0 "missing $KO_PATH"
    exit 0
fi

ACTUAL_SHA256="$(sha256sum "$KO_PATH" | awk '{print $1}')"
if [ "$ACTUAL_SHA256" != "$EXPECTED_SHA256" ]; then
    write_env 0 "sha256 mismatch: $ACTUAL_SHA256"
    exit 0
fi

KREL="$(uname -r)"
VERMAGIC="$(modinfo -F vermagic "$KO_PATH" 2>/dev/null || true)"
case "$VERMAGIC" in
    "${KREL} "*) ;;
    *)
        write_env 0 "vermagic mismatch: '$VERMAGIC' vs '$KREL'"
        exit 0
        ;;
esac

LOADED_BUILDID="$(get_loaded_buildid || true)"
if [ "$LOADED_BUILDID" = "$EXPECTED_BUILDID" ]; then
    write_env 1 "patched meson_vdec already loaded (build-id=$LOADED_BUILDID)"
    exit 0
fi

if [ -d /sys/module/meson_vdec ]; then
    REFCNT="$(cat /sys/module/meson_vdec/refcnt 2>/dev/null || echo 99)"
    if [ "$REFCNT" != "0" ]; then
        write_env 0 "stock meson_vdec busy (refcnt=$REFCNT)"
        exit 0
    fi
    if [ -e /dev/video0 ] && command -v fuser >/dev/null 2>&1 && fuser /dev/video0 >/dev/null 2>&1; then
        write_env 0 "/dev/video0 busy"
        exit 0
    fi
    if ! rmmod meson_vdec; then
        write_env 0 "rmmod meson_vdec failed"
        exit 0
    fi
fi

DEPENDS="$(modinfo -F depends "$KO_PATH" 2>/dev/null || true)"
if [ -n "$DEPENDS" ]; then
    IFS=',' read -ra DEP_ARR <<< "$DEPENDS"
    for dep in "${DEP_ARR[@]}"; do
        [ -n "$dep" ] && modprobe "$dep" 2>/dev/null || true
    done
else
    modprobe v4l2-mem2mem 2>/dev/null || true
    modprobe videobuf2-dma-contig 2>/dev/null || true
fi

if ! insmod "$KO_PATH"; then
    modprobe meson_vdec 2>/dev/null || true
    write_env 0 "insmod failed; restored stock if possible"
    exit 0
fi

NEW_BUILDID="$(get_loaded_buildid || true)"
if [ "$NEW_BUILDID" = "$EXPECTED_BUILDID" ]; then
    write_env 1 "patched meson_vdec loaded and verified (build-id=$NEW_BUILDID)"
else
    write_env 0 "post-load build-id mismatch ($NEW_BUILDID)"
fi
exit 0
