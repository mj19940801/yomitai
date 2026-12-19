#!/usr/bin/env python3
"""
「あとで読む」補助プログラム
- index.html を http://localhost:8765 で開けるようにする
- 登録したページから 表紙画像 / タイトル / 作者 を読み取る (/api/meta)
- 直リンクが禁止された表紙画像を代わりに取ってくる (/api/img)

Python 3 の標準機能だけで動きます。Windows では start.bat をダブルクリックで起動できます。

setup.bat を一度実行すると（Playwright をインストール）、ブラウザ自動操作が有効になります。
普通の読み取りで表紙・タイトルが取れないページは、Windows に入っている Edge を裏で動かして
実際にページを開き、ブックマークレットと同じ読み取りをします。年齢確認などの状態は
同じフォルダの browser-profile に保存されます（このパソコンの中だけ）。
このパソコンの中だけで動き、外からは接続できません（127.0.0.1 限定）。

年齢確認ページに阻まれて取得できないサイトがある場合は、同じフォルダに
cookies.json を作ると、そのサイトへのアクセス時にCookieを付けて取りに行きます。
  例: {"example.com": "age_check=1; adult=1"}
（ブラウザの開発者ツール等で、そのサイトの年齢確認後のCookie名を確認してください）
"""
import asyncio, gzip, html, json, os, re, sys, threading, webbrowser, zlib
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

# ===================== ブラウザ自動操作（Edge を裏で動かす） =====================
# setup.bat（pip install playwright）を実行していれば有効になります。
try:
    from playwright.async_api import async_playwright
    HAS_PW = True
except Exception:
    HAS_PW = False

PROFILE_DIR = os.path.join(HERE, "browser-profile")   # 年齢確認などの状態はここに保存されます
SESSION_FILE = os.path.join(PROFILE_DIR, "yomitai-session-cookies.json")  # ブラウザを閉じると消えるクッキーの控え

# ブックマークレットと同じ読み取り処理
EXTRACT_JS = r"""() => {
  const m = s => { const e = document.querySelector(s); return e ? (e.getAttribute('content') || '') : ''; };
  let a = m('meta[name="author"]');
  try { document.querySelectorAll('script[type="application/ld+json"]').forEach(s => {
    const j = JSON.parse(s.textContent); [].concat(j['@graph'] || j).forEach(x => {
      if (!a && x && x.author) a = [].concat(x.author).map(v => v.name || v).join('、'); }); }); } catch (e) {}
  let i = m('meta[property="og:image"]') || m('meta[property="og:image:url"]') || m('meta[name="twitter:image"]');
  if (!i) { let b = 0; document.querySelectorAll('img').forEach(g => {
    const r = g.getBoundingClientRect(), c = g.currentSrc || g.src, z = r.width * r.height;
    if (z > b && r.width >= 80 && r.height >= 80 && r.top < innerHeight * 2 && /^https?:/.test(c) && !/logo|icon|avatar|banner|sprite/i.test(c)) { b = z; i = c; } }); }
  try { if (i) i = new URL(i, location.href).href; } catch (e) {}
  const gj = document.querySelector('#gj');
  return { title: (gj && gj.textContent.trim()) || m('meta[property="og:title"]') || document.title || '', image: i || '', author: a || '' };
}"""

GATE = re.compile(r"年齢|18歳|成人向け|age verif|are you 18|just a moment|attention required|cloudflare|access denied|403 forbidden", re.I)

