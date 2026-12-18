#!/usr/bin/env python3
"""
「あとで読む」補助プログラム
- index.html を http://localhost:8765 で開けるようにする
- 登録したページから 表紙画像 / タイトル / 作者 を読み取る (/api/meta)
- 直リンクが禁止された表紙画像を代わりに取ってくる (/api/img)

Python 3 の標準機能だけで動きます（ライブラリの追加インストール不要）。
Windows では start.bat をダブルクリックで起動できます。
このパソコンの中だけで動き、外からは接続できません（127.0.0.1 限定）。

年齢確認ページに阻まれて取得できないサイトがある場合は、同じフォルダに
cookies.json を作ると、そのサイトへのアクセス時にCookieを付けて取りに行きます。
  例: {"example.com": "age_check=1; adult=1"}
（ブラウザの開発者ツール等で、そのサイトの年齢確認後のCookie名を確認してください）
"""
import gzip, html, json, os, re, sys, threading, webbrowser, zlib
import urllib.request, urllib.error
from html.parser import HTMLParser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, urljoin

PORT = int(os.environ.get("YOMITAI_PORT", "8765"))
HERE = os.path.dirname(os.path.abspath(__file__))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

def load_cookies():
    p = os.path.join(HERE, "cookies.json")
    try:
        with open(p, encoding="utf-8") as f:
            return {k.lower().lstrip("."): v for k, v in json.load(f).items()}
    except FileNotFoundError:
        return {}
    except Exception as e:
        print("cookies.json を読めませんでした:", e)
        return {}

def cookie_for(host):
    cookies = load_cookies()
    host = host.lower()
    for dom, val in cookies.items():
        if host == dom or host.endswith("." + dom):
            return val
    return None

def http_get(url, referer=None, limit=3_000_000, accept="text/html,application/xhtml+xml,*/*;q=0.8"):
    u = urlparse(url)
    if u.scheme not in ("http", "https"):
        raise ValueError("http/https のみ対応")
    headers = {"User-Agent": UA, "Accept": accept, "Accept-Language": "ja,en;q=0.8",
               "Accept-Encoding": "gzip, deflate"}
    if referer:
        headers["Referer"] = referer
    c = cookie_for(u.hostname or "")
    if c:
        headers["Cookie"] = c
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=15) as r:
        body = r.read(limit)
        enc = (r.headers.get("Content-Encoding") or "").lower()
        if enc == "gzip":
            body = gzip.decompress(body)
        elif enc == "deflate":
            body = zlib.decompress(body)
        return body, r.headers, r.geturl()

BAD_IMG = re.compile(r"logo|icon|avatar|banner|sprite|\.svg|\.gif", re.I)

class MetaParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta, self.ld, self.title = {}, [], ""
        self._in_title = self._in_ld = False
        self._buf = []
        self.imgs, self.bg = [], []
    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta":
            key = (a.get("property") or a.get("name") or a.get("itemprop") or "").lower()
            if key and "content" in a and key not in self.meta:
                self.meta[key] = a["content"].strip()
        elif tag == "title":
            self._in_title, self._buf = True, []
        elif tag == "script" and "ld+json" in a.get("type", "").lower():
            self._in_ld, self._buf = True, []
        elif tag == "link" and a.get("rel", "").lower() == "image_src" and "image_src" not in self.meta:
            self.meta["image_src"] = a.get("href", "")
        elif tag == "img":
            src = a.get("data-src") or a.get("data-original") or a.get("src") or ""
            w = a.get("width", "")
            if src and not src.startswith("data:") and not BAD_IMG.search(src) and not (w.isdigit() and int(w) < 80):
                self.imgs.append(src)
        # 表紙らしい要素の背景画像（例: <div id="gd1"><div style="background:url(...)">）
        style = a.get("style", "")
        if "url(" in style:
            m = re.search(r"url\(['\"]?([^'\")]+)", style)
            if m and not BAD_IMG.search(m.group(1)):
                self.bg.append(m.group(1))
    def handle_endtag(self, tag):
        if tag == "title" and self._in_title:
            self.title = "".join(self._buf).strip(); self._in_title = False
        elif tag == "script" and self._in_ld:
            self.ld.append("".join(self._buf)); self._in_ld = False
    def handle_data(self, d):
        if self._in_title or self._in_ld:
            self._buf.append(d)

