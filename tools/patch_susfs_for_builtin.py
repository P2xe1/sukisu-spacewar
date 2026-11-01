#!/usr/bin/env python3
"""把 SUSFS v1.5.5 内核侧改造成「可由内核内部调用」并挂上自写的 reboot 分派器。

为什么需要这一步（两条都是真机/源码实证，不是猜）：

A) susfs v1.5.5 的公开 API 全部长这样：
       int susfs_add_sus_path(struct st_susfs_sus_path* __user user_info);
   内部第一句是 copy_from_user(&info, user_info, sizeof(info))。
   而我们要从**内核态**（reboot syscall hook，buf 是我们 kmalloc 的）调用它，
   copy_from_user 会因 access_ok 失败直接 -EFAULT。
   → 把这几处 copy_from_user 换成 memcpy，并去掉签名里的 __user。
     做法是 `memcpy(...); if (0) {`：错误分支变成死代码，花括号结构不变，
     不需要重排 2000 行代码，diff 极小、可审计。

B) builtin 在 CONFIG_KSU_SUSFS=y 时没有 SUSFS_MAGIC 的分派表
   （supercall.c 里只剩 ksu_supercall_reboot_handler 装 fd）。
   → 编入 susfs/dispatch/susfs_dispatch.c，它提供四参数
     ksu_handle_sys_reboot()，与 tools/apply_ksu_hooks.py 在 fs/reboot.c 里
     插入的调用签名完全一致；非 SUSFS 构建下该文件整体 #ifdef 掉，不冲突。

用法: python3 tools/patch_susfs_for_builtin.py <kernel_root> <dispatch_c_path>
"""
import pathlib
import re
import sys

MARK = "KSU_SUSFS_INTERNAL"

# copy_from_user 的三种写法（size 表达式不同）
COPY_PATTERNS = [
    "if (copy_from_user(&info, user_info, sizeof(info))) {",
    "if (copy_from_user(&info, user_info, sizeof(struct st_susfs_uname))) {",
    "if (copy_from_user(&info, user_info, sizeof(struct st_sus_su))) {",
]


def patch_user_ptr(text: str) -> str:
    """去掉公开 API 参数里的 __user 限定（调用方传内核指针）。"""
    return text.replace("* __user user_info", "* user_info")


def patch_copy_from_user(text: str, log: list) -> str:
    total = 0
    for pat in COPY_PATTERNS:
        n = text.count(pat)
        if not n:
            continue
        size_expr = pat[len("if (copy_from_user(&info, user_info, "):-len(")) {")]
        repl = (
            f"/* {MARK}: 内核内部调用，改用 memcpy；错误分支保留但不执行 */\n"
            f"\tmemcpy(&info, user_info, {size_expr});\n"
            f"\tif (0) {{"
        )
        text = text.replace(pat, repl)
        total += n
        log.append(f"OK   susfs.c: {n} 处 {size_expr} 改成 memcpy")
    if not total:
        log.append("FAIL susfs.c 里一处 copy_from_user(&info, user_info, ...) 都没找到")
    return text


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    root = pathlib.Path(sys.argv[1]).resolve()
    dispatch_src = pathlib.Path(sys.argv[2]).resolve()

    susfs_c = root / "fs" / "susfs.c"
    susfs_h = root / "include" / "linux" / "susfs.h"
    ksu_mk = root / "drivers" / "kernelsu" / "Makefile"
    dst_c = root / "drivers" / "kernelsu" / "supercall" / "susfs_dispatch.c"

    for p in (susfs_c, susfs_h, ksu_mk, dispatch_src):
        if not p.is_file():
            print(f"FAIL 找不到 {p}")
            return 2
    if not dst_c.parent.is_dir():
        print(f"FAIL 目录不存在 {dst_c.parent}")
        return 2

    log = []

    # 1) susfs.c / susfs.h：__user → 内核指针
    src = susfs_c.read_text(encoding="utf-8", errors="surrogateescape")
    if MARK in src:
        log.append("SKIP susfs.c 已改造过")
    else:
        src = patch_user_ptr(src)
        src = patch_copy_from_user(src, log)
        if "FAIL" in "".join(log):
            for line in log:
                print(line)
            return 1
        susfs_c.write_text(src, encoding="utf-8", errors="surrogateescape", newline="")
        log.append("OK   susfs.c 已改为内核指针语义")

    hsrc = susfs_h.read_text(encoding="utf-8", errors="surrogateescape")
    if "* __user user_info" in hsrc:
        susfs_h.write_text(patch_user_ptr(hsrc), encoding="utf-8", errors="surrogateescape", newline="")
        log.append("OK   susfs.h 原型去掉 __user")
    else:
        log.append("SKIP susfs.h 无需改动")

    # 2) 编入分派器
    dst_c.write_text(dispatch_src.read_text(encoding="utf-8"), encoding="utf-8", newline="")
    log.append(f"OK   dispatch -> {dst_c.relative_to(root)}")

    mk = ksu_mk.read_text(encoding="utf-8", errors="surrogateescape")
    line = "ksu-y += supercall/susfs_dispatch.o"
    if line in mk:
        log.append("SKIP Makefile 已含 dispatch 对象")
    else:
        if not mk.endswith("\n"):
            mk += "\n"
        mk += line + "\n"
        ksu_mk.write_text(mk, encoding="utf-8", errors="surrogateescape", newline="")
        log.append("OK   Makefile 追加 dispatch 对象")

    for l in log:
        print(l)

    # 3) 收尾断言
    checks = [
        (susfs_c, "memcpy(&info, user_info", "susfs.c 仍有 copy_from_user 语义"),
        (dst_c, "KSU_SUSFS_MAGIC", "dispatch 文件内容异常"),
        (dst_c, "int ksu_handle_sys_reboot", "dispatch 缺少四参数 ksu_handle_sys_reboot"),
        (ksu_mk, "supercall/susfs_dispatch.o", "Makefile 未挂上 dispatch"),
    ]
    for path, needle, why in checks:
        if needle not in path.read_text(encoding="utf-8", errors="surrogateescape"):
            print(f"FAIL {why}（{path}）")
            return 1
    if "copy_from_user(&info, user_info" in susfs_c.read_text(
        encoding="utf-8", errors="surrogateescape"
    ):
        print("FAIL susfs.c 还有 copy_from_user(&info, user_info,...)")
        return 1
    print("PATCHED: susfs internal-call ready + reboot dispatcher wired")
    return 0


if __name__ == "__main__":
    sys.exit(main())
