#!/usr/bin/env python3
"""修 boot 链：让 ksud 的 post-fs-data 一定被执行（真机实证 init.rc 注入没生效）。

真机证据（run 41297910790 的内核，2026-11-01 23:39 boot）：
  [1.374] KernelSU: /system/bin/init second_stage executed
  [1.428] KernelSU: read init.rc, comm: init, rc_count: 355      <- ksu_install_rc_hook 打到了
  ...没有任何 read_proxy / read_iter_proxy / append 日志
  ...init 日志里 "post-fs-data" 出现 0 次，也没有 exec .../ksud 的 service
  => 追加的 KERNEL_SU_RC 从未进入 init 的 parser，因此：
     ksud post-fs-data 没跑 -> /data/adb/modules 不合并 -> Zygisk Next 不启动 -> LSPosed 未激活
     同时 SELinux 侧 rule 只在 second_stage 生效，su 的 shell profile 仍是 u:r:shell:s0

本脚本做三件事（全部可幂等重跑）：
  1) runtime/ksud.c: 在 read_proxy/read_iter_proxy 的关键分支加日志，并在 f_op 替换后打印
     orig_read/orig_read_iter，**用来在下一版内核里定位注入到底断在哪一步**。
  2) runtime/ksud.c: 加"内核兜底拉起 ksud post-fs-data"。
     触发点在 zygote exec（`app_process -Xzygote`），此时 /data 已挂载、SELinux 已 load、
     system_server 还没起；用 call_usermodehelper(UMH_WAIT_PROC) 同步跑，
     只有在内核没观察到 init 执行过 ksud（ksu_init_ksud_seen==false）时才触发，
     因此 init.rc 注入一旦恢复也不会重复跑。
     依据：builtin runtime/ksud.c 里 on_post_fs_data() 就是在这一处被调用；
           Zygisk Next 的 post-fs-data.sh 里 `./bin/zygiskd daemon` 会自行 daemonize 返回，
           不会与 UMH_WAIT_PROC 形成死锁（2026-11-01 19:29 的 znctx 落地时间可证）。
  3) 断言：所有插入点都必须落地，缺一个就 fail（宁可 10 秒失败，不要白等 40 分钟）。

用法: python3 tools/patch_ksu_boot_hooks.py <kernel_root>
      (<kernel_root>/drivers/kernelsu/runtime/ksud.c 必须存在)
"""
import pathlib
import re
import sys

MARK_UMH = "KSU_BOOT54_UMH"
MARK_LOG = "KSU_BOOT54_RCLOG"
MARK_FLAG = "KSU_BOOT54_SEEN"

INCLUDE_BLOCK = f"""/* {MARK_UMH}: call_usermodehelper() */
#include <linux/kmod.h>

static bool ksu_init_ksud_seen = false; /* {MARK_FLAG}: init 是否已经执行过 ksud */

"""

UMH_BLOCK = f"""{{ /* {MARK_UMH}: init.rc 注入没生效时的兜底，详见 tools/patch_ksu_boot_hooks.py */
                static char *ksu_pfsd_argv[] = {{ (char *)KSUD_PATH, (char *)"post-fs-data", NULL }};
                static char *ksu_pfsd_envp[] = {{ (char *)"HOME=/", (char *)"PATH=/sbin:/system/sbin:/system/bin:/system/xbin", NULL }};
                int ksu_umh_rc;
                ksu_init_ksud_seen = true;
                pr_info("{MARK_UMH}: init never exec'd ksud, spawning post-fs-data from kernel\\n");
                ksu_umh_rc = call_usermodehelper(ksu_pfsd_argv[0], ksu_pfsd_argv, ksu_pfsd_envp, UMH_WAIT_PROC);
                pr_info("{MARK_UMH}: ksud post-fs-data umh rc=%d\\n", ksu_umh_rc);
            }}
"""


def patch_include(src: str, log) -> str:
    if MARK_UMH in src:
        log.append("SKIP include/flag 已存在")
        return src
    anchor = "bool ksu_boot_completed __read_mostly = false;\n"
    if src.count(anchor) != 1:
        log.append(f"FAIL 找不到唯一锚点 {anchor.strip()!r}（出现 {src.count(anchor)} 次）")
        return None
    return src.replace(anchor, anchor + "\n" + INCLUDE_BLOCK, 1)


def patch_seen_flag(src: str, log) -> str:
    """init 执行 ksud 时置位 ksu_init_ksud_seen（两个分支都覆盖）。"""
    if f"{MARK_FLAG}_SET" in src:
        log.append("SKIP seen-flag 已打")
        return src
    pat = re.compile(r"(?m)^([ \t]*)escape_to_root_for_init\(\);$")
    hits = len(pat.findall(src))
    if hits == 0:
        log.append("FAIL 找不到 escape_to_root_for_init(); 调用点")
        return None
    src = pat.sub(
        lambda m: f"{m.group(1)}ksu_init_ksud_seen = true; /* {MARK_FLAG}_SET */\n"
                  f"{m.group(1)}escape_to_root_for_init();",
        src,
    )
    log.append(f"OK   escape_to_root_for_init() 前插入 seen 置位（{hits} 处）")
    return src