def decode(body, headers):
    m = re.search(r"charset=([\w-]+)", headers.get("Content-Type", ""), re.I)
    cs = m.group(1) if m else None
    if not cs:
        m = re.search(rb'<meta[^>]+charset=["\']?([\w-]+)', body[:4000], re.I)
        cs = m.group(1).decode() if m else "utf-8"
    for c in (cs, "utf-8", "cp932", "euc-jp"):
        try:
            return body.decode(c)
        except Exception:
            continue
    return body.decode("utf-8", "replace")

def names_from_ld(obj):
    out = []
    def walk(o):
        if isinstance(o, list):
            for x in o: walk(x)
        elif isinstance(o, dict):
            for key in ("author", "creator"):
                v = o.get(key)
                if v:
                    for x in (v if isinstance(v, list) else [v]):
                        n = x.get("name") if isinstance(x, dict) else x
                        if isinstance(n, str) and n.strip():
                            out.append(n.strip())
            if "@graph" in o: walk(o["@graph"])
    walk(obj)
    return list(dict.fromkeys(out))

def get_meta(url):
    body, headers, final = http_get(url)
    text = decode(body, headers)
    p = MetaParser()
    p.feed(text)
    gj = re.search(r'<h1[^>]*id="gj"[^>]*>(.*?)</h1>', text, re.S)
    m = p.meta
    image = m.get("og:image") or m.get("og:image:url") or m.get("twitter:image") or m.get("twitter:image:src") or m.get("image_src") or ""
    if not image:
        image = (p.bg or p.imgs or [""])[0]
    title = (html.unescape(re.sub(r"<[^>]+>", "", gj.group(1))).strip() if gj else "") \
        or m.get("og:title") or m.get("twitter:title") or p.title or ""
    site = m.get("og:site_name") or ""
    # 「タイトル | サイト名」の サイト名 部分を除く
    if site and title.endswith(site):
        title = re.sub(r"\s*[|｜\-–—:：]\s*$", "", title[: -len(site)]).strip() or title
    authors = []
    for s in p.ld:
        try:
            authors += names_from_ld(json.loads(s))
        except Exception:
            pass
    if not authors:
        for k in ("author", "book:author", "article:author", "dc.creator", "twitter:creator"):
            v = m.get(k)
            if v and not v.startswith("http") and not v.startswith("@"):
                authors = [v]; break
    return {
        "title": html.unescape(title).strip(),
        "image": urljoin(final, html.unescape(image)) if image else "",
        "author": "、".join(dict.fromkeys(authors)),
        "site": site,
    }

class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass  # 閲覧したURLをログに残さない

    def send_json(self, code, obj):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                b = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
        elif u.path == "/api/ping":
            self.send_json(200, {"ok": True})
        elif u.path == "/api/meta":
            url = (q.get("url") or [""])[0]
            try:
                self.send_json(200, get_meta(url))
            except urllib.error.HTTPError as e:
                self.send_json(502, {"error": f"HTTP {e.code}"})
            except Exception as e:
                self.send_json(502, {"error": str(e)[:200]})
        elif u.path == "/api/img":
            url = (q.get("url") or [""])[0]
            ref = (q.get("ref") or [""])[0] or None
            try:
                body, headers, _ = http_get(url, referer=ref, limit=15_000_000, accept="image/*,*/*;q=0.5")
                ct = headers.get("Content-Type", "")
                if not ct.startswith("image/"):
                    raise ValueError("画像ではありません")
                self.send_response(200)
                self.send_header("Content-Type", ct)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "max-age=2592000")
                self.end_headers()
                self.wfile.write(body)
            except Exception:
                self.send_response(404); self.end_headers()
        else:
            self.send_response(404); self.end_headers()

def main():
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        print(f"ポート {PORT} は使用中です。すでに起動していないか確認してください。")
        webbrowser.open(f"http://localhost:{PORT}/")
        return
    url = f"http://localhost:{PORT}/"
    print("=" * 50)
    print(" あとで読む 補助プログラム 起動中")
    print(f" ブラウザで開く: {url}")
    print(" 終了するには このウィンドウを閉じるか Ctrl+C")
    print("=" * 50)
    if "--no-browser" not in sys.argv:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n終了しました")

if __name__ == "__main__":
    main()
