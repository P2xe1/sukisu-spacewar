#!/usr/bin/env python3
"""让 SukiSU builtin 的 SUSFS 分派与手工 Hook 能在 susfs v1.5.5（5.4 内核）之上正常工作。

核心根因与修复（基于 SukiSU-Ultra @ b16e899a、simonpunk/susfs4ksu v1.5.5 源码与 vmlinux 反汇编）：

  1) Root Cause #1（0.3s 秒退 bootloader 的 100% 致命根因）：
     builtin 的 feature/sucompat.{h,c} 在 `#ifdef CONFIG_KSU_SUSFS` 下把
       ksu_handle_faccessat / ksu_handle_stat
     第二个参数从 `const char __user **filename_user` 改成了 `struct filename **filename`，
     且去掉了 `is_su_allowed()` UID/seccomp 守卫，直接解引用 `(*filename)->name`。
     而 5.4 手工 hook（fs/open.c do_faccessat、fs/stat.c vfs_statx）传的仍是用户态字符串地址
     `&filename`（`const char __user **`），被 ThinLTO 内联进 vfs_statx 后：
       ldr x8, [x1]   ; 读用户态字符串前 8 字节 ASCII
       ldr x9, [x8]   ; 把 ASCII 当 64 位内核指针解引用 -> PID 1 第一次 stat/faccessat 立即 PAN/Oops -> watchdog 回 fastboot！
     同时 runtime/ksud.c、sulog/event.{h,c}、feature/adb_root.c、feature/kernel_umount.c
     在 `#ifdef CONFIG_KSU_SUSFS` 下也切到了依赖 SUSFS v2.3.0 内联 static key 的分支。
     => 将这批手工 hook 相关文件里的 `CONFIG_KSU_SUSFS` 替换为 `KSU_SUSFS_INLINE_FILENAME_HOOK`（未定义），
        使其统一走已在 run 41323216886 真机验证通过的 `#else`（`const char __user **` + `is_su_allowed` + `ksu_vfs_read_hook`）分支。

  2) Root Cause #2（lsm_hook.c 在 CONFIG_KSU_SUSFS=y 下编译掉了 ksu_task_fix_setuid）：
     builtin 的 hook/lsm_hook.c 用 `#ifndef CONFIG_KSU_SUSFS` 包住了 `LSM_HOOK_INIT(task_fix_setuid, ksu_task_fix_setuid)`，
     改用 `ksu_handle_setresuid`（期望 kernel/sys.c 手工 hook，但 5.4 未挂），导致整套 setuid 逻辑被 ThinLTO 裁空。
     => 让 hook/lsm_hook.c 继续注册 `ksu_task_fix_setuid` LSM hook，并在其中对 zygote 派生的普通用户 App / isolated 进程
        调用 `susfs_set_current_proc_umounted()` 置位 `TASK_STRUCT_NON_ROOT_USER_APP_PROC`。

  3) Root Cause #3（<5.10 分支未调用 susfs_set_batch_sid）：
     在 selinux/selinux.c 的 `cache_sid()`（以及 patch_ksu_54_compat.py 的 `<5.10` `apply_kernelsu_rules()`）中补调 `susfs_set_batch_sid()`。

  4) Root Cause #4（root 提权进程清理 TASK_STRUCT_NON_ROOT_USER_APP_PROC）：
     在 policy/app_profile.c 的 `escape_with_root_profile()` 与 `escape_to_root_for_init()` 中清除
     `TASK_STRUCT_NON_ROOT_USER_APP_PROC` 位，确保 root 进程绝不被 VFS 当成普通 App 隐藏路径。

  5) V2 兼容分派层（A/B/C）：
     将 v1.5.5 的 6 个同名实现 rename 成 `susfs155_*`，追加 v2.x 声明到 `include/linux/susfs.h`，
     并把 `susfs/dispatch/susfs_v2_compat.c` 编入 `drivers/kernelsu/Makefile`。

用法: python3 tools/patch_susfs_for_builtin.py <kernel_root> <compat_c_path>
"""
import pathlib
import sys

