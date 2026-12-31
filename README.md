# Patched Amlogic `meson-vdec` H.264 Driver (Linux 6.6)

Patched out-of-tree copy of the Linux staging Amlogic Meson V4L2 M2M hardware video decoder driver (`drivers/staging/media/meson/vdec`), verified on **Armbian `6.6.163-ophub` aarch64** (Amlogic S905X3 / SM1 TV boxes) for continuous low-latency H.264 decoding with FFmpeg / OpenCV.

Used as an optional hardware acceleration backend for:
- https://github.com/Backwardblast/domophone-pakt

## What This Patch Fixes vs Stock Staging `meson-vdec`

1. **H.264 `async_drain` & EOS state machine (`V4L2_DEC_CMD_STOP`):**
   Defers `should_stop` and EOS signaling until queued `OUTPUT` buffers are actually fed through the ESPARSER, preventing premature EOS and dropped tail frames.
2. **`esparser` H.264 backpressure & locking:**
   Adds `esparser_lock` serialization, atomic `esparser_queued_bufs` accounting on error paths, and adaptive H.264 queue-depth backpressure derived from ready `CAPTURE` buffers.
3. **Cacheable `CAPTURE` buffers:**
   Improves CPU readback throughput when copying decoded frames into userspace pipelines (FFmpeg `v4l2m2m` → OpenCV/NumPy).
4. **Safe boot-time loader & fallback:**
   `scripts/load-vdec.sh` + `systemd/domophone-vdec.service` verify SHA-256, `vermagic`, and GNU `build-id` before replacing the stock module, and export `DOMOPHONE_HW_DECODER_ENABLED=0/1` to `/run/domophone-vdec.env`.

See [docs/DIAGNOSTIC_TRACE.md](docs/DIAGNOSTIC_TRACE.md) for the `async_drain` comparison and diagnostic event design.

## Known Hardware Limitation

The Amlogic Meson VDEC hardware decoder in this staging driver is **single-instance**: opening a second concurrent decoding session while `/dev/video0` is busy returns `-EBUSY`. Run only one hardware-accelerated stream per box and use software decoding for additional streams.

## Repository Layout

- `src/` — complete patched `meson-vdec` module source (`*.c`, `*.h`, `Makefile`, `Kconfig`, `TODO`)
- `patches/meson-vdec-final.patch` — unified diff against stock Linux `6.6.163` `drivers/staging/media/meson/vdec`
- `scripts/load-vdec.sh` — verified boot-time module loader (update `EXPECTED_SHA256` and `EXPECTED_BUILDID` after building your own `.ko`)
- `systemd/domophone-vdec.service` — oneshot systemd unit running `load-vdec.sh` before consumers
- `tests/test_v4l2_cache_hints.py` — V4L2 cache-hint / non-coherent buffer check script
- `docs/DIAGNOSTIC_TRACE.md` — diagnostic trace instrumentation notes and `async_drain` analysis

## Build Instructions

### Out-of-tree build against installed kernel headers

```bash
make -C /lib/modules/$(uname -r)/build \
  M=$(pwd)/src \
  CONFIG_VIDEO_MESON_VDEC=m \
  modules
```

### Or apply patch inside a Linux 6.6 source tree

```bash
cd /path/to/linux-6.6/drivers/staging/media/meson/vdec
patch -p1 < /path/to/meson-vdec-h264-patch/patches/meson-vdec-final.patch
```

## Safe Installation with `systemd`

1. Build `src/meson-vdec.ko` for your exact running kernel (`uname -r`).
2. Compute its SHA-256 and GNU `build-id`:
   ```bash
   sha256sum src/meson-vdec.ko
   readelf -n src/meson-vdec.ko | grep "Build ID"
   ```
3. Update `EXPECTED_SHA256` and `EXPECTED_BUILDID` in `scripts/load-vdec.sh`.
4. Install and enable:
   ```bash
   sudo install -d /usr/local/lib/domophone/vdec
   sudo install -m 0644 src/meson-vdec.ko /usr/local/lib/domophone/vdec/meson-vdec.ko
   sudo install -m 0755 scripts/load-vdec.sh /usr/local/lib/domophone/vdec/load-vdec.sh
   sudo install -m 0644 systemd/domophone-vdec.service /etc/systemd/system/domophone-vdec.service
   sudo systemctl daemon-reload
   sudo systemctl enable --now domophone-vdec.service
   cat /run/domophone-vdec.env
   ```

## Attribution & License

- Original `meson-vdec` driver: Maxime Jourdan (`drivers/staging/media/meson/vdec`, Linux kernel).
- `async_drain` design reference: `ray38080289/meson-sm1-codecs`.
- Licensed under **GNU General Public License v2.0** (see [LICENSE](LICENSE)), matching the Linux kernel `SPDX-License-Identifier: GPL-2.0`.
