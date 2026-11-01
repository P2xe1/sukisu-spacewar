#!/usr/bin/env python3
"""给 SukiSU-Ultra `builtin` 分支补 5.4 兼容（run 41282456542 第 13 步实证的两处编译错误）。

依据：
  * 官方集成页明确"非 GKI 内核高度碎片化，缺乏通用构建方法"，需按目标树实际情况适配。
  * builtin 分支自身已经有大量 `LINUX_VERSION_CODE` / 探测式 compat（见 kernel_compat.h、
    extension/cpu_spoof.c 的 6.18 守卫），本脚本沿用同一套写法，不新造机制。

两处缺陷（b16e899a = builtin 分支 tip，上游暂无后续修复）：
  1. extension/cpu_spoof.c:173  (*curr_cs_ptr)->vdso_clock_mode = ...
     `struct clocksource::vdso_clock_mode` 是 5.5+ 才有的字段，5.4 没有 → 编译失败。
     处理：仅当目标树的 include/linux/clocksource.h 里确实没有该字段时，用版本守卫把
     整个 curr_clocksource 块跳过（vDSO 侧的 clock_mode 已由上面的 vdso_data 分支处理）。
  2. manager/pkg_observer.c:35  susfs_parse_priority_app_strings();
     该符号来自 SUSFS 的**内核侧**集成（include/linux/susfs.h，本机未集成 SUSFS，
     CONFIG_KSU_SUSFS=n），所以既无声明也无定义 → implicit-function-declaration。
     处理：用 `#ifdef CONFIG_KSU_SUSFS` 包住该调用（SUSFS 关掉时这个"刷新 priority
     uid 过滤位图"的动作本来就没有意义）。

用法: python3 tools/patch_ksu_54_compat.py <kernel_root>
      （<kernel_root>/drivers/kernelsu 为 setup.sh 建出的软链）

幂等：已打过补丁的文件会被识别并跳过。
"""
import pathlib
import re
import sys

MARK_CLKSRC = "KSU_54_NO_CLKSRC_VDSO_MODE"
MARK_SUSFS = "KSU_54_SUSFS_OFF_PKG_OBSERVER"
MARK_RULES = "KSU_54_RULES_AFTER_POLICY"

CLKSRC_HEAD_MARKER = "struct clocksource **curr_cs_ptr ="
CLKSRC_ELSE = """#else
                    pr_info("ksu: %s: struct clocksource has no vdso_clock_mode, skip\\n");
#endif
""" % MARK_CLKSRC


def find_block(src: str, head_marker: str):
    """返回 (open_brace_start, close_brace_end)：包含 head_marker 的最内层 {...} 块。"""
    i = src.find(head_marker)
    if i < 0:
        return None
    # 往回找最近的 '{'，再做括号配平（块内字符串里没有引号干扰）
    j = src.rfind("{", 0, i)
    if j < 0:
        return None
    depth = 0
    k = j
    while k < len(src):
        ch = src[k]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                # 回到行首 / 行尾，连同缩进一起包住
                start = src.rfind("\n", 0, j) + 1
                end = src.find("\n", k)
                end = len(src) if end < 0 else end + 1
                return start, end
        k += 1
    return None


def patch_cpu_spoof(root: pathlib.Path, log):
    """返回 (rc, state)：state ∈ patched / already / backport / fail。"""
    p = root / "drivers" / "kernelsu" / "extension" / "cpu_spoof.c"
    if not p.is_file():
        log.append(f"FAIL cpu_spoof.c 不存在: {p}")
        return 1, "fail"
    src = p.read_text(encoding="utf-8", errors="surrogateescape")
    if MARK_CLKSRC in src:
        log.append("SKIP cpu_spoof.c 已打过 5.4 守卫")
        return 0, "already"

    clocksource_h = root / "include" / "linux" / "clocksource.h"
    has_field = clocksource_h.is_file() and "vdso_clock_mode" in clocksource_h.read_text(
        encoding="utf-8", errors="surrogateescape"
    )
    if has_field:
        log.append("SKIP clocksource.h 自带 vdso_clock_mode（vendor 已 backport），无需守卫")
        return 0, "backport"

    span = find_block(src, CLKSRC_HEAD_MARKER)
    if span is None:
        log.append("FAIL cpu_spoof.c 找不到 curr_clocksource 块")
        return 1, "fail"
    start, end = span
    block = src[start:end]
    if "vdso_clock_mode" not in block:
        log.append("FAIL curr_clocksource 块里没有 vdso_clock_mode，锚点不匹配")
        return 1, "fail"

    guarded = (
        f"#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 5, 0)\n"
        f"{block}"
        f"{CLKSRC_ELSE}"
    )
    p.write_text(src[:start] + guarded + src[end:], encoding="utf-8", errors="surrogateescape")
    log.append("OK   cpu_spoof.c: curr_clocksource->vdso_clock_mode 用 >=5.5 守卫跳过")
    return 0, "patched"


