#!/usr/bin/env python3
"""Strict MTProto proxy verification, v2.
For every proxy: full fake-TLS/obf2 handshake + req_pq_multi to EVERY Telegram DC (1..5),
validate the decrypted response is a real MTProto message (resPQ / bad_msg_notification),
measure latency, and re-test dc2 a second time for stability.
Only proxies passing everything are listed.
"""
import re, socket, struct, time, os, sys, json, hmac, hashlib, urllib.parse, random
import concurrent.futures
from Crypto.Cipher import AES
from Crypto.Util import Counter

SRC = "/Users/user/.kimi-code/sessions/wm_ca9a0bb7-51bc-43cf-9abb-a1c9e4a9ce8e/session_fdf14591-b596-4736-a231-ba250b2c702a/agents/main/tool-results/FetchURL-tool_XoKPXYKHuOQXzzycxblbvKeX-5b8521e2-bfe7-40a8-a14d-95532eae1055.txt"

CONNECT_TIMEOUT = 6
READ_TIMEOUT = 10
DCS = [1, 2, 3, 4, 5]
VALID_CTORS = {0x05162463, 0xa7eff811, 0xedab447b}  # resPQ, bad_msg_notification, bad_server_salt

def aes_ctr(key, iv):
    return AES.new(key, AES.MODE_CTR, counter=Counter.new(128, initial_value=int.from_bytes(iv, "big")))

def make_obf2(secret16, proto_tag, dc):
    while True:
        rnd = bytearray(os.urandom(64))
        if rnd[0] == 0xef: continue
        if bytes(rnd[:4]) in (b"HEAD", b"POST", b"GET ", b"\xee\xee\xee\xee", b"\xdd\xdd\xdd\xdd", b"\x16\x03\x01\x02"): continue
        if rnd[4:8] == b"\x00\x00\x00\x00": continue
        break
    rnd[56:60] = proto_tag
    rnd[60:62] = dc.to_bytes(2, "little", signed=True)
    rnd = bytes(rnd)
    enc = aes_ctr(hashlib.sha256(rnd[8:40] + secret16).digest(), rnd[40:56])
    rev = rnd[8:56][::-1]
    dec = aes_ctr(hashlib.sha256(rev[:32] + secret16).digest(), rev[32:48])
    enc_all = enc.encrypt(rnd)
    return rnd[:56] + enc_all[56:64], enc, dec

def build_req_pq(padded):
    msg_data = struct.pack("<I", 0xbe7e8ef1) + os.urandom(16)  # req_pq_multi
    msg_id = (int(time.time() * (1 << 32)) & ~3) | 1
    payload = b"\x00" * 8 + struct.pack("<q", msg_id) + struct.pack("<I", len(msg_data)) + msg_data
    if padded:
        pad = (16 - (4 + len(payload)) % 16) % 16 or 16
        body = payload + os.urandom(pad)
        return struct.pack("<I", len(body)) + body
    return struct.pack("<I", len(payload)) + payload

def recv_exact(sock, n, buf):
    while len(buf[0]) < n:
        chunk = sock.recv(65536)
        if not chunk: raise ConnectionError("closed")
        buf[0] += chunk
    out, buf[0] = buf[0][:n], buf[0][n:]
    return out

def validate_mtproto_body(plain):
    """plain = decrypted intermediate stream starting at a 4-byte length. Returns ctor or None."""
    if len(plain) < 20: return None
    length = struct.unpack("<I", plain[:4])[0]
    if length <= 16 or length > 1_000_000 or len(plain) < 4 + length: return None
    body = plain[4:4 + length]
    if body[:8] != b"\x00" * 8: return None
    dlen = struct.unpack("<I", body[16:20])[0]
    if dlen < 4 or 20 + dlen > len(body): return None
    ctor = struct.unpack("<I", body[20:24])[0]
    return ctor if ctor in VALID_CTORS else None