MARK = "KSU_SUSFS_V2COMPAT"
INLINE_HOOK_MACRO = "KSU_SUSFS_INLINE_FILENAME_HOOK"

RENAMES = [
    ("susfs_add_sus_path", "susfs155_add_sus_path"),
    ("susfs_add_sus_kstat", "susfs155_add_sus_kstat"),
    ("susfs_update_sus_kstat", "susfs155_update_sus_kstat"),
    ("susfs_set_uname", "susfs155_set_uname"),
    ("susfs_set_log", "susfs155_set_log"),
    ("susfs_add_open_redirect", "susfs155_add_open_redirect"),
    ("susfs_set_cmdline_or_bootconfig", "susfs155_set_cmdline_or_bootconfig"),
]

COPY_PATTERNS = [
    "if (copy_from_user(&info, user_info, sizeof(info))) {",
    "if (copy_from_user(&info, user_info, sizeof(struct st_susfs_uname))) {",
    "if (copy_from_user(&info, user_info, sizeof(struct st_sus_su))) {",
]

MANUAL_HOOK_FILES = [
    "feature/sucompat.h",
    "feature/sucompat.c",
    "runtime/ksud.c",
    "sulog/event.h",
    "sulog/event.c",
    "feature/adb_root.c",
    "feature/kernel_umount.c",
    "hook/lsm_hook.c",
]

V2_DECLS = """

/* ==================== KSU_SUSFS_V2COMPAT: builtin 期望的 v2.x 接口 ====================
 * 实现见 drivers/kernelsu/supercall/susfs_v2_compat.c。
 * 下面这些宏/helper 在 susfs v1.5.5 里没有（v2.x 才有），但 SukiSU builtin 会用到：
 *   - supercall/dispatch.c 需要 SUSFS_MAGIC 与 4 个新命令号
 *     （数值取自 userspace/ksud/src/susfs/abi/consts.rs，必须逐位一致）
 *   - feature/adb_root.c 需要 susfs_starts_with / susfs_ends_with
 */
#ifndef SUSFS_MAGIC
#define SUSFS_MAGIC 0xFAFAFAFA
#endif
#ifndef CMD_SUSFS_ADD_SUS_PATH_LOOP
#define CMD_SUSFS_ADD_SUS_PATH_LOOP 0x00055553
#endif
#ifndef CMD_SUSFS_HIDE_SUS_MNTS_FOR_NON_SU_PROCS
#define CMD_SUSFS_HIDE_SUS_MNTS_FOR_NON_SU_PROCS 0x00055561
#endif
#ifndef CMD_SUSFS_ENABLE_AVC_LOG_SPOOFING
#define CMD_SUSFS_ENABLE_AVC_LOG_SPOOFING 0x00060010
#endif
#ifndef CMD_SUSFS_ADD_SUS_MAP
#define CMD_SUSFS_ADD_SUS_MAP 0x00060020
#endif
#ifndef CMD_SUSFS_SET_PRIORITY_UID_FILTER
#define CMD_SUSFS_SET_PRIORITY_UID_FILTER 0x00060030
#endif

#include <linux/string.h>

static inline bool susfs_starts_with(const char *str, const char *prefix)
{
	return !strncmp(str, prefix, strlen(prefix));
}

static inline bool susfs_ends_with(const char *str, const char *suffix)
{
	size_t sl = strlen(str), pl = strlen(suffix);

	return sl >= pl && !strcmp(str + sl - pl, suffix);
}

/* 入参就是 ksud 的 payload（末尾带 err），内部逐字段映射到 v1.5.5 的 susfs155_*；
 * 没实现的命令把 err 写成 126，ksud 视为"内核不支持，跳过"。 */
void susfs_add_sus_path(void __user **user_info);
void susfs_add_sus_path_loop(void __user **user_info);
void susfs_add_sus_kstat(void __user **user_info);
void susfs_update_sus_kstat(void __user **user_info);
void susfs_set_uname(void __user **user_info);
void susfs_enable_log(void __user **user_info);
void susfs_add_open_redirect(void __user **user_info);
void susfs_add_sus_map(void __user **user_info);
void susfs_set_hide_sus_mnts_for_non_su_procs(void __user **user_info);
void susfs_set_avc_log_spoofing(void __user **user_info);
void susfs_set_cmdline_or_bootconfig(void __user **user_info);
void susfs_set_priority_uid_filter(void __user **user_info);
void susfs_show_version(void __user **user_info);
void susfs_show_variant(void __user **user_info);
void susfs_get_enabled_features(void __user **user_info);
void susfs_set_current_proc_no_su(void);
void susfs_set_current_proc_umounted(void);
void susfs_set_current_proc_umounted_for_zygote_next(void);
void susfs_parse_priority_app_strings(void);
void susfs_start_sdcard_monitor_fn(void);
/* ==================== /KSU_SUSFS_V2COMPAT ==================== */
"""


