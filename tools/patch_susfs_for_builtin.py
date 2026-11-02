#!/usr/bin/env python3
"""让 SukiSU builtin 的 SUSFS 分派能在 susfs v1.5.5（上游唯一支持 5.4 的版本）之上工作。

事实链（逐文件核对，不是猜）：

  1) SukiSU builtin **本来就有** reboot 通道分派：
       kernel/supercall/dispatch.c:419
         int ksu_handle_sys_reboot(int magic1, int magic2, unsigned int cmd, void __user **arg)
         { if (magic2 == SUSFS_MAGIC && current_uid().val == 0) switch (cmd) {
               case CMD_SUSFS_ADD_SUS_PATH: susfs_add_sus_path(arg); ...
  2) 它调的是 **v2.x 风格入口**：int susfs_*(void __user *arg)，用到的符号有：
       susfs_add_sus_path / _loop, susfs_set_hide_sus_mnts_for_non_su_procs,
       susfs_add_sus_kstat, susfs_update_sus_kstat, susfs_set_uname, susfs_enable_log,
       susfs_set_cmdline_or_bootconfig, susfs_add_open_redirect, susfs_add_sus_map,
       susfs_set_priority_uid_filter, susfs_set_avc_log_spoofing,
       susfs_show_version, susfs_show_variant, susfs_get_enabled_features,
     以及 lsm_hook.c / sucompat.c / pkg_observer.c 用的
       susfs_set_current_proc_no_su, susfs_set_current_proc_umounted,
       susfs_set_current_proc_umounted_for_zygote_next, susfs_parse_priority_app_strings
  3) 上游 susfs4ksu 的 5.4 分支停在 **v1.5.5**：入口是
       int susfs_add_sus_path(struct st_susfs_sus_path *user_info)
     （内核结构体、无 err、字段顺序不同），且没有上面那 15 个 v2.x 符号；
     带这些符号的 v2.3.0 只有 6.6/6.12 补丁。

  => 本脚本三步：
     A) 把 v1.5.5 里与 v2.x 同名的 6 个实现 rename 成 susfs155_*，
        并把 __user / copy_from_user 改成内核指针语义（兼容层在内核态调用它们）。
     B) 往 include/linux/susfs.h 追加 v2.x 风格声明。
     C) 把 susfs/dispatch/susfs_v2_compat.c 编进 drivers/kernelsu（ksu-y）。

用法: python3 tools/patch_susfs_for_builtin.py <kernel_root> <compat_c_path>
"""
import sys
import pathlib

MARK = "KSU_SUSFS_V2COMPAT"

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


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    root = pathlib.Path(sys.argv[1]).resolve()
    compat_src = pathlib.Path(sys.argv[2]).resolve()

    susfs_c = root / "fs" / "susfs.c"
    susfs_h = root / "include" / "linux" / "susfs.h"
    ksu_mk = root / "drivers" / "kernelsu" / "Makefile"
    dst_c = root / "drivers" / "kernelsu" / "supercall" / "susfs_v2_compat.c"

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

    # ---- B2) 给 builtin 自己的分派器加调试打点（定位 reboot 通道到底有没有被调用）----
    disp = root / "drivers" / "kernelsu" / "supercall" / "dispatch.c"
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
    for needle, where, why in (
        ("memcpy(&info, user_info", src, "susfs.c 仍走 copy_from_user"),
        ("susfs155_add_sus_path", src, "susfs.c 未 rename"),
        (MARK, hdr, "susfs.h 未追加 v2 声明"),
        ("void susfs_add_sus_path(void __user **user_info);", hdr, "susfs.h 缺 v2 入口声明"),
        ("supercall/susfs_v2_compat.o", mk, "Makefile 未挂 compat"),
        ("susfs155_add_sus_path(&k)", dst, "compat 内容异常"),
    ):
        if needle not in where:
            print(f"FAIL {why}")
            return 1
    if "copy_from_user(&info, user_info" in src:
        print("FAIL susfs.c 仍有 copy_from_user(&info, user_info,...)")
        return 1
    print("PATCHED: susfs v2-compat entry layer wired (v1.5.5 backend)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