def tls_session_check(sock, secret16, dc):
    """obf2(dddd) inside TLS records + req_pq. sock already past fake-TLS handshake."""
    init_packet, enc, dec = make_obf2(secret16, b"\xdd\xdd\xdd\xdd", dc)
    def wrap(d): return b"\x17\x03\x03" + len(d).to_bytes(2, "big") + d
    sock.sendall(wrap(init_packet) + wrap(enc.encrypt(build_req_pq(True))))
    raw = [b""]
    plain = b""
    deadline = time.time() + READ_TIMEOUT
    while time.time() < deadline:
        hdr = recv_exact(sock, 5, raw)
        ln = struct.unpack(">H", hdr[3:5])[0]
        data = recv_exact(sock, ln, raw)
        if hdr[0] != 0x17: continue
        plain += dec.decrypt(data)
        ctor = validate_mtproto_body(plain)
        if ctor: return ctor
        if len(plain) >= 4:
            length = struct.unpack("<I", plain[:4])[0]
            if length <= 16 or length > 1_000_000: return None
    return None

def raw_session_check(sock, secret16, tag, padded, dc):
    init_packet, enc, dec = make_obf2(secret16, tag, dc)
    sock.sendall(init_packet + enc.encrypt(build_req_pq(padded)))
    raw = [b""]
    plain = b""
    deadline = time.time() + READ_TIMEOUT
    while time.time() < deadline:
        chunk = sock.recv(65536)
        if not chunk: raise ConnectionError("closed")
        plain += dec.decrypt(chunk)
        ctor = validate_mtproto_body(plain)
        if ctor: return ctor
        if len(plain) >= 4:
            length = struct.unpack("<I", plain[:4])[0]
            if length <= 16 or length > 1_000_000: return None
    return None

GREASE_VALUES = [bytes([i * 17, i * 17]) for i in range(16)]