def patch_umh(src: str, log) -> str:
    """zygote exec 处：没观察到 init 跑过 ksud 就由内核同步拉起。"""
    if f"{MARK_UMH}:" in src.replace(INCLUDE_BLOCK, ""):
        log.append("SKIP umh 兜底已打")
        return src
    pat = re.compile(r"(?m)^([ \t]*)on_post_fs_data\(\);$")
    hits = len(pat.findall(src))
    if hits == 0:
        log.append("FAIL 找不到 on_post_fs_data(); 调用点")
        return None

    def repl(m):
        indent = m.group(1)
        block = UMH_BLOCK.replace("\n                ", "\n" + indent + "    ")
        block = block.replace("\n            }", "\n" + indent + "    }")
        # 首行缩进
        block = indent + block
        return f"{indent}if (unlikely(!ksu_init_ksud_seen)) {block}\n{indent}on_post_fs_data();"

    src = pat.sub(repl, src)
    log.append(f"OK   on_post_fs_data() 前插入 umh 兜底（{hits} 处）")
    return src


def patch_rclog(src: str, log) -> str:
    """f_op 替换后打印 orig_read/orig_read_iter，并在两个 proxy 入口打点。"""
    if MARK_LOG in src:
        log.append("SKIP rc 注入日志已打")
        return src

    anchor = "    // replace the file_operations\n    file->f_op = &fops_proxy;\n"
    if src.count(anchor) != 1:
        log.append(f"FAIL 找不到 f_op 替换锚点（{src.count(anchor)} 次）")
        return None
    src = src.replace(
        anchor,
        anchor
        + f'    pr_info("{MARK_LOG}: installed, orig_read=%pS orig_read_iter=%pS rc_len=%zu\\n",\n'
        + f'            orig_read, orig_read_iter, ksu_rc_len);\n',
        1,
    )

    a2 = "static ssize_t read_proxy(struct file *file, char __user *buf, size_t count, loff_t *pos)\n{\n"
    if src.count(a2) != 1:
        log.append("FAIL 找不到 read_proxy 定义")
        return None
    src = src.replace(
        a2, a2 + f'    pr_info("{MARK_LOG}: read_proxy enter pos=%ld\\n", (long)ksu_rc_pos);\n', 1
    )

    a3 = "static ssize_t read_iter_proxy(struct kiocb *iocb, struct iov_iter *to)\n{\n"
    if src.count(a3) != 1:
        log.append("FAIL 找不到 read_iter_proxy 定义")
        return None
    src = src.replace(
        a3, a3 + f'    pr_info("{MARK_LOG}: read_iter_proxy enter pos=%ld\\n", (long)ksu_rc_pos);\n', 1
    )

    log.append("OK   rc 注入日志已插入（install / read_proxy / read_iter_proxy）")
    return src


NO_UMH = "--no-umh" in sys.argv


def main() -> int:
    argv = [a for a in sys.argv if a != "--no-umh"]
    if len(argv) < 2:
        print(__doc__)
        return 2
    root = pathlib.Path(argv[1]).resolve()
    p = root / "drivers" / "kernelsu" / "runtime" / "ksud.c"
    if not p.is_file():
        print(f"FAIL 找不到 {p}（SukiSU 未集成？）")
        return 2

    src = p.read_text(encoding="utf-8", errors="surrogateescape")
    log = []
    steps = [patch_include, patch_seen_flag, patch_rclog]
    if not NO_UMH:
        steps.insert(2, patch_umh)
    for fn in steps:
        src = fn(src, log)
        if src is None:
            for line in log:
                print(line)
            return 1
    p.write_text(src, encoding="utf-8", errors="surrogateescape")
    for line in log:
        print(line)

    # 收尾断言
    txt = p.read_text(encoding="utf-8", errors="surrogateescape")
    need_list = [
        f"{MARK_UMH}: call_usermodehelper()",
        f"{MARK_FLAG}_SET",
        f"{MARK_LOG}: installed",
        f"{MARK_LOG}: read_iter_proxy enter",
    ]
    if NO_UMH:
        need_list = [n for n in need_list if "init never exec" not in n]
    for need in need_list:
        if need not in txt:
            print(f"FAIL 断言缺 {need!r}")
            return 1
    if not NO_UMH and txt.count("call_usermodehelper(") < 2:
        print("FAIL call_usermodehelper 调用缺失")
        return 1
    print("PATCHED: boot chain hardening ok (seen-flag / umh fallback / rc-injection logs)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
