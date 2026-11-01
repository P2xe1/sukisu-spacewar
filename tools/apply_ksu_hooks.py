#!/usr/bin/env python3
"""按 SukiSU 官方文档给内核打手工 hook（builtin 分支，非 GKI 5.4 必需）。

文档依据：
  https://sukisu.org/guide/how-to-integrate  （builtin branch：不注册 kprobe，手工调用 hook 入口）
  https://github.com/tiann/kernelsu/blob/main/website/docs/guide/how-to-integrate-for-non-gki.md
  hook 签名取自 builtin/kernel/feature/sucompat.h（非 SUSFS 路径，故此处要求 CONFIG_KSU_SUSFS=n）

插入点（已在 PixelOS-Devices/android_kernel_nothing_sm7325 @2d57aeab5000 上核对）：
  fs/exec.c  static int do_execveat_common(...)            -> ksu_handle_execveat_sucompat
  fs/open.c  SYSCALL_DEFINE3(faccessat, ...)               -> ksu_handle_faccessat
  fs/stat.c  SYSCALL_DEFINE4(newfstatat, ...)              -> ksu_handle_stat

用法: python3 tools/apply_ksu_hooks.py <kernel_tree>
退出码 0 = 三处全部插入；非 0 = 有锚点不匹配（宁可早失败，不要白编 37 分钟）
"""
import pathlib
import sys

EXEC_HOOK = """#ifdef CONFIG_KSU
\textern int ksu_handle_execveat_sucompat(int *fd, struct filename **filename_ptr,
\t\t\t\t\t\tvoid *argv, void *envp, int *flags);
\tksu_handle_execveat_sucompat(&fd, &filename, &argv, &envp, &flags);
#endif

"""

OPEN_HOOK = """#ifdef CONFIG_KSU
\textern int ksu_handle_faccessat(int *dfd, const char __user **filename_user,
\t\t\t\t\tint *mode, int *__unused_flags);
\tksu_handle_faccessat(&dfd, &filename, &mode, NULL);
#endif

"""

STAT_HOOK = """#ifdef CONFIG_KSU
\textern int ksu_handle_stat(int *dfd, const char __user **filename_user, int *flags);
\tksu_handle_stat(&dfd, &filename, &flag);
#endif

"""

# (相对路径, 函数标记, 函数内锚点, 钩子)   —— 先定位函数，再在函数体内找锚点，
# 因为 fs/stat.c 里 "\tint error;\n\n\terror = vfs_fstatat(...)" 这种片段会被多个 fstatat 变体复用。
PATCHES = [
    ("fs/exec.c",
     "static int do_execveat_common(",
     "\treturn __do_execve_file(fd, filename, argv, envp, flags, NULL);\n",
     EXEC_HOOK),
    ("fs/open.c",
     "SYSCALL_DEFINE3(faccessat,",
     "\treturn do_faccessat(dfd, filename, mode);\n",
     OPEN_HOOK),
    ("fs/stat.c",
     "SYSCALL_DEFINE4(newfstatat, int, dfd, const char __user *, filename,\n\t\tstruct stat __user *, statbuf, int, flag)\n{\n",
     "\terror = vfs_fstatat(dfd, filename, &stat, flag);\n",
     STAT_HOOK),
]

SYMBOLS = {
    "fs/exec.c": "ksu_handle_execveat_sucompat",
    "fs/open.c": "ksu_handle_faccessat",
    "fs/stat.c": "ksu_handle_stat",
}


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    root = pathlib.Path(sys.argv[1])
    if not (root / "fs" / "exec.c").is_file():
        print(f"FAIL: {root} 看起来不是内核源码树")
        return 2

    rc = 0
    for rel, func_marker, anchor, block in PATCHES:
        p = root / rel
        src = p.read_text(encoding="utf-8", errors="surrogateescape")

        if src.count(func_marker) != 1:
            print(f"FAIL {rel}: 函数标记 {func_marker!r} 出现 {src.count(func_marker)} 次（期望 1）")
            rc = 1
            continue

        fstart = src.index(func_marker)
        idx = src.find(anchor, fstart)
        if idx < 0:
            print(f"FAIL {rel}: 在 {func_marker!r} 之后找不到锚点 {anchor.strip()!r}")
            rc = 1
            continue

        # 锚点必须落在本函数体内：从函数结尾闭括号之前找，避免跨进下一个 fstatat 变体
        # 做法：取 fstart 之后第一处锚点，然后确认 fstart..idx 之间没有出现新的函数定义
        if idx < fstart + len(func_marker):
            print(f"FAIL {rel}: 插入点在函数定义之前（锚点与函数标记重叠）")
            rc = 1
            continue
        seg = src[fstart:idx]
        tail = seg[len(func_marker):]
        if ("SYSCALL_DEFINE" in tail) or ("\nstatic " in tail) or ("\nint " in tail):
            print(f"FAIL {rel}: 锚点跨入了下一个函数，停止")
            rc = 1
            continue

        p.write_text(src[:idx] + block + src[idx:], encoding="utf-8", errors="surrogateescape")
        print(f"OK   {rel}: 已在 {func_marker} 内插入 hook")

    if rc:
        return rc

    for rel, sym in SYMBOLS.items():
        if sym not in (root / rel).read_text(encoding="utf-8", errors="surrogateescape"):
            print(f"FAIL {rel}: 插入后仍找不到 {sym}")
            return 1

    print("ALL MANUAL HOOKS APPLIED (execveat / faccessat / newfstatat)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
