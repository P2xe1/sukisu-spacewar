// SPDX-License-Identifier: GPL-2.0
/*
 * SuSFS v2.x 风格入口层 —— 让 SukiSU builtin 的 supercall/dispatch.c 能在
 * susfs v1.5.5（上游唯一还支持 5.4 的版本）之上工作。
 *
 * 为什么需要这层（实证链）：
 *   1) SukiSU builtin 的 kernel/supercall/dispatch.c 里已经有完整分派：
 *        if (magic2 == SUSFS_MAGIC && current_uid().val == 0) {
 *            case CMD_SUSFS_ADD_SUS_PATH: susfs_add_sus_path(arg); ...
 *        }
 *      也就是说"reboot 通道"是 builtin 自己实现的，不需要我们再写。
 *   2) 但它调用的入口签名是 v2.x 风格：int susfs_add_sus_path(void __user *);
 *      ——入参就是 ksud 的 payload（userspace/ksud/src/susfs/abi/types.rs，
 *        末尾带 err，sus_kstat 的 atime/mtime/ctime sec/nsec 交错排列）。
 *   3) 上游 susfs4ksu 的 5.4 分支停在 v1.5.5，它的入口是
 *        int susfs_add_sus_path(struct st_susfs_sus_path *user_info);
 *      ——结构体布局不同（无 err、字段顺序不同），还缺 15 个 v2.x 才有的符号。
 *   4) 而 v2.3.0 只提供 6.6/6.12 的补丁，没有 5.4。
 *
 * 所以本文件把 v2.x 的入口层补出来，内部映射到 v1.5.5 的实现（rename 成
 * susfs155_*，见 tools/patch_susfs_for_builtin.py），逐字段搬运，不整块 memcpy。
 *
 * 没实现的命令一律"什么都不做"：ksud 会把 payload 里预置的
 * 126(ERR_CMD_NOT_SUPPORTED) 当成"内核不支持，跳过"，不报错（syscall.rs）。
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

static int ks_write_err(void __user *arg, size_t off, int err)
{
	return copy_to_user((char __user *)arg + off, &err, sizeof(err)) ? -EFAULT : 0;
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
static int ks_do_add_sus_path(void __user *arg)
{
	struct ksud_sus_path u;
	struct st_susfs_sus_path k;
	int err;

	if (copy_from_user(&u, arg, sizeof(u)))
		return -EFAULT;
	u.target_pathname[KS_PATH_LEN - 1] = '\0';

	memset(&k, 0, sizeof(k));
	k.target_ino = ks_ino_of(u.target_pathname);
	if (!k.target_ino) {
		err = 1;
		goto out;
	}
	strscpy(k.target_pathname, u.target_pathname, sizeof(k.target_pathname));
	err = susfs155_add_sus_path(&k);
out:
	ks_write_err(arg, offsetof(struct ksud_sus_path, err), err);
	return err;
}

int susfs_add_sus_path(void __user *arg)
{
	return ks_do_add_sus_path(arg);
}

/* v2.x 的 add_sus_path_loop 用同一份 payload；这里退化成一次性添加（不做周期刷新） */
int susfs_add_sus_path_loop(void __user *arg)
{
	return ks_do_add_sus_path(arg);
}

/* ---------------- sus_kstat ---------------- */
#define KS_KSTAT_ADD	0
#define KS_KSTAT_UPDATE	1

static int ks_do_sus_kstat(void __user *arg, int mode)
{
	struct ksud_kstat u;
	struct st_susfs_sus_kstat k;
	int err;

	if (copy_from_user(&u, arg, sizeof(u)))
		return -EFAULT;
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

	if (mode == KS_KSTAT_UPDATE)
		err = susfs155_update_sus_kstat(&k);
	else
		err = susfs155_add_sus_kstat(&k);

	ks_write_err(arg, offsetof(struct ksud_kstat, err), err);
	return err;
}

int susfs_add_sus_kstat(void __user *arg)
{
	return ks_do_sus_kstat(arg, KS_KSTAT_ADD);
}

int susfs_update_sus_kstat(void __user *arg)
{
	return ks_do_sus_kstat(arg, KS_KSTAT_UPDATE);
}

/* ---------------- uname ---------------- */
int susfs_set_uname(void __user *arg)
{
	struct ksud_uname u;
	struct st_susfs_uname k;
	int err;

	if (copy_from_user(&u, arg, sizeof(u)))
		return -EFAULT;
	u.release[KS_UTS_LEN] = '\0';
	u.version[KS_UTS_LEN] = '\0';

	memset(&k, 0, sizeof(k));
	strscpy(k.release, u.release, sizeof(k.release));
	strscpy(k.version, u.version, sizeof(k.version));

	err = susfs155_set_uname(&k);
	ks_write_err(arg, offsetof(struct ksud_uname, err), err);
	return err;
}

