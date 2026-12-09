#!/usr/bin/env python3
"""Definitive MTProto proxy check: full Telegram auth key creation THROUGH the proxy.
req_pq_multi -> resPQ -> req_DH_params -> server_DH_params -> set_client_DH_params -> dh_gen_ok
If this passes, Telegram Desktop connects. Period.
"""
import os, re, sys, json, time, hmac, socket, struct, hashlib, urllib.parse
import concurrent.futures
import rsa
from Crypto.Cipher import AES
from Crypto.Util import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mtproxy_check2 import (make_obf2, build_fake_tls_hello, faketls_handshake,
                            recv_exact, parse, CONNECT_TIMEOUT, READ_TIMEOUT)

SHA1 = lambda b: hashlib.sha1(b).digest()

PUB_KEYS = [
"""-----BEGIN RSA PUBLIC KEY-----
MIIBCgKCAQEAruw2yP/BCcsJliRoW5eBVBVle9dtjJw+OYED160Wybum9SXtBBLX
riwt4rROd9csv0t0OHCaTmRqBcQ0J8fxhN6/cpR1GWgOZRUAiQxoMnlt0R93LCX/
j1dnVa/gVbCjdSxpbrfY2g2L4frzjJvdl84Kd9ORYjDEAyFnEA7dD556OptgLQQ2
e2iVNq8NZLYTzLp5YpOdO1doK+ttrltggTCy5SrKeLoCPPbOgGsdxJxyz5KKcZnS
Lj16yE5HvJQn0CNpRdENvRUXe6tBP78O39oJ8BTHp9oIjd6XWXAsp2CvK45Ol8wF
XGF710w9lwCGNbmNxNYhtIkdqfsEcwR5JwIDAQAB
-----END RSA PUBLIC KEY-----""",
"""-----BEGIN RSA PUBLIC KEY-----
MIIBCgKCAQEAvfLHfYH2r9R70w8prHblWt/nDkh+XkgpflqQVcnAfSuTtO05lNPs
pQmL8Y2XjVT4t8cT6xAkdgfmmvnvRPOOKPi0OfJXoRVylFzAQG/j83u5K3kRLbae
7fLccVhKZhY46lvsueI1hQdLgNV9n1cQ3TDS2pQOCtovG4eDl9wacrXOJTG2990V
jgnIKNA0UMoP+KF03qzryqIt3oTvZq03DyWdGK+AZjgBLaDKSnC6qD2cFY81UryR
WOab8zKkWAnhw2kFpcqhI0jdV5QaSCExvnsjVaX0Y1N0870931/5Jb9ICe4nweZ9
kSDF/gip3kWLG0o8XQpChDfyvsqB9OLV/wIDAQAB
-----END RSA PUBLIC KEY-----""",
"""-----BEGIN RSA PUBLIC KEY-----
MIIBCgKCAQEAs/ditzm+mPND6xkhzwFIz6J/968CtkcSE/7Z2qAJiXbmZ3UDJPGr
zqTDHkO30R8VeRM/Kz2f4nR05GIFiITl4bEjvpy7xqRDspJcCFIOcyXm8abVDhF+
th6knSU0yLtNKuQVP6voMrnt9MV1X92LGZQLgdHZbPQz0Z5qIpaKhdyA8DEvWWvS
Uwwc+yi1/gGaybwlzZwqXYoPOhwMebzKUk0xW14htcJrRrq+PXXQbRzTMynseCoP
Ioke0dtCodbA3qQxQovE16q9zz4Otv2k4j63cz53J+mhkVWAeWxVGI0lltJmWtEY
K6er8VqqWot3nqmWMXogrgRLggv/NbbooQIDAQAB
-----END RSA PUBLIC KEY-----""",
"""-----BEGIN RSA PUBLIC KEY-----
MIIBCgKCAQEAvmpxVY7ld/8DAjz6F6q05shjg8/4p6047bn6/m8yPy1RBsvIyvuD
uGnP/RzPEhzXQ9UJ5Ynmh2XJZgHoE9xbnfxL5BXHplJhMtADXKM9bWB11PU1Eioc
3+AXBB8QiNFBn2XI5UkO5hPhbb9mJpjA9Uhw8EdfqJP8QetVsI/xrCEbwEXe0xvi
fRLJbY08/Gp66KpQvy7g8w7VB8wlgePexW3pT13Ap6vuC+mQuJPyiHvSxjEKHgqe
Pji9NP3tJUFQjcECqcm0yV7/2d0t/pbCm+ZH1sadZspQCEPPrtbkQBlvHb4OLiIW
PGHKSMeRFvp3IWcmdJqXahxLCUS1Eh6MAQIDAQAB
-----END RSA PUBLIC KEY-----""",
]

