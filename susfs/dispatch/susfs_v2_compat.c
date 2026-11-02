// SPDX-License-Identifier: GPL-2.0
/*
 * SuSFS v2.x 风格入口层 —— 让 SukiSU builtin 的 supercall/dispatch.c 跑在
 * susfs v1.5.5（上游唯一还支持 5.4 的版本）之上。
 *
 * 关键事实（逐条核对上游源码，不是猜）：
 *   1) builtin 的 kernel/supercall/dispatch.c:419 已经有完整分派：
 *        int ksu_handle_sys_reboot(int magic1, int magic2, unsigned int cmd, void __user **arg) {
 *            if (magic2 == SUSFS_MAGIC && current_uid().val == 0)
 *                switch (cmd) { case CMD_SUSFS_ADD_SUS_PATH: susfs_add_sus_path(arg); ...
 *      注意它传的是 **arg 本身**（双重指针）。
 *   2) 上游 susfs4ksu gki-android16-6.12（SUSFS v2.3.0）签名表正是
 *        void susfs_add_sus_path(void __user **user_info);   ← void 返回 + 双重指针
 *      共 15 个命令入口 + 2 个无参 helper。
 *   3) 而 5.4 能用的 susfs v1.5.5 是
 *        int susfs_add_sus_path(struct st_susfs_sus_path *user_info)
 *      —— 内核结构体、无 err、字段顺序不同，且没有那批符号。
 *      （v2.3.0 只提供 6.6/6.12 补丁，没有 5.4）
 *
 * 所以本文件把 v2.x 的入口层补出来，内部逐字段映射到 v1.5.5 的实现
 * （rename 成 susfs155_*，见 tools/patch_susfs_for_builtin.py）。
 *
 * 没实现的命令一律写 err=126(ERR_CMD_NOT_SUPPORTED)，ksud 视为"内核不支持，跳过"。
 */
#ifdef CONFIG_KSU_SUSFS

#include <linux/types.h>
#include <linux/kernel.h>
#include <linux/errno.h>
#include <linux/string.h>
#include <linux/slab.h>
#include <linux/uaccess.h>
#include <linux/stddef.h>
#include <linux/path.h>
#include <linux/namei.h>
#include <linux/dcache.h>
#include <linux/fs.h>
#include <linux/workqueue.h>

#include <linux/susfs.h>

#define KS_PATH_LEN	256	/* SUSFS_MAX_PATHNAME */
#define KS_UTS_LEN	64	/* NEW_UTS_LEN，结构体里 +1 */
#define KS_VER_BUF	16	/* SUSFS_MAX_VERSION_BUFSIZE */
#define KS_FEAT_BUF	8192	/* SUSFS_ENABLED_FEATURES_SIZE */
#define KS_NOT_SUP	126	/* ERR_CMD_NOT_SUPPORTED */

/* ------------------------------------------------------------------ *
 * ksud 侧 payload：严格对齐 userspace/ksud/src/susfs/abi/types.rs
 * ------------------------------------------------------------------ */
struct ksud_sus_path {
	char	target_pathname[KS_PATH_LEN];
	s32	err;
};

struct ksud_uname {
	char	release[KS_UTS_LEN + 1];
	char	version[KS_UTS_LEN + 1];
	s32	err;
};

struct ksud_log {
	u32	enabled;
	s32	err;
};

struct ksud_kstat {
	u32	is_statically;
	u64	target_ino;
	char	target_pathname[KS_PATH_LEN];
	u64	spoofed_ino;
	u64	spoofed_dev;
	u32	spoofed_nlink;
	u64	spoofed_size;
	s64	spoofed_atime_tv_sec;
	u64	spoofed_atime_tv_nsec;
	s64	spoofed_mtime_tv_sec;
	u64	spoofed_mtime_tv_nsec;
	s64	spoofed_ctime_tv_sec;
	u64	spoofed_ctime_tv_nsec;
	u64	spoofed_blocks;
	s64	spoofed_blksize;
	u32	flags;
	s32	err;
};

struct ksud_open_redirect {
	char	target_pathname[KS_PATH_LEN];
	char	redirected_pathname[KS_PATH_LEN];
	u32	uid_scheme;
	s32	err;
};

struct ksud_version {
	char	susfs_version[KS_VER_BUF];
	s32	err;
};

struct ksud_features {
	char	enabled_features[KS_FEAT_BUF];
	s32	err;
};

struct ksud_variant {
	char	susfs_variant[KS_VER_BUF];
	s32	err;
};

/* dispatch.c 传进来的是 &user_arg（双重指针），这里解一次引用拿到 payload */
static void __user *ks_arg(void __user **user_info)
{
	if (!user_info)
		return NULL;
	return (void __user *)*user_info;
}

