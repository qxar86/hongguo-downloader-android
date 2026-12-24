#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
红果短剧下载器 (csp_HongGuo 逆向复刻)
=====================================
来源: spider.jar -> com.github.catvod.spider.HongGuo
      + com.github.catvod.spider.merge.hg.StreamServer / Mp4Cenc / c.CencHelper

用法:
    python hongguo_downloader.py                           # 交互模式: 提示输入 id,
                                                           # 列出可下载分辨率, 选档后下载
    python hongguo_downloader.py -i                        # 同上 (交互模式)
    python hongguo_downloader.py -i <series_id>            # 已知 id, 只交互选集数/分辨率
    python hongguo_downloader.py <series_id>               # 只给 id: 进入交互模式, 依次问集数/分辨率/线程数
                                                           # (想直接批量下载就加下载选项, 如 -e / -q / -t)
    python hongguo_downloader.py <series_id> -e all -q 1080 # 批量模式: 不提问, 默认全集 1080p
    python hongguo_downloader.py <series_id> -e 1-5        # 只下 1~5 集
    python hongguo_downloader.py <series_id> -e 1,3,5 -q 720
    python hongguo_downloader.py <series_id> -t 8        # 同时下载 8 集 (默认 5, 范围 1-16)
    python hongguo_downloader.py <series_id> -t 1        # 单线程顺序下载
    python hongguo_downloader.py <series_id> -r 3        # 下载失败最多再重试 3 次 (默认 10 次)
    python hongguo_downloader.py <series_id> --merge       # 全集下完后按集序合并成一个
                                                           # 整体视频 (ffmpeg 流拷贝不重编码;
                                                           # 交互模式会在选档后询问是否合并)
    python hongguo_downloader.py --vid <vid>               # 只下单集 (vid = 每集 id)
    python hongguo_downloader.py <series_id> --list        # 只看剧名/集数, 不下载
    python hongguo_downloader.py "https://hongguoduanju.com/detail?series_id=xxxx"
    python hongguo_downloader.py "https://hongguoduanju.com/player/xxxx"
                                                           # 播放页链接: /player/ 后面的数字就是 series_id,
                                                           # 与详情页链接等价, 整剧下载 (原先的输入方式不变)

解密方式 (优先 ffmpeg):
    若本 py 文件同目录下有 ffmpeg / ffmpeg.exe (或系统 PATH 里有 ffmpeg, 或环境变量
    FFMPEG 指向它), 优先用 ffmpeg 解密:
        ffmpeg -decryption_key <内容密钥hex> -i 加密.mp4 -c copy 明文.mp4
    (ffmpeg 的 mov 解复用器原生支持 cenc-aes-ctr, 实测与 Python 解密同样全片 0 解码错误,
     且是流拷贝、速度快得多。) 找不到 ffmpeg 或 ffmpeg 解密失败时, 自动回退到内置的
    Python CENC 解密 (见链路第 5 步), 结果一致。

id 说明:
    series_id 是剧 id (详情页 URL 里的那个), vid 是单集 id (详情数据 vid_list 里每集一个)。
    位置参数给 series_id; 给单集 vid 时用 --vid, 或直接给 vid 也行 (自动识别:
    先按 series 查详情, 查不到就当 vid 下单集)。

链路 (与 jar 一致):
    1. GET  https://hongguoduanju.com/detail?series_id={id}
            页面 _ROUTER_DATA -> loaderData.detail_page.seriesDetail
            {series_name, series_cover, series_intro, vid_list:[vid,...]}
    2. POST https://api5-normal-sinfonlineb.fqnovel.com/novel/player/multi_video_model/v1/
            params/body 与 jar 的 StreamServer.videoModel 完全一致
            -> data[vid].video_model -> video_list[{definition, main_url,
               encrypt_info:{spade_a, kid, cenc-aes-ctr}, video_meta}]
       注: jar 里这一步还套了 Signing.coreSixgod (X-Gorgon/X-Medusa 六神签),
           但 2026-10-24 实测该接口不验签, 无签名头直接 POST 即返回 code=0
           和完整 video_model, 故本脚本不做签名 (若日后服务端开始验签,
           报错会是签名类错误, 需再移植 merge.hg.Signing)。
    3. 内容密钥: Mp4Cenc.deriveContentKey(spade_a) -> 16B AES key (见函数注释)
    4. main_url 有三种返回形态 (同 vid 不同请求都出现过, _resolve_url 全兼容):
            明文 https / base64(明文 https) / spade 加密串 (须 model 带 key_seed,
            走 StreamServer.decryptSpadeUrl)。jar 本身只处理明文与 spade 两种,
            拿到 base64 形态会把 base64 串当 URL 请求而失败。
    5. 下载 main_url (CENC 加密的 mp4), 按 c.CencHelper.decryptCenc 解密:
            AES-128-CTR, 每 sample 用 senc 里的 IV (tenc 声明的 iv_size, 右补 0 到 16B),
            sample 偏移/大小由 stsz/stsc/stco(co64) 展开;
            moov 打补丁: encv/enca -> sinf/frma 原格式 (hvc1/mp4a 等),
            sinf/senc/saio/saiz/sgpd/sbgp 改名为 free。
       产物是可直接播放的明文 mp4 (实测 hevc+aac, ffmpeg 解码无错)。

依赖:
    必需: requests            (pip install requests)
    可选: pycryptodome         (pip install pycryptodome, AES 加速;
                                不装也能跑, 自动用内置纯 Python AES, 慢一些)
