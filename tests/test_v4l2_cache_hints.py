#!/usr/bin/env python3
"""
Userspace V4L2 test for meson-vdec cacheable CAPTURE buffers:
1. Checks V4L2_BUF_CAP_SUPPORTS_MMAP_CACHE_HINTS and V4L2_MEMORY_FLAG_NON_COHERENT
   via VIDIOC_REQBUFS(count=0) on CAPTURE_MPLANE and OUTPUT_MPLANE.
2. Allocates 2 CAPTURE_MPLANE MMAP buffers (1280x720 NM12), queries & mmaps them,
   and benchmarks CPU readback speed (to distinguish cached vs uncached DMA).
"""
import fcntl
import mmap
import os
import struct
import sys
import time


def _IOC(dir_, type_, nr, size):
    return (dir_ << 30) | (size << 16) | (ord(type_) << 8) | nr


def _IOWR(t, n, s):
    return _IOC(3, t, n, s)


V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE = 9
V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE = 10
V4L2_MEMORY_MMAP = 1
V4L2_MEMORY_FLAG_NON_COHERENT = 1 << 0
V4L2_BUF_CAP_SUPPORTS_MMAP_CACHE_HINTS = 1 << 6

VIDIOC_S_FMT = _IOWR('V', 5, 208)
VIDIOC_REQBUFS = _IOWR('V', 8, 20)
VIDIOC_QUERYBUF = _IOWR('V', 9, 88)


def reqbufs(fd, buf_type, memory, count, flags):
    buf = bytearray(20)
    struct.pack_into('IIIIB3x', buf, 0, count, buf_type, memory, 0, flags)
    fcntl.ioctl(fd, VIDIOC_REQBUFS, buf)
    cnt, tp, mem, caps, out_flags = struct.unpack_from('IIIIB3x', buf, 0)
    return cnt, caps, out_flags


def main():
    dev = sys.argv[1] if len(sys.argv) > 1 else '/dev/video0'
    fd = os.open(dev, os.O_RDWR)
    try:
        # 1. Capability & flag retention check (count=0)
        for btype, name in [
            (V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE, 'CAPTURE_MPLANE'),
            (V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE, 'OUTPUT_MPLANE'),
        ]:
            _, caps, flags = reqbufs(fd, btype, V4L2_MEMORY_MMAP, 0, V4L2_MEMORY_FLAG_NON_COHERENT)
            has_hints = bool(caps & V4L2_BUF_CAP_SUPPORTS_MMAP_CACHE_HINTS)
            kept_nc = bool(flags & V4L2_MEMORY_FLAG_NON_COHERENT)
            print(f"{name} (count=0, req NON_COHERENT): caps=0x{caps:08x} "
                  f"SUPPORTS_MMAP_CACHE_HINTS={has_hints} returned_NON_COHERENT={kept_nc}")

        # 2. Set OUTPUT 1280x720 H264 so CAPTURE format is 1280x720 NM12
        fmt = bytearray(208)
        struct.pack_into('I4xII4s', fmt, 0, V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE, 1280, 720, b'H264')
        fcntl.ioctl(fd, VIDIOC_S_FMT, fmt)

        # 3. Allocate 2 CAPTURE_MPLANE MMAP buffers WITHOUT passing NON_COHERENT
        #    (simulating stock FFmpeg h264_v4l2m2m)
        cnt, caps, flags = reqbufs(fd, V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE, V4L2_MEMORY_MMAP, 2, 0)
        print(f"CAPTURE_MPLANE (count={cnt}, req flags=0): caps=0x{caps:08x} "
              f"forced_NON_COHERENT={bool(flags & V4L2_MEMORY_FLAG_NON_COHERENT)}")

        # 4. QUERYBUF + mmap + CPU readback benchmark
        import ctypes
        class V4L2Plane(ctypes.Structure):
            _fields_ = [
                ('bytesused', ctypes.c_uint32),
                ('length', ctypes.c_uint32),
                ('mem_offset', ctypes.c_uint32),
                ('m_pad', ctypes.c_uint32),
                ('data_offset', ctypes.c_uint32),
                ('reserved', ctypes.c_uint32 * 11),
            ]

        class V4L2Buffer(ctypes.Structure):
            _fields_ = [
                ('index', ctypes.c_uint32),
                ('type', ctypes.c_uint32),
                ('bytesused', ctypes.c_uint32),
                ('flags', ctypes.c_uint32),
                ('field', ctypes.c_uint32),
                ('timestamp_sec', ctypes.c_int64),
                ('timestamp_usec', ctypes.c_int64),
                ('timecode', ctypes.c_ubyte * 16),
                ('sequence', ctypes.c_uint32),
                ('memory', ctypes.c_uint32),
                ('planes_ptr', ctypes.c_uint64),
                ('length', ctypes.c_uint32),
                ('reserved2', ctypes.c_uint32),
                ('request_fd', ctypes.c_int32),
            ]

        pl = (V4L2Plane * 2)()
        vb = V4L2Buffer()
        vb.index = 0
        vb.type = V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE
        vb.memory = V4L2_MEMORY_MMAP
        vb.planes_ptr = ctypes.addressof(pl)
        vb.length = 2
        fcntl.ioctl(fd, VIDIOC_QUERYBUF, vb)

        total_bytes = pl[0].length + pl[1].length
        m0 = mmap.mmap(fd, pl[0].length, mmap.MAP_SHARED, mmap.PROT_READ, offset=pl[0].mem_offset)
        m1 = mmap.mmap(fd, pl[1].length, mmap.MAP_SHARED, mmap.PROT_READ, offset=pl[1].mem_offset)
        try:
            # Warmup + 50 sequential readbacks to RAM
            _ = bytes(m0) + bytes(m1)
            t0 = time.monotonic_ns()
            iters = 50
            for _ in range(iters):
                b0 = bytes(m0)
                b1 = bytes(m1)
            dt_ms = (time.monotonic_ns() - t0) / 1e6
            per_frame_ms = dt_ms / iters
            mb_s = (total_bytes * iters / (1024 * 1024)) / (dt_ms / 1000.0)
            print(f"CPU readback ({total_bytes} B/frame): {per_frame_ms:.2f} ms/frame ({mb_s:.1f} MB/s)")
        finally:
            m0.close()
            m1.close()
            reqbufs(fd, V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE, V4L2_MEMORY_MMAP, 0, 0)
    finally:
        os.close(fd)


if __name__ == '__main__':
    main()