static void ks_write_err(void __user *arg, size_t off, int err)
{
	if (!arg)
		return;
	if (copy_to_user((char __user *)arg + off, &err, sizeof(err)))
		pr_err("susfs: write err failed\n");
}

static unsigned long ks_ino_of(const char *pathname)
{
	struct path p;
	unsigned long ino = 0;

	if (!pathname || !pathname[0])
		return 0;
	if (kern_path(pathname, LOOKUP_FOLLOW, &p))
		return 0;
	if (d_inode(p.dentry))
		ino = d_inode(p.dentry)->i_ino;
	path_put(&p);
	return ino;
}

/* ---------------- sus_path ---------------- */
static void ks_do_add_sus_path(void __user **user_info)
{
	void __user *arg = ks_arg(user_info);
	struct ksud_sus_path u;
	struct st_susfs_sus_path k;
	int err;

	if (!arg || copy_from_user(&u, arg, sizeof(u)))
		return;
	u.target_pathname[KS_PATH_LEN - 1] = '\0';

	memset(&k, 0, sizeof(k));
	k.target_ino = ks_ino_of(u.target_pathname);
	if (!k.target_ino) {
		err = 1;
		goto out;
	}
	strscpy(k.target_pathname, u.target_pathname, sizeof(k.target_pathname));
#ifdef CONFIG_KSU_SUSFS_SUS_PATH
	err = susfs155_add_sus_path(&k);
#else
	err = KS_NOT_SUP;
#endif
out:
	ks_write_err(arg, offsetof(struct ksud_sus_path, err), err);
}

void susfs_add_sus_path(void __user **user_info)
{
	ks_do_add_sus_path(user_info);
}

/* v2.x 的 add_sus_path_loop 用同一份 payload；这里退化成一次性添加（不做周期刷新） */
void susfs_add_sus_path_loop(void __user **user_info)
{
	ks_do_add_sus_path(user_info);
}

/* ---------------- sus_kstat ---------------- */
#define KS_KSTAT_ADD	0
#define KS_KSTAT_UPDATE	1

static void ks_do_sus_kstat(void __user **user_info, int mode)
{
	void __user *arg = ks_arg(user_info);
	struct ksud_kstat u;
	struct st_susfs_sus_kstat k;
	int err;

	if (!arg || copy_from_user(&u, arg, sizeof(u)))
		return;
	u.target_pathname[KS_PATH_LEN - 1] = '\0';

	memset(&k, 0, sizeof(k));
	k.is_statically		= (int)u.is_statically;
	k.target_ino		= (unsigned long)u.target_ino;
	memcpy(k.target_pathname, u.target_pathname, KS_PATH_LEN);
	k.spoofed_ino		= (unsigned long)u.spoofed_ino;
	k.spoofed_dev		= (unsigned long)u.spoofed_dev;
	k.spoofed_nlink		= (unsigned int)u.spoofed_nlink;
	k.spoofed_size		= (long long)u.spoofed_size;
	/* ksud: sec/nsec 交错；内核 v1.5.5: 先 3 个 sec 再 3 个 nsec */
	k.spoofed_atime_tv_sec	= (long)u.spoofed_atime_tv_sec;
	k.spoofed_mtime_tv_sec	= (long)u.spoofed_mtime_tv_sec;
	k.spoofed_ctime_tv_sec	= (long)u.spoofed_ctime_tv_sec;
	k.spoofed_atime_tv_nsec	= (long)u.spoofed_atime_tv_nsec;
	k.spoofed_mtime_tv_nsec	= (long)u.spoofed_mtime_tv_nsec;
	k.spoofed_ctime_tv_nsec	= (long)u.spoofed_ctime_tv_nsec;
	k.spoofed_blksize	= (unsigned long)u.spoofed_blksize;
	k.spoofed_blocks	= (unsigned long long)u.spoofed_blocks;

#ifdef CONFIG_KSU_SUSFS_SUS_KSTAT
	if (mode == KS_KSTAT_UPDATE)
		err = susfs155_update_sus_kstat(&k);
	else
		err = susfs155_add_sus_kstat(&k);
#else
	err = KS_NOT_SUP;
#endif

	ks_write_err(arg, offsetof(struct ksud_kstat, err), err);
}

void susfs_add_sus_kstat(void __user **user_info)
{
	ks_do_sus_kstat(user_info, KS_KSTAT_ADD);
}

void susfs_update_sus_kstat(void __user **user_info)
{
	ks_do_sus_kstat(user_info, KS_KSTAT_UPDATE);
}