"""

import argparse
import gzip
import base64
import hashlib
import json
import os
import random
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

try:
    import requests
except ImportError:
    sys.exit("缺少 requests, 先执行: pip install requests")

# ----------------------------------------------------------------------------
# 常量 (与 jar 对齐)
# ----------------------------------------------------------------------------
SITE = "https://hongguoduanju.com"
# 取流端点 (2026-12-22 按 HGTV 1.4.2.9 对齐: a/b/c 三机房轮换)
VIDEO_URL = "https://api5-normal-sinfonlinea.fqnovel.com/novel/player/multi_video_model/player/v1"
VIDEO_URL_ALT = "https://api5-normal-sinfonlineb.fqnovel.com/novel/player/multi_video_model/player/v1"
VIDEO_URL_C = "https://api5-normal-sinfonlinec.fqnovel.com/novel/player/multi_video_model/player/v1"
VIDEO_HOSTS = (VIDEO_URL, VIDEO_URL_ALT, VIDEO_URL_C)
DETAIL_API_URL = "https://api5-normal-sinfonlinea.fqnovel.com/novel/player/multi_video_detail/preload/v1"
DETAIL_API_URL_ALT = "https://api5-normal-sinfonlineb.fqnovel.com/novel/player/multi_video_detail/preload/v1"
WEB_UA = ("Mozilla/5.0 (Linux; Android 12) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
APP_UA = ("com.phoenix.read/71332 (Linux; U; Android 16; zh_CN; 25053RT47C; "
          "Build/BP2A.250605.031.A3; Cronet/TTNetVersion:04657795 2026-01-23 "
          "QuicVersion:c67e9834 2025-09-08)")
MEDIA_UA = "com.phoenix.read/71332"
QUALITY_ORDER = ["2160", "1440", "1080", "720", "576", "540", "480", "360"]

__VERSION__ = "2026-12-24.3"  # 每次改动加一档, 启动时打印, 供截图核对版本

# 固定设备标识 (2026-10-28 用户提供, 替换原来每次随机生成的):
# 之前每次启动都随机生成 device_id/install_id, 现在默认用下面这组固定值
# (命令行 --device-id/--install-id 仍可覆盖)。注意: 这两个值会随代码
# 一起出现, 推到公开仓库就等于公开, 介意的话不要推 GitHub。
DEFAULT_DEVICE_ID = "41154853790009"
DEFAULT_INSTALL_ID = "41154853794105"

SESSION = requests.Session()
SESSION.headers.update({"Accept-Encoding": "identity"})
# 默认连接池 pool_maxsize=10: 5 线程 x 4 分段 = 20 条连接会排队/被丢弃重连,
# 实测聚合速度反而减半。放大连接池到 64。
_adapter = requests.adapters.HTTPAdapter(pool_connections=16, pool_maxsize=64)
SESSION.mount("https://", _adapter)
SESSION.mount("http://", _adapter)

# --- video_model 空响应风暴的全局冷却 (2026-10-28 漫剧实测) -------------
# 服务端有时进入"HTTP 200 但 body 0 字节"的空响应期 (同一 vid 连试 30 次
# 全空), 疑似按 IP/频率限流。旧逻辑内层 3 次重试只隔 0.6/1.2 秒、5 线程
# 并发等于 5 倍速刷接口, 反而把限流刷得更狠, 表现为"漫剧 220 集下不动、
# 其他分类能下" (其他分类多半是接口健康时下的, 并非分类本身有差异:
# 漫剧详情页/video_model/加密/解密全链路与普通剧实测一致)。
# 做法: 任一线程撞到空响应, 就把全局冷却时间推后 8~15 秒, 所有线程下次
# 请求 video_model 前先等冷却过去, 再用 2/4/6/8 秒的慢速间隔重试。
# 风暴要靠等过去, 不是靠多刷。
_EMPTY_UNTIL = 0.0
_EMPTY_LOCK = threading.Lock()


def _wait_empty_cooldown():
    """等全局空响应冷却过去 (多线程共用, 避免并发刷接口加重限流)。"""
    while True:
        with _EMPTY_LOCK:
            remain = _EMPTY_UNTIL - time.time()
        if remain <= 0:
            return
        time.sleep(min(remain, 2.0))


def _mark_empty_response():
    """撞到一次空响应: 把冷却时间推后 8~15 秒 (随机抖动防齐步)。"""
    with _EMPTY_LOCK:
        global _EMPTY_UNTIL
        _EMPTY_UNTIL = max(_EMPTY_UNTIL, time.time() + random.uniform(8, 15))


def log(*a):
    print(*a, flush=True)


def retry(fn, times=3, desc="", base_delay=0.6):
    """通用重试: 失败后按 base_delay*(1..n-1) 秒 + 0~0.5 秒抖动等待。
    video_model 这类易限流的接口用更大的 base_delay (慢速重试)。"""
    last = None
    for i in range(times):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            last = e
            if i + 1 < times:
                time.sleep(base_delay * (i + 1) + random.uniform(0, 0.5))
    raise RuntimeError(f"{desc} 失败(重试{times}次): {last}")


def random_device_id():
    # jar: String.valueOf((long)(Math.random()*4875422447187506176 + 4861130398305394688))
    # 2026-10-28 起默认改用上面固定的 DEFAULT_DEVICE_ID/DEFAULT_INSTALL_ID,
    # 本函数仅保留作备用 (例如用户想恢复随机时调用)。
    return str(random.randint(4861130398305394688, 4861130398305394688 + 4875422447187506176))


# ----------------------------------------------------------------------------
# AES: 优先 pycryptodome / cryptography, 否则内置纯 Python 实现
# ----------------------------------------------------------------------------
_AES_BACKEND = None
try:
    from Crypto.Cipher import AES as _CryptoAES
    from Crypto.Util import Counter as _CryptoCounter
    _AES_BACKEND = "pycryptodome"
except ImportError:
    try:
        from cryptography.hazmat.primitives.ciphers import (
            Cipher as _Cipher, algorithms as _algorithms, modes as _modes)
        _AES_BACKEND = "cryptography"
    except ImportError:
        _AES_BACKEND = "pure"

# --- 纯 Python AES (仅作兜底: ECB encrypt/decrypt block) ---
_SBOX = (
    0x63,0x7c,0x77,0x7b,0xf2,0x6b,0x6f,0xc5,0x30,0x01,0x67,0x2b,0xfe,0xd7,0xab,0x76,
    0xca,0x82,0xc9,0x7d,0xfa,0x59,0x47,0xf0,0xad,0xd4,0xa2,0xaf,0x9c,0xa4,0x72,0xc0,
    0xb7,0xfd,0x93,0x26,0x36,0x3f,0xf7,0xcc,0x34,0xa5,0xe5,0xf1,0x71,0xd8,0x31,0x15,
    0x04,0xc7,0x23,0xc3,0x18,0x96,0x05,0x9a,0x07,0x12,0x80,0xe2,0xeb,0x27,0xb2,0x75,
    0x09,0x83,0x2c,0x1a,0x1b,0x6e,0x5a,0xa0,0x52,0x3b,0xd6,0xb3,0x29,0xe3,0x2f,0x84,
    0x53,0xd1,0x00,0xed,0x20,0xfc,0xb1,0x5b,0x6a,0xcb,0xbe,0x39,0x4a,0x4c,0x58,0xcf,
    0xd0,0xef,0xaa,0xfb,0x43,0x4d,0x33,0x85,0x45,0xf9,0x02,0x7f,0x50,0x3c,0x9f,0xa8,
    0x51,0xa3,0x40,0x8f,0x92,0x9d,0x38,0xf5,0xbc,0xb6,0xda,0x21,0x10,0xff,0xf3,0xd2,
    0xcd,0x0c,0x13,0xec,0x5f,0x97,0x44,0x17,0xc4,0xa7,0x7e,0x3d,0x64,0x5d,0x19,0x73,
    0x60,0x81,0x4f,0xdc,0x22,0x2a,0x90,0x88,0x46,0xee,0xb8,0x14,0xde,0x5e,0x0b,0xdb,
    0xe0,0x32,0x3a,0x0a,0x49,0x06,0x24,0x5c,0xc2,0xd3,0xac,0x62,0x91,0x95,0xe4,0x79,
    0xe7,0xc8,0x37,0x6d,0x8d,0xd5,0x4e,0xa9,0x6c,0x56,0xf4,0xea,0x65,0x7a,0xae,0x08,
    0xba,0x78,0x25,0x2e,0x1c,0xa6,0xb4,0xc6,0xe8,0xdd,0x74,0x1f,0x4b,0xbd,0x8b,0x8a,
    0x70,0x3e,0xb5,0x66,0x48,0x03,0xf6,0x0e,0x61,0x35,0x57,0xb9,0x86,0xc1,0x1d,0x9e,
    0xe1,0xf8,0x98,0x11,0x69,0xd9,0x8e,0x94,0x9b,0x1e,0x87,0xe9,0xce,0x55,0x28,0xdf,
    0x8c,0xa1,0x89,0x0d,0xbf,0xe6,0x42,0x68,0x41,0x99,0x2d,0x0f,0xb0,0x54,0xbb,0x16)
_INV_SBOX = [0] * 256
for _i, _v in enumerate(_SBOX):
    _INV_SBOX[_v] = _i
_RCON = (0x01,0x02,0x04,0x08,0x10,0x20,0x40,0x80,0x1b,0x36,0x6c,0xd8,0xab,0x4d)


def _gmul(a, b):
    p = 0
    for _ in range(8):
        if b & 1:
            p ^= a
        hi = a & 0x80
        a = (a << 1) & 0xFF
        if hi:
            a ^= 0x1B
        b >>= 1
    return p


# 预乘表 (MixColumns 用), 避免逐块现算 _gmul 把纯 Python 后端拖得太慢
_MUL = {m: [_gmul(x, m) for x in range(256)] for m in (2, 3, 9, 11, 13, 14)}


class _PureAES:
    """最小 AES (128/192/256) 块加解密, 只供兜底。"""

    def __init__(self, key):
        nk = len(key) // 4
        self.nr = nk + 6
        w = [list(key[i * 4:(i + 1) * 4]) for i in range(nk)]
        for i in range(nk, 4 * (self.nr + 1)):
            t = list(w[-1])
            if i % nk == 0:
                t = [_SBOX[t[1]] ^ _RCON[i // nk - 1], _SBOX[t[2]], _SBOX[t[3]], _SBOX[t[0]]]
            elif nk > 6 and i % nk == 4:
                t = [_SBOX[x] for x in t]
            w.append([w[i - nk][j] ^ t[j] for j in range(4)])
        self._rk = [[w[r * 4 + c][row] for c in range(4) for row in range(4)]
                    for r in range(self.nr + 1)]

    @staticmethod
    def _shift(s, inv=False):
        # state 为列主序 list[16], s[r + 4c]
        out = [0] * 16
        for r in range(4):
            for c in range(4):
                src_c = (c + r) % 4 if not inv else (c - r) % 4
                out[r + 4 * c] = s[r + 4 * src_c]
        return out

    @staticmethod
    def _mix(s, inv=False):
        out = [0] * 16
        for c in range(4):
            a = s[4 * c:4 * c + 4]
            if not inv:
                out[4 * c + 0] = _MUL[2][a[0]] ^ _MUL[3][a[1]] ^ a[2] ^ a[3]
                out[4 * c + 1] = a[0] ^ _MUL[2][a[1]] ^ _MUL[3][a[2]] ^ a[3]
                out[4 * c + 2] = a[0] ^ a[1] ^ _MUL[2][a[2]] ^ _MUL[3][a[3]]
                out[4 * c + 3] = _MUL[3][a[0]] ^ a[1] ^ a[2] ^ _MUL[2][a[3]]
            else:
                out[4 * c + 0] = _MUL[14][a[0]] ^ _MUL[11][a[1]] ^ _MUL[13][a[2]] ^ _MUL[9][a[3]]
                out[4 * c + 1] = _MUL[9][a[0]] ^ _MUL[14][a[1]] ^ _MUL[11][a[2]] ^ _MUL[13][a[3]]
                out[4 * c + 2] = _MUL[13][a[0]] ^ _MUL[9][a[1]] ^ _MUL[14][a[2]] ^ _MUL[11][a[3]]
                out[4 * c + 3] = _MUL[11][a[0]] ^ _MUL[13][a[1]] ^ _MUL[9][a[2]] ^ _MUL[14][a[3]]
        return out

    def encrypt_block(self, block):
        s = [block[i] ^ self._rk[0][i] for i in range(16)]
        for rnd in range(1, self.nr):
            s = [_SBOX[x] for x in s]
            s = self._mix(self._shift(s))
            s = [s[i] ^ self._rk[rnd][i] for i in range(16)]
        s = [_SBOX[x] for x in s]
        s = self._shift(s)
        return bytes(s[i] ^ self._rk[self.nr][i] for i in range(16))

    def decrypt_block(self, block):
        s = [block[i] ^ self._rk[self.nr][i] for i in range(16)]
        for rnd in range(self.nr - 1, 0, -1):
            s = self._shift(s, inv=True)
            s = [_INV_SBOX[x] for x in s]
            s = [s[i] ^ self._rk[rnd][i] for i in range(16)]
            s = self._mix(s, inv=True)
        s = self._shift(s, inv=True)
        s = [_INV_SBOX[x] for x in s]
        return bytes(s[i] ^ self._rk[0][i] for i in range(16))


from functools import lru_cache


@lru_cache(maxsize=8)
def _pure_aes(key):
    return _PureAES(key)


def _ecb_encrypt_block(key, block):
    if _AES_BACKEND == "pycryptodome":
        return _CryptoAES.new(key, _CryptoAES.MODE_ECB).encrypt(block)
    if _AES_BACKEND == "cryptography":
        enc = _Cipher(_algorithms.AES(key), _modes.ECB()).encryptor()
        return enc.update(block) + enc.finalize()
    return _pure_aes(key).encrypt_block(block)


def aes_ctr_crypt(key, iv16, data):
    """AES-CTR (加解密同形), iv16 为 16B 初始计数器, 大端递增。与 Java AES/CTR/NoPadding 一致。"""
    if not data:
        return b""
    if _AES_BACKEND == "pycryptodome":
        ctr = _CryptoCounter.new(128, initial_value=int.from_bytes(iv16, "big"))
        return _CryptoAES.new(key, _CryptoAES.MODE_CTR, counter=ctr).decrypt(data)
    if _AES_BACKEND == "cryptography":
        dec = _Cipher(_algorithms.AES(key), _modes.CTR(iv16)).decryptor()
        return dec.update(data) + dec.finalize()
    # 纯 Python: 逐块生成密钥流
    aes = _pure_aes(key)
    counter = int.from_bytes(iv16, "big")
    out = bytearray(len(data))
    for off in range(0, len(data), 16):
        ks = aes.encrypt_block(counter.to_bytes(16, "big"))
        chunk = data[off:off + 16]
        for i, b in enumerate(chunk):
            out[off + i] = b ^ ks[i]
        counter += 1
    return bytes(out)


def aes_cbc_decrypt(key, iv, data):
    """AES-CBC NoPadding 解密 (长度须为 16 的倍数)。"""
    if not data:
        return b""
    data = data[:len(data) - (len(data) % 16)]
    if _AES_BACKEND == "pycryptodome":
        return _CryptoAES.new(key, _CryptoAES.MODE_CBC, iv[:16]).decrypt(data)
    if _AES_BACKEND == "cryptography":
        dec = _Cipher(_algorithms.AES(key), _modes.CBC(iv[:16])).decryptor()
        return dec.update(data) + dec.finalize()
    aes = _pure_aes(key)
    out = bytearray()
    prev = iv[:16]
    for off in range(0, len(data), 16):
        blk = data[off:off + 16]
        dec = aes.decrypt_block(blk)
        out.extend(d ^ p for d, p in zip(dec, prev))
        prev = blk
    return bytes(out)


def b64decode_loose(s):
    """Util.b64decode: 补齐 padding, 标准表失败再试 URL 安全表。"""
    s = (s or "").strip()
    s += "=" * ((-len(s)) % 4)
    try:
        return base64.b64decode(s)
    except Exception:
        try:
            return base64.urlsafe_b64decode(s)
        except Exception:
            return b""


# ----------------------------------------------------------------------------
# spade: 内容密钥派生 + URL 解密 (Mp4Cenc.deriveContentKey / StreamServer.decryptSpadeUrl)
# ----------------------------------------------------------------------------
def derive_content_key(spade_a):
    """spade_a(base64) -> 16B 内容密钥。逐行对应 Mp4Cenc.deriveContentKey:
    raw = b64decode(spade_a)
    n   = len(raw) - (raw[0]^raw[1]^raw[2]) + 47; 越界则 n = len(raw)-1; 须 >=33
    buf = raw[1:1+n], 逐字节: out[i] = (-21 - bitCount(i) + (prev_parity_byte ^ buf[i])) & 0xFF
          其中 prev 初始 even=246, odd=85, 每步用同奇偶的上一个原始字节更新
    key = buf[1:33] 当作 32 个 hex 字符解码成的 16B
    """
    raw = b64decode_loose(spade_a)
    if len(raw) < 3:
        raise RuntimeError("spade_a too short")
    n = len(raw) - (raw[0] ^ raw[1] ^ raw[2]) + 47
    if n <= 0 or n + 1 > len(raw):
        n = len(raw) - 1
    if n < 33:
        raise RuntimeError("spade_a length invalid")
    buf = bytearray(raw[1:1 + n])
    prev_even, prev_odd = 246, 85
    for i in range(n):
        orig = buf[i]
        if i & 1:
            x = prev_odd
            prev_odd = orig
        else:
            x = prev_even
            prev_even = orig
        buf[i] = ((-21 - bin(i).count("1")) + (x ^ orig)) & 0xFF
    return bytes.fromhex(bytes(buf[1:33]).decode("ascii"))


_SPADE_CONST = bytes.fromhex(
    "4dd4c2e6b83162090e52b3c7a6733ba41cb2462b829ab58a196b39db57177524"
    "f49baf7f08e8d68d26a72e37c1a95a2f1f05a51892aef2949732b62a38aadd58")


def decrypt_spade_url(spade_url, key_seed):
    """StreamServer.decryptSpadeUrl: 头 4B (A8 ?? 01 00) + AES-CBC 密文。
    key/iv = SHA512(SHA512(key_seed) + CONST) 的前 16/次 16 字节。"""
    raw = b64decode_loose(spade_url)
    if len(raw) < 20 or raw[0] != 0xA8 or raw[2] != 1 or raw[3] != 0:
        raise RuntimeError("spade URL header invalid")
    cipher = raw[4:4 + ((len(raw) - 4) - (len(raw) - 4) % 16)]
    if not cipher:
        raise RuntimeError("spade URL cipher empty")
    material = hashlib.sha512(hashlib.sha512(key_seed).digest() + _SPADE_CONST).digest()
    plain = aes_cbc_decrypt(material[:16], material[16:32], cipher)
    if plain:
        pad = plain[-1]
        if 1 <= pad <= 16 and pad <= len(plain):
            plain = plain[:-pad]
    return plain.rstrip(b"\x00").decode("utf-8", "ignore")


# ----------------------------------------------------------------------------
# CENC 解密 (c.CencHelper.decryptCenc 的 Python 版)
# ----------------------------------------------------------------------------
def _u32(b, o):
    return struct.unpack_from(">I", b, o)[0]


def _u64(b, o):
    return struct.unpack_from(">Q", b, o)[0]


def _boxes(buf, start, end):
    out, i = [], start
    while i + 8 <= end:
        size, hdr = _u32(buf, i), 8
        typ = bytes(buf[i + 4:i + 8]).decode("latin1")
        if size == 1:
            size, hdr = _u64(buf, i + 8), 16
        elif size == 0:
            size = end - i
        if size < 8 or i + size > end + 8:
            break
        out.append((i, size, hdr, typ))
        i += size
    return out


def _child(buf, box, typ):
    if box is None:
        return None
    for b in _boxes(buf, box[0] + box[2], box[0] + box[1]):
        if b[3] == typ:
            return b
    return None


def _path(buf, box, *types):
    cur = box
    for t in types:
        cur = _child(buf, cur, t)
        if cur is None:
            return None
    return cur


def _expand_samples(data, stsz, stsc, stco, co64):
    """stsz/stsc/stco(co64) -> [(file_offset, size), ...] (CencHelper.expandSamples)"""
    body = stsz[0] + stsz[2]
    sample_size, count = _u32(data, body + 4), _u32(data, body + 8)
    if not (0 < count <= 2_000_000):
        return []
    sizes = ([sample_size] * count if sample_size
             else [_u32(data, body + 12 + i * 4) for i in range(count)])
    body = stsc[0] + stsc[2]
    entries = [(_u32(data, body + 8 + i * 12), _u32(data, body + 12 + i * 12))
               for i in range(_u32(data, body + 4))]
    if stco is not None:
        body = stco[0] + stco[2]
        chunk_offs = [_u32(data, body + 8 + i * 4) for i in range(_u32(data, body + 4))]
    else:
        body = co64[0] + co64[2]
        chunk_offs = [_u64(data, body + 8 + i * 8) for i in range(_u32(data, body + 4))]
    samples, idx = [], 0
    for ci, coff in enumerate(chunk_offs):
        spc = 0
        for first_chunk, per_chunk in entries:
            if first_chunk <= ci + 1:
                spc = per_chunk
            else:
                break
        pos = coff
        for _ in range(spc):
            if idx >= count:
                break
            samples.append((pos, sizes[idx]))
            pos += sizes[idx]
            idx += 1
    return samples


def _parse_senc(data, senc, iv_size):
    """senc -> [(iv, subsamples|None)]; subsamples=[(clear, protected), ...]"""
    body = senc[0] + senc[2]
    flags, count = _u32(data, body), _u32(data, body + 4)
    if not (0 < count <= 2_000_000):
        return []
    out, p = [], body + 8
    for _ in range(count):
        iv = bytes(data[p:p + iv_size])
        p += iv_size
        subs = None
        if flags & 0x000002:  # use_subsample_encryption
            n_sub = struct.unpack_from(">H", data, p)[0]
            p += 2
            subs = []
            for _ in range(n_sub):
                clear, prot = struct.unpack_from(">HI", data, p)
                subs.append((clear, prot))
                p += 6
        out.append((iv, subs))
    return out


def _find_sinf(data, start, end):
    """在 stsd entry 区域内定位 sinf box, 返回 (sinf_box, 原始格式 bytes, iv_size)。"""
    i = start
    while i + 8 <= end:
        if data[i + 4:i + 8] == b"sinf":
            size = _u32(data, i)
            if 8 <= size <= end - i:
                box = (i, size, 8, "sinf")
                frma = _child(data, box, "frma")
                schi = _child(data, box, "schi")
                tenc = _child(data, schi, "tenc") if schi else None
                if frma and tenc:
                    orig = bytes(data[frma[0] + frma[2]:frma[0] + frma[2] + 4])
                    iv_size = data[tenc[0] + tenc[2] + 7]
                    return box, orig, iv_size
        i += 1  # entry 内子 box 偏移不保证 4 对齐 (实测差 1), 必须逐字节扫
    return None, None, 8


def _ctr_keystream_xor(key, iv, subs, chunk, out, out_off):
    """带 subsample 的情况下按受保护区间连续推进 CTR (clear 区间不消耗密钥流)。"""
    # 用整块密钥流生成 + 偏移跟踪, 保证跨区间/非整块长度时计数器正确
    state = _ctr_keystream_xor.state
    for clear, prot in subs:
        if clear:
            out[out_off:out_off + clear] = chunk[:clear]
            chunk = chunk[clear:]
            out_off += clear
        if prot:
            seg = chunk[:prot]
            # 取/续密钥流
            while len(state["ks"]) < len(seg):
                state["ks"] += _ecb_encrypt_block(key, state["ctr"].to_bytes(16, "big"))
                state["ctr"] += 1
            ks, state["ks"] = state["ks"][:len(seg)], state["ks"][len(seg):]
            for j, b in enumerate(seg):
                out[out_off + j] = b ^ ks[j]
            chunk = chunk[prot:]
            out_off += prot
    return out_off


def decrypt_cenc(data_bytes, key):
    """CencHelper.decryptCenc: 整文件 CENC-AES-CTR 解密 + moov 补丁。
    无 senc 的轨道原样保留; 整体无加密轨道时返回原文。"""
    data = bytearray(data_bytes)
    moov = None
    for b in _boxes(data, 0, len(data)):
        if b[3] == "moov":
            moov = b
            break
    if moov is None:
        raise RuntimeError("MP4 moov not found")
    moov_end = moov[0] + moov[1]
    patched = bytearray(data[:moov_end])
    decrypted_any = False
    seen_senc = False

    for trak in _boxes(data, moov[0] + moov[2], moov_end):
        if trak[3] != "trak":
            continue
        stbl = _path(data, trak, "mdia", "minf", "stbl")
        if stbl is None:
            continue
        stsd, senc = _child(data, stbl, "stsd"), _child(data, stbl, "senc")
        stsz, stsc = _child(data, stbl, "stsz"), _child(data, stbl, "stsc")
        stco, co64 = _child(data, stbl, "stco"), _child(data, stbl, "co64")
        if senc:
            seen_senc = True
        if not (stsd and senc and stsz and stsc and (stco or co64)):
            continue
        # stsd 第一个 entry 的格式 (encv/enca) 与其中的 sinf
        sbody = stsd[0] + stsd[2]
        entry_size = _u32(data, sbody + 8)
        sinf, orig_fmt, iv_size = _find_sinf(data, sbody + 8, sbody + 8 + entry_size)
        if sinf is None:
            continue
        if not (1 <= iv_size <= 16):
            iv_size = 8
        samples = _expand_samples(data, stsz, stsc, stco, co64)
        ivs = _parse_senc(data, senc, iv_size)
        if not samples or not ivs:
            continue
        for (off, size), (iv, subs) in zip(samples, ivs):
            iv16 = iv.ljust(16, b"\x00")
            if subs is None:
                data[off:off + size] = aes_ctr_crypt(key, iv16, bytes(data[off:off + size]))
            else:
                _ctr_keystream_xor.state = {
                    "ctr": int.from_bytes(iv16, "big"), "ks": b""}
                _ctr_keystream_xor(key, iv, subs, bytes(data[off:off + size]),
                                   data, off)
            decrypted_any = True
        # moov 补丁: 还原编码格式, 加密相关 box 改 free
        patched[sbody + 12:sbody + 16] = orig_fmt
        patched[sinf[0] + 4:sinf[0] + 8] = b"free"
        patched[senc[0] + 4:senc[0] + 8] = b"free"
        for name in ("saio", "saiz", "sgpd", "sbgp"):
            bx = _child(data, stbl, name)
            if bx:
                patched[bx[0] + 4:bx[0] + 8] = b"free"

    if not decrypted_any:
        if seen_senc:
            # 有加密轨道却一集都没解开 = 解析异常, 绝不能把加密文件当成品交出去
            raise RuntimeError("CENC: found senc but no samples decrypted")
        return bytes(data)
    data[:moov_end] = patched
    return bytes(data)


# ----------------------------------------------------------------------------
# 站点/接口层
# ----------------------------------------------------------------------------
def fetch_detail(series_id):
    """剧详情: 官网 SSR 取标题/简介, 全集 vid_list 走详情 API。

    2026-12-22 实测: SSR 的 vid_list 只剩前 3 集的 v1_ token (非数字 vid),
    episode_cnt 仍是全集数; multi_video_detail/preload/v1 (v5 签名) 返回
    全集数字 vid。SSR 列表完整且全是数字时直接用 SSR, 否则用 API 补齐。
    """
    ssr = _fetch_detail_ssr(series_id)
    vids = [str(v) for v in (ssr or {}).get("vid_list") or []]
    ep_cnt = (ssr or {}).get("episode_cnt")
    if ssr and vids and all(v.isdigit() for v in vids) and (
            not ep_cnt or len(vids) >= ep_cnt):
        return ssr
    try:
        api = fetch_detail_api(series_id)
    except Exception as e:
        log(f"详情 API 取全集列表失败: {e}")
        api = None
    if api and api.get("vid_list"):
        merged = dict(ssr or {})
        for k, v in api.items():
            if v:
                merged[k] = v
        merged["vid_list"] = api["vid_list"]
        log(f"全集列表来自详情 API: {len(api['vid_list'])} 集"
            f" (SSR 只有 {len(vids)} 条)")
        return merged
    return ssr


def _fetch_detail_ssr(series_id):
    """HongGuo.detailContent: 详情页 _ROUTER_DATA -> seriesDetail (含 vid_list)。"""
    url = f"{SITE}/detail?series_id={series_id}"
    headers = {"User-Agent": WEB_UA, "Accept-Language": "zh-CN,zh;q=0.9",
               "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
               "Cache-Control": "no-cache"}

    def _get():
        r = SESSION.get(url, headers=headers, timeout=30)
        r.raise_for_status()
        return r.text

    html = retry(_get, desc="详情页")
    m = re.search(r"(?:window\.)?_ROUTER_DATA\s*=\s*", html)
    if not m:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(html[m.end():])
    except Exception:
        return None
    loader = (obj or {}).get("loaderData") or {}
    page = loader.get("detail_page") or {}
    detail = page.get("seriesDetail")
    return detail or None



# ------------------------------------------------------------------
# 红果取流 v5 签名（2026-11-17）：jackotom/hongguo-drama 7.5 playback-v5.js
# （GPL-3.0，源头 N3urda/hongguoTV）的 Python 移植。
# 新路径 + gzip body + Medusa/Helios/Khronos（SDK v04.10.03）。
# 独立验证：f13 向量 32/32、carrier 向量 4/4、沙箱实测取流成功。

import base64
import gzip
import hashlib
import json
import os
import struct
import time
import urllib.parse
import uuid

# ---------------------------------------------------------------- SM3
# 与 upload-2.py 里的 class SM3 完全一致（纯 Python 回退实现）。


class _V5SM3:
    def __init__(self, data=b""):
        if isinstance(data, str):
            data = data.encode("utf-8")
        self._data = bytearray(data)

    def update(self, data):
        self._data.extend(data)

    def digest(self):
        data = bytes(self._data)
        bit_len = len(data) * 8
        data += b"\x80"
        data += b"\x00" * ((56 - len(data) % 64) % 64)
        data += bit_len.to_bytes(8, "big")
        iv = [0x7380166F, 0x4914B2B9, 0x172442D7, 0xDA8A0600,
              0xA96F30BC, 0x163138AA, 0xE38DEE4D, 0xB0FB0E4E]

        def rol32(v, n):
            return ((v << n) | (v >> (32 - n))) & 0xFFFFFFFF

        for off in range(0, len(data), 64):
            block = data[off:off + 64]
            w = [int.from_bytes(block[i:i + 4], "big") for i in range(0, 64, 4)]
            for j in range(16, 68):
                x = w[j - 16] ^ w[j - 9] ^ rol32(w[j - 3], 15)
                w.append((x ^ rol32(x, 15) ^ rol32(x, 23) ^ rol32(w[j - 13], 7) ^ w[j - 6]) & 0xFFFFFFFF)
            w1 = [w[j] ^ w[j + 4] for j in range(64)]
            a, b, c, d, e, f, g, h = iv
            for j in range(64):
                tj = 0x79CC4519 if j < 16 else 0x7A879D8A
                ss1 = rol32((rol32(a, 12) + e + rol32(tj, j % 32)) & 0xFFFFFFFF, 7)
                ss2 = ss1 ^ rol32(a, 12)
                ff = a ^ b ^ c if j < 16 else (a & b) | (a & c) | (b & c)
                gg = e ^ f ^ g if j < 16 else (e & f) | ((~e) & g)
                tt1 = (ff + d + ss2 + w1[j]) & 0xFFFFFFFF
                tt2 = (gg + h + ss1 + w[j]) & 0xFFFFFFFF
                d, c, b, a = c, rol32(b, 9), a, tt1
                h, g, f, e = g, rol32(f, 19), e, (tt2 ^ rol32(tt2, 9) ^ rol32(tt2, 17)) & 0xFFFFFFFF
            iv = [(x ^ y) & 0xFFFFFFFF for x, y in zip(iv, (a, b, c, d, e, f, g, h))]
        return b"".join(x.to_bytes(4, "big") for x in iv)


def _v5_sm3(data):
    return _V5SM3(data).digest()


# ---------------------------------------------------------------- 常量
_V5_MAGIC = bytes.fromhex("2d4b4fca49750d433fb5ae2c226dcc56")
_V5_SIGN_KEY = bytes.fromhex("b23c2a470a20d105dc3f8c4438f8272ed46d6c89ffdcdedd5108698d26e9489d")
_V5_SBOX = bytes.fromhex(
    "53290fe9e51f316f90f74a7e034d367784ab49237cd0135cdc632c322fd3be0e"
    "2624a417ecd9151a7ff64f60730a87f9445ec6ada2f865d22b696c4188f24c0d"
    "f37b75510b939f6bc2fe6883e68bc8c722181ba0bdb08c9871b50c9a16b46eea"
    "8eed20ba4b8a14e0fcf1468dbbef05a93e5a9d7dcf06898635c1fd99f5de287a"
    "80c594daaab19b6279fbd75070cb52eb2555c456e39e7839853874e2f0013ac0"
    "b64742d8ca10e4b79c955de8b843ce4ed464a6a72ed508091c92e7b3eedd1e1d"
    "d12afac321618fa3d65f9167c982f43d66a53c6a1997585b346dbf9672ff37cd"
    "bc073b2dae11453304df00815476b2a13fccdb30b957a8acafe1274002485912"
    "38922563e36406d37a24100b7902a028044e218453c2a399199c9d13dc40c55b"
    "a67e502273850ebdc1a2e2188b8f2d9e3cb909b8c46a2a9f4a6dd93007eafa65"
    "b7b3a881aa908cc74f0ad76bbbb58617c37012ca05a469fd44e62eecf1e4272c"
    "e860c0ae5eadf99b20d8f0234174006f3f110d7657d01645d4eff8f71471cbfe"
    "1cb2f52648727bf3c9de55153e031b4d61757db63dbf7782eeafe9018a889136"
    "2fb14759ac32bab03b349aeb5a377c5156be4c8dfbe13a684bda39cf836697c8"
    "94545fe0f2491acea9fc6252f4ff1e0fe72bd2df6e67a7f635e5bcc6d1a5dd95"
    "1d89960887a18eb40c785cdb1f80ed42299333ab98cdd67f316cd54346585dcc"
    "d759fb722789b08807cc0fda293f7e5e1819bb0353517020b31d3d00374952be"
    "a2c421e862040a9ec892a05b266b7a0d0cc316f483b81af39715657ffe32ad8d"
    "e0c13077646035236ee5363e5f900e9a7cf850a81cd9960b6df73317226f99ea"
    "a6fff15cec34acb98246639b918ab2851466a7cdfc4ad1b52c2ae95a58d3734e"
    "47ddd5b7560193f644ef9c408b7dee39b4d6aabf4de761e3252d4c7ba3843187"
    "745d55e6a5db05d42b45caed43c0c5d0b64bfa9d94a4a9d8f2f0e1a108dcfd28"
    "8fd2bc1fc7bd675412138169cb09249875ba3b68cfb11180afae104fc9789571"
    "c6dfce02413886796ae21e3c488cc21b9f423a066c2eabf98e2fdeeb5776e4f5"
    "d09a515ba58cbbab3e37b09fd4f6d9244df80512e84cd7956be301cf64f1429d"
    "58577cc241f3a2c655144f81aaf95a4e108da894b38970561ae9002619fbbac9"
    "1fa922ed202bfc62cb08e0de2a7f3631435f8b47c8a3c563b4db4071ce74c46d"
    "a6fa696a9e282d1e825d663b93bfd56c48dce1884bb10fccea063929f746443f"
    "d830a4232e53da21a1f2d1bdfebc3a02c10a1b8ad31d04fd616590d272ac737e"
    "98eb33af60528716bee78ec0ee8699031177277d9cff32542c67caf5f4459168"
    "1335ae0e178f3409a7803db83892dde5b9b7f0c750e24aef077badd678a09b85"
    "0b84ec1597e4963cb5e675df1c0d6fb618496ecd76c35c798325590c2fb27a5e")
_V5_HASH_TABLE = [
    0xebb64faf, 0x7aadcc2, 0xcf3187bf, 0xe01138ff, 0x6d0bfcff, 0x5a30a3be,
    0xb41ad638, 0x34180eb8, 0xf233eb6f, 0xb1a584cc, 0xccc30dc7, 0x47d1db51,
    0xd55653de, 0x70a84fa1, 0x57473c12, 0xf76f0288, 0x2c077f0a, 0xda0dcad0,
    0xfbb86f6c, 0xfdc4cf00, 0x688a020d, 0xe676c6a6, 0x8cd6338b, 0x1a3c8d0e,
    0xcce8b06b, 0x6ad0ed0b, 0xa0522717, 0xdc71ac83, 0x2285db71, 0xd5b4dda6,
    0x736f8650, 0x6560306c, 0x617ce2a6, 0xe423417e, 0xa40e143, 0x544e4032,
    0x88dffb2a, 0x716c1ae0, 0x4c467a88, 0x5b23bb3, 0xe1d0b866, 0xbaa3dcb8,
    0xae3374d3, 0xc3381a50, 0x1702f75b, 0xfe6da368, 0xf0b4cf48, 0x4e0ffbb8,
    0x72aad10d, 0x26c53a3d, 0xf2bce0f6, 0xb4557581, 0x4a257fdd, 0x8c3182a2,
    0xab0b3b86, 0x3d5dfb14, 0x4f103634, 0xd37b52d7, 0x444eff16, 0xeb0a33d1,
    0x6ca86f6e, 0x284ba7, 0x8387cfa, 0x5fb37586,
]
assert len(_V5_SBOX) == 1024 and len(_V5_HASH_TABLE) == 64

_PROCESS_NONCE = base64.urlsafe_b64encode(os.urandom(18)).decode()
_PROCESS_STARTED = int(time.time() * 1000)
_V5_CDID = None  # 进程内复用一个 cdid（模拟已注册设备身份）
_IDENTITY = None  # 持久化注册身份 (hongguo_device.json), 见 _ensure_identity

# ---------------------------------------------------------------- 基础运算
_MASK32 = 0xFFFFFFFF
_MASK64 = 0xFFFFFFFFFFFFFFFF


def _v5_rol32(v, c):
    n = c & 31
    return ((v << n) | (v >> ((32 - c) & 31))) & _MASK32


def _v5_ror32(v, c):
    return _v5_rol32(v, -c)


def _v5_ror64(v, c):
    return ((v >> c) | (v << (64 - c))) & _MASK64


def _v5_le32(v):
    return struct.pack("<I", v & _MASK32)


def _v5_random32():
    return int.from_bytes(os.urandom(4), "little")


def _v5_xor(a, b):
    return bytes(x ^ y for x, y in zip(a, b))


def _v5_varint(n):
    out = bytearray()
    n = int(n)
    while n > 127:
        out.append((n & 127) | 128)
        n >>= 7
    out.append(n)
    return bytes(out)


def _v5_proto(fields):
    """fields: [(tag, value, type)]，type 为 'sint' 或缺省（bytes/str）。"""
    out = bytearray()
    for field in fields:
        tag, value = field[0], field[1]
        typ = field[2] if len(field) > 2 else "bytes"
        if typ == "sint":
            n = int(value)
            u = -n * 2 - 1 if n < 0 else n * 2
            out += _v5_varint(tag * 8)
            out += _v5_varint(u)
        else:
            b = value if isinstance(value, (bytes, bytearray)) else str(value).encode("utf-8")
            if len(b):
                out += _v5_varint(tag * 8 + 2)
                out += _v5_varint(len(b))
                out += b
    return bytes(out)


def _v5_get_iv(initial, data):
    v = initial & _MASK32
    for i, b in enumerate(data):
        if i % 2 == 0:
            v = ((v >> 4) ^ v ^ ((v << 6) & _MASK32) ^ b) & _MASK32
        else:
            v = (~((v >> 7) ^ v ^ (b | ((v << 12) & _MASK32)))) & _MASK32
    return v


def _v5_branch(query_hash, body_hash, ts):
    return _v5_get_iv(_v5_get_iv(_v5_get_iv(0x20230928, query_hash), body_hash), _v5_le32(ts)) & 15


def _v5_sum_md5(data):
    check = 0x20220420
    for i in range(12):
        temp = ((check >> (3 if i % 2 == 0 else 5)) ^ check) & _MASK32
        if i % 2 == 0:
            check = ((data[i] ^ ((check << 7) & _MASK32)) ^ temp) & _MASK32
        else:
            check = ((~((data[i] | ((check << 11) & _MASK32))) & _MASK32) ^ temp) & _MASK32
    return ((check | 4) ^ 0x1000000) & _MASK32


# ---------------------------------------------------------------- hashF13（v5，branch 12）
def _v5_hash_f13(query_hash, body_hash, ts):
    if _v5_branch(query_hash, body_hash, ts) != 12:
        raise ValueError("Unsupported v5 hash branch")
    seed = 0x9D4A97C2
    count = (seed + ts) & _MASK32
    table = [_v5_ror32(v, count + 1) for v in _V5_HASH_TABLE]
    shift = (count + 2) & 7
    pad = bytes((((v | (v << 8)) >> shift) & 255) for v in (0xFA, 0x45, 0x61, 0xD7))
    data = query_hash + body_hash + _v5_le32(ts) + pad + bytes.fromhex("00000000000001a0")
    schedule = [int.from_bytes(data[i:i + 4], "big") for i in range(0, len(data), 4)]
    for i in range(112):
        x = schedule[i + 1]
        y = schedule[i + 14]
        schedule.append((schedule[i] + schedule[i + 9]
                         + (_v5_rol32(x, 14) ^ _v5_rol32(x, 25) ^ (x >> 3))
                         + (_v5_rol32(y, 13) ^ _v5_rol32(y, 15) ^ (y >> 10))) & _MASK32)
    initial = [_v5_ror32(v, count) for v in
               (0x7ABA4FC8, 0x67166507, 0x6403FA00, 0x340F512F,
                984304912, 3005047866, 2874125293, 2152413264)]
    state = list(initial)
    for i in range(96):
        base = seed + i
        n1 = ((state[4] ^ state[0]) & state[1]) ^ state[4]
        n2 = _v5_rol32(state[1], 26) ^ _v5_rol32(state[1], 21) ^ _v5_rol32(state[1], 7)
        n4 = (schedule[base & 127] + n1 + n2 + table[base & 63] + state[6]) & _MASK32
        n5 = _v5_rol32(state[3], 30) ^ _v5_rol32(state[3], 19) ^ _v5_rol32(state[3], 10)
        n6 = (state[3] & state[5]) | ((state[3] | state[5]) & state[2])
        old = state[7]
        state = [state[7]] + state[0:7]
        state[7] = (n5 + n6 + n4) & _MASK32
        state[0] = (old + n4) & _MASK32
    output = b"".join(((state[i] + initial[i]) & _MASK32).to_bytes(4, "big") for i in range(8))
    folded = _v5_xor(output[0:16], output[16:32])
    return folded + _v5_le32(_v5_sum_md5(folded) | 0x20)


# ---------------------------------------------------------------- CarrierV5（协议专用的两轮载体，非标准 AES）
class _CarrierV5:
    def __init__(self, key, ts):
        word = ts & 3
        self.box = _V5_SBOX[word * 256:(word + 1) * 256]
        self.con = [[2, 0, 3, 1], [1, 3, 2, 0], [3, 2, 1, 0], [2, 3, 1, 0]][word]
        self.order = [
            [0, 9, 14, 15, 4, 13, 2, 7, 8, 1, 6, 3, 12, 5, 10, 11],
            [0, 9, 14, 11, 4, 13, 2, 3, 8, 1, 6, 15, 12, 5, 10, 7],
            [0, 9, 14, 3, 4, 13, 2, 15, 8, 1, 6, 11, 12, 5, 10, 7],
            [0, 9, 14, 15, 4, 13, 2, 3, 8, 1, 6, 11, 12, 5, 10, 7],
        ][word]
        initial = [0xBBB5DE72, 0xD4638D5B, 0x92A5F73B, 0x89F8A1C9][word]
        init_s = initial - 0x100000000 if initial >= 0x80000000 else initial
        expanded = bytearray(_v5_xor(_v5_le32(initial) * 4, key) + bytes(32))
        rounds = 8
        for i in range(4, 12):
            at = 4 * (i - 1)
            a, b, c, d = expanded[at], expanded[at + 1], expanded[at + 2], expanded[at + 3]
            if (i & 3) == 0:
                temp = ((init_s >> (rounds & 24)) ^ self.box[b]) & 255
                b, c, d, a = self.box[c], self.box[d], self.box[a], temp
            rounds += 2
            expanded[at + 4] = a ^ expanded[at - 12]
            expanded[at + 5] = b ^ expanded[at - 11]
            expanded[at + 6] = c ^ expanded[at - 10]
            expanded[at + 7] = d ^ expanded[at - 9]
        self.keys = [bytes(expanded[i * 4:i * 4 + 4]) for i in range(12)]

    def block(self, value):
        rows = [list(value[i * 4:i * 4 + 4]) for i in range(4)]

        def add(offset):
            for i in range(4):
                for j in range(4):
                    rows[i][j] ^= self.keys[offset + i][self.con[j]]

        add(0)
        for rnd in (1, 2):
            before = [[self.box[v] for v in row] for row in rows]
            flat = []
            for k in self.con:
                flat.extend(before[k])
            rows = [[flat[self.order[i * 4 + k]] for k in range(4)] for i in range(4)]
            if rnd == 1:
                rows = [[row[at] for at in self.con] for row in rows]

                def xt(x):
                    return ((x << 1) ^ (0x1B if x & 128 else 0)) & 255

                for i in range(4):
                    t = rows[0][i] ^ rows[1][i] ^ rows[2][i] ^ rows[3][i]
                    u = rows[0][i]
                    rows[0][i] ^= t ^ xt(rows[0][i] ^ rows[1][i])
                    rows[1][i] ^= t ^ xt(rows[1][i] ^ rows[2][i])
                    rows[2][i] ^= t ^ xt(rows[2][i] ^ rows[3][i])
                    rows[3][i] ^= t ^ xt(rows[3][i] ^ u)
            add(rnd * 4)
        for i in range(4):
            for j in range(4):
                rows[i][j] ^= self.keys[4 + i][j]
        return bytes(v for row in rows for v in row)

    def encrypt(self, source, iv):
        if len(source) < 248:
            raise ValueError("V5 carrier requires at least 248 bytes")
        wire = [6, 5, 3, 4, 2, 7, 1, 0]
        compact = [1, 7, 3, 6, 2, 0, 4, 5]
        plaintext = bytearray(32)
        for i in range(31):
            for j in range(8):
                plaintext[i] |= ((source[i * 8 + j] >> wire[j]) & 1) << compact[j]
        plaintext[31] = 1
        first = self.block(_v5_xor(bytes(plaintext[0:16]), iv))
        key = first + self.block(_v5_xor(bytes(plaintext[16:32]), first))
        out = bytearray(source)
        for i in range(31):
            for j in range(8):
                at = i * 8 + j
                out[at] = (out[at] & (~(1 << wire[j]) & 0xFF)) | (((key[i] >> compact[j]) & 1) << wire[j])
        return bytes(key[31:32]) + bytes(out)


# ---------------------------------------------------------------- xmxor
def _v5_xmxor(data, key):
    encoded = bytearray(len(data))
    for i in range(len(data)):
        at = (i * 4) & 28
        d0, d1 = key[at], key[at + 1]
        value = (~((((data[i] << 4) | (data[i] >> 4)) & 255) + d0)) ^ d1
        value = (((value & 255) << 3) | ((value & 255) >> 5)) & 255
        encoded[len(data) - i - 1] = (~(((value + d1) & 255) ^ d0)) & 255
    last = encoded[-1] ^ encoded[-2]
    first = encoded[0]
    encoded[0] = (~last + first) & 255
    encoded[1] = ((encoded[0] ^ encoded[-1] ^ 254) + encoded[1]) & 255
    encoded[2] = (encoded[2] + ((last - first) ^ (((encoded[1] << 3) | (encoded[1] >> 5)) & 255) ^ 2)) & 255
    for i in range(len(encoded) - 4):
        temp = (((encoded[i + 2] << 3) | (encoded[i + 2] >> 5)) & 255) ^ encoded[i + 1] ^ (i + 3)
        encoded[i + 3] = (~temp + encoded[i + 3]) & 255
    encoded[-1] ^= encoded[-2]
    total = sum(encoded[1:])
    encoded[0] = ((encoded[0] ^ encoded[1]) + total) & 255
    return bytes(encoded)


# ---------------------------------------------------------------- Medusa / Helios
def _v5_medusa_message(query_hash, f13, ts, who):
    device = _v5_proto([
        (1, 1, "sint"), (2, 2, "sint"), (3, "8662"), (4, who["device_id"]),
        (5, _PROCESS_NONCE), (6, "!noperm!"), (12, "Asia/Shanghai,8"), (13, "zh_CN"),
        (22, who["os_version"]), (25, _PROCESS_STARTED, "sint"), (30, who["device_type"]),
        (31, who.get("device_brand") or "HUAWEI"), (32, who["device_type"]),
        (34, who.get("device_brand") or "HUAWEI"),
    ])
    env = _v5_proto([
        (6, "v04.10.03.04-bugfix"), (8, who["channel"]), (12, device), (14, who["version_name"]),
    ])
    return _v5_proto([
        (1, _V5_MAGIC), (2, 5, "sint"), (3, _v5_random32(), "sint"), (4, "8662"),
        (5, who["device_id"]), (6, "646637794"), (7, who["version_name"]),
        (8, "v04.10.03-ml-android"), (9, 0x040A0300, "sint"), (10, bytes(8)),
        (12, ts, "sint"), (13, f13), (14, query_hash[0:6]),
        (15, _v5_proto([(1, 1, "sint"), (2, 694367, "sint"),
                        (3, 694367, "sint"), (5, 694367, "sint")])),
        (17, ts, "sint"), (20, "none"), (21, 369, "sint"), (23, env),
        (24, '{"cmr":16777216,"cmr2":16777216,"un_h":11,"vpn":0,"kd":0,"dyn":"","do":1,"tk":true}'),
    ])


def _v5_medusa(query_hash, f13, ts, who):
    message = _v5_medusa_message(query_hash, f13, ts, who)
    nonce = _v5_random32()
    high = (nonce >> 16) & 255
    h = _v5_sm3(_V5_SIGN_KEY + _v5_le32(nonce) + _V5_SIGN_KEY)
    seed = _v5_le32(~(((high << 11) | (nonce >> 24)) ^ (high >> 5) ^ high))
    transformed = bytearray((bytes(8) + _v5_xmxor(message, h))[::-1])
    for i in range(len(transformed)):
        transformed[i] ^= seed[(~i) & 3]
    check = 0x18000001 | ((query_hash[0] & 63) << 14) | ((f13[0] & 63) << 8)
    packed = b"\xca" + _v5_le32(_v5_random32()) + _v5_le32(check) + bytes(transformed) + bytes(
        [nonce >> 16 & 0xFF, nonce >> 24 & 0xFF])
    encrypted = _CarrierV5(hashlib.md5(_V5_SIGN_KEY[0:16]).digest(), ts).encrypt(
        packed, hashlib.md5(_V5_SIGN_KEY[16:32]).digest())
    prefix = bytearray(_v5_le32(5) + _V5_MAGIC)
    time_b = _v5_le32(ts)
    for i in range(len(prefix)):
        prefix[i] ^= time_b[i & 3]
    return base64.b64encode(bytes(prefix) + bytes(
        [nonce & 0xFF, (nonce >> 8) & 0xFF, 0, 1]) + encrypted).decode()


def _v5_helios(ts):
    nonce = _v5_le32(_v5_random32())
    ascii_b = hashlib.md5(nonce + b"8662").hexdigest().encode("ascii")
    words = list(struct.unpack("<4Q", ascii_b))
    table = [words[0]]
    b0 = words.pop(0)
    b8 = words.pop(0)
    for i in range(34):
        value = (((_v5_ror64(b8, 8) + b0) & _MASK64) ^ i)
        words.append(value)
        value = (value ^ _v5_ror64(b0, 61)) & _MASK64
        table.append(value)
        b0 = value
        b8 = words.pop(0)
    text = ("%d-646637794-8662" % ts).encode()
    padding = 16 - len(text) % 16
    data = text + bytes([padding]) * padding
    output = bytearray()
    for at in range(0, len(data), 16):
        a, b = struct.unpack_from("<2Q", data, at)
        for i in range(34):
            b = (table[i] ^ ((a + _v5_ror64(b, 8)) & _MASK64)) & _MASK64
            a = (b ^ _v5_ror64(a, 61)) & _MASK64
        output += struct.pack("<2Q", a, b)
    return base64.b64encode(nonce + bytes(output)).decode()


# ---------------------------------------------------------------- 入口
def _v5_encode(value):
    out = urllib.parse.quote(str(value), safe="~*")
    return (out.replace("!", "%21").replace("'", "%27")
               .replace("(", "%28").replace(")", "%29"))


def _v5_sign_playback(base, values, body, now_ms, plain_body=False):
    if not isinstance(base, str) or len(base) > 8192 or any(c in base for c in " \t\n?#"):
        raise TypeError("V5 base must be an HTTPS URL without query or fragment")
    parsed = urllib.parse.urlparse(base)
    if parsed.scheme != "https" or parsed.username or parsed.password or (
            parsed.port and parsed.port != 443):
        raise TypeError("V5 base must use HTTPS without credentials or a custom port")
    if not isinstance(now_ms, int) or now_ms < 0 or now_ms // 1000 > 0x7FFFFFFF:
        raise ValueError("V5 now must be nonnegative integer milliseconds within signed timestamp range")
    who = dict(values)
    for key in ("device_id", "iid"):
        v = who.get(key) or ""
        if not (v.isdigit() and v[0] != "0" and len(v) <= 30):
            raise TypeError("V5 %s must be a positive decimal string" % key)
    for key in ("cdid", "version_name", "channel", "os_version", "device_type"):
        v = who.get(key) or ""
        if not v.strip() or len(v) > 128:
            raise TypeError("V5 %s is required and must be bounded" % key)
    if who.get("aid") is not None and who.get("aid") != "8662":
        raise TypeError("V5 aid must be 8662")
    if not isinstance(body, (bytes, bytearray)) or len(body) < 2 or len(body) > 2 * 1024 * 1024:
        raise TypeError("V5 body must be bounded bytes")
    if not plain_body:
        if body[0:3] != b"\x1f\x8b\x08":
            raise TypeError("V5 body must be a bounded gzip Buffer")
        try:
            gzip.decompress(bytes(body))
        except Exception as exc:
            raise TypeError("V5 body must contain valid bounded gzip data") from exc
    ts = now_ms // 1000
    body_hash = hashlib.md5(bytes(body)).digest()
    if "ts" in who:
        who["ts"] = str(ts)
    for offset in range(1024):
        ticket = str(now_ms + offset)
        q = dict(who)
        q["_rticket"] = ticket
        query = "&".join(_v5_encode(k) + "=" + _v5_encode(v) for k, v in q.items())
        query_hash = _v5_sm3(query.encode("utf-8"))
        if _v5_branch(query_hash, body_hash, ts) != 12:
            continue
        f13 = _v5_hash_f13(query_hash, body_hash, ts)
        return (base + "?" + query, {
            "x-khronos": str(ts),
            "x-helios": _v5_helios(ts),
            "x-medusa": _v5_medusa(query_hash, f13, ts, who),
            "x-ss-stub": body_hash.hex().upper(),
            "x-ss-req-ticket": ticket,
        })
    raise ValueError("Unable to select V5 playback signature branch within 1024 tickets")


_V5_PLAYER_API = VIDEO_URL
_V5_PLAYER_API_ALT = VIDEO_URL_ALT
# 2026-12-22 按 HGTV 1.4.2.9 (com.hgtv.star) 反编译对齐请求形态:
# 版本 7.4.7.32/74732、channel 69310258a、机型 ALN-AL00/HUAWEI、31 项 query、
# biz_param device_level=4 + use_server_dns + cold_start_stage、六签名头全发。
# 签名常量 (SIGN_KEY/MAGIC/SDK v04.10.03) 与 11-17 版一致, 未轮换 (dex 实测)。
_V5_UA = ("com.phoenix.read/74732 (Linux; U; Android 12; zh_CN; ALN-AL00; "
          "Build/W528JS; Cronet/TTNetVersion:8d40f833 2026-03-03 "
          "QuicVersion:21ac1950 2025-11-18)")
_V5_BIZ_PARAM = {
    "detail_page_version": 0, "device_level": 4, "disable_digg_stat": False,
    "disable_video_relate_book": False, "need_all_video_definition": True,
    "need_mp4_align": False, "use_os_player": False, "use_server_dns": True,
    "use_server_dns_scene": "cold_start_stage", "video_platform": 1024,
}


def _v5_cdid(cdid=None):
    global _V5_CDID
    if cdid:
        return str(cdid)
    if _V5_CDID is None:
        _V5_CDID = str(uuid.uuid4())
    return _V5_CDID


def _hgtv_values(device_id, install_id, cdid=None):
    """HGTV 1.4.2.9 的 query 参数表 (dex 中 h4.a 静态表 + 身份字段)。
    机型/cdid/klink_egdi 取自持久化身份, 与注册时一致 (身份自洽)。"""
    ident = _IDENTITY or {}
    values = {
        "iid": str(install_id), "device_id": str(device_id), "ac": "wifi",
        "channel": "69310258a", "aid": "8662", "app_name": "novelread",
        "version_code": "74732", "version_name": "7.4.7.32",
        "device_platform": "android", "os": "android", "ssmix": "a",
        "device_type": ident.get("device_type") or "ALN-AL00",
        "device_brand": "HUAWEI", "language": "zh",
        "os_api": "32", "os_version": "12", "manifest_version_code": "74732",
        "resolution": "1920*1080", "dpi": "280", "update_version_code": "74732",
        "host_abi": "arm64-v8a", "dragon_device_type": "phone",
        "pv_player": "74732", "compliance_status": "0",
        "need_personal_recommend": "1", "player_so_load": "1",
        "is_64_runtime": "true", "is_64_device": "true",
        "is_x86_device": "false", "is_android_pad_screen": "1",
        "rom_version": "W528JS release-keys",
        "cdid": cdid or ident.get("cdid") or _v5_cdid(),
    }
    if ident.get("klink_egdi"):
        values["klink_egdi"] = ident["klink_egdi"]
    return values


def _xg_rc4(data, key):
    table = list(range(256))
    j = 0
    for i in range(256):
        j = (j + table[i] + key[i % len(key)]) % 256
        table[i] = table[j]
    i = j = 0
    result = bytearray(len(data))
    for index, value in enumerate(data):
        i = (i + 1) & 0xFF
        x = table[i]
        j = (j + x) & 0xFF
        y = table[j]
        table[i] = y
        result[index] = value ^ table[(y + y) & 0xFF]
    return result


def _encrypt_gorgon(body, query, khronos):
    """X-Gorgon (与蜘蛛 _encrypt_gorgon 一致, body 为实际发送的字节)。"""
    xg_rand = random.randint(0, 0xFFFF)
    body_md5 = hashlib.md5(body).hexdigest() if body else ""
    data = bytearray(hashlib.md5(query.encode()).digest()[:4])
    data += bytes.fromhex(body_md5)[:4] if body_md5 else b"\0\0\0\0"
    data += b"\0\0\0\0" + (67764992).to_bytes(4, "little") + khronos.to_bytes(4, "big")
    key = bytes((0x4A, 320 & 0xFF, 0x16, (xg_rand >> 8) & 0xFF, 0x47, 0x6C, 1, xg_rand & 0xFF))
    result = _xg_rc4(data, key)
    for index, value in enumerate(result):
        value = ((value >> 4) | (value << 4)) & 0xFF
        following = result[index + 1] if index + 1 < len(result) else result[0]
        rev = int(f"{following ^ value:08b}"[::-1], 2)
        result[index] = (~(rev ^ 20)) & 0xFF
    return (b"\x84\x04" + xg_rand.to_bytes(2, "little") + (320).to_bytes(2, "little") + result).hex()


def _v5_build_request(base, payload, device_id, install_id, cdid=None, now_ms=None, plain_body=False):
    """v5 签名 POST 请求 (HGTV 1.4.2.9 形态): 返回 (url, headers, gzip_body)。
    六签名头全发: medusa/helios/khronos (v5) + ladon/argus/gorgon。"""
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    body = raw if plain_body else gzip.compress(raw, compresslevel=9, mtime=0)
    values = _hgtv_values(device_id, install_id, cdid)
    url, signed = _v5_sign_playback(
        base, values, body,
        now_ms if now_ms is not None else int(time.time() * 1000),
        plain_body=plain_body)
    khronos = int(signed["x-khronos"])
    query = url.split("?", 1)[1] if "?" in url else ""
    headers = dict(signed)
    ident = _IDENTITY or {}
    cookies = ident.get("cookies") or {}
    if cookies:
        # HGTV 匿名模式: Cookie 头 = 注册响应 Set-Cookie 收集的 registered-cookies
        headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
    headers.update({
        "User-Agent": _identity_ua(),
        "Accept": "application/json; charset=utf-8,application/x-protobuf",
        "Content-Type": "application/json; charset=utf-8",
        "sdk-version": "2", "passport-sdk-version": "5051452", "lc": "101",
        "x-vc-bdturing-sdk-version": "4.0.3.cn", "x-ss-dp": "8662",
        "x-tt-store-region": cookies.get("store-region") or "cn-gd",
        "x-tt-store-region-src": cookies.get("store-region-src") or "did",
        "x-xs-from-web": "0",
        "x-tt-trace-id": "00-%s-%s-01" % (uuid.uuid4().hex, uuid.uuid4().hex[:16]),
        "x-ladon": base64.b64encode(os.urandom(4)).decode(),
        "x-argus": base64.b64encode(khronos.to_bytes(4, "little")).decode(),
        "x-gorgon": _encrypt_gorgon(body, query, khronos),
        "x-reading-request": "%s-%d" % (
            signed["x-ss-req-ticket"], random.randint(0, 0xFFFFFFFF)),
    })
    if not plain_body:
        headers["Content-Encoding"] = "gzip"
    return url, headers, body


def _v5_build_playback_request(vid, device_id, install_id, cdid=None, base=None, now_ms=None):
    """取流请求: biz_param + mixed_video_id_map (HGTV q0 同款 body)。"""
    payload = {
        "biz_param": dict(_V5_BIZ_PARAM),
        "dr_scene": "player",
        "mixed_video_id_map": {"1004": [str(vid)]},
    }
    return _v5_build_request(base or _V5_PLAYER_API, payload,
                             device_id, install_id, cdid, now_ms)

# ----------------------------------------------------------------------------
# 设备注册 (2026-12-22 补齐; 2026-11-19 hongguoTV DeviceRegister.kt 同款,
# HGTV 1.4.2.9 dex 实测同路径同参数): 未注册设备调 v5 取流一律 200+0 字节。
# 旧版下载器没有注册这一步, 固定 id 一旦不在服务端注册表里就全集空响应。
# ----------------------------------------------------------------------------
_TT_MAGIC = bytes([0x74, 0x63, 0x05, 0x10, 0x00, 0x00])
_TT_KDF_SALT = bytes.fromhex(
    "4dd4c2e6b83162090e52b3c7a6733ba4"
    "1cb2462b829ab58a196b39db57177524"
    "f49baf7f08e8d68d26a72e37c1a95a2f"
    "1f05a51892aef2949732b62a38aadd58"
)


def _tt_encrypt(data):
    """ttEncrypt: MAGIC || rnd[32] || AES-128-CBC(SHA512(SHA512(rnd)+SALT)
    前 32 字节, PKCS7(SHA512(data)||data))。"""
    rnd = os.urandom(32)
    derived = hashlib.sha512(hashlib.sha512(rnd).digest() + _TT_KDF_SALT).digest()
    body = hashlib.sha512(data).digest() + data
    pad = 16 - (len(body) % 16)
    body += bytes([pad]) * pad
    aes = _PureAES(derived[:16])
    out = bytearray()
    prev = derived[16:32]
    for i in range(0, len(body), 16):
        blk = bytes(a ^ b for a, b in zip(body[i:i + 16], prev))
        enc = aes.encrypt_block(blk)
        out.extend(enc)
        prev = enc
    return _TT_MAGIC + rnd + bytes(out)


# ----------------------------------------------------------------------------
# 注册身份 (2026-12-22 按 HGTV 1.4.2.9 完整复刻): HGTV 把注册当一整套
# 身份经营 —— device_id/iid/device_token/klink_egdi、注册响应 Set-Cookie
# (registered-cookies)、cdid/openudid/clientudid、机型 profile 全部持久化,
# 取流带 Cookie + klink_egdi, 注册与取流机型/品牌/版本自洽, 空响应只换
# host/path 从不换号。旧版只存一对数字、不带 Cookie、注册机型 AOSP/SAMSUNG
# 与取流 ALN-AL00/HUAWEI 矛盾、空响应就注册新号 —— 同 IP 下被风控降级。
# ----------------------------------------------------------------------------
_DEVICE_MODELS = ["23046PNC9C", "24069RA21C", "23127PN0CC", "2211133C"]
_DEVICE_LOCK = threading.Lock()
_DEVICE_STATE = {"pair": None, "registered": False, "last_register": 0.0,
                 "renewed_this_run": False}


def _java_hash(s):
    h = 0
    for ch in s:
        h = (31 * h + ord(ch)) & 0xFFFFFFFF
    return h - 0x100000000 if h >= 0x80000000 else h


def _device_state_path():
    return os.path.join(_app_dir(), "hongguo_device.json")


def _identity_ua():
    dtype = (_IDENTITY or {}).get("device_type") or "ALN-AL00"
    return ("com.phoenix.read/74732 (Linux; U; Android 12; zh_CN; "
            f"{dtype}; Build/W528JS; Cronet/TTNetVersion:8d40f833 2026-03-03 "
            "QuicVersion:21ac1950 2025-11-18)")


def _load_identity():
    try:
        with open(_device_state_path(), "r", encoding="utf-8") as f:
            d = json.load(f)
        if str(d.get("device_id") or "").isdigit() and str(d.get("install_id") or "").isdigit():
            return d
    except Exception:
        pass
    return None


def _save_identity(ident):
    try:
        with open(_device_state_path(), "w", encoding="utf-8") as f:
            json.dump(ident, f, ensure_ascii=False)
    except Exception:
        pass


def _identity_complete(ident):
    return bool(ident and ident.get("device_token") and ident.get("cookies")
                and ident.get("cdid") and ident.get("device_type"))


def _register_identity(old=None):
    """匿名设备注册 (HGTV h1.b0 同款): profile 自洽的 header, 收集响应
    Set-Cookie + device_token/klink_egdi。old 存在时带旧 device_id/
    install_id/klink_egdi 做续期注册。成功返回完整身份 dict 并落盘。"""
    global _IDENTITY
    try:
        now = int(time.time() * 1000)
        cdid = (old or {}).get("cdid") or str(uuid.uuid4())
        openudid = (old or {}).get("openudid") or uuid.uuid4().hex[:16]
        clientudid = (old or {}).get("clientudid") or str(uuid.uuid4())
        dtype = (old or {}).get("device_type") or _DEVICE_MODELS[
            (_java_hash(cdid) & 0x7FFFFFFF) % len(_DEVICE_MODELS)]
        header = {
            "display_name": "红果免费短剧", "update_version_code": 74732,
            "manifest_version_code": 74732, "app_version_minor": "7.4.7.32",
            "aid": 8662, "channel": "69310258a", "package": "com.phoenix.read",
            "app_version": "7.4.7.32", "version_code": 74732,
            "sdk_version": "3.7.0-rc.34-fanqie-xiaoshuo", "sdk_target_version": 29,
            "git_hash": "3a88f4e", "os": "Android", "os_version": "12", "os_api": 32,
            "device_model": dtype, "device_brand": "HUAWEI",
            "device_manufacturer": "HUAWEI", "cpu_abi": "arm64-v8a",
            "release_build": "b5e187f", "density_dpi": 280, "display_density": "mdpi",
            "resolution": "1920x1080", "language": "zh", "timezone": 8,
            "access": "wifi", "not_request_sender": 0, "carrier": "CHINA MOBILE",
            "mcc_mnc": "46000", "rom": "eng.root.20231116.160340",
            "rom_version": "W528JS release-keys", "cdid": cdid,
            "sig_hash": "56a962410c494bbaf0b58dba20cae56f",
            "openudid": openudid, "clientudid": clientudid,
            "ipv6_list": [], "region": "CN", "tz_name": "Asia/Shanghai",
            "tz_offset": 28800, "sim_region": "cn", "sim_serial_number": [],
            "oaid_may_support": False, "req_id": str(uuid.uuid4()),
            "device_platform": "android",
            "custom": {"account_region_src": "fallback", "host_bit": 64,
                       "account_region": "cn", "dragon_device_type": "phone"},
            "pre_installed_channel": "", "apk_first_install_time": now,
            "is_system_app": 0, "sdk_flavor": "china", "guest_mode": 0,
        }
        if old and old.get("device_id"):
            header["device_id"] = int(old["device_id"]) if str(old["device_id"]).isdigit() else old["device_id"]
            header["install_id"] = int(old["install_id"]) if str(old.get("install_id") or "").isdigit() else old.get("install_id")
            if old.get("klink_egdi"):
                header["klink_egdi"] = old["klink_egdi"]
        payload = json.dumps(
            {"magic_tag": "ss_app_log", "header": header, "_gen_time": now},
            ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        body = _tt_encrypt(gzip.compress(payload, mtime=0))
        resp = SESSION.post(
            "https://log5-applog-lf.fqnovel.com/service/2/device_register/"
            "?tt_data=a&cronet_version=8d40f833_2026-03-03"
            "&ttnet_version=4.2.243.31-douyin&use_store_region_cookie=1",
            data=body,
            headers={
                "User-Agent": _identity_ua_for(dtype),
                "Content-Type": "application/octet-stream;tt-data=a",
                "log-encode-type": "gzip", "x-ss-dp": "8662",
                "x-ss-req-ticket": str(now), "x-vc-bdturing-sdk-version": "4.0.3.cn",
                "lc": "101", "sdk-version": "2", "passport-sdk-version": "5051452",
                "x-neptune": "-8|50:51:59:30:40:47:49:39",
                "x-ss-stub": hashlib.md5(body).hexdigest().upper(),
            },
            timeout=20,
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        did = str(data.get("device_id_str") or data.get("device_id") or "")
        iid = str(data.get("install_id_str") or data.get("install_id") or "")
        if not (did.isdigit() and iid.isdigit() and did != "0" and iid != "0"):
            return None
        cookies = {}
        for raw in resp.headers.get("Set-Cookie", "").split(", "):
            first = raw.split(";", 1)[0].strip()
            if "=" in first:
                k, v = first.split("=", 1)
                if k and v:
                    cookies[k] = v
        # requests 会合并多条 Set-Cookie; 用 raw 头再补一遍
        try:
            for raw in resp.raw.headers.getlist("Set-Cookie"):
                first = raw.split(";", 1)[0].strip()
                if "=" in first:
                    k, v = first.split("=", 1)
                    if k and v:
                        cookies[k] = v
        except Exception:
            pass
        cookies.setdefault("install_id", iid)
        ident = {
            "device_id": did, "install_id": iid,
            "device_token": data.get("device_token") or "",
            "klink_egdi": data.get("klink_egdi") or "",
            "cookies": cookies, "cdid": cdid, "openudid": openudid,
            "clientudid": clientudid, "device_type": dtype,
            "registered_at": int(time.time()),
        }
        _IDENTITY = ident
        _save_identity(ident)
        with _DEVICE_LOCK:
            _DEVICE_STATE["pair"] = (did, iid)
            _DEVICE_STATE["registered"] = True
            _DEVICE_STATE["last_register"] = time.time()
        return ident
    except Exception:
        return None


def _identity_ua_for(dtype):
    return ("com.phoenix.read/74732 (Linux; U; Android 12; zh_CN; "
            f"{dtype}; Build/W528JS; Cronet/TTNetVersion:8d40f833 2026-03-03 "
            "QuicVersion:21ac1950 2025-11-18)")


def _register_device_pair():
    ident = _register_identity(_IDENTITY)
    return (ident["device_id"], ident["install_id"]) if ident else None


def _ensure_identity(device_id, install_id):
    """启动时确立身份: 完整身份直接复用; 旧版只有一对数字或无文件时
    注册一次补全 (带旧号续期)。返回 (device_id, install_id)。"""
    global _IDENTITY
    with _DEVICE_LOCK:
        if _DEVICE_STATE["pair"] is not None:
            return _DEVICE_STATE["pair"]
    saved = _load_identity()
    if _identity_complete(saved):
        _IDENTITY = saved
        with _DEVICE_LOCK:
            _DEVICE_STATE["pair"] = (saved["device_id"], saved["install_id"])
            _DEVICE_STATE["registered"] = True
        log(f"复用已保存设备 device_id={saved['device_id']} "
            f"(hongguo_device.json, 含注册 cookie)")
        return _DEVICE_STATE["pair"]
    ident = _register_identity(saved)
    if ident:
        log(f"已注册完整身份 device_id={ident['device_id']} "
            f"机型={ident['device_type']} cookie={len(ident['cookies'])} 条 (已保存复用)")
        return ident["device_id"], ident["install_id"]
    log("设备注册失败, 暂用固定 device_id (取流可能空响应)")
    pair = (str(device_id), str(install_id))
    with _DEVICE_LOCK:
        _DEVICE_STATE["pair"] = pair
    return pair


def _current_pair(device_id, install_id):
    return _ensure_identity(device_id, install_id)


def _rotate_device():
    """身份额度耗尽时全新注册 (等效手动删 hongguo_device.json)。
    实测: 一个身份下完整部剧后取流额度烧完, 下一部剧旧身份必空,
    全新注册 (新 cdid/profile) 立即恢复; 带旧身份续期会返回同一个
    已烧的 device_id, 没用。每进程最多全新注册一次, 防连刷风控。"""
    with _DEVICE_LOCK:
        if _DEVICE_STATE["renewed_this_run"]:
            return _DEVICE_STATE["pair"]
        _DEVICE_STATE["renewed_this_run"] = True
    old_did = (_IDENTITY or {}).get("device_id")
    log("当前身份取流空响应 (额度可能已耗尽), 全新注册设备...")
    ident = _register_identity(None)
    if ident is None:
        log("全新注册失败 (可能注册被限), 继续用当前身份重试")
        return None
    if ident["device_id"] == old_did:
        log("注册返回同一 device_id (服务端按 IP 去重), "
            "额度未恢复时只能等一段时间或换网络")
    else:
        log(f"已注册新身份 device_id={ident['device_id']} 机型={ident['device_type']} (已保存复用)")
    return ident["device_id"], ident["install_id"]


class _EmptyResponseError(RuntimeError):
    pass


def _signed_post(base_list, payload, device_id, install_id, desc, plain_body=False):
    """对多个机房依次发 v5 签名 POST, 返回首个非空 JSON; 全空抛
    _EmptyResponseError。"""
    last_err = RuntimeError(f"{desc} 未请求")
    saw_empty = False
    for base in base_list:
        try:
            url, headers, body = _v5_build_request(
                base, payload, device_id, install_id, plain_body=plain_body)
        except Exception as e:
            last_err = e
            continue
        r = SESSION.post(url, headers=headers, data=body, timeout=30)
        r.raise_for_status()
        if not r.content:
            _mark_empty_response()
            saw_empty = True
            last_err = _EmptyResponseError(
                f"{desc} 返回空响应 (HTTP {r.status_code}, 0 字节, {base})")
            continue
        try:
            return r.json()
        except ValueError as e:
            last_err = RuntimeError(
                f"{desc} 返回非 JSON (HTTP {r.status_code}, "
                f"{len(r.content)} 字节, 开头: {r.content[:80]!r}): {e}")
            continue
    raise last_err


def fetch_detail_api(series_id, device_id=None, install_id=None):
    """详情 API (2026-12-22): POST multi_video_detail/preload/v1 (v5 签名),
    返回 {series_name, series_intro, episode_cnt, episode_right_text,
    series_cover, vid_list:[数字 vid...]}。官网 SSR 的 vid_list 已变成
    只给前 3 集的 v1_ token, 全集列表只能走这个接口 (沙箱实测 220 集)。"""
    pair = _current_pair(device_id or DEFAULT_DEVICE_ID,
                          install_id or DEFAULT_INSTALL_ID)
    # HGTV 1.4.3 h1.U 原样: 明文 JSON (不 gzip) + 完整 biz_param +
    # dr_scene=preload, host 偏好 sinfonlineb。旧版只发 gzip 的
    # {"series_id": ...} 单字段, 2026-12-24 起详情回空只剩 SSR 3 集。
    payload = {
        "biz_param": {
            "detail_page_version": 0,
            "disable_digg_stat": False,
            "disable_video_relate_book": False,
            "image_shrink_datas_str": "W3siaW1hZ2VfdHlwZSI6MywiaW1hZ2Vfd2lkdGgiOjEwODAsInNocmlua190eXBlIjozfSx7ImltYWdlX3R5cGUiOjQsImltYWdlX3dpZHRoIjo0Nywic2hyaW5rX3R5cGUiOjR9XQ==",
            "need_all_video_definition": False,
            "need_mp4_align": False,
            "screen_width_px": "1080",
            "source": 7,
            "use_os_player": False,
            "use_server_dns": False,
        },
        "dr_scene": "preload",
        "series_id": str(series_id),
    }
    detail_hosts = tuple(
        f"https://api5-normal-{h}.fqnovel.com/novel/player/multi_video_detail/preload/v1"
        for h in ("sinfonlineb", "sinfonlinea", "sinfonlinec", "lf", "lq", "hl"))
    resp = None
    for attempt in range(2):
        try:
            resp = _signed_post(
                detail_hosts, payload,
                pair[0], pair[1], "详情API", plain_body=True)
            break
        except _EmptyResponseError:
            if attempt == 0:
                new_pair = _rotate_device()
                if new_pair and new_pair != pair:
                    pair = new_pair
                    continue
            raise
    data = (resp or {}).get("data") or {}
    entry = data.get(str(series_id)) or next(
        (v for v in data.values() if isinstance(v, dict)), {})
    vd = entry.get("video_data") or {}
    rows = [r for r in (vd.get("video_list") or []) if isinstance(r, dict)]
    rows.sort(key=lambda r: r.get("vid_index") or 0)
    vids = [str(r["vid"]) for r in rows if str(r.get("vid") or "").isdigit()]
    if not vids:
        return None
    return {
        "series_name": vd.get("series_title") or vd.get("series_name"),
        "series_intro": vd.get("series_intro"),
        "series_cover": vd.get("series_cover"),
        "episode_cnt": vd.get("episode_cnt") or len(vids),
        "episode_right_text": vd.get("episode_right_text"),
        "vid_list": vids,
    }


def video_model(vid, device_id, install_id):
    """取流: v5 签名 POST multi_video_model/player/v1, 返回 video_model dict。

    2026-11-17: 服务端开始验签, 无签名/旧签名请求一律回 HTTP 200 + 0 字节。
    2026-12-22: 按 HGTV 1.4.2.9 对齐请求形态 (版本/参数/六签名头/三机房),
    并补设备注册: 当前设备号全机房空响应时注册新号轮换再试一轮。
    """
    with _MODEL_CACHE_LOCK:
        cached = _MODEL_CACHE.get(str(vid))
    if cached is not None:
        return cached
    pair = _current_pair(device_id, install_id)
    payload = {
        "biz_param": dict(_V5_BIZ_PARAM),
        "dr_scene": "player",
        "mixed_video_id_map": {"1004": [str(vid)]},
    }
    resp = None
    for attempt in range(2):
        def _post(pair=pair):
            _wait_empty_cooldown()
            return _signed_post(VIDEO_HOSTS, payload, pair[0], pair[1],
                                "video_model")
        try:
            # 首轮只试 2 次: 未注册设备全机房空响应是确定性的, 早点轮换
            # 注册新号; 轮换后慢速重试 5 次、间隔 2/4/6/8 秒。
            resp = retry(_post, times=2 if attempt == 0 else 5,
                         desc="video_model", base_delay=2.0)
            break
        except RuntimeError as e:
            if attempt == 0 and "空响应" in str(e):
                new_pair = _rotate_device()
                if new_pair and new_pair != pair:
                    pair = new_pair
                    continue
            raise
    data = resp.get("data")
    if not data:
        raise RuntimeError(f"video_model data empty: {str(resp)[:300]}")
    return _extract_model(data, vid)


def _extract_model(data, vid):
    """从取流响应 data 里取出某 vid 的 video_model dict (形态容错:
    data[vid] / data.video_model_data[vid] / data["1004"][vid],
    video_model 为 dict 或 JSON 字符串)。"""
    if isinstance(data, dict) and isinstance(data.get("video_model_data"), dict):
        data = data["video_model_data"]
    if isinstance(data, dict) and isinstance(data.get("1004"), dict):
        data = data["1004"]
    entry = data.get(str(vid)) if isinstance(data, dict) else None
    if entry is None and isinstance(data, dict):
        entry = next((v for v in data.values() if isinstance(v, (dict, list))), data)
        if isinstance(entry, list):
            entry = entry[0] if entry else {}
    model = entry.get("video_model") if isinstance(entry, dict) else None
    if isinstance(model, str):
        model = json.loads(model)
    if not model and isinstance(data, dict):
        model = data.get("video_model")
        if isinstance(model, str):
            model = json.loads(model)
    if not model:
        raise RuntimeError("video_model empty")
    return model


# 取流模型缓存: 整剧下载前按 15 集一批预取 (HGTV 同款批量队列),
# 84 集只要 6 次取流请求而不是 84 次, 大幅降低撞限流/烧设备号的概率。
_MODEL_CACHE = {}
_MODEL_CACHE_LOCK = threading.Lock()


def prefetch_models(vids, device_id, install_id):
    """批量预取 video_model 到缓存; 失败的批次留给单集下载时再试。"""
    todo = [str(v) for v in vids if str(v) not in _MODEL_CACHE]
    if not todo:
        return
    pair = _current_pair(device_id, install_id)
    got = 0
    empty_streak = 0
    for i in range(0, len(todo), 15):
        batch = todo[i:i + 15]
        payload = {
            "biz_param": dict(_V5_BIZ_PARAM),
            "dr_scene": "player",
            "mixed_video_id_map": {"1004": batch},
        }
        resp = None
        for attempt in range(2):
            try:
                resp = _signed_post(VIDEO_HOSTS, payload, pair[0], pair[1],
                                    "video_model批量")
                break
            except _EmptyResponseError:
                if attempt == 0:
                    new_pair = _rotate_device()
                    if new_pair and new_pair != pair:
                        pair = new_pair
                        continue
            except Exception as e:
                log(f"批量取流失败 (第 {i // 15 + 1} 批): {e}, 下载时逐集再试")
                break
        data = (resp or {}).get("data") or {}
        batch_got = 0
        for vid in batch:
            try:
                model = _extract_model(data, vid)
            except Exception:
                continue
            with _MODEL_CACHE_LOCK:
                _MODEL_CACHE[vid] = model
            batch_got += 1
        got += batch_got
        if batch_got == 0:
            empty_streak += 1
            log(f"批量取流空响应 (第 {i // 15 + 1} 批 {len(batch)} 集)")
            if empty_streak >= 2:
                log("连续 2 批取流空响应, 停止预取 (身份额度可能已耗尽, "
                    "继续刷只会加重风控); 下载时逐集再试")
                break
        else:
            empty_streak = 0
        if i + 15 < len(todo):
            time.sleep(0.5)
    log(f"批量取流预取: {got}/{len(todo)} 集模型已缓存")


def _find_key(obj, key):
    """递归找 key (jar 只查 dynamic_video/video_info/data 三层, 这里放宽为全递归)。"""
    if isinstance(obj, dict):
        v = obj.get(key)
        if v not in (None, "", 0):
            return v
        for sub in obj.values():
            r = _find_key(sub, key)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for sub in obj:
            r = _find_key(sub, key)
            if r is not None:
                return r
    return None


def _video_rows(model):
    """video_model -> [(quality_digits, row_dict)] (兼容 list / dict 两种 video_list)。"""
    vlist = _find_key(model, "video_list")
    if vlist is None:
        vlist = _find_key(model, "dynamic_video_list")
    rows = []
    if isinstance(vlist, list):
        for row in vlist:
            if isinstance(row, dict):
                rows.append((_quality_of(row, ""), row))
    elif isinstance(vlist, dict):
        for k, row in vlist.items():
            if isinstance(row, dict):
                rows.append((_quality_of(row, str(k)), row))
    return rows


def _quality_of(row, fallback_key=""):
    meta = row.get("video_meta") or {}
    for cand in (meta.get("definition"), row.get("definition"),
                 meta.get("vheight"), row.get("vheight"), fallback_key):
        if cand is not None:
            m = re.search(r"(2160|1440|1080|720|576|540|480|360)", str(cand).lower())
            if m:
                return m.group(1)
    return "1080"


def select_quality(model, want):
    """按 jar 的思路选档: 先要请求档, 再按 QUALITY_ORDER 兜底;
    选中档是 bytevc2 时优先换到其它非 bytevc2 档 (老播放器兼容)。"""
    rows = _video_rows(model)
    if not rows:
        raise RuntimeError("play model has no quality")
    by_q = {}
    for q, row in rows:
        by_q.setdefault(q, row)

    def codec(row):
        return str((row.get("video_meta") or {}).get("codec_type", "")).lower()

    order = [want] + [q for q in QUALITY_ORDER if q != want]
    chosen_q = next((q for q in order if q in by_q), None)
    if chosen_q is None:
        chosen_q = max(by_q, key=lambda x: int(x))
    if codec(by_q[chosen_q]) == "bytevc2":
        alt = next((q for q in QUALITY_ORDER
                    if q in by_q and codec(by_q[q]) != "bytevc2"), None)
        if alt:
            chosen_q = alt
    return chosen_q, by_q[chosen_q]


def _resolve_url(u, key_seed=b""):
    """还原一档的真实下载 URL。服务端对 main_url/backup_url 存在三种返回形态
    (同 vid 不同请求都出现过, 必须全兼容):
      1. 明文 https://...                       -> 直接用
      2. base64(明文 https://...)              -> b64 解码即得 (实测 2026-10-24 出现)
      3. spade 加密串 (b64 解码后头 A8 ?? 01 00) -> 须 model 带 key_seed,
         走 decrypt_spadeUrl (jar 的路径)
    jar 只处理了 1 和 3: 它拿到形态 2 时也会失败 (把 base64 串当 URL 请求)。
    这里按解码结果判断, 三种都收。"""
    s = str(u or "").strip()
    if not s or s.startswith(("http://", "https://")):
        return s
    raw = b64decode_loose(s)
    if raw.startswith((b"http://", b"https://")):
        return raw.decode("utf-8", "ignore")
    if key_seed:
        try:
            return decrypt_spade_url(s, key_seed)
        except Exception:
            pass
    return s


def _prepare_episode(vid, want_quality, device_id, install_id):
    """取 model + 选档 + 还原真实 URL + 派生内容密钥 (下载前的全部准备)。"""
    model = video_model(vid, device_id, install_id)
    q, row = select_quality(model, want_quality)
    meta = row.get("video_meta") or {}

    seed = _find_key(model, "key_seed")
    key_seed = b64decode_loose(seed) if seed else b""

    urls = []
    for cand_key in ("main_url", "backup_url", "backup_url_1"):
        u = row.get(cand_key)
        if u and str(u).strip() and str(u) not in urls:
            urls.append(str(u))
    real_urls = []
    for u in urls:
        u = _resolve_url(u, key_seed)
        if u and u not in real_urls:
            real_urls.append(u)
    if not real_urls:
        raise RuntimeError(f"vid={vid} 无可用下载 URL")

    enc_info = row.get("encrypt_info") or {}
    spade = row.get("spade_a") or enc_info.get("spade_a") or ""
    encrypted = bool(enc_info.get("encrypt", spade))
    key = derive_content_key(spade) if (encrypted and spade) else None
    return {"q": q, "meta": meta, "urls": real_urls, "key": key,
            "encrypted": encrypted, "model": model}


def available_resolutions(model):
    """video_model -> 可下载分辨率列表 (按高度从高到低, 同档去重)。
    每项: {q, definition, vwidth, vheight, codec_type, size, bitrate}"""
    seen, out = set(), []
    for q, row in _video_rows(model):
        if q in seen:
            continue
        seen.add(q)
        meta = row.get("video_meta") or {}
        out.append({
            "q": q,
            "definition": meta.get("definition") or f"{q}p",
            "vwidth": meta.get("vwidth"), "vheight": meta.get("vheight"),
            "codec_type": meta.get("codec_type", ""),
            "size": meta.get("size"), "bitrate": meta.get("bitrate"),
        })
    out.sort(key=lambda r: int(r["q"]), reverse=True)
    return out


# ----------------------------------------------------------------------------
# ffmpeg 优先解密: py 同目录 ffmpeg(.exe) > 环境变量 FFMPEG > PATH
# ----------------------------------------------------------------------------
_FFMPEG_CACHE = "unset"


def _app_dir():
    """脚本所在目录; PyInstaller 打包成 exe (frozen) 时 __file__ 指向临时
    解压目录, 必须改用 exe 文件本身所在目录, 否则"ffmpeg 放 exe 旁边"会失效。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def find_ffmpeg():
    """查找 ffmpeg: py/exe 同目录优先 (用户把 ffmpeg 放在旁边的场景),
    其次环境变量 FFMPEG/FFMPEG_PATH, 最后系统 PATH。找不到返回 None。"""
    global _FFMPEG_CACHE
    if _FFMPEG_CACHE != "unset":
        return _FFMPEG_CACHE
    script_dir = _app_dir()
    candidates = []
    env = os.environ.get("FFMPEG") or os.environ.get("FFMPEG_PATH")
    if env:
        candidates.append(env)
    for name in ("ffmpeg.exe", "ffmpeg"):
        candidates.append(os.path.join(script_dir, name))
        candidates.append(os.path.join(script_dir, "ffmpeg", name))
    found = None
    for c in candidates:
        if c and os.path.isfile(c):
            found = c
            break
    if not found:
        found = shutil.which("ffmpeg") or shutil.which("ffmpeg.exe")
    _FFMPEG_CACHE = found
    return found


def _still_encrypted(path):
    """粗检产物是否仍是加密 mp4: 文件里还有 senc box / encv / enca 标记即未解开。"""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return True
    return (b"senc" in data) or (b"encv" in data) or (b"enca" in data)


def ffmpeg_decrypt(enc_path, out_path, key):
    """ffmpeg -decryption_key <hex> -i enc -c copy out (mov 解复用器原生解 cenc)。
    成功 (返回 0 且产物存在且不再带加密标记) 返回 True, 否则 False 交回 Python 解密。"""
    ff = find_ffmpeg()
    if not ff or not key:
        return False
    cmd = [ff, "-y", "-v", "error", "-decryption_key", key.hex(),
           "-i", enc_path, "-c", "copy", out_path]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=900)
    except Exception:  # noqa: BLE001
        return False
    if r.returncode != 0:
        return False
    if not (os.path.isfile(out_path) and os.path.getsize(out_path) > 1024):
        return False
    return not _still_encrypted(out_path)


