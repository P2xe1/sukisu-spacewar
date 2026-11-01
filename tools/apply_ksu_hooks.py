#!/usr/bin/env python3
"""SukiSU-Ultra builtin 分支在 5.4 上的手工 hook（非 GKI 必需）。

签名全部取自 builtin 分支源码（逐条核对）：
  feature/sucompat.c : int ksu_handle_execveat(int *fd, struct filename **filename_ptr, void *argv, void *envp, int *flags)
                       —— 内部先 ksu_handle_execveat_ksud()（SELinux 规则/setup_ksu_cred/on_post_fs_data/adb root）再转 sucompat；
                          只调 _sucompat 会"能开机但 su/管理器不可用"。
  feature/sucompat.h : ksu_handle_faccessat(int *dfd, const char __user **filename_user, int *mode, int *flags)   [SUSFS=n]
                       ksu_handle_stat(int *dfd, const char __user **filename_user, int *flags)
  runtime/ksud.c     : ksu_handle_vfs_read(struct file **, char __user **, size_t *, loff_t **)  + extern bool ksu_vfs_read_hook
                       ksu_handle_sys_read(unsigned int fd, char __user **buf_ptr, size_t *count_ptr)
  supercall/supercall.c : ksu_handle_sys_reboot(int magic1, int magic2, unsigned int cmd, void __user **arg)

插入点均在本树 PixelOS-Devices/android_kernel_nothing_sm7325@2d57aeab5000 上核实：
  fs/exec.c        do_execveat_common()           -> ksu_handle_execveat
  fs/open.c        do_faccessat()                 -> ksu_handle_faccessat  (覆盖 faccessat + access)
  fs/stat.c        vfs_statx()                    -> ksu_handle_stat       (覆盖全部 stat 变体)
  fs/read_write.c  vfs_read()                     -> ksu_handle_vfs_read
  fs/read_write.c  SYSCALL_DEFINE3(read)          -> ksu_handle_sys_read   (init.rc 注入)
  kernel/reboot.c  SYSCALL_DEFINE4(reboot)        -> ksu_handle_sys_reboot (supercall / Manager 识别)

注意：本树 fs/stat.c 里没有 int vfs_fstat( 的定义（只有调用点），故不做 vfs_fstat hook；
      ksud 启动走 preinit 路径（本构建已能编出 preinit/preinit.o + runner.elf）。

用法: python3 tools/apply_ksu_hooks.py <kernel_tree>
"""
import pathlib
import sys

EXEC_HOOK = """#ifdef CONFIG_KSU
\textern int ksu_handle_execveat(int *fd, struct filename **filename_ptr,
\t\t\t\t\tvoid *argv, void *envp, int *flags);
\tksu_handle_execveat(&fd, &filename, &argv, &envp, &flags);
#endif

"""

FACCESSAT_HOOK = """#ifdef CONFIG_KSU
\textern int ksu_handle_faccessat(int *dfd, const char __user **filename_user,
\t\t\t\t\tint *mode, int *__unused_flags);
\tksu_handle_faccessat(&dfd, &filename, &mode, NULL);
#endif

"""

STAT_HOOK = """#ifdef CONFIG_KSU
\textern int ksu_handle_stat(int *dfd, const char __user **filename_user, int *flags);
\tksu_handle_stat(&dfd, &filename, &flags);
#endif

"""

VFS_READ_HOOK = """#ifdef CONFIG_KSU
\textern bool ksu_vfs_read_hook;
\textern int ksu_handle_vfs_read(struct file **file_ptr, char __user **buf_ptr,
\t\t\t\t\tsize_t *count_ptr, loff_t **pos);
\tif (unlikely(ksu_vfs_read_hook))
\t\tksu_handle_vfs_read(&file, &buf, &count, &pos);
#endif

"""

SYS_READ_HOOK = """#ifdef CONFIG_KSU
\textern int ksu_handle_sys_read(unsigned int fd, char __user **buf_ptr, size_t *count_ptr);
\tksu_handle_sys_read(fd, &buf, &count);
#endif

"""

REBOOT_HOOK = """#ifdef CONFIG_KSU
\textern int ksu_handle_sys_reboot(int magic1, int magic2, unsigned int cmd, void __user **arg);
\tksu_handle_sys_reboot(magic1, magic2, cmd, &arg);
#endif

"""

