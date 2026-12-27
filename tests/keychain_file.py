"""keychain_file.py make|lock <path>: makes a keychain of macOS in a file of its own, with the password that comes on its input, or locks it.

It becomes nobody's default, and macOS adds only a keychain with the name login.keychain to the list of those that it searches. The test runs this
where it can't write anything into the person's Library."""

import ctypes
import sys


def main(does: str, path: str) -> int:
    security, keychain = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security"), ctypes.c_void_p()
    security.SecKeychainSetUserInteractionAllowed(ctypes.c_ubyte(0))
    if does == "make":
        password = sys.stdin.buffer.read()
        return security.SecKeychainCreate(path.encode(), ctypes.c_uint32(len(password)), password, ctypes.c_ubyte(0), None, ctypes.byref(keychain))
    return security.SecKeychainOpen(path.encode(), ctypes.byref(keychain)) or security.SecKeychainLock(keychain)


if __name__ == "__main__":
    print(status := main(*sys.argv[1:]))
    sys.exit(status != 0)