def patch_pkg_observer(root: pathlib.Path, log):
    p = root / "drivers" / "kernelsu" / "manager" / "pkg_observer.c"
    if not p.is_file():
        log.append(f"FAIL pkg_observer.c 不存在: {p}")
        return 1
    src = p.read_text(encoding="utf-8", errors="surrogateescape")
    if MARK_SUSFS in src:
        log.append(f"SKIP pkg_observer.c 已打过 SUSFS 守卫")
        return 0

    pat = re.compile(r"(?m)^([ \t]*)susfs_parse_priority_app_strings\(\);[ \t]*$")
    hits = pat.findall(src)
    if len(hits) != 1:
        log.append(f"FAIL pkg_observer.c 里 susfs_parse_priority_app_strings() 出现 {len(hits)} 次（期望 1）")
        return 1
    new, n = pat.subn(
        lambda m: (
            f"{m.group(1)}/* {MARK_SUSFS}: 该函数来自 SUSFS 内核侧集成，CONFIG_KSU_SUSFS=n 时不存在 */\n"
            f"#ifdef CONFIG_KSU_SUSFS\n"
            f"{m.group(1)}susfs_parse_priority_app_strings();\n"
            f"#endif"
        ),
        src,
    )
    if n != 1:
        log.append("FAIL pkg_observer.c 替换失败")
        return 1
    p.write_text(new, encoding="utf-8", errors="surrogateescape")
    log.append("OK   pkg_observer.c: susfs_parse_priority_app_strings() 用 CONFIG_KSU_SUSFS 守卫")
    return 0


