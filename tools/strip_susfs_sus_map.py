#!/usr/bin/env python3
"""把 susfs4ksu 的 5.4 内核补丁过滤成本树可以直接 apply 的版本。

真机内核树（PixelOS-Devices/android_kernel_nothing_sm7325 @ 2d57aeab5000，CAF sm7325 5.4）
实测：`git apply` 只有两处 hunk 打不上，其余 10 个文件全部成功（带 offset）：

  fs/proc/base.c       hunk #8  ...  p->mode = vma->vm_file->f_mode;
  fs/proc/task_mmu.c   hunk #3  ...  show_vma_header_prefix(m, start, end, ...)

这两处都是 **CONFIG_KSU_SUSFS_SUS_MAP**（隐藏 /proc/pid/[maps|smaps...]）的挂点，
CAF 的 task_mmu.c / base.c 与 mainline 5.4 结构不同（vma->vm_ops->name / show_smap 拆分差异）。

处理：整块丢掉这两个 hunk，编译时把 CONFIG_KSU_SUSFS_SUS_MAP 关掉；
其余 SUSFS 功能（sus_path / sus_mount / sus_kstat / spoof_uname / hide_symbols /
cmdline spoof / open_redirect）不受影响。

用法:
  python3 tools/strip_susfs_sus_map.py <原补丁> <输出补丁>
退出码 0 = 过滤后 `git apply --check` 应当可以通过（由 CI 再次校验）。
"""
import pathlib
import re
import sys

DROP_NEEDLES = (
    "p->mode = vma->vm_file->f_mode;",
    "show_vma_header_prefix(m, start, end, flags, pgoff, dev, ino)",
)


def split_hunks(text: str):
    """把补丁切成 [(filename, [chunk_lines...])]，file 头 + 每个 hunk 一个 chunk。"""
    files = []          # [(file_header_lines, [hunk_lines,...])]
    cur_header = None
    cur_hunks = []
    cur_hunk = None

    for line in text.splitlines(keepends=True):
        if line.startswith("diff --git "):
            if cur_hunk is not None:
                cur_hunks.append(cur_hunk)
                cur_hunk = None
            if cur_header is not None:
                files.append((cur_header, cur_hunks))
            cur_header = [line]
            cur_hunks = []
            continue
        if cur_header is None:
            continue
        if line.startswith("@@"):
            if cur_hunk is not None:
                cur_hunks.append(cur_hunk)
            cur_hunk = [line]
            continue
        if cur_hunk is None:
            cur_header.append(line)
        else:
            cur_hunk.append(line)
    if cur_hunk is not None:
        cur_hunks.append(cur_hunk)
    if cur_header is not None:
        files.append((cur_header, cur_hunks))
    return files


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    src = pathlib.Path(sys.argv[1])
    dst = pathlib.Path(sys.argv[2])
    text = src.read_text(encoding="utf-8", errors="surrogateescape")

    files = split_hunks(text)
    out = []
    dropped = []
    for header, hunks in files:
        name = header[0].strip()
        kept = []
        for h in hunks:
            body = "".join(h)
            if any(n in body for n in DROP_NEEDLES):
                dropped.append((name, h[0].strip()))
                continue
            kept.append(h)
        if not kept:
            # 整文件都被丢掉（本补丁里不会发生，发生就说明判断错了）
            dropped.append((name, "<entire file dropped>"))
            continue
        out.extend(header)
        for h in kept:
            out.extend(h)
    dst.write_text("".join(out), encoding="utf-8", errors="surrogateescape", newline="")

    print(f"files: {len(files)} -> {len(out) and 'kept'}")
    for name, h in dropped:
        print(f"DROPPED hunk in {name}: {h}")
    if not dropped:
        print("WARN: 没有匹配到任何 hunk，补丁可能换版本了")

    # 断言：丢掉的必须正好是 SUS_MAP 那两处
    if len(dropped) != 2:
        print(f"FAIL 期望丢 2 个 hunk，实际 {len(dropped)}")
        return 1
    if not any("fs/proc/base.c" in n for n, _ in dropped):
        print("FAIL 没有丢 fs/proc/base.c 的 hunk")
        return 1
    if not any("fs/proc/task_mmu.c" in n for n, _ in dropped):
        print("FAIL 没有丢 fs/proc/task_mmu.c 的 hunk")
        return 1
    if src.read_text(encoding="utf-8", errors="surrogateescape") == dst.read_text(
        encoding="utf-8", errors="surrogateescape"
    ):
        print("FAIL 输出与输入相同")
        return 1
    if not re.search(r"^diff --git ", dst.read_text(encoding="utf-8", errors="surrogateescape"), re.M):
        print("FAIL 输出不是补丁")
        return 1
    print("OK filtered (SUS_MAP hunks stripped)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
