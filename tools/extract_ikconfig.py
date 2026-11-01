#!/usr/bin/env python3
"""从 arm64 Image 里抽出内嵌的 .config（依赖 CONFIG_IKCONFIG=y）。

用途：upload-artifact 默认不上传隐藏文件（.config 就会被丢掉），
但内核自己内嵌了配置，抽出来比工件更权威——这就是真正编译进内核的那份 config。

用法: python tools/extract_ikconfig.py <Image> [out.txt]
退出码 0 = 成功写出；1 = Image 里没有 IKCONFIG
"""
import sys, zlib, pathlib

def extract(img_bytes: bytes):
    off = 0
    cands = []
    while True:
        off = img_bytes.find(b'\x1f\x8b\x08', off)
        if off < 0:
            break
        try:
            d = zlib.decompressobj(16 + zlib.MAX_WBITS)
            out = d.decompress(img_bytes[off:off + 2_000_000])
            if b'CONFIG_IKCONFIG=y' in out:
                cands.append((off, out))
        except Exception:
            pass
        off += 1
    return cands

def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    img_path = pathlib.Path(sys.argv[1])
    data = img_path.read_bytes()
    cands = extract(data)
    if not cands:
        print(f'FAIL: {img_path} 里没有内嵌 config（CONFIG_IKCONFIG?）')
        return 1
    off, cfg = cands[0]
    out_path = pathlib.Path(sys.argv[2]) if len(sys.argv) > 2 else img_path.with_name('Image.ikconfig')
    out_path.write_bytes(cfg)
    lines = cfg.decode('utf-8', 'replace').splitlines()
    print(f'OK: offset={hex(off)} bytes={len(cfg)} lines={len(lines)} -> {out_path}')
    return 0

if __name__ == '__main__':
    sys.exit(main())