def _stream_download(url, path, segments=4):
    """下载到文件, 返回字节数。CDN 单连接限速明显 (实测约 0.8MB/s),
    支持 Range 时切 segments 段并行下载 (实测约 1.8 倍), 不支持则单流。"""
    headers = {"User-Agent": MEDIA_UA, "Referer": "https://novel.snssdk.com/"}

    def _single():
        total = 0
        with SESSION.get(url, headers=headers, timeout=180, stream=True) as r:
            r.raise_for_status()
            expected = int(r.headers.get("Content-Length") or 0)
            with open(path, "wb") as f:
                for chunk in r.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        f.write(chunk)
                        total += len(chunk)
        if expected and total != expected:
            raise RuntimeError(f"下载不完整: {total}/{expected}")
        return total

    def _segmented(size):
        bounds = [(size * i // segments,
                   size * (i + 1) // segments - 1) for i in range(segments)]
        errors = []

        def _part(start, end):
            try:
                h = dict(headers)
                h["Range"] = f"bytes={start}-{end}"
                got = 0
                with SESSION.get(url, headers=h, timeout=180, stream=True) as r:
                    if r.status_code != 206:
                        raise RuntimeError(f"Range 请求回 {r.status_code}")
                    with open(path, "r+b") as f:
                        f.seek(start)
                        for chunk in r.iter_content(chunk_size=1024 * 1024):
                            if chunk:
                                f.write(chunk)
                                got += len(chunk)
                if got != end - start + 1:
                    raise RuntimeError(f"分段不完整: {got}/{end - start + 1}")
            except Exception as e:  # noqa: BLE001
                errors.append(e)

        with open(path, "wb") as f:
            f.truncate(size)
        threads = [threading.Thread(target=_part, args=b) for b in bounds]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        if errors:
            raise RuntimeError(f"分段下载失败: {errors[0]}")
        return size

    def _dl():
        if segments > 1:
            try:
                r = SESSION.head(url, headers=headers, timeout=30,
                                 allow_redirects=True)
                size = int(r.headers.get("Content-Length") or 0)
                if (r.status_code == 200 and size >= 2 * 1024 * 1024
                        and "bytes" in (r.headers.get("Accept-Ranges") or "")):
                    return _segmented(size)
            except Exception:
                pass  # 探不到大小/不支持 Range 就走单流
        return _single()

    return retry(_dl, desc="媒体下载")


def download_episode(vid, want_quality, device_id, install_id):
    """单集全流程 (内存版, 兼容旧调用) -> (quality, 明文 mp4 bytes, video_meta)"""
    prep = _prepare_episode(vid, want_quality, device_id, install_id)
    headers = {"User-Agent": MEDIA_UA, "Referer": "https://novel.snssdk.com/"}
    last_err = None
    for u in prep["urls"]:
        try:
            def _get(url=u):
                r = SESSION.get(url, headers=headers, timeout=120)
                r.raise_for_status()
                return r.content
            blob = retry(_get, desc="媒体下载")
            if prep["key"]:
                blob = decrypt_cenc(blob, prep["key"])
            return prep["q"], blob, prep["meta"]
        except Exception as e:  # noqa: BLE001
            last_err = e
    raise RuntimeError(f"vid={vid} 下载/解密失败: {last_err}")


def download_episode_to_file(vid, want_quality, device_id, install_id, out_path,
                             retries=10, segments=4):
    """单集全流程 (文件版) -> (quality, 文件字节数, video_meta, 解密方式)
    解密方式: 'ffmpeg' (优先) / 'python' (回退) / 'none' (源本身未加密)。
    加密中间文件落在目标同目录的 .enc.mp4, 成功后删除; 失败保留以便排查。
    失败自动重试: retries=10 表示首次失败后最多再试 10 次 (共 11 次尝试),
    每次重试都重新取 model/取真实 URL/派生密钥 (URL 可能过期, 换一次
    可能就通了)。普通失败重试间隔 2/4/6... 秒递增、上限 20 秒; 空响应
    (服务端限流期) 则 5/10/15... 秒递增、上限 60 秒, 风暴要靠等过去。
    注意内层 video_model 本身已有 5 次慢速小重试, 外层是整集级重试。"""
    retries = _parse_retries(retries)
    last_err = None
    for attempt in range(retries + 1):
        try:
            return _download_episode_to_file_once(
                vid, want_quality, device_id, install_id, out_path,
                segments=segments)
        except Exception as e:  # noqa: BLE001
            last_err = e
            # 删掉本次失败留下的不完整成品, 免得被当成下好的集数 (enc 中间
            # 文件保留, 以便排查; 下次重试下载时会覆盖它)
            try:
                if os.path.isfile(out_path):
                    os.remove(out_path)
            except OSError:
                pass
            if attempt < retries:
                # 空响应 = 服务端限流期: 等久一点 (5/10/15... 上限 60 秒),
                # 别拿 2 秒间隔去刷它; 其他失败保持 2/4/6... 上限 20 秒。
                if "空响应" in str(e):
                    wait = min(5 * (attempt + 1), 60)
                else:
                    wait = min(2 * (attempt + 1), 20)
                log(f"vid={vid} 下载失败 (第{attempt + 1}/{retries + 1}次尝试): "
                    f"{e}, {wait} 秒后自动重试 ({attempt + 1}/{retries})...")
                time.sleep(wait)
    raise RuntimeError(f"vid={vid} 下载/解密失败 (已重试{retries}次, "
                       f"共{retries + 1}次尝试): {last_err}")


def _download_episode_to_file_once(vid, want_quality, device_id, install_id, out_path, segments=4):
    """单集全流程单次尝试 (不重试, 供 download_episode_to_file 循环调用)。"""
    prep = _prepare_episode(vid, want_quality, device_id, install_id)
    enc_path = out_path + ".enc.mp4"
    last_err = None
    for u in prep["urls"]:
        try:
            _stream_download(u, enc_path, segments=segments)
            if not prep["key"]:
                os.replace(enc_path, out_path)
                return prep["q"], os.path.getsize(out_path), prep["meta"], "none"
            if ffmpeg_decrypt(enc_path, out_path, prep["key"]):
                os.remove(enc_path)
                return prep["q"], os.path.getsize(out_path), prep["meta"], "ffmpeg"
            # ffmpeg 不可用或解密失败 -> Python 解密回退
            with open(enc_path, "rb") as f:
                blob = decrypt_cenc(f.read(), prep["key"])
            with open(out_path, "wb") as f:
                f.write(blob)
            os.remove(enc_path)
            return prep["q"], os.path.getsize(out_path), prep["meta"], "python"
        except Exception as e:  # noqa: BLE001
            last_err = e
    raise RuntimeError(f"vid={vid} 下载/解密失败: {last_err}")


# ----------------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------------
def sanitize(name, default="hongguo"):
    name = re.sub(r'[\\/:*?"<>|\r\n\t]', "_", str(name or "")).strip()
    return (name[:80] or default)


def parse_episodes(spec, total):
    if not spec or spec.lower() == "all":
        return list(range(1, total + 1))
    out = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            out.extend(range(int(a), int(b) + 1))
        else:
            out.append(int(part))
    return sorted({n for n in out if 1 <= n <= total})


def _parse_threads(value, default=5):
    """解析用户输入的线程数: 转 int 失败/越界时回落。
    1 = 单线程顺序下载; 上限 16 (再高对单机带宽/服务端限流无收益,
    反而容易触发限流或把 CPU/磁盘占满)。"""
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    return max(1, min(16, n))


def _parse_retries(value, default=10):
    """解析重试次数: 失败后最多再试几次 (0=失败即放弃, 不重试)。
    非法输入回落默认值; 上限 20, 防止误输过大把一集卡死。"""
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    return max(0, min(20, n))


def _ask_threads(preset=None):
    """交互模式问线程数: 预设值 (-t 传入) 直接用, 否则提示输入。"""
    if preset is not None:
        n = _parse_threads(preset)
        log(f"同时下载线程数: {n} (命令行 -t {preset})")
        return n
    while True:
        raw = _ask("同时下载几集? 线程数 [1-16] (直接回车=5, 1=单线程顺序下载): ", "5")
        if str(raw).strip().isdigit() and 1 <= int(raw) <= 16:
            return int(raw)
        log("输入无效, 请输入 1-16 的整数。")


def split_episode_token(token):
    """HongGuo.splitEpisodeToken / detail 的前缀处理。"""
    t = str(token or "").strip()
    t = t.replace("hg-series-v1:", "")
    if t.startswith("hg-episode-v1:"):
        t = t[len("hg-episode-v1:"):]
        head, _, rest = t.partition(":")
        if head.isdigit() and rest:
            t = rest
    return t


def extract_id(raw):
    """从用户输入里提取 series_id / vid, 支持的输入 (原先的全部保留):
      - 纯数字 series_id / vid
      - 详情页 URL: https://hongguoduanju.com/detail?series_id=xxxx
      - 播放页 URL: https://hongguoduanju.com/player/xxxx
        (实测 2026-10-25: /player/{id} 的 id 就是 series_id, 播放页
         _ROUTER_DATA 里 publicVideoSeo.seriesId 与路径 id 一致,
         itemId 才是当集 vid, 且是详情 vid_list 的第 1 集; 故播放页
         链接按整剧处理, 与详情页链接等价)
      - hg-series-v1: / hg-episode-v1: 前缀 token
    提取不到数字时返回原串经 split_episode_token 处理的结果, 供后续判错。"""
    t = str(raw or "").strip()
    m = re.search(r"series_id=(\d+)", t)
    if m:
        return m.group(1)
    m = re.search(r"/player/(\d+)", t)
    if m:
        return m.group(1)
    m = re.search(r"/detail/(\d+)", t)
    if m:
        return m.group(1)
    return split_episode_token(t)


def log_env(device_id, install_id):
    ff = find_ffmpeg()
    log(f"红果短剧下载器 v{__VERSION__} | AES 后端: {_AES_BACKEND} | 解密: "
        f"{('ffmpeg 优先 (' + ff + ')') if ff else 'Python (未找到 ffmpeg)'}"
        f" | device_id={device_id} iid={install_id}")


def _mp4_duration(path):
    """读 mp4 的 mvhd 时长 (秒), 读不到返回 None。只读 box 头, 不整读文件。"""
    try:
        with open(path, "rb") as f:
            file_size = os.fstat(f.fileno()).st_size
            off = 0
            while off + 8 <= file_size:
                f.seek(off)
                hdr = f.read(8)
                if len(hdr) < 8:
                    return None
                size, typ = struct.unpack(">I4s", hdr)
                hdr_len = 8
                if size == 1:
                    size = struct.unpack(">Q", f.read(8))[0]
                    hdr_len = 16
                elif size == 0:
                    size = file_size - off
                if typ == b"moov":
                    f.seek(off + hdr_len)
                    child_hdr = f.read(8)
                    if len(child_hdr) < 8:
                        return None
                    csize, ctyp = struct.unpack(">I4s", child_hdr)
                    if ctyp != b"mvhd":
                        return None
                    body = f.read(min(csize, 128))
                    if body[0] == 1:
                        timescale = _u32(body, 20)
                        duration = _u64(body, 24)
                    else:
                        timescale = _u32(body, 12)
                        duration = _u32(body, 16)
                    return duration / timescale if timescale else None
                if size < 8:
                    return None
                off += size
    except Exception:  # noqa: BLE001
        return None
    return None


def _probe_duration(path):
    """用 ffprobe 读文件时长 (秒)。ffprobe 一般和 ffmpeg 在同一目录
    (Windows 上就是 ffprobe.exe, 在 exe/ffmpeg.exe 旁边), 找不到时用 PATH
    里的 ffprobe; 都没有则回落到手写的 _mp4_duration (只读 mvhd)。
    ffprobe 的 format duration 是 ffmpeg 自己算的时长, 合并前后用同一把
    尺子量, 不会像手写 mvhd 解析那样和 ffmpeg 的结果对不上。"""
    ff = find_ffmpeg()
    candidates = []
    if ff:
        d = os.path.dirname(ff)
        candidates.append(os.path.join(d, "ffprobe.exe"))
        candidates.append(os.path.join(d, "ffprobe"))
    ffprobe = next((c for c in candidates if c and os.path.isfile(c)), None)
    if not ffprobe:
        ffprobe = shutil.which("ffprobe") or shutil.which("ffprobe.exe")
    if ffprobe:
        try:
            r = subprocess.run(
                [ffprobe, "-v", "error", "-show_entries", "format=duration",
                 "-of", "csv=p=0", path],
                capture_output=True, timeout=60)
            if r.returncode == 0:
                return float((r.stdout or b"").decode("utf-8", "ignore").strip())
        except Exception:  # noqa: BLE001
            pass
    return _mp4_duration(path)

def _find_ffprobe():
    ff = find_ffmpeg()
    candidates = []
    if ff:
        d = os.path.dirname(ff)
        candidates.append(os.path.join(d, "ffprobe.exe"))
        candidates.append(os.path.join(d, "ffprobe"))
    ffprobe = next((c for c in candidates if c and os.path.isfile(c)), None)
    return ffprobe or shutil.which("ffprobe") or shutil.which("ffprobe.exe")


def _probe_stream_spec(path):
    """ffprobe 读一集的流规格: 视频 codec/宽高/帧率/pix_fmt + 音频
    codec/采样率/声道。读不到返回 None。"""
    ffprobe = _find_ffprobe()
    if not ffprobe:
        return None
    try:
        r = subprocess.run(
            [ffprobe, "-v", "error", "-show_streams", "-of", "json", path],
            capture_output=True, timeout=60)
        if r.returncode != 0:
            return None
        streams = json.loads((r.stdout or b"").decode("utf-8", "ignore")).get("streams") or []
    except Exception:  # noqa: BLE001
        return None
    spec = {"vcodec": None, "width": 0, "height": 0, "fps": 0.0, "pix_fmt": "",
            "acodec": None, "sample_rate": 0, "channels": 0}
    for s in streams:
        if s.get("codec_type") == "video" and spec["vcodec"] is None:
            spec["vcodec"] = s.get("codec_name")
            spec["width"] = int(s.get("width") or 0)
            spec["height"] = int(s.get("height") or 0)
            spec["pix_fmt"] = s.get("pix_fmt") or ""
            rate = s.get("avg_frame_rate") or s.get("r_frame_rate") or "0/1"
            try:
                num, den = rate.split("/")
                spec["fps"] = round(float(num) / float(den), 3) if float(den) else 0.0
            except Exception:  # noqa: BLE001
                spec["fps"] = 0.0
        elif s.get("codec_type") == "audio" and spec["acodec"] is None:
            spec["acodec"] = s.get("codec_name")
            spec["sample_rate"] = int(s.get("sample_rate") or 0)
            spec["channels"] = int(s.get("channels") or 0)
    return spec if spec["width"] and spec["height"] else None


def _spec_key(spec):
    # fps 取整比较: 29.97/30 这类微差流合并无碍, 别误判成不一致去转码
    return (spec["vcodec"], spec["width"], spec["height"], round(spec["fps"]),
            spec["pix_fmt"], spec["acodec"], spec["sample_rate"], spec["channels"])


def _spec_desc(spec):
    fps = f" {spec['fps']:g}fps" if spec["fps"] else ""
    audio = (f" {spec['acodec']} {spec['sample_rate']}Hz {spec['channels']}ch"
             if spec["acodec"] else " 无音频")
    return f"{spec['vcodec']} {spec['width']}x{spec['height']}{fps} {spec['pix_fmt']}{audio}"


def _normalize_outliers(paths, ff):
    """找出规格与多数集不一致的个别集, 转码成多数规格的临时文件。
    返回 (合并用路径列表, 临时文件列表); 全部一致时原样返回。
    流拷贝 concat 要求各集编码/分辨率/帧率一致, 个别集分辨率不同
    (源站个别集只有低档或宽高不同) 直接拼会花屏/音画错位, 故只
    转码个别集, 多数集仍流拷贝, 速度和画质都不受影响。"""
    specs = [_probe_stream_spec(p) for p in paths]
    if any(s is None for s in specs):
        log("合并规格检查: 有集数读不到流信息 (缺 ffprobe?), 跳过转码统一, 直接流合并")
        return paths, []
    from collections import Counter
    target_key, target_count = Counter(_spec_key(s) for s in specs).most_common(1)[0]
    target = next(s for s in specs if _spec_key(s) == target_key)
    outliers = [(p, s) for p, s in zip(paths, specs) if _spec_key(s) != target_key]
    if not outliers:
        log(f"合并规格检查: {len(paths)} 集规格一致 ({_spec_desc(target)}), 直接流合并")
        return paths, []
    log(f"合并规格检查: 多数规格 {_spec_desc(target)} ({target_count}/{len(paths)} 集), "
        f"{len(outliers)} 集不一致, 转码统一后再合并:")
    vcodec = "libx265" if target["vcodec"] in ("hevc", "h265") else "libx264"
    pix_fmt = target["pix_fmt"] if target["pix_fmt"] in (
        "yuv420p", "yuv420p10le", "yuv422p", "yuv444p") else "yuv420p"
    vf = f"scale={target['width']}:{target['height']}:flags=lanczos,setsar=1"
    if target["fps"]:
        vf += f",fps={target['fps']:g}"
    out_paths, temps = [], []
    for p, s in zip(paths, specs):
        if _spec_key(s) == target_key:
            out_paths.append(p)
            continue
        tmp = p + ".norm.mp4"
        log(f"  转码 {os.path.basename(p)}: {_spec_desc(s)} -> {_spec_desc(target)}")
        cmd = [ff, "-y", "-v", "error", "-i", p,
               "-vf", vf, "-c:v", vcodec, "-preset", "medium", "-crf", "18",
               "-pix_fmt", pix_fmt]
        if vcodec == "libx265":
            cmd += ["-tag:v", "hvc1"]
        if target["acodec"]:
            if s["acodec"]:
                cmd += ["-c:a", "aac", "-ar", str(target["sample_rate"] or 48000),
                        "-ac", str(target["channels"] or 2), "-b:a", "192k"]
            else:
                cmd += ["-f", "lavfi", "-i",
                        f"anullsrc=channel_layout={'stereo' if (target['channels'] or 2) == 2 else 'mono'}"
                        f":sample_rate={target['sample_rate'] or 48000}",
                        "-map", "0:v", "-map", "1:a", "-shortest",
                        "-c:a", "aac", "-b:a", "192k"]
        else:
            cmd += ["-an"]
        cmd.append(tmp)
        r = subprocess.run(cmd, capture_output=True, timeout=3600)
        if r.returncode != 0 or not (os.path.isfile(tmp) and os.path.getsize(tmp) > 1024):
            tail = (r.stderr or b"").decode("utf-8", "ignore").strip().splitlines()
            log(f"  转码失败 {os.path.basename(p)}: {tail[-1] if tail else r.returncode}, "
                f"该集按原文件参与合并 (可能花屏)")
            out_paths.append(p)
            try:
                os.remove(tmp)
            except OSError:
                pass
            continue
        temps.append(tmp)
        out_paths.append(tmp)
    return out_paths, temps



def merge_videos(paths, out_path, normalize=False):
    """按给定顺序用 ffmpeg concat 分离器 + 流拷贝合并 mp4 (不重编码)。
    各集须同编码/同分辨率 (本下载器同剧同档下载天然满足)。
    成功返回 True; 无 ffmpeg 或合并失败返回 False (单集文件不受影响)。
    时长校验用 ffprobe 量合并前后 (同一把尺子); 校验不通过时产物保留
    不删除, 只记警告并逐集打出时长对照, 供抽查播放/定位异常集数。"""
    ff = find_ffmpeg()
    if not ff:
        log("合并跳过: 未找到 ffmpeg (合并必须用 ffmpeg, 请把它放到 py 同目录或 PATH)")
        return False
    temps = []
    orig_paths = paths
    if normalize:
        paths, temps = _normalize_outliers(paths, ff)
    list_path = out_path + ".concat.txt"
    try:
        with open(list_path, "w", encoding="utf-8") as f:
            for p in paths:
                ap = os.path.abspath(p).replace("'", "'\\''")
                f.write(f"file '{ap}'\n")
        cmd = [ff, "-y", "-v", "error", "-f", "concat", "-safe", "0",
               "-i", list_path, "-c", "copy", out_path]
        r = subprocess.run(cmd, capture_output=True, timeout=3600)
        if r.returncode != 0:
            tail = (r.stderr or b"").decode("utf-8", "ignore").strip().splitlines()
            log(f"合并失败: ffmpeg 退出 {r.returncode} "
                f"{tail[-1] if tail else ''}")
            return False
    except Exception as e:  # noqa: BLE001
        log(f"合并失败: {e}")
        return False
    finally:
        try:
            os.remove(list_path)
        except OSError:
            pass
        for tmp in temps:
            try:
                os.remove(tmp)
            except OSError:
                pass
    if not (os.path.isfile(out_path) and os.path.getsize(out_path) > 1024):
        log("合并失败: 产物为空")
        return False
    # 时长校验: 合并时长应约等于各集时长之和 (流拷贝不改时长)。
    # 旧版只读 mvhd 手算, 个别集数的 mvhd 时长与实际流时长对不上
    # (源文件带 edit list / 非零起始时间戳时常见), 求和会系统性偏小,
    # 而 ffmpeg 合出来的文件按真实包时间戳计, 两边能差出 20% 以上,
    # 于是好好的合并也被判失败删掉。改成 ffprobe 两边同尺子量。
    durs = [_probe_duration(p) for p in orig_paths]
    merged_dur = _probe_duration(out_path)
    if merged_dur and all(d is not None for d in durs):
        total = sum(durs)
        if abs(merged_dur - total) > max(3.0, total * 0.02):
            log(f"合并警告: 时长校验不通过 (合并 {merged_dur:.1f}s vs 各集之和 "
                f"{total:.1f}s, 差 {merged_dur - total:+.1f}s), 产物已保留未删除, "
                f"请抽查播放确认 (拖到中间/结尾看画面是否正常、有无重复段落)")
            for pth, d in zip(orig_paths, durs):
                mv = _mp4_duration(pth)
                flag = ""
                if mv and abs(d - mv) > 2:
                    flag = f" (mvhd {mv:.1f}s, 与 ffprobe 差 {d - mv:+.1f}s, 该集元数据异常)"
                log(f"  {os.path.basename(pth)}: {d:.1f}s{flag}")
            return False
        log(f"合并完成: {out_path} ({os.path.getsize(out_path)/1e6:.2f} MB, "
            f"{len(paths)} 集, 总时长 {merged_dur/60:.1f} 分钟)")
    else:
        log(f"合并完成: {out_path} ({os.path.getsize(out_path)/1e6:.2f} MB, "
            f"{len(paths)} 集, 时长未校验)")
    return True


def _download_episodes(eps, vids, outdir, want_q, device_id, install_id, overwrite,
                       merge=False, title="", max_workers=5, retries=10, merge_normalize=False):
    """整剧批量下载 (CLI 与交互模式共用), 返回退出码。
    多集并行: 各集写各自的文件 (中间文件为目标同名的 .enc.mp4, 互不干扰),
    日志与结果汇总只在主线程做, 不存在跨线程写同一文件的竞争; max_workers
    由用户输入 (-t / 交互提问, 默认 5, 范围 1-16), <=1 时退回单线程顺序下载
    (线程池 worker 数为 1)。merge=True 时, 全部下完后把成功集数按集序合并为
    一个整体视频 (单集文件保留)。单集失败自动重试 retries 次 (默认 10,
    见 download_episode_to_file), 10 次都失败才记为失败集。"""
    max_workers = _parse_threads(max_workers)
    os.makedirs(outdir, exist_ok=True)
    ok, fail = 0, []
    failed_eps = set()
    total = len(vids)
    # 先批量预取全部待下集数的取流模型 (15 集/次请求), 再逐集下载;
    # 已存在且不覆盖的集数不用取流。
    todo_vids = []
    for n in eps:
        path = os.path.join(outdir, f"第{n:02d}集.mp4")
        if overwrite or not (os.path.isfile(path) and os.path.getsize(path) > 1024):
            todo_vids.append(vids[n - 1])
    if todo_vids:
        prefetch_models(todo_vids, device_id, install_id)

    def _run_one(n):
        vid = vids[n - 1]
        path = os.path.join(outdir, f"第{n:02d}集.mp4")
        log(f"[{n}/{total}] vid={vid} 请求 {want_q}p 下载中...")
        # 总连接数控制在 ~10: 线程多时每集少分段。实测 5 线程x4分段=20连接
        # 聚合 2.2MB/s, 5x1=5连接反而 4.8MB/s (CDN 按 IP 连接数限速)。
        segments = max(1, 10 // max(1, max_workers))
        q, size, _meta, method = download_episode_to_file(
            vid, want_q, device_id, install_id, path, retries=retries,
            segments=segments)
        return n, vid, path, q, size, method

    jobs = []
    for n in eps:
        path = os.path.join(outdir, f"第{n:02d}集.mp4")
        if os.path.exists(path) and not overwrite:
            log(f"[{n}/{total}] 跳过已存在: {path}")
            ok += 1
            continue
        jobs.append(n)

    if jobs:
        workers = min(max_workers, len(jobs))
        log(f"开始下载 {len(jobs)} 集, 线程数 {workers}"
            f"{' (单线程顺序)' if workers <= 1 else ''}"
            f", 单集失败自动重试 {retries} 次")
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(_run_one, n): n for n in jobs}
            for fut in as_completed(futs):
                n = futs[fut]
                try:
                    n, vid, path, q, size, method = fut.result()
                except Exception as e:  # noqa: BLE001
                    vid = vids[n - 1]
                    fail.append((n, vid, str(e)))
                    failed_eps.add(n)
                    log(f"[{n}/{total}] 失败 vid={vid}: {e}")
                else:
                    ok += 1
                    log(f"[{n}/{total}] 完成 {path} ({size/1e6:.2f} MB, 实际 {q}p, 解密={method})")
    log(f"全部结束: 成功 {ok}, 失败 {len(fail)}")
    for n, vid, err in fail:
        log(f"  失败: 第{n}集 vid={vid} {err}")

    if merge:
        ready = [os.path.join(outdir, f"第{n:02d}集.mp4") for n in eps
                 if n not in failed_eps
                 and os.path.isfile(os.path.join(outdir, f"第{n:02d}集.mp4"))]
        if len(ready) < 2:
            log(f"合并跳过: 可合并的集数不足 2 集 (现有 {len(ready)} 集)")
        else:
            base = sanitize(title) if title else "红果短剧"
            if eps == list(range(1, len(vids) + 1)):
                name = f"{base}_全{len(vids)}集.mp4"
            elif eps == list(range(eps[0], eps[-1] + 1)):
                name = f"{base}_第{eps[0]}-{eps[-1]}集.mp4"
            else:
                name = f"{base}_合并{len(ready)}集.mp4"
            out_path = os.path.join(outdir, name)
            if failed_eps:
                log(f"提示: {len(failed_eps)} 集下载失败, 合并将只包含成功的 "
                    f"{len(ready)} 集 (顺序不变)")
            log(f"开始合并 {len(ready)} 集 -> {out_path}")
            merge_videos(ready, out_path, normalize=merge_normalize)
    return 0 if not fail else 1


# ----------------------------------------------------------------------------
# 交互模式: 输入 id -> 显示可下载分辨率 -> 选择 -> 下载
# ----------------------------------------------------------------------------
def _ask(prompt, default=""):
    try:
        s = input(prompt)
    except (EOFError, KeyboardInterrupt):
        log("")
        return default
    s = (s or "").strip()
    return s or default


def _probe_quality(vids, eps, device_id, install_id, default_q="1080"):
    """取分辨率列表 (交互模式用): 依次试计划里的前 3 集, 哪集拿到 model
    就用哪集列分辨率 (同剧各集档位通常一致)。某集取不到 model 时不直接
    炸掉整个程序: 服务端 video_model 接口本身会抖 (实测同一 vid 连试
    8 次 3 成 5 空), 换一集通常就能拿到; 3 集都拿不到则默认 default_q
    继续下载, 每集下载时还有 10 次重试兜底, 失败集最后汇总里能看到。"""
    tried = []
    for n in eps[:3]:
        vid = vids[n - 1]
        tried.append(n)
        try:
            model = video_model(vid, device_id, install_id)
            return _choose_quality(model, f"以第{n}集为例")
        except Exception as e:  # noqa: BLE001
            log(f"取第{n}集分辨率失败: {e}, 换一集再试...")
            time.sleep(3)  # 探分辨率也别连刷, 给服务端喘口气
    log(f"连续 {len(tried)} 集都取不到分辨率列表, 默认用 {default_q}p 继续下载 "
        f"(下载每集时还会自动重试, 失败的集最后会汇总)")
    return default_q


def _choose_quality(model, sample_desc):
    rows = available_resolutions(model)
    if not rows:
        raise RuntimeError("该集没有可下载的分辨率数据")
    log(f"可下载分辨率 ({sample_desc}, 同剧各集档位通常一致):")
    for i, r in enumerate(rows, 1):
        wh = f"{r['vwidth']}x{r['vheight']}" if r.get("vwidth") else ""
        size = f"{r['size']/1e6:.2f} MB" if r.get("size") else "大小未知"
        br = f"{int(r['bitrate'])//1000} kbps" if r.get("bitrate") else ""
        warn = "  <- bytevc2, 老播放器可能不兼容" if r.get("codec_type") == "bytevc2" else ""
        log(f"  {i}. {r['definition']:<6} {wh:<10} {str(r.get('codec_type') or ''):<8} "
            f"{size:<10} {br}{warn}")
    while True:
        sel = _ask(f"请选择分辨率序号 [1-{len(rows)}] (直接回车=1, 最高画质): ", "1")
        if sel.isdigit() and 1 <= int(sel) <= len(rows):
            chosen = rows[int(sel) - 1]
            log(f"已选择: {chosen['definition']} ({chosen['q']}p)")
            return chosen["q"]
        log("输入无效, 请输入列表中的序号。")


def run_interactive(first_id=None, is_vid=False, outdir_base="downloads",
                    overwrite=False, device_id="", install_id="", merge_preset=None,
                    threads=None, retries=10, merge_normalize_preset=None):
    device_id = device_id or DEFAULT_DEVICE_ID
    install_id = install_id or DEFAULT_INSTALL_ID
    log(f"=== 红果短剧下载器 v{__VERSION__} (交互模式) ===")
    log_env(device_id, install_id)

    raw = first_id
    tries = 0
    while not raw:
        raw = _ask("请输入剧集 ID (series_id / 详情页 URL / 播放页 URL / 单集 vid): ")
        tries += 1
        if not raw and tries >= 3:
            log("未输入 ID, 退出。")
            return 2
    raw = extract_id(raw)

    detail = None
    if not is_vid:
        try:
            detail = fetch_detail(raw)
        except Exception as e:  # noqa: BLE001
            log(f"查详情失败: {e}")

    if is_vid or not detail or not detail.get("vid_list"):
        vid = split_episode_token(raw)
        if not re.fullmatch(r"\d+", vid or ""):
            log(f"无法识别 id: {raw} (既不是有效 series_id, 也不是纯数字 vid)")
            return 1
        log(f"单集模式 vid={vid}")
        try:
            model = video_model(vid, device_id, install_id)
            want_q = _choose_quality(model, "该集")
        except Exception as e:  # noqa: BLE001
            log(f"取该集分辨率失败: {e}, 默认用 1080p 继续下载 "
                f"(下载时还会自动重试)")
            want_q = "1080"
        os.makedirs(outdir_base, exist_ok=True)
        path = os.path.join(outdir_base, f"{vid}.mp4")
        if os.path.exists(path) and not overwrite:
            log(f"跳过已存在: {path}")
            return 0
        log(f"开始下载 vid={vid} {want_q}p ...")
        q, size, meta, method = download_episode_to_file(
            vid, want_q, device_id, install_id, path, retries=retries)
        log(f"完成: {path} ({size/1e6:.2f} MB, 实际 {q}p, "
            f"{meta.get('vwidth')}x{meta.get('vheight')}, 解密={method})")
        return 0

    title = sanitize(detail.get("series_name") or raw)
    vids = [str(v) for v in detail.get("vid_list") or []]
    log(f"剧名: {detail.get('series_name')} | series_id={raw} | "
        f"共 {len(vids)} 集 | {detail.get('episode_right_text', '')}")
    if detail.get("series_intro"):
        log(f"简介: {str(detail['series_intro'])[:80]}...")
    spec = _ask(f"下载哪些集? 共 {len(vids)} 集 (直接回车=全部, 如 1-5 或 1,3,5): ", "all")
    try:
        eps = parse_episodes(spec, len(vids))
    except Exception:
        log(f"集数输入无效: {spec}")
        return 1
    if not eps:
        log("没有有效的集数, 退出。")
        return 1
    log(f"计划下载 {len(eps)} 集: {eps if len(eps) <= 20 else str(eps[:20]) + ' ...'}")
    want_q = _probe_quality(vids, eps, device_id, install_id)
    max_workers = _ask_threads(threads)
    merge = False
    merge_normalize = bool(merge_normalize_preset)
    if len(eps) >= 2:
        if merge_preset is not None:
            merge = bool(merge_preset)
        else:
            log("下载完成后合并选项:")
            log("  1. 不合并 (只保留单集)")
            log("  2. 流合并 (快, 不重编码; 个别集分辨率不同会花屏)")
            log("  3. 转码统一后合并 (个别分辨率/编码不一致的集先转成多数规格再拼, 防花屏)")
            ans = _ask("请选择 [1-3] (直接回车=1): ", "1")
            merge = ans in ("2", "3")
            merge_normalize = ans == "3"
    outdir = os.path.join(outdir_base, title)
    return _download_episodes(eps, vids, outdir, want_q, device_id, install_id,
                              overwrite, merge=merge, title=title,
                              max_workers=max_workers, retries=retries,
                              merge_normalize=merge_normalize)


def run_probe(series_id, device_id, install_id):
    """链路探针: 注册/详情/取流各一行, 供现场确认哪一层断了。"""
    log(f"=== 红果短剧下载器 v{__VERSION__} 探针 series_id={series_id} ===")
    pair = _ensure_identity(device_id, install_id)
    ident = _IDENTITY or {}
    log(f"[1/3] 设备身份: {'OK device_id=' + pair[0] if ident else 'FAIL 无完整身份'}"
        f" 机型={ident.get('device_type')} cookie={len(ident.get('cookies') or {})} 条")
    detail = None
    try:
        detail = fetch_detail(series_id)
        vids = (detail or {}).get("vid_list") or []
        log(f"[2/3] 详情全集列表: {'OK ' + str(len(vids)) + ' 集' if vids else 'FAIL 空'}"
            f" ({(detail or {}).get('series_name')})")
    except Exception as e:
        log(f"[2/3] 详情全集列表: FAIL {e}")
    vids = (detail or {}).get("vid_list") or []
    if not vids:
        log("[3/3] 取流: SKIP (无 vid)")
        return 1
    try:
        model = video_model(str(vids[0]), device_id, install_id)
        rows = _video_rows(model)
        log(f"[3/3] 取流第 1 集: OK {len(rows)} 档 "
            f"{[q for q, _ in rows]} 时长 {model.get('video_duration')}s")
        return 0
    except Exception as e:
        log(f"[3/3] 取流第 1 集: FAIL {e}")
        return 1


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="红果短剧下载器 (csp_HongGuo 逆向): 按 series_id / vid 解密下载")
    ap.add_argument("id", nargs="?", help="series_id (剧 id), 或详情页/播放页 URL, 或单集 vid "
                         "(只给 id 时进入交互模式, 问集数/分辨率/线程数; 加 -e/-q/-t 等选项走批量)")
    ap.add_argument("--vid", help="只下这一集 (vid), 与位置参数二选一")
    ap.add_argument("-i", "--interactive", action="store_true",
                    help="交互模式: 提示输入 id, 显示可下载分辨率并选择后下载 "
                         "(不带任何参数启动时也自动进入交互模式)")
    ap.add_argument("-q", "--quality", default="1080",
                    help="清晰度: 2160/1440/1080/720/576/540/480/360 (默认 1080, 无此档自动兜底)")
    ap.add_argument("-e", "--episodes", default="all",
                    help="集数范围: all / 1 / 1-5 / 1,3,5 (默认 all)")
    ap.add_argument("-o", "--outdir", default="downloads",
                    help="输出目录 (默认脚本同目录下的 downloads; 相对路径按脚本目录算)")
    ap.add_argument("-t", "--threads", default=None, type=int,
                    help="同时下载的集数/线程数: 1-16 (默认 5, 1=单线程顺序下载; "
                         "交互模式下不带 -t 时会提示输入线程数, 带 -t 则直接用该值)")
    ap.add_argument("-r", "--retries", default=10, type=int,
                    help="单集下载失败后自动重试次数: 0-20 (默认 10, 即首次失败后"
                         "最多再试 10 次, 共 11 次尝试; 0=不重试)")
    ap.add_argument("--list", action="store_true", help="只打印剧信息和集列表, 不下载")
    ap.add_argument("--probe", action="store_true",
                    help="只做链路探针 (注册/详情/取流各一行结果), 不下载; "
                         "给 series_id 时测该剧, 不给用内置测试剧")
    ap.add_argument("--device-id", default="", help="固定 device_id (默认用内置固定值 41154853790009)")
    ap.add_argument("--install-id", default="", help="固定 install_id/iid (默认用内置固定值 41154853794105)")
    ap.add_argument("--overwrite", action="store_true", help="已存在文件也重新下载")
    ap.add_argument("--merge-normalize", action="store_true",
                    help="合并前把个别分辨率/编码不一致的集转码成多数规格再流合并 "
                         "(防花屏; 含 --merge, 需要 ffmpeg+ffprobe)")
    ap.add_argument("--merge", action="store_true",
                    help="全部集数下载完毕后, 按集数顺序用 ffmpeg 将它们合并成一个 "
                         "整体视频 (流拷贝不重编码, 需要 ffmpeg; 单集文件保留)")
    args = ap.parse_args(argv)

    device_id = args.device_id or DEFAULT_DEVICE_ID
    install_id = args.install_id or DEFAULT_INSTALL_ID
    if args.probe:
        return run_probe(extract_id(args.id) if args.id else "7699809932706597913",
                         device_id, install_id)
    want_q = re.search(r"\d+", str(args.quality))
    want_q = want_q.group(0) if want_q else "1080"
    # 相对输出目录按脚本所在目录算 (默认就是脚本同目录下的 downloads),
    # 不随启动时的当前目录漂移。
    if not os.path.isabs(args.outdir):
        args.outdir = os.path.join(_app_dir(), args.outdir)

    # 交互模式: 显式 -i, 或不带 id 启动, 或只给了 id 没给任何下载选项
    # (只给 id 时也进交互: 依次问集数/分辨率/线程数, id 已预填不用重输。
    #  给了 -e/-q/-t/-r/--merge/--overwrite/--list/--vid 任一选项才走批量,
    #  这样脚本/定时任务的批量用法不受影响。)
    batch_opt = (args.vid or args.list or args.merge or args.merge_normalize or args.overwrite
                 or args.episodes != "all" or args.quality != "1080"
                 or args.threads is not None or args.retries != 10)
    if args.interactive or not batch_opt:
        return run_interactive(first_id=args.vid or args.id, is_vid=bool(args.vid),
                               outdir_base=args.outdir, overwrite=args.overwrite,
                               device_id=device_id, install_id=install_id,
                               merge_preset=True if (args.merge or args.merge_normalize) else None,
                               merge_normalize_preset=args.merge_normalize,
                               threads=args.threads, retries=args.retries)

    raw_id = extract_id(args.vid or args.id)

    log_env(device_id, install_id)

    # --vid 或位置参数查不到详情时按单集处理
    detail = None
    if not args.vid:
        try:
            detail = fetch_detail(raw_id)
        except Exception as e:  # noqa: BLE001
            log(f"查详情失败: {e}")
    if args.vid or not detail or not detail.get("vid_list"):
        vid = split_episode_token(raw_id)
        if not re.fullmatch(r"\d+", vid or ""):
            log(f"无法识别 id: {raw_id} (既不是有效 series_id, 也不是纯数字 vid)")
            return 1
        outdir = args.outdir
        os.makedirs(outdir, exist_ok=True)
        path = os.path.join(outdir, f"{vid}.mp4")
        if os.path.exists(path) and not args.overwrite:
            log(f"跳过已存在: {path}")
            return 0
        log(f"单集模式 vid={vid} 请求 {want_q}p ...")
        q, size, meta, method = download_episode_to_file(
            vid, want_q, device_id, install_id, path, retries=args.retries)
        log(f"完成: {path} ({size/1e6:.2f} MB, 实际 {q}p, "
            f"{meta.get('vwidth')}x{meta.get('vheight')}, {meta.get('codec_type')}, 解密={method})")
        return 0

    # 整剧模式
    title = sanitize(detail.get("series_name") or raw_id)
    vids = [str(v) for v in detail.get("vid_list") or []]
    log(f"剧名: {detail.get('series_name')} | series_id={raw_id} | "
        f"共 {len(vids)} 集 | {detail.get('episode_right_text', '')}")
    if detail.get("series_intro"):
        log(f"简介: {str(detail['series_intro'])[:80]}...")
    eps = parse_episodes(args.episodes, len(vids))
    log(f"计划下载 {len(eps)} 集: {eps if len(eps) <= 20 else str(eps[:20]) + ' ...'}")
    if args.list:
        for n, v in enumerate(vids, 1):
            log(f"  第{n}集 vid={v}")
        return 0

    outdir = os.path.join(args.outdir, title)
    return _download_episodes(eps, vids, outdir, want_q,
                              device_id, install_id, args.overwrite,
                              merge=args.merge or args.merge_normalize, title=title,
                              merge_normalize=args.merge_normalize,
                              max_workers=args.threads, retries=args.retries)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log("已取消。")
        sys.exit(130)
    except Exception as e:  # noqa: BLE001
        log(f"出错: {e}")
        sys.exit(1)