# init.rc 注入的第二半：ksu_handle_vfs_fstat 把 init.rc 的 st_size 加上 ksu_rc_len，
# 否则 init 按 fstat 得到的长度读完就停，永远不会读到 EOF，也就永远拿不到追加的那 355 字节。
# 本树（sm7325 5.4）没有 int vfs_fstat( 的定义，fstat 全部走 vfs_statx_fd()：
#   fs/stat.c: SYSCALL_DEFINE2(newfstat) -> vfs_fstat -> vfs_statx_fd()
# 依据：SukiSU-Ultra builtin runtime/ksud.c: ksu_handle_vfs_fstat(int fd, loff_t *kstat_size_ptr)
FSTAT_HOOK = """#ifdef CONFIG_KSU
\textern void ksu_handle_vfs_fstat(int fd, loff_t *kstat_size_ptr);
\tksu_handle_vfs_fstat(fd, &stat->size);
#endif

"""

PATCHES = [
    ("fs/exec.c",
     "static int do_execveat_common(int fd, struct filename *filename,",
     "\treturn __do_execve_file(fd, filename, argv, envp, flags, NULL);\n",
     EXEC_HOOK, "ksu_handle_execveat (含 ksud 链路)"),
    ("fs/open.c",
     "long do_faccessat(int dfd, const char __user *filename, int mode)",
     "\n\tif (mode & ~S_IRWXO)",
     FACCESSAT_HOOK, "ksu_handle_faccessat @ do_faccessat"),
    ("fs/stat.c",
     "int vfs_statx(int dfd, const char __user *filename, int flags,",
     "\n\tif ((flags & ~(AT_SYMLINK_NOFOLLOW",
     STAT_HOOK, "ksu_handle_stat @ vfs_statx"),
    ("fs/stat.c",
     "int vfs_statx_fd(unsigned int fd, struct kstat *stat,",
     "\t\tfdput(f);\n",
     FSTAT_HOOK, "ksu_handle_vfs_fstat @ vfs_statx_fd (init.rc size 注入)"),
    ("fs/read_write.c",
     "ssize_t vfs_read(struct file *file, char __user *buf, size_t count, loff_t *pos)",
     "\n\tif (!(file->f_mode & FMODE_READ))",
     VFS_READ_HOOK, "ksu_handle_vfs_read @ vfs_read"),
    ("fs/read_write.c",
     "SYSCALL_DEFINE3(read, unsigned int, fd, char __user *, buf, size_t, count)",
     "\treturn ksys_read(fd, buf, count);\n",
     SYS_READ_HOOK, "ksu_handle_sys_read @ read syscall"),
    ("kernel/reboot.c",
     "SYSCALL_DEFINE4(reboot, int, magic1, int, magic2, unsigned int, cmd,",
     "\n\t/* We only trust the superuser with rebooting the system. */\n",
     REBOOT_HOOK, "ksu_handle_sys_reboot @ reboot syscall"),
]

SYMBOLS = [
    ("fs/exec.c", "ksu_handle_execveat(&fd"),
    ("fs/open.c", "ksu_handle_faccessat(&dfd"),
    ("fs/stat.c", "ksu_handle_stat(&dfd"),
    ("fs/stat.c", "ksu_handle_vfs_fstat(fd"),
    ("fs/read_write.c", "ksu_handle_vfs_read(&file"),
    ("kernel/reboot.c", "ksu_handle_sys_reboot(magic1"),
]


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    root = pathlib.Path(sys.argv[1])
    if not (root / "fs" / "exec.c").is_file():
        print(f"FAIL: {root} 不是内核源码树")
        return 2

    rc = 0
    for rel, func_marker, anchor, block, note in PATCHES:
        p = root / rel
        src = p.read_text(encoding="utf-8", errors="surrogateescape")
        if src.count(func_marker) != 1:
            print(f"FAIL {rel}: 函数标记出现 {src.count(func_marker)} 次（期望 1）")
            rc = 1
            continue
        fstart = src.index(func_marker)
        idx = src.find(anchor, fstart + len(func_marker))
        if idx < 0:
            print(f"FAIL {rel}: 函数内找不到锚点 {anchor.strip()!r}")
            rc = 1
            continue
        tail = src[fstart + len(func_marker):idx]
        if ("SYSCALL_DEFINE" in tail) or ("\nstatic " in tail) or ("\nlong " in tail) or ("\nssize_t " in tail):
            print(f"FAIL {rel}: 锚点跨入下一个函数")
            rc = 1
            continue
        p.write_text(src[:idx] + block + src[idx:], encoding="utf-8", errors="surrogateescape")
        print(f"OK   {rel}: {note}")

    if rc:
        return rc

    for rel, sym in SYMBOLS:
        if sym not in (root / rel).read_text(encoding="utf-8", errors="surrogateescape"):
            print(f"FAIL {rel}: 插入后仍找不到 {sym}")
            return 1
    print("ALL MANUAL HOOKS APPLIED (execveat/vfs_read/sys_read/reboot/faccessat/stat/vfs_fstat)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