def _curve25519_public_like():
    """32 bytes that are a valid main-curve Curve25519 u-coordinate multiplied by 8,
    exactly like TDLib's Key op (real X25519 public keys are main-curve points)."""
    p = 2 ** 255 - 19
    A = 486662
    while True:
        x = int.from_bytes(os.urandom(32), "little") & ((1 << 255) - 1)
        f = (x * x * x + A * x * x + x) % p
        if pow(f, (p - 1) // 2, p) != 1:
            continue  # not on main curve
        for _ in range(3):  # three point doublings == multiply by 8
            denom = (4 * x * (x * x + A * x + 1)) % p
            x = ((x * x - 1) ** 2) * pow(denom, p - 2, p) % p
        return x.to_bytes(32, "little")

def _mlkem768_like():
    """1184 bytes shaped like TDLib's MlKem768Key op."""
    out = bytearray()
    for _ in range(384):
        a = int.from_bytes(os.urandom(4), "little") % 3329
        b = int.from_bytes(os.urandom(4), "little") % 3329
        out += bytes([a & 255, (a >> 8) + ((b & 15) << 4), b >> 4])
    return bytes(out) + os.urandom(32)

def build_fake_tls_hello(secret16, domain):
    """ClientHello byte-compatible with Telegram Desktop (TDLib, macOS/Darwin variant)."""
    grease = random.sample(GREASE_VALUES, 7)
    sess_id = os.urandom(32)
    ciphers = random.choice([
        b"\x00\x1c" + grease[0] + bytes.fromhex("130213011303c02cc030c02bcca9c02fcca8c00ac009c014c013"),
        b"\x00\x2a" + grease[0] + bytes.fromhex("130213031301c02cc02bcca9c030c02fcca8c00ac009c014c013009d009c0035002fc008c012000a"),
    ])
    alpn = random.choice([
        b"\x00\x10\x00\x0b\x00\x09\x08http/1.1",
        b"\x00\x10\x00\x0e\x00\x0c\x02h2\x08http/1.1",
    ])
    def scope(content, len_bytes=2):
        return len(content).to_bytes(len_bytes, "big") + content
    name = domain.encode()
    sni = b"\x00\x00" + scope(scope(b"\x00" + scope(name)))
    key_share = (b"\x00\x33\x04\xef\x04\xed" + grease[4] + b"\x00\x01\x00"
                 + b"\x11\xec\x04\xc0" + _mlkem768_like() + _curve25519_public_like()
                 + b"\x00\x1d\x00\x20" + _curve25519_public_like())
    exts = (
        grease[2] + b"\x00\x00"
        + sni
        + b"\x00\x17\x00\x00"
        + b"\xff\x01\x00\x01\x00"
        + b"\x00\x0a\x00\x0e\x00\x0c" + grease[4] + b"\x11\xec\x00\x1d\x00\x17\x00\x18\x00\x19"
        + b"\x00\x0b\x00\x02\x01\x00"
        + alpn
        + b"\x00\x05\x00\x05\x01\x00\x00\x00\x00"
        + b"\x00\x0d\x00\x16\x00\x14\x04\x03\x08\x04\x04\x01\x05\x03\x08\x05\x08\x05\x05\x01\x08\x06\x06\x01\x02\x01"
        + b"\x00\x12\x00\x00"
        + key_share
        + b"\x00\x2d\x00\x02\x01\x01"
        + b"\x00\x2b\x00\x07\x06" + grease[6] + b"\x03\x04\x03\x03"
        + b"\x00\x1b\x00\x03\x02\x00\x01"
        + grease[3] + b"\x00\x01\x00"
    )
    body = b"\x03\x03" + b"\x00" * 32 + b"\x20" + sess_id + ciphers + b"\x01\x00" + scope(exts)
    hs = b"\x01\x00" + scope(body)  # "\x01\x00" + 2-byte scope == 3-byte handshake length
    record = b"\x16\x03\x01" + scope(hs)
    msg = record[:11] + b"\x00" * 32 + record[43:]
    digest = hmac.new(secret16, msg, hashlib.sha256).digest()
    ts = int(time.time()).to_bytes(4, "little")
    random32 = bytes(digest[i] ^ (ts[i - 28] if i >= 28 else 0) for i in range(32))
    return record[:11] + random32 + record[43:], random32

def faketls_handshake(host, port, secret16, domain):
    s = socket.create_connection((host, port), timeout=CONNECT_TIMEOUT)
    s.settimeout(READ_TIMEOUT)
    hello, client_random = build_fake_tls_hello(secret16, domain)
    s.sendall(hello)
    raw = [b""]
    rec_hdr = recv_exact(s, 5, raw)
    if rec_hdr[0] != 0x16:
        s.close(); raise ValueError("no-server-hello")
    l1 = struct.unpack(">H", rec_hdr[3:5])[0]
    resp = rec_hdr + recv_exact(s, l1, raw)
    resp += recv_exact(s, 6, raw)  # change cipher spec
    app_hdr = recv_exact(s, 5, raw)
    if app_hdr[0] != 0x17:
        s.close(); raise ValueError("no-appdata")
    l2 = struct.unpack(">H", app_hdr[3:5])[0]
    resp += app_hdr + recv_exact(s, l2, raw)
    expected = hmac.new(secret16, client_random + resp[:11] + b"\x00" * 32 + resp[43:], hashlib.sha256).digest()
    if resp[11:43] != expected:
        s.close(); raise ValueError("bad-server-digest")
    return s

def one_dc_faketls(host, port, secret16, domain, dc):
    t0 = time.time()
    s = faketls_handshake(host, port, secret16, domain)
    try:
        ctor = tls_session_check(s, secret16, dc)
        return ctor, time.time() - t0
    finally:
        s.close()

def one_dc_obf2(host, port, secret16, tag, padded, dc):
    t0 = time.time()
    s = socket.create_connection((host, port), timeout=CONNECT_TIMEOUT)
    s.settimeout(READ_TIMEOUT)
    try:
        ctor = raw_session_check(s, secret16, tag, padded, dc)
        return ctor, time.time() - t0
    finally:
        s.close()

def parse(link):
    q = urllib.parse.parse_qs(urllib.parse.urlparse(link).query)
    return q["server"][0], int(q["port"][0]), q["secret"][0]

def check_one(link):
    """Returns (link, ok, detail). ok only if ALL DCs answered with a valid MTProto message
    and a repeated dc2 check also passed."""
    try:
        host, port, secret = parse(link)
    except Exception:
        return link, False, {"err": "parse"}
    try:
        if secret.startswith("ee") and len(secret) > 34:
            secret16 = bytes.fromhex(secret[2:34])
            try: domain = bytes.fromhex(secret[34:]).decode()
            except Exception: domain = "www.google.com"
            mode = ("tls",)
        elif secret.startswith("dd") and len(secret) == 34:
            secret16 = bytes.fromhex(secret[2:]); mode = ("obf2", b"\xdd\xdd\xdd\xdd", True)
        elif len(secret) == 32:
            secret16 = bytes.fromhex(secret); mode = ("obf2-any",)
        elif len(secret) == 34:
            secret16 = bytes.fromhex(secret[2:]); mode = ("obf2", b"\xdd\xdd\xdd\xdd", True)
        else:
            return link, False, {"err": "secret-format"}
    except Exception:
        return link, False, {"err": "secret-format"}

    def probe(dc, tag_override=None):
        if mode[0] == "tls":
            return one_dc_faketls(host, port, secret16, domain, dc)
        if mode[0] == "obf2":
            return one_dc_obf2(host, port, secret16, mode[1], mode[2], dc)
        # plain: try intermediate first, then secure
        try:
            return one_dc_obf2(host, port, secret16, b"\xee\xee\xee\xee", False, dc)
        except Exception:
            return one_dc_obf2(host, port, secret16, b"\xdd\xdd\xdd\xdd", True, dc)

    lat = {}
    try:
        ctor, dt = probe(2)  # cheap pre-filter
        if not ctor: return link, False, {"err": "dc2-no-valid-response"}
        lat[2] = round(dt, 2)
    except Exception as e:
        return link, False, {"err": "dc2-" + type(e).__name__}
    for dc in [1, 3, 4, 5]:
        try:
            ctor, dt = probe(dc)
            if not ctor: return link, False, {"err": f"dc{dc}-no-valid-response", "lat": lat}
            lat[dc] = round(dt, 2)
        except Exception as e:
            return link, False, {"err": f"dc{dc}-" + type(e).__name__, "lat": lat}
    try:  # stability re-check
        ctor, dt2 = probe(2)
        if not ctor: return link, False, {"err": "recheck-no-valid-response", "lat": lat}
    except Exception as e:
        return link, False, {"err": "recheck-" + type(e).__name__, "lat": lat}
    return link, True, {"lat": lat}

def main():
    links = re.findall(r'https://t\.me/proxy\?\S+', open(SRC).read())
    seen, uniq = set(), []
    for l in links:
        if l not in seen: seen.add(l); uniq.append(l)
    candidates = uniq
    print(f"checking all {len(candidates)}", flush=True)
    results = {}
    done = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=100) as ex:
        for link, ok, detail in ex.map(check_one, candidates):
            results[link] = {"ok": ok, **detail}
            done += 1
            if done % 25 == 0:
                print(f"{done}/{len(candidates)}, alive {sum(1 for v in results.values() if v['ok'])}", flush=True)
    json.dump(results, open("/tmp/mtproxy_verified2.json", "w"))
    alive = [l for l, v in results.items() if v["ok"]]
    print("STRICT ALIVE:", len(alive), "of", len(candidates))

if __name__ == "__main__":
    main()