class BrowserWorker:
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.pw = self.ctx = None
        self.headed = False
        self.lock = self.sem = None
        self.error = ""

    def run(self, coro, timeout=90):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    async def _ensure(self, headed):
        if self.lock is None:
            self.lock, self.sem = asyncio.Lock(), asyncio.Semaphore(3)
        async with self.lock:
            if self.ctx and (self.headed == headed or (self.headed and not headed)):
                return self.ctx
            if self.ctx:
                await self.ctx.close(); self.ctx = None
            if not self.pw:
                self.pw = await async_playwright().start()
            base = dict(user_data_dir=PROFILE_DIR, headless=not headed, locale="ja-JP",
                        viewport={"width": 1280, "height": 900})
            exe = os.environ.get("YOMITAI_BROWSER_PATH")
            tries = [dict(executable_path=exe)] if exe else [dict(channel="msedge"), dict(channel="chrome"), {}]
            last = None
            for extra in tries:
                try:
                    self.ctx = await self.pw.chromium.launch_persistent_context(**base, **extra)
                    break
                except Exception as e:
                    last = e
            if not self.ctx:
                self.error = "Edge / Chrome を起動できませんでした: " + str(last)[:200]
                raise RuntimeError(self.error)
            self.headed, self.error = headed, ""
            ctx = self.ctx
            try:   # 前回の年齢確認（閉じると消えるタイプのクッキー）を戻す
                with open(SESSION_FILE, encoding="utf-8") as f:
                    await ctx.add_cookies(json.load(f))
            except Exception:
                pass
            def closed(*_):   # ウィンドウを手で閉じられたとき
                if self.ctx is ctx:
                    self.ctx, self.headed = None, False
            ctx.on("close", closed)
            return self.ctx

    async def _meta(self, url):
        ctx = await self._ensure(False)
        async with self.sem:
            page = await ctx.new_page()
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=25000)
                try:
                    await page.wait_for_load_state("networkidle", timeout=6000)
                except Exception:
                    pass
                await page.wait_for_timeout(400)
                return await page.evaluate(EXTRACT_JS)
            finally:
                await page.close()

    async def _save_cookies(self, ctx):
        try:
            ck = [c for c in await ctx.cookies() if c.get("expires", -1) in (-1, None)]
            with open(SESSION_FILE, "w", encoding="utf-8") as f:
                json.dump(ck, f)
        except Exception:
            pass

    async def _autosave(self, ctx):
        while self.ctx is ctx and self.headed:
            await asyncio.sleep(3)
            if self.ctx is ctx:
                await self._save_cookies(ctx)

    async def _login(self):
        ctx = await self._ensure(True)
        asyncio.ensure_future(self._autosave(ctx))
        page = await ctx.new_page()
        await page.set_content("<meta charset=utf-8><body style='font:16px sans-serif;padding:40px;line-height:1.8'>"
            "<h2>年齢確認・ログイン用のウィンドウです</h2><p>このウィンドウで、よく使う同人誌サイトを開いて年齢確認を通しておいてください"
            "（アドレスバーにサイトのURLを入力）。<br>終わったら「あとで読む」の画面で「終わった」を押してください。</p></body>")
        await page.bring_to_front()

    async def _done(self):
        if self.lock is None:
            return
        async with self.lock:
            if self.ctx:
                await self._save_cookies(self.ctx)
                await self.ctx.close(); self.ctx = None
            self.headed = False

    def meta(self, url):  return self.run(self._meta(url))
    def login(self):      return self.run(self._login(), 60)
    def done(self):       return self.run(self._done(), 30)

BROWSER = BrowserWorker() if HAS_PW else None

def get_meta_best(url):
    """まず普通に取得し、表紙・タイトルが取れない／年齢確認ページだったときはブラウザで開いて読む"""
    m, err = None, None
    try:
        m = get_meta(url)
    except Exception as e:
        err = e
    need = (not m) or (not m.get("image")) or (not m.get("title")) or bool(GATE.search((m or {}).get("title", "")))
    if need and BROWSER:
        try:
            b = BROWSER.meta(url)
            if b and (b.get("title") or b.get("image")):
                m = m or {"title": "", "image": "", "author": "", "site": ""}
                if b.get("image") and b["image"].startswith("http"):
                    m["image"] = b["image"]
                # 実際に表示されたタイトル（Safariのタブと同じもの）を優先。ただし年齢確認画面のタイトルは使わない
                if b.get("title") and not (GATE.search(b["title"]) and m.get("title") and not GATE.search(m["title"])):
                    m["title"] = b["title"].strip()
                if b.get("author") and not m.get("author"):
                    m["author"] = b["author"]
                m["via"] = "browser"
        except Exception as e:
            err = err or e
    if not m:
        raise err or RuntimeError("取得できませんでした")
    return m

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
            self.send_json(200, {"ok": True, "browser": HAS_PW, "browserError": BROWSER.error if BROWSER else ""})
        elif u.path in ("/api/browser/login", "/api/browser/done"):
            if not BROWSER:
                self.send_json(400, {"error": "setup.bat を実行してください"}); return
            try:
                (BROWSER.login if u.path.endswith("login") else BROWSER.done)()
                self.send_json(200, {"ok": True})
            except Exception as e:
                self.send_json(500, {"error": str(e)[:300]})
        elif u.path == "/api/meta":
            url = (q.get("url") or [""])[0]
            try:
                self.send_json(200, get_meta_best(url))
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
    print(" ブラウザ自動操作:", "有効（Edge を裏で使います）" if HAS_PW else "無効（setup.bat を実行すると有効になります）")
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
