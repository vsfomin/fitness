#!/usr/bin/env python3
"""MTProxy auto-refresh: fetch proxy lists from sources, verify strictly
(fake-TLS handshake + req_pq to all 5 Telegram DCs + full auth key exchange),
regenerate ~/mtproxy_links.html and ~/mtproxy_working.txt.
"""
import os, re, sys, json, html, time, urllib.parse, urllib.request
import concurrent.futures

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import mtproxy_check2 as m2
import mtproxy_check4 as m4

OUT_HTML = os.path.expanduser("~/mtproxy_links.html")
OUT_TXT = os.path.expanduser("~/mtproxy_working.txt")
STATE = os.path.join(HERE, "state.json")

SOURCES = [
    ("tgmtproxy", "https://raw.githubusercontent.com/tgmtproxy/telegram-mtproto-proxy-list/main/proxies.txt"),
    ("lumintomc", "https://mt.lumintomc.ru/?sort=newest"),
    ("0xRadikal", "https://raw.githubusercontent.com/0xRadikal/Free-Telegram-Proxy/main/all/tg.txt"),
    ("ferhatacer90", "https://raw.githubusercontent.com/ferhatacer90/mtproxy-list/main/proxies.txt"),
    ("tgproxypink", "https://raw.githubusercontent.com/tgproxypink/telegram-proxy-list/main/mtproto.txt"),
    ("Argh94", "https://raw.githubusercontent.com/Argh94/Proxy-List/main/MTProto.txt"),
    ("Iliya3ProX", "https://raw.githubusercontent.com/Iliya3ProX/good_proxies/main/proxies.txt"),
    ("Therealwh", "https://raw.githubusercontent.com/Therealwh/MTPproxyLIST/main/verified/proxy_all_verified.txt"),
    ("MisterOrangeGreen", "https://raw.githubusercontent.com/MisterOrangeGreen/proxy-list/main/all_proxies.txt"),
    ("suryadev-sm", "https://raw.githubusercontent.com/suryadev-sm/free-mtproto-proxy-list/main/proxies.txt"),
]
UA = {"User-Agent": "Mozilla/5.0 (Macintosh) mtproxy-refresh"}