/* ---------------- log ---------------- */
int susfs_enable_log(void __user *arg)
{
	struct ksud_log u;

	if (copy_from_user(&u, arg, sizeof(u)))
		return -EFAULT;
	susfs155_set_log(u.enabled ? true : false);
	ks_write_err(arg, offsetof(struct ksud_log, err), 0);
	return 0;
}

/* ---------------- open_redirect ---------------- */
int susfs_add_open_redirect(void __user *arg)
{
	struct ksud_open_redirect u;
	struct st_susfs_open_redirect k;
	int err;

	if (copy_from_user(&u, arg, sizeof(u)))
		return -EFAULT;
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
	err = susfs155_add_open_redirect(&k);
out:
	ks_write_err(arg, offsetof(struct ksud_open_redirect, err), err);
	return err;
}

/* ---------------- show_* ---------------- */
int susfs_show_version(void __user *arg)
{
	struct ksud_version u;

	memset(&u, 0, sizeof(u));
	strscpy(u.susfs_version, SUSFS_VERSION, sizeof(u.susfs_version));
	u.err = 0;
	return copy_to_user(arg, &u, sizeof(u)) ? -EFAULT : 0;
}

int susfs_show_variant(void __user *arg)
{
	struct ksud_variant u;

	memset(&u, 0, sizeof(u));
#ifdef SUSFS_VARIANT
	strscpy(u.susfs_variant, SUSFS_VARIANT, sizeof(u.susfs_variant));
#else
	strscpy(u.susfs_variant, "NON-GKI", sizeof(u.susfs_variant));
#endif
	u.err = 0;
	return copy_to_user(arg, &u, sizeof(u)) ? -EFAULT : 0;
}

int susfs_get_enabled_features(void __user *arg)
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
	struct ksud_features *u;
	int i, off = 0;

	u = kzalloc(sizeof(*u), GFP_KERNEL);
	if (!u)
		return -ENOMEM;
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
	if (copy_to_user(arg, u, sizeof(*u))) {
		kfree(u);
		return -EFAULT;
	}
	kfree(u);
	return 0;
}

/* ---------------- v2.x 有、v1.5.5 没有：先接住，行为降级 ----------------
 * 这些命令的 payload 我们只认 err 位置；功能上不做处理，
 * 直接把 err 写成 126，ksud 会显示"内核不支持"但不会报错。
 */
static int ks_not_supported(void __user *arg, size_t err_off)
{
	return ks_write_err(arg, err_off, KS_NOT_SUP);
}

int susfs_add_sus_map(void __user *arg)
{
	/* payload: { char path[256]; int err; } */
	return ks_not_supported(arg, offsetof(struct ksud_sus_path, err));
}

int susfs_set_hide_sus_mnts_for_non_su_procs(void __user *arg)
{
	/* payload: { u32 enabled; int err; } */
	return ks_not_supported(arg, offsetof(struct ksud_log, err));
}

int susfs_set_avc_log_spoofing(void __user *arg)
{
	return ks_not_supported(arg, offsetof(struct ksud_log, err));
}

int susfs_set_cmdline_or_bootconfig(void __user *arg)
{
	/* payload: { char fake[8192]; int err; }；本树没打 bootconfig hook */
	return ks_not_supported(arg, KS_FEAT_BUF);
}

int susfs_set_priority_uid_filter(void __user *arg)
{
	/* payload: { char app_strings[65535]; int err; } */
	return ks_not_supported(arg, 65535);
}

/* ---------------- 进程标记类 ----------------
 * 这组不是可选的：SUS_PATH 的隐藏判定在 fs/readdir.c 里长这样
 *     if (likely(current->susfs_task_state & TASK_STRUCT_NON_ROOT_USER_APP_PROC) &&
 *         susfs_sus_ino_for_filldir64(ino)) return 0;   // 从 getdents 里抹掉
 * 而 builtin 的 hook/lsm_hook.c 在 zygote setresuid 命中"普通用户 app"时调
 * susfs_set_current_proc_no_su() + susfs_set_current_proc_umounted() 来置这个位。
 * 如果不实现（置位），SUS_PATH 对 app 进程永远不生效 —— 所以这里按 v2.x 语义真正置位。
 * task_struct.susfs_task_state 是 SUSFS 补丁通过 ANDROID_KABI_USE(7, u64 ...) 加进来的。
 */
void susfs_set_current_proc_no_su(void)
{
	current->susfs_task_state |= TASK_STRUCT_NON_ROOT_USER_APP_PROC;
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
