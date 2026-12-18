import ctypes as ct
import errno


def restrict():
    lib = ct.CDLL("libseccomp.so.2")
    lib.seccomp_init.restype = ct.c_void_p
    ctx = ct.c_void_p(lib.seccomp_init(0x50000 | errno.EPERM))
    if not ctx.value:
        raise RuntimeError("seccomp init")
    for (
        name
    ) in "read write close fstat lseek brk mmap munmap mremap mprotect madvise futex clock_gettime rt_sigreturn rt_sigaction rt_sigprocmask exit exit_group getpid gettid sigaltstack".split():
        nr = lib.seccomp_syscall_resolve_name(name.encode())
        if nr >= 0 and lib.seccomp_rule_add(ctx, 0x7FFF0000, nr, 0):
            raise RuntimeError("seccomp rule")
    if lib.seccomp_load(ctx):
        raise RuntimeError("seccomp load")
    lib.seccomp_release(ctx)