/* ---------------- uname ---------------- */
void susfs_set_uname(void __user **user_info)
{
	void __user *arg = ks_arg(user_info);
	struct ksud_uname u;
	struct st_susfs_uname k;
	int err;

	if (!arg || copy_from_user(&u, arg, sizeof(u)))
		return;
	u.release[KS_UTS_LEN] = '\0';
	u.version[KS_UTS_LEN] = '\0';

	memset(&k, 0, sizeof(k));
	strscpy(k.release, u.release, sizeof(k.release));
	if (u.release[0] != '\0' && u.version[0] == '\0')
		strscpy(k.version, "default", sizeof(k.version));
	else
		strscpy(k.version, u.version, sizeof(k.version));

#ifdef CONFIG_KSU_SUSFS_SPOOF_UNAME
	err = susfs155_set_uname(&k);
#else
	err = KS_NOT_SUP;
#endif
	ks_write_err(arg, offsetof(struct ksud_uname, err), err);
}

/* ---------------- log ---------------- */
void susfs_enable_log(void __user **user_info)
{
	void __user *arg = ks_arg(user_info);
	struct ksud_log u;

	if (!arg || copy_from_user(&u, arg, sizeof(u)))
		return;
#ifdef CONFIG_KSU_SUSFS_ENABLE_LOG
	susfs155_set_log(u.enabled ? true : false);
	ks_write_err(arg, offsetof(struct ksud_log, err), 0);
#else
	ks_write_err(arg, offsetof(struct ksud_log, err), KS_NOT_SUP);
#endif
}

/* ---------------- open_redirect ---------------- */
void susfs_add_open_redirect(void __user **user_info)
{
	void __user *arg = ks_arg(user_info);
	struct ksud_open_redirect u;
	struct st_susfs_open_redirect k;
	int err;

	if (!arg || copy_from_user(&u, arg, sizeof(u)))
		return;
	u.target_pathname[KS_PATH_LEN - 1] = '\0';
	u.redirected_pathname[KS_PATH_LEN - 1] = '\0';

	memset(&k, 0, sizeof(k));
	k.target_ino = ks_ino_of(u.target_pathname);
	if (!k.target_ino) {
		err = 1;
		goto out;
	}
	strscpy(k.target_pathname, u.target_pathname, sizeof(k.target_pathname));
	strscpy(k.redirected_pathname, u.redirected_pathname, sizeof(k.redirected_pathname));
#ifdef CONFIG_KSU_SUSFS_OPEN_REDIRECT
	err = susfs155_add_open_redirect(&k);
#else
	err = KS_NOT_SUP;
#endif
out:
	ks_write_err(arg, offsetof(struct ksud_open_redirect, err), err);
}

/* ---------------- show_* ---------------- */
void susfs_show_version(void __user **user_info)
{
	void __user *arg = ks_arg(user_info);
	struct ksud_version u;

	if (!arg)
		return;
	memset(&u, 0, sizeof(u));
	strscpy(u.susfs_version, SUSFS_VERSION, sizeof(u.susfs_version));
	u.err = 0;
	if (copy_to_user(arg, &u, sizeof(u)))
		pr_err("susfs: show_version copy_to_user failed\n");
}

void susfs_show_variant(void __user **user_info)
{
	void __user *arg = ks_arg(user_info);
	struct ksud_variant u;

	if (!arg)
		return;
	memset(&u, 0, sizeof(u));
#ifdef SUSFS_VARIANT
	strscpy(u.susfs_variant, SUSFS_VARIANT, sizeof(u.susfs_variant));
#else
	strscpy(u.susfs_variant, "NON-GKI", sizeof(u.susfs_variant));
#endif
	u.err = 0;
	if (copy_to_user(arg, &u, sizeof(u)))
		pr_err("susfs: show_variant copy_to_user failed\n");
}

void susfs_get_enabled_features(void __user **user_info)
{
	static const char *const feats[] = {
#ifdef CONFIG_KSU_SUSFS_SUS_PATH
		"SUS_PATH",
#endif
#ifdef CONFIG_KSU_SUSFS_SUS_MOUNT
		"SUS_MOUNT",
#endif
#ifdef CONFIG_KSU_SUSFS_SUS_KSTAT
		"SUS_KSTAT",
#endif
#ifdef CONFIG_KSU_SUSFS_SPOOF_UNAME
		"SPOOF_UNAME",
#endif
#ifdef CONFIG_KSU_SUSFS_OPEN_REDIRECT
		"OPEN_REDIRECT",
#endif
#ifdef CONFIG_KSU_SUSFS_ENABLE_LOG
		"ENABLE_LOG",
#endif
#ifdef CONFIG_KSU_SUSFS_HIDE_KSU_SUSFS_SYMBOLS
		"HIDE_KSU_SUSFS_SYMBOLS",
#endif
		NULL,
	};
	void __user *arg = ks_arg(user_info);
	struct ksud_features *u;
	int i, off = 0;

	if (!arg)
		return;
	u = kzalloc(sizeof(*u), GFP_KERNEL);
	if (!u)
		return;
	for (i = 0; feats[i]; i++) {
		int n = snprintf(u->enabled_features + off,
				 sizeof(u->enabled_features) - off,
				 "%s%s", off ? "," : "", feats[i]);
		if (n <= 0)
			break;
		off += n;
		if (off >= (int)sizeof(u->enabled_features))
			break;
	}
	u->err = 0;
	if (copy_to_user(arg, u, sizeof(*u)))
		pr_err("susfs: get_enabled_features copy_to_user failed\n");
	kfree(u);
}

