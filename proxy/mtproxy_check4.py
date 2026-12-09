#!/usr/bin/env python3
"""MTProto proxy check v4 — the closest possible approximation of a real Telegram session:
1. fake-TLS handshake with HMAC verification
2. full auth key creation (req_pq -> DH -> dh_gen_ok)
3. encrypted ping/pong using the created auth key (MTProto 2.0 message encryption)
4. sustained phase: keep the connection 30s, encrypted ping every 5s — catches DPI
   that kills fake-TLS connections a few seconds after the handshake.
"""
import os, sys, json, time, socket, struct, hashlib
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mtproxy_check2 as m2
import mtproxy_check3 as m3
from mtproxy_check3 import (Channel, RawChannel, faketls_handshake, make_obf2,
                            tl_bytes, read_tl_bytes, factor_pq, aes_ige, KEYS, SHA1)

SHA256 = lambda b: hashlib.sha256(b).digest()

PING = 0x7abe77ec
PONG = 0x347773c5

def auth_key_exchange_full(ch):
    """Like m3.auth_key_exchange but returns auth_key and server_time."""
    nonce = os.urandom(16)
    ch.send_msg(struct.pack("<I", 0xbe7e8ef1) + nonce)
    msg = ch.read_msg()
    if struct.unpack("<I", msg[:4])[0] != 0x05162463: return None, "no-resPQ"
    off = 4
    if msg[off:off+16] != nonce: return None, "nonce-mismatch"
    off += 16
    server_nonce = msg[off:off+16]; off += 16
    pq_b, off = read_tl_bytes(msg, off)
    off += 4
    cnt = struct.unpack("<I", msg[off:off+4])[0]; off += 4
    fps = struct.unpack(f"<{cnt}q", msg[off:off+8*cnt])
    fp = next((f for f in fps if f in KEYS), None)
    if fp is None: return None, "no-known-rsa-key"
    key = KEYS[fp]
    pq = int.from_bytes(pq_b, "big")
    p, q = factor_pq(pq)
    new_nonce = os.urandom(32)
    inner = (struct.pack("<I", 0x83c95aec) + tl_bytes(m3_int(pq)) + tl_bytes(m3_int(p))
             + tl_bytes(m3_int(q)) + nonce + server_nonce + new_nonce)
    enc_inner = pow(int.from_bytes(SHA1(inner) + inner + os.urandom(255 - 20 - len(inner)), "big"),
                    key.e, key.n).to_bytes(256, "big")
    ch.send_msg(struct.pack("<I", 0xd712e4be) + nonce + server_nonce
                + tl_bytes(m3_int(p)) + tl_bytes(m3_int(q))
                + struct.pack("<q", fp) + tl_bytes(enc_inner))
    msg = ch.read_msg()
    if struct.unpack("<I", msg[:4])[0] != 0xd0e8075c: return None, "no-server_DH_params"
    if msg[4:20] != nonce or msg[20:36] != server_nonce: return None, "dh-nonce-mismatch"
    enc_answer, _ = read_tl_bytes(msg, 36)
    tmp_key = SHA1(new_nonce + server_nonce) + SHA1(server_nonce + new_nonce)[:12]
    tmp_iv = SHA1(server_nonce + new_nonce)[12:20] + SHA1(new_nonce + new_nonce) + new_nonce[:4]
    decrypted = aes_ige(tmp_key, tmp_iv, decrypt=True)(enc_answer)
    answer = decrypted[20:]
    if struct.unpack("<I", answer[:4])[0] != 0xb5890dba: return None, "no-server_DH_inner"
    off = 4 + 16 + 16
    g = struct.unpack("<i", answer[off:off+4])[0]; off += 4
    dh_prime_b, off = read_tl_bytes(answer, off)
    g_a_b, off = read_tl_bytes(answer, off)
    server_time = struct.unpack("<i", answer[off:off+4])[0]
    off += 4
    if SHA1(answer[:off]) != decrypted[:20]: return None, "bad-answer-hash"
    dh_prime = int.from_bytes(dh_prime_b, "big")
    g_a = int.from_bytes(g_a_b, "big")
    b_rand = int.from_bytes(os.urandom(256), "big")
    g_b = pow(g, b_rand, dh_prime)
    client_inner = (struct.pack("<I", 0x6643b654) + nonce + server_nonce
                    + struct.pack("<q", 0) + tl_bytes(m3_int(g_b)))
    plain = SHA1(client_inner) + client_inner
    plain += os.urandom((16 - len(plain) % 16) % 16)
    enc_client = aes_ige(tmp_key, tmp_iv)(plain)
    ch.send_msg(struct.pack("<I", 0xf5045f1f) + nonce + server_nonce + tl_bytes(enc_client))
    msg = ch.read_msg()
    ctor = struct.unpack("<I", msg[:4])[0]
    if ctor not in (0x3bcbf734, 0xb5a2b7d3, 0xa69dae02):
        return None, f"no-dh_gen-{hex(ctor)}"
    auth_key = pow(g_a, b_rand, dh_prime).to_bytes(256, "big")
    return (auth_key, server_time), "dh_gen_ok"