def fetch(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")

def normalize(link):
    link = html.unescape(link).strip()
    link = link.replace("tg://proxy?", "https://t.me/proxy?")
    try:
        m2.parse(link)
        return link
    except Exception:
        return None

def collect():
    links = []
    for name, url in SOURCES:
        try:
            text = fetch(url)
        except Exception as e:
            print(f"[{name}] fetch failed: {e}", flush=True)
            continue
        found = re.findall(r'(?:tg://proxy\?|https://t\.me/proxy\?)\S+?(?=["\'\s<]|$)', text)
        good = [normalize(l) for l in found]
        good = [l for l in good if l]
        print(f"[{name}] {len(good)} links", flush=True)
        links.extend(good)
    seen, uniq = set(), []
    for l in links:
        if l not in seen:
            seen.add(l); uniq.append(l)
    return uniq

def gen_html(rows_data, total, checked_at, nsrc):
    rows = []
    for n, (link, dt) in enumerate(rows_data, 1):
        host, port, _ = m2.parse(link)
        tgl = link.replace("https://t.me/proxy?", "tg://proxy?")
        rows.append(
            f'<tr><td class="n">{n}</td><td class="srv">{html.escape(host)}<small>:{port}</small></td>'
            f'<td class="lat">{dt:.2f}s</td>'
            f'<td><a class="btn" href="{html.escape(tgl, quote=True)}">Подключить</a></td></tr>'
        )
    page = f"""<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8">
<meta http-equiv="refresh" content="1800">
<title>MTProxy — {checked_at} — {len(rows_data)} рабочих</title>
<style>
 body {{ font: 15px -apple-system, system-ui, sans-serif; max-width: 900px; margin: 24px auto; padding: 0 16px; background: #f7f7f8; color: #111; }}
 h1 {{ font-size: 20px; }}
 .note {{ background: #e8f7e8; border: 1px solid #a0d8a0; border-radius: 8px; padding: 10px 14px; margin: 12px 0; }}
 table {{ border-collapse: collapse; width: 100%; background: #fff; border-radius: 10px; overflow: hidden; box-shadow: 0 1px 4px rgba(0,0,0,.08); }}
 td, th {{ padding: 7px 10px; border-bottom: 1px solid #eee; text-align: left; }}
 th {{ background: #2aabee; color: #fff; font-weight: 600; }}
 tr:hover td {{ background: #f0f8ff; }}
 .n {{ color: #999; width: 3em; }}
 .srv {{ font-family: ui-monospace, monospace; font-size: 13px; }}
 .srv small {{ color: #999; }}
 .lat {{ color: #2a7; font-size: 13px; white-space: nowrap; }}
 .btn {{ display: inline-block; background: #2aabee; color: #fff; text-decoration: none; padding: 6px 14px; border-radius: 16px; font-size: 13px; }}
 .btn:hover {{ background: #1d8fc9; }}
</style></head><body>
<h1>Рабочие MTProto-прокси: {len(rows_data)}</h1>
<div class="note">Обновлено: <b>{checked_at}</b> (страница обновляется сама каждые 30 минут).<br>
Каждый прокси проверен как реальная сессия Telegram Desktop (ClientHello байт-в-байт как у TD на macOS):
fake-TLS рукопожатие → создание auth-ключа → настоящие зашифрованные ping→<b>pong</b> —
и так <b>3 раза подряд без единого сбоя</b>. Флаки-прокси (перегруженные, умирающие под DPI)
сюда не попадают. Из {total} ссылок из {nsrc} источников прошли <b>{len(rows_data)}</b>.
Время — создание ключа. Бери верхние.</div>
<table><tr><th>#</th><th>Сервер</th><th>Auth за</th><th></th></tr>
{''.join(rows)}
</table>
</body></html>"""
    with open(OUT_HTML, "w") as f:
        f.write(page)

def main():
    t0 = time.time()
    links = collect()
    print(f"total unique: {len(links)}", flush=True)

    strict = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=150) as ex:
        for link, ok, detail in ex.map(m2.check_one, links):
            strict[link] = {"ok": ok, **detail}
    alive = [l for l, v in strict.items() if v["ok"]]
    print(f"strict 5-DC alive: {len(alive)}", flush=True)

    auth = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=40) as ex:
        for link, ok, stage in ex.map(m4.check_stable, alive):
            auth[link] = {"ok": ok, "stage": stage}
    def secs(stage):
        m = re.search(r"([\d.]+)s", stage)
        return float(m.group(1)) if m else 99.0
    good = sorted(((l, secs(v["stage"])) for l, v in auth.items() if v["ok"]), key=lambda x: x[1])
    print(f"full-auth ok: {len(good)} (took {time.time()-t0:.0f}s)", flush=True)

    checked_at = time.strftime("%d.%m.%Y %H:%M")
    gen_html(good, len(links), checked_at, len(SOURCES))
    with open(OUT_TXT, "w") as f:
        f.write("\n".join(l.replace("https://t.me/proxy?", "tg://proxy?") for l, _ in good) + "\n")
    json.dump({"checked_at": checked_at, "total": len(links),
               "strict_alive": len(alive), "auth_ok": len(good)},
              open(STATE, "w"))
    print("done:", OUT_HTML, flush=True)

    # заливаем проверенную страницу в облако (если настроено)
    up_url, up_tok = os.environ.get("UPLOAD_URL"), os.environ.get("UPLOAD_TOKEN")
    if up_url and up_tok:
        try:
            req = urllib.request.Request(
                up_url, data=open(OUT_HTML, "rb").read(), method="PUT",
                headers={"Content-Type": "text/html; charset=utf-8", "X-Upload-Token": up_tok})
            with urllib.request.urlopen(req, timeout=30) as r:
                print("uploaded:", r.status, flush=True)
        except Exception as e:
            print(f"upload failed: {e}", flush=True)

if __name__ == "__main__":
    main()
