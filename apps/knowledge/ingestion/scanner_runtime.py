"""Minimal Windows AMSI child process for the WP-201 malware scanner."""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes


_AMSI_RESULT_CLEAN = 0
_AMSI_RESULT_NOT_DETECTED = 1
_AMSI_RESULT_DETECTED = 32_768


def _read_bounded(limit: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = sys.stdin.buffer.read(min(1024 * 1024, limit + 1 - total))
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            return b""
        chunks.append(chunk)
    return b"".join(chunks)


def _scan(data: bytes) -> bytes:
    if sys.platform != "win32":
        return b"N"
    if not data:
        return b"E"
    context = ctypes.c_void_p()
    session = ctypes.c_void_p()
    try:
        amsi = ctypes.WinDLL("amsi.dll")
        amsi.AmsiInitialize.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p))
        amsi.AmsiInitialize.restype = ctypes.c_long
        amsi.AmsiOpenSession.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
        amsi.AmsiOpenSession.restype = ctypes.c_long
        amsi.AmsiScanBuffer.argtypes = (
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.ULONG,
            wintypes.LPCWSTR,
            ctypes.c_void_p,
            ctypes.POINTER(wintypes.ULONG),
        )
        amsi.AmsiScanBuffer.restype = ctypes.c_long
        amsi.AmsiCloseSession.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
        amsi.AmsiUninitialize.argtypes = (ctypes.c_void_p,)
        if amsi.AmsiInitialize("TestHubKnowledgeIngestion", ctypes.byref(context)) < 0:
            return b"I"
        if amsi.AmsiOpenSession(context, ctypes.byref(session)) < 0:
            return b"S"
        result = wintypes.ULONG()
        buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
        status = amsi.AmsiScanBuffer(
            context,
            ctypes.cast(buffer, ctypes.c_void_p),
            len(data),
            "artifact",
            session,
            ctypes.byref(result),
        )
        if status < 0:
            return b"F"
        if result.value >= _AMSI_RESULT_DETECTED:
            return b"M"
        if result.value in {_AMSI_RESULT_CLEAN, _AMSI_RESULT_NOT_DETECTED}:
            return b"C"
        return b"B"
    except BaseException:
        return b"X"
    finally:
        if context.value:
            try:
                if session.value:
                    amsi.AmsiCloseSession(context, session)
                amsi.AmsiUninitialize(context)
            except BaseException:
                pass


def _main() -> int:
    if len(sys.argv) != 2:
        sys.stdout.buffer.write(b"U")
        return 0
    try:
        limit = int(sys.argv[1])
    except ValueError:
        limit = 0
    if not 1 <= limit <= 512 * 1024 * 1024:
        sys.stdout.buffer.write(b"U")
        return 0
    sys.stdout.buffer.write(_scan(_read_bounded(limit)))
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