def m3_int(i):
    return i.to_bytes((i.bit_length() + 7) // 8 or 1, "big")

class EncSession:
    """MTProto 2.0 encrypted messaging on top of Channel (auth_key_id != 0)."""
    def __init__(self, ch, auth_key, server_time):
        self.ch = ch
        self.auth_key = auth_key
        self.auth_key_id = SHA1(auth_key)[12:20]
        self.session_id = os.urandom(8)
        self.salt = struct.pack("<q", server_time << 20 ^ int.from_bytes(os.urandom(4), "little"))
        # ping is a non-content-related message: msg_id % 4 == 0, seq_no even;
        # msg_id from SERVER time to avoid clock-skew rejections
        self.msg_id_base = (server_time << 32) & ~3
        self.n = 0
        self.pending = []
    def _crypt(self, data, x):
        if x == 0:  # client->server
            msg_key = SHA256(self.auth_key[88:120] + data)[8:24]
        else:
            msg_key = SHA256(self.auth_key[96:128] + data)[8:24]
        a = SHA256(msg_key + self.auth_key[x:x+36])
        b = SHA256(self.auth_key[40+x:76+x] + msg_key)
        k = a[:8] + b[8:24] + a[24:32]
        iv = b[:8] + a[8:24] + b[24:32]
        return msg_key, k, iv
    def send_ping(self):
        ping_id = os.urandom(8)
        msg = struct.pack("<I", PING) + ping_id
        msg_id = self.msg_id_base + 4 * self.n; self.n += 1
        plain = (self.salt + self.session_id + struct.pack("<q", msg_id)
                 + struct.pack("<i", 0) + struct.pack("<I", len(msg)) + msg)
        pad = (16 - len(plain) % 16) % 16
        if pad < 12: pad += 16
        plain += os.urandom(pad)
        msg_key, k, iv = self._crypt(plain, 0)
        enc = aes_ige(k, iv)(plain)
        self.ch.send_packet(self.auth_key_id + msg_key + enc)
        return ping_id, msg_id
    def ping_until_pong(self, attempts=3, timeout=10):
        """Send ping, handle bad_server_salt like a real client, require real PONG
        with matching ping_id. Returns True only on genuine pong."""
        pid, _ = self.send_ping()
        for _ in range(attempts):
            r = self.read_encrypted(timeout=timeout)
            if not r:
                return False
            ctor, msg = r
            if ctor == PONG and msg[12:20] == pid:
                return True
            if ctor == 0xedab447b:  # bad_server_salt -> adopt and resend
                self.salt = msg[20:28]
                pid, _ = self.send_ping()
                continue
            if ctor == 0xa7eff811:  # bad_msg_notification
                err = struct.unpack("<i", msg[16:20])[0]
                if err in (16, 17):  # msg_id too low/high: rebase and resend
                    bad_id = struct.unpack("<q", msg[4:12])[0]
                    self.msg_id_base = (bad_id + (4 if err == 16 else -4)) & ~3
                    self.n = 0
                    pid, _ = self.send_ping()
                    continue
                return False
            # any other valid message: keep waiting for our pong
        return False

    def read_encrypted(self, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.pending:
                return self.pending.pop(0)
            body = self.ch.read_packet(max(0.1, deadline - time.time()))
            if body[:8] != self.auth_key_id:
                continue
            msg_key = body[8:24]
            # transport padding (padded intermediate) makes the real envelope length
            # ambiguous; try 24+16k cuts from the end until msg_key verifies
            for cut in range(len(body) - (len(body) - 24) % 16, 23, -16):
                enc = body[24:cut]
                if not enc:
                    continue
                _, k, iv = self._crypt_msg_key(msg_key)
                plain = aes_ige(k, iv, decrypt=True)(enc)
                if SHA256(self.auth_key[96:128] + plain)[8:24] != msg_key:
                    continue
                mlen = struct.unpack("<I", plain[28:32])[0]
                msg = plain[32:32+mlen]
                ctor = struct.unpack("<I", msg[:4])[0]
                if ctor == 0x73f1f8dc:  # msg_container: unwrap inner messages
                    cnt = struct.unpack("<I", msg[4:8])[0]
                    off = 8
                    for _ in range(min(cnt, 100)):
                        off += 12  # msg_id + seq_no
                        ilen = struct.unpack("<I", msg[off:off+4])[0]; off += 4
                        inner = msg[off:off+ilen]; off += ilen
                        self.pending.append((struct.unpack("<I", inner[:4])[0], inner))
                else:
                    self.pending.append((ctor, msg))
                break
        return None
    def _crypt_msg_key(self, msg_key):
        a = SHA256(msg_key + self.auth_key[8:44])
        b = SHA256(self.auth_key[48:84] + msg_key)
        k = a[:8] + b[8:24] + a[24:32]
        iv = b[:8] + a[8:24] + b[24:32]
        return msg_key, k, iv

# add raw-packet send/read to Channel classes (envelope body incl. auth_key_id)
def _ch_send_packet(self, body):
    pad = (16 - (4 + len(body)) % 16) % 16 or 16
    framed = body + os.urandom(pad)
    pkt = struct.pack("<I", len(framed)) + framed
    data = self.enc.encrypt(pkt)
    if self.tls:
        data = b"\x17\x03\x03" + len(data).to_bytes(2, "big") + data
    self.s.sendall(data)

def _ch_read_packet(self, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if len(self.plain) >= 4:
            ln = struct.unpack("<I", self.plain[:4])[0]
            if not (16 < ln <= 1_000_000):
                raise ValueError("bad-frame")
            if len(self.plain) >= 4 + ln:
                body = self.plain[4:4+ln]
                self.plain = self.plain[4+ln:]
                return body
        hdr = m2.recv_exact(self.s, 5, self.raw)
        ln = struct.unpack(">H", hdr[3:5])[0]
        data = m2.recv_exact(self.s, ln, self.raw)
        if hdr[0] != 0x17: continue
        self.plain += self.dec.decrypt(data)
    raise TimeoutError("read_packet")

def _raw_send_packet(self, body):
    pad = (16 - (4 + len(body)) % 16) % 16 or 16
    framed = body + os.urandom(pad)
    pkt = struct.pack("<I", len(framed)) + framed
    self.s.sendall(self.enc.encrypt(pkt))

def _raw_read_packet(self, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if len(self.plain) >= 4:
            ln = struct.unpack("<I", self.plain[:4])[0]
            if not (16 < ln <= 1_000_000):
                raise ValueError("bad-frame")
            if len(self.plain) >= 4 + ln:
                body = self.plain[4:4+ln]
                self.plain = self.plain[4+ln:]
                return body
        chunk = self.s.recv(65536)
        if not chunk: raise ConnectionError("closed")
        self.plain += self.dec.decrypt(chunk)
    raise TimeoutError("read_packet")

Channel.send_packet = _ch_send_packet
Channel.read_packet = _ch_read_packet
RawChannel.send_packet = _raw_send_packet
RawChannel.read_packet = _raw_read_packet

SUSTAIN_SECONDS = 15
PING_INTERVAL = 5

def check_stable(link, rounds=3):
    """Proxy is listed only if it passes the full Telegram-like session
    `rounds` times in a row — flakiness (overloaded hosts, DPI bursts) disqualifies."""
    stages = []
    for i in range(rounds):
        _, ok, stage = check_v4(link)
        stages.append(stage)
        if not ok:
            return link, False, f"round{i+1}:{stage}"
    return link, True, stages[-1]

def check_v4(link):
    """Full Telegram-like session. ok only if auth key created AND encrypted pings
    keep getting answered for SUSTAIN_SECONDS."""
    try:
        host, port, secret = m2.parse(link)
    except Exception:
        return link, False, "parse"
    try:
        if secret.startswith("ee") and len(secret) > 34:
            secret16 = bytes.fromhex(secret[2:34])
            try: domain = bytes.fromhex(secret[34:]).decode()
            except Exception: domain = "www.google.com"
            tls = True
        elif secret.startswith("dd") and len(secret) == 34:
            secret16 = bytes.fromhex(secret[2:]); tls = False
        elif len(secret) == 32:
            secret16 = bytes.fromhex(secret); tls = False
        elif len(secret) == 34:
            secret16 = bytes.fromhex(secret[2:]); tls = False
        else:
            return link, False, "secret-format"

        t0 = time.time()
        if tls:
            s = faketls_handshake(host, port, secret16, domain)
        else:
            s = socket.create_connection((host, port), timeout=m2.CONNECT_TIMEOUT)
            s.settimeout(m2.READ_TIMEOUT)
        try:
            init_packet, enc, dec = make_obf2(secret16, b"\xdd\xdd\xdd\xdd", 2)
            if tls:
                s.sendall(b"\x17\x03\x03" + len(init_packet).to_bytes(2, "big") + init_packet)
                ch = Channel(s, enc, dec, tls=True)
            else:
                s.sendall(init_packet)
                ch = RawChannel(s, enc, dec, tls=False)
            res, stage = auth_key_exchange_full(ch)
            if not res:
                return link, False, stage
            t_auth = time.time() - t0
            auth_key, server_time = res
            es = EncSession(ch, auth_key, server_time)
            if not es.ping_until_pong():
                return link, False, "no-real-pong"
            # sustained phase: real pongs every PING_INTERVAL for SUSTAIN_SECONDS
            end = time.time() + SUSTAIN_SECONDS
            pings = 1
            while time.time() < end:
                time.sleep(PING_INTERVAL)
                if not es.ping_until_pong():
                    return link, False, f"died-after-{int(time.time()-t0)}s-{pings}pings"
                pings += 1
            return link, True, f"ok {t_auth:.2f}s sustained {pings}pings"
        finally:
            s.close()
    except Exception as e:
        return link, False, type(e).__name__