def patch_manual_hook_compat(ksu_dir: pathlib.Path, log) -> int:
    """将手工 hook 相关文件中的 CONFIG_KSU_SUSFS 切到 KSU_SUSFS_INLINE_FILENAME_HOOK，
    并补齐 lsm_hook.c / app_profile.c / selinux.c 的 SUSFS 联动逻辑。"""
    for rel in MANUAL_HOOK_FILES:
        fp = ksu_dir / rel
        if not fp.is_file():
            log.append(f"FAIL 找不到 {fp}")
            return 1
        txt = fp.read_text(encoding="utf-8", errors="surrogateescape")
        if INLINE_HOOK_MACRO in txt:
            log.append(f"SKIP {rel} 已切换 {INLINE_HOOK_MACRO}")
            continue
        cnt = txt.count("CONFIG_KSU_SUSFS")
        if cnt == 0:
            log.append(f"FAIL {rel} 中未找到 CONFIG_KSU_SUSFS")
            return 1
        txt = txt.replace("CONFIG_KSU_SUSFS", INLINE_HOOK_MACRO)
        fp.write_text(txt, encoding="utf-8", errors="surrogateescape", newline="")
        log.append(f"OK   {rel}: {cnt} 处 CONFIG_KSU_SUSFS -> {INLINE_HOOK_MACRO}")

    # 1) hook/lsm_hook.c: 在 ksu_task_fix_setuid 中补充 SUSFS 的 zygote 子进程标记
    lsm_p = ksu_dir / "hook" / "lsm_hook.c"
    lsm_txt = lsm_p.read_text(encoding="utf-8", errors="surrogateescape")
    if MARK in lsm_txt:
        log.append("SKIP hook/lsm_hook.c 已注入 SUSFS app 标记")
    else:
        fn_head = "static int ksu_task_fix_setuid(struct cred *new, const struct cred *old, int flags)\n"
        umount_anchor = "    // Handle kernel umount\n    ksu_handle_umount(old_uid, new_uid);\n"
        if lsm_txt.count(fn_head) != 1 or lsm_txt.count(umount_anchor) != 1:
            log.append("FAIL hook/lsm_hook.c 锚点不匹配")
            return 1
        extern_block = (
            "#ifdef CONFIG_KSU_SUSFS\n"
            "extern u32 susfs_zygote_sid;\n"
            "extern u32 susfs_zygote_next_sid;\n"
            "#endif\n"
        )
        mark_block = (
            f"#ifdef CONFIG_KSU_SUSFS\n"
            f"    /* {MARK}: 仅对 zygote 派生的需卸载普通 App / isolated 进程置位 TASK_STRUCT_NON_ROOT_USER_APP_PROC */\n"
            f"    if (old_uid == 0 && (is_isolated_process(new_uid) || (is_appuid(new_uid) && ksu_uid_should_umount(new_uid)))) {{\n"
            f"        if (is_zygote(old) || susfs_is_sid_equal(old, susfs_zygote_sid) || susfs_is_sid_equal(old, susfs_zygote_next_sid)) {{\n"
            f"            susfs_set_current_proc_no_su();\n"
            f"            susfs_set_current_proc_umounted();\n"
            f"        }}\n"
            f"    }}\n"
            f"#endif\n\n"
        )
        lsm_txt = lsm_txt.replace(fn_head, extern_block + fn_head, 1)
        lsm_txt = lsm_txt.replace(umount_anchor, mark_block + umount_anchor, 1)
        lsm_p.write_text(lsm_txt, encoding="utf-8", errors="surrogateescape", newline="")
        log.append("OK   hook/lsm_hook.c: ksu_task_fix_setuid 注入 SUSFS zygote 子进程标记")

    # 2) policy/app_profile.c: 提权为 root 时清理 TASK_STRUCT_NON_ROOT_USER_APP_PROC
    prof_p = ksu_dir / "policy" / "app_profile.c"
    prof_txt = prof_p.read_text(encoding="utf-8", errors="surrogateescape")
    if MARK in prof_txt:
        log.append("SKIP policy/app_profile.c 已注入 root 状态清理")
    else:
        target = "    commit_creds(cred);\n"
        if prof_txt.count(target) < 2:
            log.append(f"FAIL policy/app_profile.c commit_creds 数量异常 ({prof_txt.count(target)})")
            return 1
        clear_block = (
            "    commit_creds(cred);\n"
            f"#ifdef CONFIG_KSU_SUSFS\n"
            f"    /* {MARK}: root 进程绝不能带 NON_ROOT_USER_APP_PROC 标记 */\n"
            f"    current->susfs_task_state &= ~TASK_STRUCT_NON_ROOT_USER_APP_PROC;\n"
            f"#endif\n"
        )
        prof_txt = prof_txt.replace(target, clear_block)
        prof_p.write_text(prof_txt, encoding="utf-8", errors="surrogateescape", newline="")
        log.append("OK   policy/app_profile.c: commit_creds 后清理 TASK_STRUCT_NON_ROOT_USER_APP_PROC")

    # 3) selinux/selinux.c: cache_sid() 末尾调用 susfs_set_batch_sid()
    sel_p = ksu_dir / "selinux" / "selinux.c"
    sel_txt = sel_p.read_text(encoding="utf-8", errors="surrogateescape")
    if MARK in sel_txt:
        log.append("SKIP selinux/selinux.c 已注入 susfs_set_batch_sid")
    else:
        anchor = '        pr_info("Cached ksu_file SID: %u\\n", ksu_file_sid);\n    }\n}\n'
        if sel_txt.count(anchor) != 1:
            log.append("FAIL selinux/selinux.c cache_sid 锚点不匹配")
            return 1
        repl = (
            '        pr_info("Cached ksu_file SID: %u\\n", ksu_file_sid);\n    }\n'
            f"#ifdef CONFIG_KSU_SUSFS\n"
            f"    /* {MARK}: 同步刷新 susfs_*_sid */\n"
            f"    susfs_set_batch_sid();\n"
            f"#endif\n"
            "}\n"
        )
        sel_txt = sel_txt.replace(anchor, repl, 1)
        sel_p.write_text(sel_txt, encoding="utf-8", errors="surrogateescape", newline="")
        log.append("OK   selinux/selinux.c: cache_sid() 补调 susfs_set_batch_sid()")

    return 0


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    root = pathlib.Path(sys.argv[1]).resolve()
    compat_src = pathlib.Path(sys.argv[2]).resolve()

    susfs_c = root / "fs" / "susfs.c"
    susfs_h = root / "include" / "linux" / "susfs.h"
    ksu_dir = root / "drivers" / "kernelsu"
    ksu_mk = ksu_dir / "Makefile"
    dst_c = ksu_dir / "supercall" / "susfs_v2_compat.c"

    for p in (susfs_c, susfs_h, ksu_mk, compat_src):
        if not p.is_file():
            print(f"FAIL 找不到 {p}")
            return 2

    log = []
    src = susfs_c.read_text(encoding="utf-8", errors="surrogateescape")
    hdr = susfs_h.read_text(encoding="utf-8", errors="surrogateescape")

    if MARK in hdr:
        log.append("SKIP susfs.c/susfs.h 已改造过")
    else:
        for old, new in RENAMES:
            n1 = src.count(old)
            n2 = hdr.count(old)
            if not n1 and not n2:
                log.append(f"WARN rename {old}: 一处都没找到")
            src = src.replace(old, new)
            hdr = hdr.replace(old, new)
            log.append(f"OK   rename {old} -> {new} (susfs.c {n1}, susfs.h {n2})")

        src = src.replace("* __user user_info", "* user_info")
        hdr = hdr.replace("* __user user_info", "* user_info")

        total = 0
        for pat in COPY_PATTERNS:
            n = src.count(pat)
            if not n:
                continue
            size_expr = pat[len("if (copy_from_user(&info, user_info, "):-len(")) {")]
            repl = (
                f"/* {MARK}: 内核内部调用，改用 memcpy；错误分支保留但不执行 */\n"
                f"\tmemcpy(&info, user_info, {size_expr});\n"
                f"\tif (0) {{"
            )
            src = src.replace(pat, repl)
            total += n
            log.append(f"OK   susfs.c: {n} 处 {size_expr} -> memcpy")
        if not total:
            log.append("FAIL susfs.c 没找到 copy_from_user(&info, user_info, ...)")
            for l in log:
                print(l)
            return 1

        hdr = hdr.rstrip() + "\n" + V2_DECLS
        susfs_c.write_text(src, encoding="utf-8", errors="surrogateescape", newline="")
        susfs_h.write_text(hdr, encoding="utf-8", errors="surrogateescape", newline="")
        log.append("OK   susfs.c / susfs.h 已改造")

    # ---- B2) 给 builtin 自己的分派器加调试打点 ----
    disp = ksu_dir / "supercall" / "dispatch.c"
    if not disp.is_file():
        print(f"FAIL 找不到 {disp}")
        return 2
    dsrc = disp.read_text(encoding="utf-8", errors="surrogateescape")
    if "KSU_SUSFS_DBG" in dsrc:
        log.append("SKIP dispatch.c 已带调试打点")
    else:
        h = "int ksu_handle_sys_reboot(int magic1, int magic2, unsigned int cmd, void __user **arg)\n{\n"
        if dsrc.count(h) != 1:
            print(f"FAIL dispatch.c 找不到 ksu_handle_sys_reboot 定义（{dsrc.count(h)} 次）")
            return 1
        dbg = (
            '    pr_info("KSU_SUSFS_DBG: sys_reboot magic1=0x%x magic2=0x%x cmd=0x%x uid=%d\\n",\n'
            '            magic1, (unsigned int)magic2, cmd, current_uid().val);\n'
        )
        dsrc = dsrc.replace(h, h + dbg, 1)
        h2 = "    if (magic2 == SUSFS_MAGIC && current_uid().val == 0) {\n"
        if dsrc.count(h2) != 1:
            print(f"FAIL dispatch.c 找不到 SUSFS 分支（{dsrc.count(h2)} 次）")
            return 1
        dsrc = dsrc.replace(h2, h2 + '        pr_info("KSU_SUSFS_DBG: susfs branch hit, cmd=0x%x\\n", cmd);\n', 1)
        disp.write_text(dsrc, encoding="utf-8", errors="surrogateescape", newline="")
        log.append("OK   dispatch.c 已加 KSU_SUSFS_DBG 打点")

    # ---- B3) 修复手工 Hook 与 SUSFS 内联 Hook 签名/状态机冲突 ----
    if patch_manual_hook_compat(ksu_dir, log) != 0:
        for l in log:
            print(l)
        return 1

    dst_c.write_text(compat_src.read_text(encoding="utf-8"), encoding="utf-8", newline="")
    log.append(f"OK   compat -> {dst_c.relative_to(root)}")

    mk = ksu_mk.read_text(encoding="utf-8", errors="surrogateescape")
    line = "ksu-y += supercall/susfs_v2_compat.o"
    if line in mk:
        log.append("SKIP Makefile 已含 compat 对象")
    else:
        if not mk.endswith("\n"):
            mk += "\n"
        mk += line + "\n"
        ksu_mk.write_text(mk, encoding="utf-8", errors="surrogateescape", newline="")
        log.append("OK   Makefile 追加 compat 对象")

    for l in log:
        print(l)

    src = susfs_c.read_text(encoding="utf-8", errors="surrogateescape")
    hdr = susfs_h.read_text(encoding="utf-8", errors="surrogateescape")
    mk = ksu_mk.read_text(encoding="utf-8", errors="surrogateescape")
    dst = dst_c.read_text(encoding="utf-8", errors="surrogateescape")
    sucompat_h = (ksu_dir / "feature" / "sucompat.h").read_text(encoding="utf-8", errors="surrogateescape")
    sucompat_c = (ksu_dir / "feature" / "sucompat.c").read_text(encoding="utf-8", errors="surrogateescape")
    ksud_c = (ksu_dir / "runtime" / "ksud.c").read_text(encoding="utf-8", errors="surrogateescape")
    lsm_c = (ksu_dir / "hook" / "lsm_hook.c").read_text(encoding="utf-8", errors="surrogateescape")
    sel_c = (ksu_dir / "selinux" / "selinux.c").read_text(encoding="utf-8", errors="surrogateescape")

    for needle, where, why in (
        ("memcpy(&info, user_info", src, "susfs.c 仍走 copy_from_user"),
        ("susfs155_add_sus_path", src, "susfs.c 未 rename"),
        (MARK, hdr, "susfs.h 未追加 v2 声明"),
        ("void susfs_add_sus_path(void __user **user_info);", hdr, "susfs.h 缺 v2 入口声明"),
        ("supercall/susfs_v2_compat.o", mk, "Makefile 未挂 compat"),
        ("susfs155_add_sus_path(&k)", dst, "compat 内容异常"),
        (f"#ifdef {INLINE_HOOK_MACRO}", sucompat_h, "sucompat.h 未切到手工 hook 签名"),
        (f"#ifdef {INLINE_HOOK_MACRO}", sucompat_c, "sucompat.c 未切到手工 hook 实现"),
        (f"#ifdef {INLINE_HOOK_MACRO}", ksud_c, "ksud.c 未切到手工 hook 状态机"),
        (f"#ifndef {INLINE_HOOK_MACRO}\n    LSM_HOOK_INIT(task_fix_setuid, ksu_task_fix_setuid),", lsm_c, "lsm_hook.c 未恢复 ksu_task_fix_setuid"),
        ("susfs_set_current_proc_umounted();", lsm_c, "lsm_hook.c 缺 SUSFS app 标记调用"),
        ("susfs_set_batch_sid();", sel_c, "selinux.c cache_sid 缺 susfs_set_batch_sid 调用"),
    ):
        if needle not in where:
            print(f"FAIL {why}")
            return 1
    if "copy_from_user(&info, user_info" in src:
        print("FAIL susfs.c 仍有 copy_from_user(&info, user_info,...)")
        return 1
    print("PATCHED: susfs v2-compat entry layer + 5.4 manual hook compatibility wired")
    return 0


if __name__ == "__main__":
    sys.exit(main())
