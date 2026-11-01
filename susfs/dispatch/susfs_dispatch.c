// SPDX-License-Identifier: GPL-2.0
/*
 * SukiSU builtin 缺的 SuSFS 命令通道（reboot ABI）。
 *
 * 背景（真机 + 源码双向确认）：
 *   1) 用户态 ksud 4.3.0 下发 SuSFS 命令的唯一通道是
 *        syscall(SYS_reboot, KSU_INSTALL_MAGIC1=0xDEADBEEF,
 *                SUSFS_MAGIC=0xFAFAFAFA, cmd, &payload)
 *      依据：userspace/ksud/src/susfs/abi/syscall.rs
 *   2) 但 SukiSU builtin 在 CONFIG_KSU_SUSFS=y 时，把 kernel/supercall/supercall.c 里的
 *      ksu_handle_sys_reboot() 换成了只装 fd、完全不看 magic2/cmd 的
 *      ksu_supercall_reboot_handler()，于是 SUSFS_MAGIC 根本没人接。
 *   3) 上游 susfs4ksu 的内核补丁只提供 susfs_add_sus_path() 之类的实现，
 *      不含任何用户态入口（prctl/reboot 都没有）。
 *   => 这张分派表必须由我们自己补，本文件就是它。
 *
 * 另一个坑：ksud 的 payload 结构体（types.rs）末尾带 err，字段顺序也与
 * susfs v1.5.5 内核侧 st_susfs_* 不一致（例如 sus_kstat 的
 * atime/mtime/ctime sec/nsec 是交错的，内核侧是先 sec 后 nsec）。
 * 所以这里逐字段搬运，而不是 memcpy 整块。
 *
 * 未实现的命令不做任何事（ksud 把 err=126 视为"内核不支持"并当作成功，见 syscall.rs），
 * 这样新版本 ksud 多加命令也不会把老内核搞崩。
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

#include <linux/susfs.h>

#define KSU_SC_MAGIC1		0xDEADBEEFu
#define KSU_SUSFS_MAGIC		0xFAFAFAFAu

#define KS_PATH_LEN		256	/* SUSFS_MAX_PATHNAME */
#define KS_UTS_LEN		64	/* NEW_UTS_LEN，结构体里是 +1 */
#define KS_VER_BUF		16	/* SUSFS_MAX_VERSION_BUFSIZE */
#define KS_FEAT_BUF		8192	/* SUSFS_ENABLED_FEATURES_SIZE */

/* 供 fs/read_write.c 之类的源码里 extern 引用（非 SUSFS 构建里由 supercall.c 提供） */
extern int ksu_supercall_reboot_handler(void __user **arg);

/* ------------------------------------------------------------------ *
 * ksud 侧 payload：严格对齐 userspace/ksud/src/susfs/abi/types.rs
 * （#[repr(C)]，所以字段对齐/C 结构体一致）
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

/* 只在用户态 buffer 偏移 off 处写 err，其余字段原样不动 */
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

/* ---------------- ADD_SUS_PATH ---------------- */
static int ks_add_sus_path(void __user *arg)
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
	err = susfs_add_sus_path(&k);
out:
	return ks_write_err(arg, offsetof(struct ksud_sus_path, err), err);
}

/* ---------------- ADD / UPDATE_SUS_KSTAT ---------------- */
#define KS_KSTAT_ADD		0
#define KS_KSTAT_UPDATE		1

static int ks_sus_kstat(void __user *arg, int mode)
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
	/* 注意顺序差异：ksud 是 sec/nsec 交错，内核侧是先 3 个 sec 再 3 个 nsec */
	k.spoofed_atime_tv_sec	= (long)u.spoofed_atime_tv_sec;
	k.spoofed_mtime_tv_sec	= (long)u.spoofed_mtime_tv_sec;
	k.spoofed_ctime_tv_sec	= (long)u.spoofed_ctime_tv_sec;
	k.spoofed_atime_tv_nsec	= (long)u.spoofed_atime_tv_nsec;
	k.spoofed_mtime_tv_nsec	= (long)u.spoofed_mtime_tv_nsec;
	k.spoofed_ctime_tv_nsec	= (long)u.spoofed_ctime_tv_nsec;
	k.spoofed_blksize	= (unsigned long)u.spoofed_blksize;
	k.spoofed_blocks	= (unsigned long long)u.spoofed_blocks;

	if (mode == KS_KSTAT_UPDATE)
		err = susfs_update_sus_kstat(&k);
	else
		err = susfs_add_sus_kstat(&k);

	return ks_write_err(arg, offsetof(struct ksud_kstat, err), err);
}

/* ---------------- SET_UNAME ---------------- */
static int ks_set_uname(void __user *arg)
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

	err = susfs_set_uname(&k);
	return ks_write_err(arg, offsetof(struct ksud_uname, err), err);
}

/* ---------------- ENABLE_LOG ---------------- */
static int ks_enable_log(void __user *arg)
{
	struct ksud_log u;

	if (copy_from_user(&u, arg, sizeof(u)))
		return -EFAULT;
	susfs_set_log(u.enabled ? true : false);
	return ks_write_err(arg, offsetof(struct ksud_log, err), 0);
}

/* ---------------- ADD_OPEN_REDIRECT ---------------- */
static int ks_add_open_redirect(void __user *arg)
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
	err = susfs_add_open_redirect(&k);
out:
	return ks_write_err(arg, offsetof(struct ksud_open_redirect, err), err);
}

