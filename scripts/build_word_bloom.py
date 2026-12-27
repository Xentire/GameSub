from __future__ import annotations

"""从英文词表生成 OCR 乱码过滤用的布隆过滤器数据文件。

用法：
    python scripts/build_word_bloom.py <词表文件> [输出路径]

词表文件为纯文本，每行一个单词（例如 dwyl/english-words 的 words_alpha.txt）。
输出默认写到 gamesub/data/en_words.bloom；哈希算法必须与
gamesub.subtitle._bloom_has 保持一致（blake2b-128，双哈希，4 个探测位）。
"""

import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = ROOT / "gamesub" / "data" / "en_words.bloom"
BITS = 1 << 20  # 131072 字节
HASHES = 4


def _positions(word: str, total_bits: int):
    digest = hashlib.blake2b(word.encode("ascii", "ignore"), digest_size=16).digest()
    h1 = int.from_bytes(digest[:8], "little")
    h2 = int.from_bytes(digest[8:], "little") | 1
    for index in range(HASHES):
        yield (h1 + index * h2) % total_bits


def build_bloom(words, total_bits: int = BITS) -> bytes:
    data = bytearray(total_bits // 8)
    count = 0
    for word in words:
        word = word.strip().lower()
        if len(word) < 2 or not word.isalpha() or not word.isascii():
            continue
        for bit in _positions(word, total_bits):
            data[bit >> 3] |= 1 << (bit & 7)
        count += 1
    print(f"[bloom] 写入 {count} 个单词，{len(data)} 字节")
    return bytes(data)


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 1
    source = Path(argv[0])
    output = Path(argv[1]) if len(argv) > 1 else DEFAULT_OUTPUT
    if not source.is_file():
        print(f"[bloom] 找不到词表：{source}")
        return 1
    words = source.read_text(encoding="utf-8", errors="ignore").splitlines()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(build_bloom(words))
    print(f"[bloom] 已输出：{output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