def patch_rules_after_policy(root: pathlib.Path, log):
    """5.4 的 SELinux 规则时序修复（workqueue 版）。

    真机证据链（pstore + ignore_loglevel）：
      [1.285] KernelSU: apply_kernelsu_rules: type: policy_rwlock     <- init second_stage
      [1.311] selinux: Loaded file context from: ...                  <- 策略更晚才 load
      [3.436] KernelSU: on_post_fs_data!                              <- ksud 已在跑
      [40.67] KernelSU: do_execveat_common su->sh!
      [40.67] avc: denied { use } scontext=u:r:su:s0 tcontext=u:r:adbd:s0 tclass=fd permissive=0
    5.4 走 stop_machine + 全局 policydb，apply 时 policydb 还是空的 → 规则全打空。

    ⚠️ 第一版直接在 execve 路径里同步再调 apply_kernelsu_rules()，run 41288183918 刷入后
       设备没进 Android（ABL 退回 fastboot）——因为 5.4 路径里有 stop_machine()，在 exec 上下文
       里同步调用会卡死。改成 workqueue：zygote exec 时 schedule 一次，内核线程里再 apply。
    """
    p = root / "drivers" / "kernelsu" / "runtime" / "ksud.c"
    if not p.is_file():
        log.append(f"FAIL runtime/ksud.c 不存在: {p}")
        return 1
    src = p.read_text(encoding="utf-8", errors="surrogateescape")
    if MARK_RULES in src:
        log.append("SKIP runtime/ksud.c 已打过规则时序补丁")
        return 0

    helper = (
        "/* {m}: 5.4 的 apply_kernelsu_rules() 内含 stop_machine()，不能在 execve 路径同步调用\n"
        " * （否则卡死启动）。改为投递 workqueue，待 zygote 起来、SELinux 策略 load 完再 apply。\n"
        " * 依据：init second_stage 时 policydb 仍为空，规则会全部打在空表上。 */\n"
        "#if LINUX_VERSION_CODE < KERNEL_VERSION(5, 10, 0)\n"
        "#include <linux/workqueue.h>\n"
        "static void ksu_54_rules_work_fn(struct work_struct *w) {{ (void)w; apply_kernelsu_rules(); }}\n"
        "static DECLARE_WORK(ksu_54_rules_work, ksu_54_rules_work_fn);\n"
        "static void ksu_54_schedule_rules_apply(void)\n"
        "{{\n"
        "    static bool ksu_54_queued;\n"
        "    if (!ksu_54_queued) {{\n"
        "        ksu_54_queued = true;\n"
        "        schedule_work(&ksu_54_rules_work);\n"
        "    }}\n"
        "}}\n"
        "#endif\n"
    ).format(m=MARK_RULES)

    # 1) ksud.c 自己不带 #include（靠 ksu_main.c 的 Unity Build 前缀），
    #    所以 helper 直接放文件最前面；此时 selinux.h 等声明已在同一 TU 里可见。
    src = helper + "\n" + src

    # 2) 每处 on_post_fs_data() 之前换成 schedule
    pat = re.compile(r"(?m)^([ \t]*)on_post_fs_data\(\);[ \t]*$")
    hits = pat.findall(src)
    if not hits:
        log.append("FAIL runtime/ksud.c 找不到 on_post_fs_data(); 锚点")
        return 1
    block = (
        "{ind}#if LINUX_VERSION_CODE < KERNEL_VERSION(5, 10, 0)\n"
        "{ind}ksu_54_schedule_rules_apply();\n"
        "{ind}#endif\n"
        "{ind}on_post_fs_data();"
    )
    src, n = pat.subn(lambda m: block.format(ind=m.group(1)), src)
    if n == 0:
        log.append("FAIL runtime/ksud.c 规则时序补丁未写入")
        return 1
    p.write_text(src, encoding="utf-8", errors="surrogateescape")
    log.append(f"OK   runtime/ksud.c: workqueue 版规则补丁（{n} 处 on_post_fs_data 前 schedule）")
    return 0

def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    root = pathlib.Path(sys.argv[1]).resolve()
    if not (root / "drivers" / "kernelsu" / "ksu_main.c").is_file():
        print(f"FAIL: {root} 下没有 drivers/kernelsu/ksu_main.c（SukiSU 未集成？）")
        return 2

    log = []
    rc = 0
    rc_clk, state_clk = patch_cpu_spoof(root, log)
    rc |= rc_clk
    rc |= patch_pkg_observer(root, log)
    rc |= patch_rules_after_policy(root, log)
    for line in log:
        print(line)
    if rc:
        return rc

    # 收尾断言：打过的两处必须带标记；backport 情形（vendor 自带字段）不要求标记
    cpu = (root / "drivers" / "kernelsu" / "extension" / "cpu_spoof.c").read_text(
        encoding="utf-8", errors="surrogateescape")
    obs = (root / "drivers" / "kernelsu" / "manager" / "pkg_observer.c").read_text(
        encoding="utf-8", errors="surrogateescape")
    if state_clk == "patched" and MARK_CLKSRC not in cpu:
        print("FAIL: cpu_spoof.c 已打补丁但缺标记")
        return 1
    if "susfs_parse_priority_app_strings" in obs and MARK_SUSFS not in obs:
        print("FAIL: pkg_observer.c 的 SUSFS 调用仍是裸的")
        return 1
    ksud = (root / "drivers" / "kernelsu" / "runtime" / "ksud.c").read_text(
        encoding="utf-8", errors="surrogateescape")
    if "on_post_fs_data" in ksud and MARK_RULES not in ksud:
        print("FAIL: runtime/ksud.c 的规则时序补丁缺失")
        return 1
    print("PATCHED: 5.4 compat ok (clocksource vdso_clock_mode / susfs-off pkg_observer / rules-after-policy)")
    return 0


if __name__ == "__main__":
    sys.exit(main())



