"""Landlock filesystem policy applied by the single-threaded Firefox launcher."""

from __future__ import annotations

import ctypes
import errno
import os

LANDLOCK_SYSCALL_CREATE_RULESET = 444
LANDLOCK_SYSCALL_ADD_RULE = 445
LANDLOCK_SYSCALL_RESTRICT_SELF = 446
LANDLOCK_CREATE_RULESET_VERSION = 1
LANDLOCK_RULE_PATH_BENEATH = 1
LANDLOCK_ACCESS_FS_EXECUTE = 1 << 0
LANDLOCK_ACCESS_FS_WRITE_FILE = 1 << 1
LANDLOCK_ACCESS_FS_READ_FILE = 1 << 2
LANDLOCK_ACCESS_FS_READ_DIR = 1 << 3
LANDLOCK_ACCESS_FS_REMOVE_DIR = 1 << 4
LANDLOCK_ACCESS_FS_REMOVE_FILE = 1 << 5
LANDLOCK_ACCESS_FS_MAKE_CHAR = 1 << 6
LANDLOCK_ACCESS_FS_MAKE_DIR = 1 << 7
LANDLOCK_ACCESS_FS_MAKE_REG = 1 << 8
LANDLOCK_ACCESS_FS_MAKE_SOCK = 1 << 9
LANDLOCK_ACCESS_FS_MAKE_FIFO = 1 << 10
LANDLOCK_ACCESS_FS_MAKE_BLOCK = 1 << 11
LANDLOCK_ACCESS_FS_MAKE_SYM = 1 << 12
LANDLOCK_ACCESS_FS_REFER = 1 << 13
LANDLOCK_ACCESS_FS_TRUNCATE = 1 << 14
LANDLOCK_ACCESS_FS_IOCTL_DEV = 1 << 15
LANDLOCK_READ_ACCESS = LANDLOCK_ACCESS_FS_EXECUTE | LANDLOCK_ACCESS_FS_READ_FILE | LANDLOCK_ACCESS_FS_READ_DIR


class _LandlockRulesetAttr(ctypes.Structure):
    _fields_ = [("handled_access_fs", ctypes.c_uint64)]


class _LandlockPathBeneathAttr(ctypes.Structure):
    _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32), ("reserved", ctypes.c_uint32)]


def apply_firefox_filesystem_sandbox(profile: str) -> None:
    """Confine Firefox filesystem access to system reads and its lease profile."""
    libc = ctypes.CDLL(None, use_errno=True)
    abi = libc.syscall(LANDLOCK_SYSCALL_CREATE_RULESET, ctypes.c_void_p(), 0, LANDLOCK_CREATE_RULESET_VERSION)
    if abi < 3:
        error = ctypes.get_errno()
        raise OSError(error or errno.ENOSYS, "Landlock ABI 3 or newer is required")

    handled = (1 << 13) - 1
    if abi >= 2:
        handled |= LANDLOCK_ACCESS_FS_REFER
    if abi >= 3:
        handled |= LANDLOCK_ACCESS_FS_TRUNCATE
    if abi >= 5:
        handled |= LANDLOCK_ACCESS_FS_IOCTL_DEV

    ruleset_attr = _LandlockRulesetAttr(handled)
    ruleset_fd = libc.syscall(LANDLOCK_SYSCALL_CREATE_RULESET, ctypes.byref(ruleset_attr), ctypes.sizeof(ruleset_attr), 0)
    if ruleset_fd < 0:
        raise OSError(ctypes.get_errno(), "could not create Landlock ruleset")

    def add_path(path: str, access: int) -> None:
        if not os.path.exists(path):
            return
        path_fd = os.open(path, getattr(os, "O_PATH", os.O_RDONLY) | os.O_CLOEXEC)
        try:
            rule = _LandlockPathBeneathAttr(access, path_fd, 0)
            result = libc.syscall(LANDLOCK_SYSCALL_ADD_RULE, ruleset_fd, LANDLOCK_RULE_PATH_BENEATH, ctypes.byref(rule), 0)
            if result < 0:
                raise OSError(ctypes.get_errno(), "could not add Landlock path rule")
        finally:
            os.close(path_fd)

    try:
        for path in ("/usr", "/lib", "/lib64", "/bin", "/sbin", "/etc", "/opt", "/proc", "/sys"):
            add_path(path, LANDLOCK_READ_ACCESS)
        add_path("/dev", LANDLOCK_ACCESS_FS_EXECUTE)
        for device in ("/dev/null", "/dev/zero", "/dev/random", "/dev/urandom", "/dev/tty"):
            add_path(device, LANDLOCK_ACCESS_FS_READ_FILE | LANDLOCK_ACCESS_FS_WRITE_FILE)
        add_path("/tmp", LANDLOCK_ACCESS_FS_EXECUTE)
        add_path("/tmp/.X11-unix", LANDLOCK_ACCESS_FS_EXECUTE | LANDLOCK_ACCESS_FS_READ_DIR)
        add_path(profile, handled)

        if libc.prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
            raise OSError(ctypes.get_errno(), "could not enable no_new_privs")
        if libc.syscall(LANDLOCK_SYSCALL_RESTRICT_SELF, ruleset_fd, 0) < 0:
            raise OSError(ctypes.get_errno(), "could not enforce Landlock ruleset")
    finally:
        os.close(ruleset_fd)
