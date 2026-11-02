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
    """5.4 SELinux 规则应用时机补丁：在 init 读 init.rc 处再 apply 一次。

    真机 pstore 时间线（ignore_loglevel 重打包后可得）：
      [1.215] init: Opening SELinux policy
      [1.231] SELinux: policy capability ...                       <- security_load_policy 完成
      [1.284] selinux: Loaded file context from ...                <- init 读 file_contexts
      [1.285] KernelSU: apply_kernelsu_rules: type: policy_rwlock  <- 首次 apply
      [1.338] KernelSU: read init.rc, comm: init, rc_count: 355    <- sys_read hook（策略已就绪）
    现象：首次 apply 之后 u:r:su:s0 仍 enforcing（avc ... permissive=0）。
    v1（exec 路径里同步 stop_machine）刷成不可启动；v2（workqueue）有一次进 fastboot 的记录。
    v3 只在 init 读 init.rc 的上下文里补一次（与首次 apply 同类上下文），不引入 stop_machine/workqueue。
    """
    ksud = root / "drivers" / "kernelsu" / "runtime" / "ksud.c"
    if not ksud.is_file():
        log.append("FAIL 找不到 runtime/ksud.c")
        return 1
    src = ksud.read_text(encoding="utf-8", errors="surrogateescape")
    if MARK_RULES in src:
        log.append("SKIP runtime/ksud.c 已打过规则时机补丁")
        return 0

    bs = chr(92)
    anchor = 'pr_info("read init.rc, comm: %s, rc_count: %zu' + bs + 'n", current->comm, ksu_rc_len);'
    if src.count(anchor) != 1:
        log.append("FAIL ksud.c 里 init.rc 锚点出现 %d 次（期望 1）" % src.count(anchor))
        return 1

    lines = [
        anchor,
        "",
        "#if LINUX_VERSION_CODE < KERNEL_VERSION(5, 10, 0)",
        "    /* " + MARK_RULES + ": init 读 init.rc 发生在 security_load_policy() 之后，",
        "     * 这里再应用一次内核侧规则（首次 apply 在 init second_stage exec，未落到生效的 policydb）。 */",
        "    {",
        "        static bool ksu_54_rules_applied;",
        "        if (!ksu_54_rules_applied) {",
        "            ksu_54_rules_applied = true;",
        "            apply_kernelsu_rules();",
        "            cache_sid();",
        "            setup_ksu_cred();",
        "        }",
        "    }",
        "#endif",
    ]
    src = src.replace(anchor, "\n".join(lines), 1)
    ksud.write_text(src, encoding="utf-8", errors="surrogateescape")
    log.append("OK   runtime/ksud.c: 读 init.rc 处补 apply_kernelsu_rules() + cache_sid() + setup_ksu_cred()")
    return 0


def patch_rules_simple_body(root: pathlib.Path, log):
    """把 apply_kernelsu_rules() 的 <5.10 分支换成上游 v0.9.5 的写法（RCU + 直接改 policydb）。

    依据：KernelSU v0.9.5 / SukiSU 上游 rules.c 对非 GKI 内核就是
        rcu_read_lock(); db = &selinux_state.ss->policydb; apply_fn(db); rcu_read_unlock();
    没有 write_lock / set_cpus_allowed_ptr / sched_setscheduler 这一套；
    本树 security/selinux/ss/services.c 也确认活策略就是 selinux_state.ss->policydb。
    本机实测：现有带锁版本 apply 后 u:r:su:s0 仍 enforcing，故回到上游写法。
    同时补上 >=5.10 分支里有的 susfs_set_batch_sid() 调用（上游在 <5.10 分支漏了它）。
    """
    rules = root / "drivers" / "kernelsu" / "selinux" / "rules.c"
    if not rules.is_file():
        log.append("FAIL 找不到 selinux/rules.c")
        return 1
    src = rules.read_text(encoding="utf-8", errors="surrogateescape")
    if "KSU_54_RULES_SIMPLE" in src:
        log.append("SKIP rules.c 已换成上游简化写法")
        return 0

    start = src.find("    cpumask_t old_mask;")
    end_marker = "    reset_avc_cache();\n#endif"
    end = src.find(end_marker)
    if start < 0 or end < 0 or end <= start:
        log.append("FAIL rules.c 找不到 <5.10 分支边界")
        return 1
    body = (
        "    /* KSU_54_RULES_SIMPLE: 与上游 v0.9.5 非 GKI 写法一致，RCU 下直接改活 policydb；\n"
        "     * 不再使用 write_lock + set_cpus_allowed_ptr + sched_setscheduler 的组合。 */\n"
        "    rcu_read_lock();\n"
        "    db = get_policydb();\n"
        "    if (db)\n"
        "        apply_kernelsu_rules_fn((void *)db);\n"
        "    rcu_read_unlock();\n"
        "    smp_mb();\n"
        "    reset_avc_cache();\n"
        "#ifdef CONFIG_KSU_SUSFS\n"
        "    susfs_set_batch_sid();\n"
        "#endif\n"
        "#endif"
    )
    src = src[:start] + body + src[end + len(end_marker):]
    rules.write_text(src, encoding="utf-8", errors="surrogateescape")
    log.append("OK   rules.c: <5.10 分支改为上游 RCU 直接写入 + susfs_set_batch_sid()")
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
    rc |= patch_rules_simple_body(root, log)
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