/* ---------------- v2.x 有、v1.5.5 没有：接住但降级 ----------------
 * 写 err=126，ksud 视为"内核不支持，跳过"，不会误以为生效。
 */
void susfs_add_sus_map(void __user **user_info)
{
	/* payload: { char path[256]; int err; } */
	ks_write_err(ks_arg(user_info), offsetof(struct ksud_sus_path, err), KS_NOT_SUP);
}

void susfs_set_hide_sus_mnts_for_non_su_procs(void __user **user_info)
{
	/* payload: { u32 enabled; int err; } */
	ks_write_err(ks_arg(user_info), offsetof(struct ksud_log, err), KS_NOT_SUP);
}

void susfs_set_avc_log_spoofing(void __user **user_info)
{
	ks_write_err(ks_arg(user_info), offsetof(struct ksud_log, err), KS_NOT_SUP);
}

void susfs_set_cmdline_or_bootconfig(void __user **user_info)
{
	/* payload: { char fake[8192]; int err; }；本树没打 bootconfig hook */
	ks_write_err(ks_arg(user_info), KS_FEAT_BUF, KS_NOT_SUP);
}

void susfs_set_priority_uid_filter(void __user **user_info)
{
	/* payload: { char app_strings[65535]; (1B pad) int err; } -> err offset = 65536 */
	ks_write_err(ks_arg(user_info), 65536, KS_NOT_SUP);
}

/* ---------------- 进程标记类 ----------------
 * SUS_PATH / SUS_KSTAT / SUS_MOUNT 的隐藏判定在 VFS (dcache.c / namei.c / readdir.c / stat.c / statfs.c) 里是:
 *     if (likely(current->susfs_task_state & TASK_STRUCT_NON_ROOT_USER_APP_PROC) && ...)
 * 注意：
 *   - 绝不能在 susfs_set_current_proc_no_su() 里置位 TASK_STRUCT_NON_ROOT_USER_APP_PROC！
 *     因为上游 sucompat.c / lsm_hook.c 会对 init 派生的系统守护进程（ueventd/vold/servicemanager/system_server）
 *     调用 susfs_set_current_proc_no_su()，一旦置上 TASK_STRUCT_NON_ROOT_USER_APP_PROC，且 fork 时原样继承，
 *     系统守护进程就会被 VFS 判定成普通非 root 用户 App。
 *   - 只有确定是 zygote 派生的需要卸载的普通用户 App / isolated 进程时，才由
 *     susfs_set_current_proc_umounted() 置位 TASK_STRUCT_NON_ROOT_USER_APP_PROC。
 */
void susfs_set_current_proc_no_su(void)
{
	/* no-op on v1.5.5 backend: sucompat uses is_su_allowed() via manual hooks */
}

void susfs_set_current_proc_umounted(void)
{
	current->susfs_task_state |= TASK_STRUCT_NON_ROOT_USER_APP_PROC;
}

void susfs_set_current_proc_umounted_for_zygote_next(void)
{
	current->susfs_task_state |= TASK_STRUCT_NON_ROOT_USER_APP_PROC;
}

void susfs_parse_priority_app_strings(void) { }
void susfs_start_sdcard_monitor_fn(void) { }

/* ---------------- sepolicy 侧隐藏：v2.x 才有，5.4 后端不做，空实现保链接 ---------------- */
int susfs_add_sus_type(const char *secctx, u32 type_value)
{
	return 0;
}

int susfs_add_sus_avd_allowed_by_type(u32 s_type, u32 t_type, u16 type, u32 orig_avd_allowed)
{
	return 0;
}

/*
 * lsm_hook.c 里 work_pending()/schedule_work() 都用到这个 work_struct。
 * 必须给一个**初始化过**的 work，否则 schedule_work 会跳到 NULL 函数指针。
 */
static void susfs_extra_work_noop(struct work_struct *work) { }

struct work_struct susfs_extra_works =
	__WORK_INITIALIZER(susfs_extra_works, susfs_extra_work_noop);

#endif /* CONFIG_KSU_SUSFS */
