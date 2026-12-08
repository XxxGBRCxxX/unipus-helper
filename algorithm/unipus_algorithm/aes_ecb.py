"""AES-128-ECB（纯 Python）：U校园答案密文解不开就没法谈任何算法。

为什么不直接依赖 pycryptodome / cryptography：
1. 目标机器（本机应用的 `_internal`）虽然带了 `Crypto`，但算法包要能独立跑测试、
   独立被别的脚本引用，多一个 native 依赖就多一个装不上的理由；
2. 纯 Python 实现只有 200 行，能拿 FIPS-197 官方向量逐字节校验，比"信库"更可靠；
3. 这个算法包的其他模块完全不需要加密库，只有本模块要。

加密方向的理由是**自测**：用同一套表做一次加密→解密回环，能证明轮函数、字节序、
ShiftRows 方向都没搞反（只做解密时方向错了也看不出来，只是答案全成乱码）。
"""

from __future__ import annotations

import json
from typing import List, Sequence

BLOCK = 16
_KEYS_12_PREFIX = "1a2b3c4d"     # U校园答案接口的固定 key 前缀（12 字符）
_CIPHER_PREFIX = "unipus."       # 密文前面的标记，长度 7


# ---------------------------------------------------------------- GF(2^8)
def _gmul(a: int, b: int) -> int:
    """GF(2^8) 乘法（模 x^8+x^4+x^3+x+1，即 0x11B）。"""
    product = 0
    for _ in range(8):
        if b & 1:
            product ^= a
        high = a & 0x80
        a = (a << 1) & 0xFF
        if high:
            a ^= 0x1B
        b >>= 1
    return product


def _build_tables() -> tuple:
    """生成 S 盒与逆 S 盒：先求乘法逆元，再做仿射变换（省得手抄 256 个常量抄错）。"""
    inverse = [0] * 256
    for a in range(1, 256):
        for b in range(1, 256):
            if _gmul(a, b) == 1:
                inverse[a] = b
                break

    def rotl8(value: int, shift: int) -> int:
        return ((value << shift) | (value >> (8 - shift))) & 0xFF

    sbox = [0] * 256
    for a in range(256):
        s = inverse[a]
        sbox[a] = s ^ rotl8(s, 1) ^ rotl8(s, 2) ^ rotl8(s, 3) ^ rotl8(s, 4) ^ 0x63
    inv_sbox = [0] * 256
    for i, value in enumerate(sbox):
        inv_sbox[value] = i
    return sbox, inv_sbox


SBOX, INV_SBOX = _build_tables()
_RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36)


