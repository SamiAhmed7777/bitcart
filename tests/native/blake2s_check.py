"""Check public BLAKE2s vectors before building the isolated MAZA daemon."""

import ctypes
import hashlib
import sys


def main() -> None:
    library = ctypes.CDLL(sys.argv[1])
    digest = library.blake2s
    digest.argtypes = (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint8, ctypes.c_uint64, ctypes.c_uint8)
    digest.restype = ctypes.c_int
    count = 0
    for length in (0, 1, 31, 32, 63, 64, 65, 127, 128, 129, 255, 256, 1024):
        data = bytes(i % 251 for i in range(length))
        for key in (b"", b"fixture", bytes(range(32))):
            for width in (16, 32):
                output = ctypes.create_string_buffer(width)
                assert digest(output, data, key or None, width, len(data), len(key)) == 0
                assert output.raw == hashlib.blake2s(data, key=key, digest_size=width).digest()
                count += 1
    sys.stdout.write(f"PASS: {count} public BLAKE2s known-answer comparisons\n")


if __name__ == "__main__":
    main()