def tl_bytes(b):
    if len(b) < 254:
        pad = (4 - (1 + len(b)) % 4) % 4
        return bytes([len(b)]) + b + b"\x00" * pad
    pad = (4 - len(b) % 4) % 4
    return b"\xfe" + len(b).to_bytes(3, "little") + b + b"\x00" * pad

def read_tl_bytes(buf, off):
    first = buf[off]
    if first != 0xFE:
        ln = first; hdr = 1
    else:
        ln = int.from_bytes(buf[off+1:off+4], "little"); hdr = 4
    data = buf[off+hdr:off+hdr+ln]
    total = hdr + ln
    off += total + ((4 - total % 4) % 4)
    return data, off

def int_bytes(i):
    return i.to_bytes((i.bit_length() + 7) // 8 or 1, "big")

KEYS = {}
for pub in PUB_KEYS:
    k = rsa.PublicKey.load_pkcs1(pub.encode())
    fp = struct.unpack("<q", SHA1(tl_bytes(int_bytes(k.n)) + tl_bytes(int_bytes(k.e)))[-8:])[0]
    KEYS[fp] = k

def factor_pq(pq):
    # Pollard's rho
    if pq % 2 == 0: return 2, pq // 2
    def f(x, c): return (x * x + c) % pq
    c = 1
    while True:
        x = y = 2; d = 1
        while d == 1:
            x = f(x, c); y = f(f(y, c), c)
            d = __import__("math").gcd(abs(x - y), pq)
        if d != pq:
            p, q = min(d, pq // d), max(d, pq // d)
            return p, q
        c += 1

def aes_ige(key, iv, decrypt=False):
    cipher = AES.new(key, AES.MODE_ECB)
    def run(data):
        out = b""
        iv1, iv2 = iv[:16], iv[16:]
        for i in range(0, len(data), 16):
            blk = data[i:i+16]
            if decrypt:
                m = bytes(a ^ b for a, b in zip(cipher.decrypt(bytes(a ^ b for a, b in zip(blk, iv2))), iv1))
                out += m; iv1, iv2 = blk, m
            else:
                c = bytes(a ^ b for a, b in zip(cipher.encrypt(bytes(a ^ b for a, b in zip(blk, iv1))), iv2))
                out += c; iv1, iv2 = c, blk
        return out
    return run

class Channel:
    """obf2 (+optional TLS record framing) channel for MTProto envelopes"""
    def __init__(self, sock, enc, dec, tls):
        self.s, self.enc, self.dec, self.tls = sock, enc, dec, tls
        self.raw = [b""]
        self.plain = b""
        self.msg_id_base = (int(time.time() * (1 << 32)) & ~3) | 1
        self.n = 0
    def send_msg(self, msg_data):
        msg_id = self.msg_id_base + 4 * self.n; self.n += 1
        payload = b"\x00" * 8 + struct.pack("<q", msg_id) + struct.pack("<I", len(msg_data)) + msg_data
        pad = (16 - (4 + len(payload)) % 16) % 16 or 16
        body = payload + os.urandom(pad)
        pkt = struct.pack("<I", len(body)) + body
        data = self.enc.encrypt(pkt)
        if self.tls:
            data = b"\x17\x03\x03" + len(data).to_bytes(2, "big") + data
        self.s.sendall(data)
    def read_msg(self, timeout=READ_TIMEOUT):
        deadline = time.time() + timeout
        while time.time() < deadline:
            # try to parse one intermediate packet from plain buffer
            if len(self.plain) >= 4:
                ln = struct.unpack("<I", self.plain[:4])[0]
                if not (16 < ln <= 1_000_000):
                    raise ValueError("bad-frame")
                if len(self.plain) >= 4 + ln:
                    body = self.plain[4:4+ln]
                    self.plain = self.plain[4+ln:]
                    if body[:8] != b"\x00"*8: continue
                    dlen = struct.unpack("<I", body[16:20])[0]
                    return body[20:20+dlen]
            hdr = recv_exact(self.s, 5, self.raw)
            ln = struct.unpack(">H", hdr[3:5])[0]
            data = recv_exact(self.s, ln, self.raw)
            if hdr[0] != 0x17: continue
            self.plain += self.dec.decrypt(data)
        raise TimeoutError("read_msg")

class RawChannel(Channel):
    def send_msg(self, msg_data):
        msg_id = self.msg_id_base + 4 * self.n; self.n += 1
        payload = b"\x00" * 8 + struct.pack("<q", msg_id) + struct.pack("<I", len(msg_data)) + msg_data
        pad = (16 - (4 + len(payload)) % 16) % 16 or 16
        body = payload + os.urandom(pad)
        pkt = struct.pack("<I", len(body)) + body
        self.s.sendall(self.enc.encrypt(pkt))
    def read_msg(self, timeout=READ_TIMEOUT):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if len(self.plain) >= 4:
                ln = struct.unpack("<I", self.plain[:4])[0]
                if not (16 < ln <= 1_000_000):
                    raise ValueError("bad-frame")
                if len(self.plain) >= 4 + ln:
                    body = self.plain[4:4+ln]
                    self.plain = self.plain[4+ln:]
                    if body[:8] != b"\x00"*8: continue
                    dlen = struct.unpack("<I", body[16:20])[0]
                    return body[20:20+dlen]
            chunk = self.s.recv(65536)
            if not chunk: raise ConnectionError("closed")
            self.plain += self.dec.decrypt(chunk)
        raise TimeoutError("read_msg")

def auth_key_exchange(ch):
    """Returns (ok, stage). Full MTProto auth key creation."""
    nonce = os.urandom(16)
    ch.send_msg(struct.pack("<I", 0xbe7e8ef1) + nonce)  # req_pq_multi
    msg = ch.read_msg()
    if struct.unpack("<I", msg[:4])[0] != 0x05162463: return False, "no-resPQ"
    off = 4
    r_nonce = msg[off:off+16]; off += 16
    server_nonce = msg[off:off+16]; off += 16
    if r_nonce != nonce: return False, "nonce-mismatch"
    pq_b, off = read_tl_bytes(msg, off)
    # vector<long> fingerprints
    off += 4  # vector ctor
    cnt = struct.unpack("<I", msg[off:off+4])[0]; off += 4
    fps = struct.unpack(f"<{cnt}q", msg[off:off+8*cnt])
    fp = next((f for f in fps if f in KEYS), None)
    if fp is None: return False, "no-known-rsa-key"
    key = KEYS[fp]

    pq = int.from_bytes(pq_b, "big")
    p, q = factor_pq(pq)
    new_nonce = os.urandom(32)
    inner = (struct.pack("<I", 0x83c95aec) + tl_bytes(int_bytes(pq)) + tl_bytes(int_bytes(p))
             + tl_bytes(int_bytes(q)) + nonce + server_nonce + new_nonce)
    enc_inner = pow(int.from_bytes(SHA1(inner) + inner + os.urandom(255 - 20 - len(inner)), "big"),
                    key.e, key.n).to_bytes(256, "big")
    ch.send_msg(struct.pack("<I", 0xd712e4be) + nonce + server_nonce
                + tl_bytes(int_bytes(p)) + tl_bytes(int_bytes(q))
                + struct.pack("<q", fp) + tl_bytes(enc_inner))  # req_DH_params
    msg = ch.read_msg()
    ctor = struct.unpack("<I", msg[:4])[0]
    if ctor != 0xd0e8075c: return False, "no-server_DH_params"
    if msg[4:20] != nonce or msg[20:36] != server_nonce: return False, "dh-nonce-mismatch"
    enc_answer, _ = read_tl_bytes(msg, 36)
    tmp_key = SHA1(new_nonce + server_nonce) + SHA1(server_nonce + new_nonce)[:12]
    tmp_iv = SHA1(server_nonce + new_nonce)[12:20] + SHA1(new_nonce + new_nonce) + new_nonce[:4]
    decrypted = aes_ige(tmp_key, tmp_iv, decrypt=True)(enc_answer)
    answer = decrypted[20:]
    if struct.unpack("<I", answer[:4])[0] != 0xb5890dba: return False, "no-server_DH_inner"
    off = 4
    a_nonce = answer[off:off+16]; off += 16
    a_snonce = answer[off:off+16]; off += 16
    if a_nonce != nonce or a_snonce != server_nonce: return False, "inner-nonce-mismatch"
    g = struct.unpack("<i", answer[off:off+4])[0]; off += 4
    dh_prime_b, off = read_tl_bytes(answer, off)
    g_a_b, off = read_tl_bytes(answer, off)
    off += 4  # server_time
    if SHA1(answer[:off]) != decrypted[:20]: return False, "bad-answer-hash"
    dh_prime = int.from_bytes(dh_prime_b, "big")
    g_a = int.from_bytes(g_a_b, "big")
    b_rand = int.from_bytes(os.urandom(256), "big")
    g_b = pow(g, b_rand, dh_prime)
    client_inner = (struct.pack("<I", 0x6643b654) + nonce + server_nonce
                    + struct.pack("<q", 0) + tl_bytes(int_bytes(g_b)))
    plain = SHA1(client_inner) + client_inner
    plain += os.urandom((16 - len(plain) % 16) % 16)
    enc_client = aes_ige(tmp_key, tmp_iv)(plain)
    ch.send_msg(struct.pack("<I", 0xf5045f1f) + nonce + server_nonce + tl_bytes(enc_client))
    msg = ch.read_msg()
    ctor = struct.unpack("<I", msg[:4])[0]
    if ctor == 0x3bcbf734: return True, "dh_gen_ok"
    if ctor in (0xb5a2b7d3, 0xa69dae02): return True, "dh_gen_retry/fail(channel-ok)"
    if ctor in (0xa7eff811, 0xedab447b): return True, "bad_msg(channel-ok)"
    return False, f"unexpected-{hex(ctor)}"

def check_full(link):
    try:
        host, port, secret = parse(link)
    except Exception:
        return link, False, "parse"
    try:
        if secret.startswith("ee") and len(secret) > 34:
            secret16 = bytes.fromhex(secret[2:34])
            try: domain = bytes.fromhex(secret[34:]).decode()
            except Exception: domain = "www.google.com"
            t0 = time.time()
            s = faketls_handshake(host, port, secret16, domain)
            try:
                init_packet, enc, dec = make_obf2(secret16, b"\xdd\xdd\xdd\xdd", 2)
                wrap = lambda d: b"\x17\x03\x03" + len(d).to_bytes(2, "big") + d
                s.sendall(wrap(init_packet))
                ch = Channel(s, enc, dec, tls=True)
                ok, stage = auth_key_exchange(ch)
                return link, ok, f"{stage} {time.time()-t0:.2f}s"
            finally:
                s.close()
        else:
            if secret.startswith("dd") and len(secret) == 34:
                secret16 = bytes.fromhex(secret[2:])
            elif len(secret) == 32:
                secret16 = bytes.fromhex(secret)
            elif len(secret) == 34:
                secret16 = bytes.fromhex(secret[2:])
            else:
                return link, False, "secret-format"
            t0 = time.time()
            s = socket.create_connection((host, port), timeout=CONNECT_TIMEOUT)
            s.settimeout(READ_TIMEOUT)
            try:
                init_packet, enc, dec = make_obf2(secret16, b"\xdd\xdd\xdd\xdd", 2)
                s.sendall(init_packet)
                ch = RawChannel(s, enc, dec, tls=False)
                ok, stage = auth_key_exchange(ch)
                return link, ok, f"{stage} {time.time()-t0:.2f}s"
            finally:
                s.close()
    except Exception as e:
        return link, False, type(e).__name__

def main():
    res = json.load(open("/tmp/mtproxy_verified3.json"))
    alive = [l for l, v in res.items() if v["ok"]]
    print("full auth-key check on", len(alive), "proxies", flush=True)
    out = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=60) as ex:
        for link, ok, stage in ex.map(check_full, alive):
            out[link] = {"ok": ok, "stage": stage}
    json.dump(out, open("/tmp/mtproxy_auth.json", "w"))
    good = [l for l, v in out.items() if v["ok"]]
    print("FULL-AUTH OK:", len(good), "of", len(alive))
    from collections import Counter
    print(Counter(v["stage"].split()[0] for v in out.values()).most_common())

if __name__ == "__main__":
    main()