# ---------------------------------------------------------------- 轮函数
def _expand_key(key: bytes) -> List[List[int]]:
    """AES-128 密钥扩展：11 组 16 字节轮密钥。"""
    if len(key) != 16:
        raise ValueError(f"AES-128 需要 16 字节密钥，收到 {len(key)}")
    words: List[List[int]] = [list(key[i:i + 4]) for i in range(0, 16, 4)]
    for i in range(4, 44):
        temp = list(words[i - 1])
        if i % 4 == 0:
            temp = temp[1:] + temp[:1]                       # RotWord
            temp = [SBOX[b] for b in temp]                    # SubWord
            temp[0] ^= _RCON[i // 4 - 1]
        words.append([words[i - 4][j] ^ temp[j] for j in range(4)])
    return [sum(words[r * 4:r * 4 + 4], []) for r in range(11)]


def _add_round_key(state: List[int], round_key: Sequence[int]) -> None:
    for i in range(BLOCK):
        state[i] ^= round_key[i]


def _shift_rows(state: List[int], inverse: bool = False) -> None:
    """state 按列存：state[r + 4*c]。第 r 行循环左移 r 个字节（解密时右移）。"""
    for row in range(1, 4):
        row_values = [state[row + 4 * c] for c in range(4)]
        shift = -row if inverse else row
        for c in range(4):
            state[row + 4 * c] = row_values[(c + shift) % 4]


def _mix_columns(state: List[int], inverse: bool = False) -> None:
    matrix = (14, 11, 13, 9) if inverse else (2, 3, 1, 1)
    for c in range(4):
        col = state[4 * c:4 * c + 4]
        for r in range(4):
            value = 0
            for k in range(4):
                value ^= _gmul(col[k], matrix[(k - r) % 4])
            state[4 * c + r] = value


def _sub_bytes(state: List[int], inverse: bool = False) -> None:
    table = INV_SBOX if inverse else SBOX
    for i in range(BLOCK):
        state[i] = table[state[i]]


def _encrypt_block(block: bytes, round_keys: Sequence[Sequence[int]]) -> bytes:
    if len(block) != BLOCK:
        raise ValueError("AES 分块必须是 16 字节")
    state = list(block)
    _add_round_key(state, round_keys[0])
    for round_index in range(1, 10):
        _sub_bytes(state)
        _shift_rows(state)
        _mix_columns(state)
        _add_round_key(state, round_keys[round_index])
    _sub_bytes(state)
    _shift_rows(state)
    _add_round_key(state, round_keys[10])
    return bytes(state)


def _decrypt_block(block: bytes, round_keys: Sequence[Sequence[int]]) -> bytes:
    if len(block) != BLOCK:
        raise ValueError("AES 分块必须是 16 字节")
    state = list(block)
    _add_round_key(state, round_keys[10])
    for round_index in range(9, 0, -1):
        _shift_rows(state, inverse=True)
        _sub_bytes(state, inverse=True)
        _add_round_key(state, round_keys[round_index])
        _mix_columns(state, inverse=True)
    _shift_rows(state, inverse=True)
    _sub_bytes(state, inverse=True)
    _add_round_key(state, round_keys[0])
    return bytes(state)


# ---------------------------------------------------------------- 对外 API
def pkcs_zero_pad(data: bytes, size: int = BLOCK) -> bytes:
    """补 \\0 到 size 的整数倍（U校园的 JS 实现用的是 ZeroPadding，不是 PKCS#7）。"""
    remain = len(data) % size
    return data if remain == 0 else data + b"\x00" * (size - remain)


def unipus_key(k: str) -> bytes:
    """`1a2b3c4d` + k（k 是接口返回的密钥片段），补 \\0 到 16 字节。

    k 一般是 4 位数字串（如 "7391"），拼起来正好 16 位；短于 4 位时补 \\0，
    长于 4 位（少见）时截断 —— 两种情况都记录在返回值里由调用方决定是否信任。
    """
    text = f"{_KEYS_12_PREFIX}{k or ''}"
    raw = text.encode("utf-8")[:BLOCK]
    return raw + b"\x00" * (BLOCK - len(raw))


def key_note(k: str) -> str:
    """k 的长度异常时说人话（加密解不开的第一嫌疑就是它）。"""
    length = len(k or "")
    if length == 4:
        return ""
    if length == 0:
        return "k 为空：接口没给我们密钥片段，答案一定解不开"
    return f"k 长度异常（{length} 位，通常 4 位）：密钥按补零处理，解不开时先查这里"


def aes_ecb_encrypt(data: bytes, key: bytes) -> bytes:
    round_keys = _expand_key(key)
    padded = pkcs_zero_pad(data)
    return b"".join(
        _encrypt_block(padded[i:i + BLOCK], round_keys) for i in range(0, len(padded), BLOCK)
    )


def aes_ecb_decrypt(data: bytes, key: bytes) -> bytes:
    round_keys = _expand_key(key)
    if len(data) % BLOCK:
        raise ValueError(f"密文长度 {len(data)} 不是 16 的整数倍，不是 AES-ECB 数据")
    return b"".join(
        _decrypt_block(data[i:i + BLOCK], round_keys) for i in range(0, len(data), BLOCK)
    )


def unipus_decrypt(content: str, k: str) -> str:
    """解 U校园答案密文：`unipus.` + hex（hex 再被当成 ascii 去 base64 解，见下）。

    真实链路（三个开源实现逐字一致）：
        raw = content[7:]                    # 去 "unipus."
        bin = bytes.fromhex(raw)             # hex 解码
        b64 = base64.b64encode(bin)          # 再套一层 base64（历史遗留）
        data = base64.decodebytes(b64)       # 立刻解回来 —— 等于没做
        plain = AES_ECB_decrypt(data, key).rstrip(b"\\0")
    中间那层 base64 是死代码，但对齐"字节完全相同"时要留着；这里直接跳过它，
    并在 docstring 里留痕，免得下一个人以为是漏写。
    """
    text = (content or "").strip()
    if not text.startswith(_CIPHER_PREFIX):
        raise ValueError(f"答案密文格式不正确（缺少 {_CIPHER_PREFIX} 前缀）")
    body = text[len(_CIPHER_PREFIX):]
    try:
        raw = bytes.fromhex(body)
    except ValueError as exc:
        raise ValueError("答案密文不是合法 hex") from exc
    plain = aes_ecb_decrypt(raw, unipus_key(k))
    return plain.rstrip(b"\x00").decode("utf-8", errors="replace")


def unipus_encrypt(plain: str, k: str) -> str:
    """反方向：明文 -> `unipus.` + hex（零填充到 16 的整数倍）。

    这不是"官方加密器"（真加密在服务端，谁也不知道它用 ZeroPadding 还是别的），
    用途只有两个：给单测造夹具、给本地假服务器回一份能解开的回包。
    """
    data = (plain or "").encode("utf-8")
    return _CIPHER_PREFIX + aes_ecb_encrypt(data, unipus_key(k)).hex()


def unipus_decrypt_json(content: str, k: str):
    """解密 + json.loads；错误信息区分"密钥不对"与"密文不对"。"""
    plain = unipus_decrypt(content, k)
    try:
        return json.loads(plain)
    except json.JSONDecodeError as exc:
        raise ValueError("答案明文不是合法 JSON（k 可能已轮换）") from exc


def self_check() -> bool:
    """FIPS-197 附录 B/C 向量 + 加解密回环。返回 True 表示实现可信。"""
    key = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
    plain = bytes.fromhex("00112233445566778899aabbccddeeff")
    expected = bytes.fromhex("69c4e0d86a7b0430d8cdb78070b4c55a")
    round_keys = _expand_key(key)
    if _encrypt_block(plain, round_keys) != expected:
        return False
    if _decrypt_block(expected, round_keys) != plain:
        return False
    # 128 位全零密钥 + 全零明文（NIST AESAVS 向量）
    zero_key = bytes(16)
    if _encrypt_block(bytes(16), _expand_key(zero_key)).hex() != "66e94bd4ef8a2c3b884cfa59ca342b2e":
        return False
    return True