/* ---------------- SHOW_VERSION / VARIANT / FEATURES ---------------- */
static int ks_show_version(void __user *arg)
{
	struct ksud_version u;

	memset(&u, 0, sizeof(u));
	strscpy(u.susfs_version, SUSFS_VERSION, sizeof(u.susfs_version));
	u.err = 0;
	if (copy_to_user(arg, &u, sizeof(u)))
		return -EFAULT;
	return 0;
}

static int ks_show_variant(void __user *arg)
{
	struct ksud_variant u;

	memset(&u, 0, sizeof(u));
#ifdef SUSFS_VARIANT
	strscpy(u.susfs_variant, SUSFS_VARIANT, sizeof(u.susfs_variant));
#else
	strscpy(u.susfs_variant, "NON-GKI", sizeof(u.susfs_variant));
#endif
	u.err = 0;
	if (copy_to_user(arg, &u, sizeof(u)))
		return -EFAULT;
	return 0;
}

static int ks_show_features(void __user *arg)
{
	static const struct {
		const char *name;
	} feat[] = {
#ifdef CONFIG_KSU_SUSFS_SUS_PATH
		{ "SUS_PATH" },
#endif
#ifdef CONFIG_KSU_SUSFS_SUS_MOUNT
		{ "SUS_MOUNT" },
#endif
#ifdef CONFIG_KSU_SUSFS_SUS_KSTAT
		{ "SUS_KSTAT" },
#endif
#ifdef CONFIG_KSU_SUSFS_SPOOF_UNAME
		{ "SPOOF_UNAME" },
#endif
#ifdef CONFIG_KSU_SUSFS_OPEN_REDIRECT
		{ "OPEN_REDIRECT" },
#endif
#ifdef CONFIG_KSU_SUSFS_ENABLE_LOG
		{ "ENABLE_LOG" },
#endif
#ifdef CONFIG_KSU_SUSFS_SUS_MAP
		{ "SUS_MAP" },
#endif
		{ NULL },
	};
	struct ksud_features *u;
	int i, off = 0;

	u = kzalloc(sizeof(*u), GFP_KERNEL);
	if (!u)
		return -ENOMEM;
	for (i = 0; feat[i].name; i++) {
		int n = snprintf(u->enabled_features + off,
				 sizeof(u->enabled_features) - off,
				 "%s%s", off ? "," : "", feat[i].name);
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

/* ---------------- 分派表 ---------------- */
static int ksu_susfs_dispatch(unsigned int cmd, void __user *arg)
{
	if (!arg)
		return -EINVAL;

	switch (cmd) {
#ifdef CONFIG_KSU_SUSFS_SUS_PATH
	case CMD_SUSFS_ADD_SUS_PATH:
		return ks_add_sus_path(arg);
#endif
#ifdef CONFIG_KSU_SUSFS_SUS_KSTAT
	case CMD_SUSFS_ADD_SUS_KSTAT:
		return ks_sus_kstat(arg, KS_KSTAT_ADD);
	case CMD_SUSFS_UPDATE_SUS_KSTAT:
		return ks_sus_kstat(arg, KS_KSTAT_UPDATE);
	case CMD_SUSFS_ADD_SUS_KSTAT_STATICALLY:
		return ks_sus_kstat(arg, KS_KSTAT_ADD);
#endif
#ifdef CONFIG_KSU_SUSFS_SPOOF_UNAME
	case CMD_SUSFS_SET_UNAME:
		return ks_set_uname(arg);
#endif
#ifdef CONFIG_KSU_SUSFS_ENABLE_LOG
	case CMD_SUSFS_ENABLE_LOG:
		return ks_enable_log(arg);
#endif
#ifdef CONFIG_KSU_SUSFS_OPEN_REDIRECT
	case CMD_SUSFS_ADD_OPEN_REDIRECT:
		return ks_add_open_redirect(arg);
#endif
	case CMD_SUSFS_SHOW_VERSION:
		return ks_show_version(arg);
	case CMD_SUSFS_SHOW_VARIANT:
		return ks_show_variant(arg);
	case CMD_SUSFS_SHOW_ENABLED_FEATURES:
		return ks_show_features(arg);
	default:
		/*
		 * 不认识的命令：userspace 把 err 预置成 126(ERR_CMD_NOT_SUPPORTED)，
		 * 只要我们不写它，ksud 就会当成"内核不支持，跳过"（syscall.rs）。
		 */
		return 0;
	}
}

/*
 * 与 fs/reboot.c 里 apply_ksu_hooks.py 插入的调用保持一致的四参数签名。
 * 非 SUSFS 构建里这个符号由 kernel/supercall/supercall.c 提供，
 * 所以本文件整体被 #ifdef CONFIG_KSU_SUSFS 包住，不会重复定义。
 */
int ksu_handle_sys_reboot(int magic1, int magic2, unsigned int cmd, void __user **arg)
{
	void __user *argp;

	if (magic1 != (int)KSU_SC_MAGIC1)
		return -EINVAL;
	if (unlikely(!arg))
		return -EINVAL;

	argp = (void __user *)*arg;
	if (IS_ERR(argp)) {
		pr_err("KernelSU: susfs reboot: bad user arg\n");
		return -EINVAL;
	}

	if ((unsigned int)magic2 == KSU_SUSFS_MAGIC)
		return ksu_susfs_dispatch(cmd, argp);

	/* 其余（装 fd 等）保持 builtin 原行为 */
	return ksu_supercall_reboot_handler(arg);
}

#endif /* CONFIG_KSU_SUSFS */
