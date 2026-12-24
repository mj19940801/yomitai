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
import asyncio, base64, gzip, html, json, os, re, sys, threading, webbrowser, zlib
import ssl, urllib.request, urllib.error
# 証明書の確認に使う一覧。Windows の Python は古い一覧のままで「certificate has expired」になることがあるため、
# setup.bat で入る certifi（最新の一覧）があればそちらを使う。確認そのものは常に行う。
try:
    import certifi
    SSL_CTX = ssl.create_default_context(cafile=certifi.where())
    SSL_NOTE = "certifi"
except Exception:
    SSL_CTX = ssl.create_default_context()
    SSL_NOTE = "python標準（setup.bat を実行すると最新の一覧になります）"
from html.parser import HTMLParser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, urljoin, unquote, quote
URL_SAFE = ":/?#[]@!$&'()*+,;=%~"

VERSION = 5   # index.html の HELPER_VERSION と合わせる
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
        headers["Referer"] = quote(referer, safe=URL_SAFE)   # 日本語入りのURLはそのままでは送れない
    c = cookie_for(u.hostname or "")
    if c:
        headers["Cookie"] = c
    req = urllib.request.Request(quote(url, safe=URL_SAFE), headers=headers)
    with urllib.request.urlopen(req, timeout=15, context=SSL_CTX) as r:
        body = r.read(limit)
        enc = (r.headers.get("Content-Encoding") or "").lower()
        if enc == "gzip":
            body = gzip.decompress(body)
        elif enc == "deflate":
            body = zlib.decompress(body)
        return body, r.headers, r.geturl()

BAD_IMG = re.compile(r"logo|icon|avatar|banner|sprite|arrow|loading|spinner|spacer|blank\.|\.svg|\.gif", re.I)

class MetaParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta, self.ld, self.title = {}, [], ""
        self._in_title = self._in_ld = False
        self._buf = []
        self.imgs, self.bg = [], []
        self.toks, self._skip, self._a, self._h = [], [], None, 0   # 作者・サークル読み取り用（本文の文字とリンクの並び）
    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag in SKIP_TAGS:
            self._skip.append(tag)
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._h += 1
        elif tag == "a" and not self._skip:
            self._a = [a.get("href", ""), [], False]
        elif tag in ("span", "div") and self._a is not None and "name" in a.get("class", "").split():
            self._a[2] = True; self._a[1] = []   # <a><span class="name">名前</span><span class="count">12</span></a>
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
        if tag in SKIP_TAGS and tag in self._skip:
            while self._skip and self._skip.pop() != tag:
                pass
        elif tag == "a" and self._a is not None:
            self.toks.append(("a", self._a[0], " ".join(self._a[1]))); self._a = None
        elif tag in ("span", "div") and self._a is not None and self._a[2]:
            self._a[2] = None   # name 部分の終わり。以降（件数）は無視
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._h = max(0, self._h - 1)
        elif tag in END_BLOCKS and not self._skip:
            self.toks.append(("e", tag))
        if tag == "title" and self._in_title:
            self.title = "".join(self._buf).strip(); self._in_title = False
        elif tag == "script" and self._in_ld:
            self.ld.append("".join(self._buf)); self._in_ld = False
    def handle_data(self, d):
        if self._in_title or self._in_ld:
            self._buf.append(d)
        if self._skip or not d.strip():
            return
        if self._a is not None:
            if self._a[2] is not None:
                self._a[1].append(d.strip())
        else:
            self.toks.append(("h" if self._h else "t", d.strip()))   # 見出しの文字は欄の名前として扱わない

SKIP_TAGS = {"script", "style", "noscript", "nav", "header", "footer", "aside", "select", "template", "title"}
END_BLOCKS = {"tr", "dl", "table", "ul", "ol", "dd", "div", "p"}
PEOPLE_LABELS = {
    "author": re.compile(r"^(?:作者|作家|著者|漫画家|作者名|アーティスト|artists?|authors?)\s*(?:[:：]\s*(.{1,40}))?$", re.I),
    "circle": re.compile(r"^(?:サークル|サークル名|circles?|groups?)\s*(?:[:：]\s*(.{1,40}))?$", re.I),
    "parody": re.compile(r"^(?:原作|パロディ|シリーズ|parod(?:y|ies)|series)\s*(?:[:：]\s*(.{1,40}))?$", re.I),
}
PEOPLE_HREFS = {
    "author": re.compile(r"/(artists?|authors?|writers?|mangaka|cartoonists?)/|[?&](artist|author)=|artist:", re.I),
    "circle": re.compile(r"/(groups?|circles?)/|[?&](group|circle)=|group:", re.I),
    "parody": re.compile(r"/(parod(y|ies)|series)/|parody:", re.I),
}

JUNK_NAME = re.compile(r"^(もっと見る|もっと|一覧|すべて|すべて見る|全て見る|more|view all|see all|»|›|>)$", re.I)

TAGLIKE = re.compile(r"^(artists?|groups?|circles?|parod(y|ies)|series|tags?|characters?)\s*:", re.I)

def clean_name(t):
    t = re.sub(r"\s+[\(（]?\d[\d,.]*[kK]?[\)）]?$|[\(（]\d[\d,.]*[kK]?[\)）]$", "", re.sub(r"\s+", " ", html.unescape(t)).strip()).strip()
    return t if len(t) <= 50 and not JUNK_NAME.match(t) and not TAGLIKE.match(t) else ""

def people_from_tokens(toks):
    """「作者：」「サークル：」などの欄、なければ /artist/ /circle/ へのリンクから読み取る（index.html の PEOPLE_JS と同じ考え方）"""
    is_label = lambda s: any(r.match(s) for r in PEOPLE_LABELS.values())
    out = {}
    for key, lab in PEOPLE_LABELS.items():
        got = []
        for i, t in enumerate(toks):
            if got:
                break
            if t[0] != "t":
                continue
            m = lab.match(t[1])
            if not m:
                continue
            if m.group(1):
                n = clean_name(m.group(1))
                if n:
                    got.append(n)
                continue
            for u in toks[i + 1:i + 80]:
                if u[0] == "a":
                    n = clean_name(u[2])
                    if n and n not in got:
                        got.append(n)
                    if len(got) >= 6:
                        break
                elif u[0] == "h":
                    break
                elif u[0] == "t":
                    if is_label(u[1]) or len(u[1]) > 25:
                        break
                elif u[1] in ("tr", "dl", "table") or (got and u[1] in ("ul", "ol", "dd", "div", "p")):
                    break
        if not got:
            for u in toks:
                if u[0] == "a" and PEOPLE_HREFS[key].search(unquote(u[1])):
                    n = clean_name(u[2])
                    if n and n not in got:
                        got.append(n)
            if len(got) > 4:   # サイドバーの一覧などは使わない
                got = []
        out[key] = "、".join(got[:4])
    return out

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
    # サイト名がそのまま作者として書かれている場合（WordPressの投稿者など）は使わない
    tail = re.split(r"\s[-|｜–—]\s", p.title)[-1]
    siteish = lambda v: (tail != p.title and v in tail) or (site and v == site)
    authors = [a for a in authors if not siteish(a)]
    if not authors:
        for k in ("author", "book:author", "article:author", "dc.creator", "twitter:creator"):
            v = m.get(k)
            if v and not v.startswith("http") and not v.startswith("@") and not siteish(v):
                authors = [v]; break
    people = people_from_tokens(p.toks)
    return {
        "title": html.unescape(title).strip(),
        "image": urljoin(final, html.unescape(image)) if image else "",
        "author": people["author"] or "、".join(dict.fromkeys(authors)),
        "circle": people["circle"],
        "parody": people["parody"],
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

# ブックマークレットと同じ読み取り処理（index.html の PEOPLE_JS と同じもの）
PEOPLE_JS = r"""function(){var T=[],SK=/^(SCRIPT|STYLE|NOSCRIPT|NAV|HEADER|FOOTER|ASIDE|SELECT|TEMPLATE)$/,EB=/^(TR|DL|TABLE|UL|OL|DD|DIV|P)$/,L={author:/^(?:作者|作家|著者|漫画家|作者名|アーティスト|artists?|authors?)\s*(?:[:：]\s*(.{1,40}))?$/i,circle:/^(?:サークル|サークル名|circles?|groups?)\s*(?:[:：]\s*(.{1,40}))?$/i,parody:/^(?:原作|パロディ|シリーズ|parod(?:y|ies)|series)\s*(?:[:：]\s*(.{1,40}))?$/i},H={author:/\/(artists?|authors?|writers?|mangaka|cartoonists?)\/|[?&](artist|author)=|artist:/i,circle:/\/(groups?|circles?)\/|[?&](group|circle)=|group:/i,parody:/\/(parod(y|ies)|series)\/|parody:/i},K=['author','circle','parody'],R={};var cl=function(s){s=s.replace(/\s+/g,' ').trim().replace(/\s+[\(（]?\d[\d,.]*[kK]?[\)）]?$|[\(（]\d[\d,.]*[kK]?[\)）]$/,'').trim();return s.length<=50&&!/^(もっと見る|もっと|一覧|すべて|すべて見る|全て見る|more|view all|see all|»|›|>)$/i.test(s)&&!/^(artists?|groups?|circles?|parod(y|ies)|series|tags?|characters?)\s*:/i.test(s)?s:''};var lab=function(s){return K.some(function(k){return L[k].test(s)})};(function w(n){for(var c=n.firstChild;c;c=c.nextSibling){if(c.nodeType==3){var s=c.textContent.trim();if(s)T.push([/^H[1-6]$/.test(n.tagName)?'h':'t',s])}else if(c.nodeType==1&&!SK.test(c.tagName)){if(c.tagName=='A'){var nm=c.querySelector('.name');T.push(['a',c.getAttribute('href')||'',(nm||c).textContent])}else{w(c);if(EB.test(c.tagName))T.push(['e',c.tagName.toLowerCase()])}}}})(document.body);K.forEach(function(k){var g=[];for(var i=0;i<T.length&&!g.length;i++){var t=T[i];if(t[0]!='t')continue;var m=t[1].match(L[k]);if(!m)continue;if(m[1]){if(cl(m[1]))g.push(cl(m[1]));continue}for(var j=i+1;j<T.length&&j<i+80;j++){var u=T[j];if(u[0]=='a'){var n=cl(u[2]);if(n&&g.indexOf(n)<0)g.push(n);if(g.length>=6)break}else if(u[0]=='h')break;else if(u[0]=='t'){if(lab(u[1])||u[1].length>25)break}else if(/^(tr|dl|table)$/.test(u[1])||(g.length&&/^(ul|ol|dd|div|p)$/.test(u[1])))break}}if(!g.length){T.forEach(function(u){if(u[0]!='a')return;var h=u[1];try{h=decodeURIComponent(h)}catch(e){}if(H[k].test(h)){var n=cl(u[2]);if(n&&g.indexOf(n)<0)g.push(n)}});if(g.length>4)g=[]}R[k]=g.slice(0,4).join('、')});return R}"""
EXTRACT_JS = r"""async () => {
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
  let R = {}; try { R = (PEOPLE)(); } catch (e) {}
  const tail = document.title.split(/\s[-|｜–—]\s/).pop();
  const siteish = v => v && ((tail !== document.title && tail.includes(v)) || v === m('meta[property="og:site_name"]'));
  // そのページの中からなら表紙画像を読めるサイト（hitomiなど）のために、ここで画像を取り込んでおく
  let thumb = '';
  if (i) {
    i = i.replace(/^(https?:)?\/\/[a-z]?tn\.gold-usergeneratedcontent\.net\/(?:avif|webp)[a-z]*tn\/(\w\/\w\w\/[0-9a-f]{64})\.(?:avif|webp).*$/i, 'https://tn.gold-usergeneratedcontent.net/webpsmalltn/$2.webp');
    try {
      const r = await fetch(i);
      if (r.ok) { const b = await r.blob();
        if (b.size <= 45000 && /^image\//.test(b.type)) thumb = await new Promise(res => { const f = new FileReader(); f.onload = () => res(f.result); f.onerror = () => res(''); f.readAsDataURL(b); }); }
    } catch (e) {}
  }
  return { title: (gj && gj.textContent.trim()) || m('meta[property="og:title"]') || document.title || '', image: i || '', thumb,
           author: R.author || (siteish(a) ? '' : a) || '', circle: R.circle || '', parody: R.parody || '' };
}""".replace("(PEOPLE)", "(" + PEOPLE_JS + ")")

GATE = re.compile(r"年齢|18歳|成人向け|age verif|are you 18|just a moment|attention required|cloudflare|access denied|403 forbidden"
                  r"|しばらくお待ち|お待ちください|please wait|one moment|checking your browser|verifying you are human|人間であることを確認"
                  r"|ddos-guard|security check|セキュリティ(?:チェック|確認)|captcha", re.I)
# ロボット確認（Cloudflareなど）の待機画面。作品のタイトルとしては使わない
CHALLENGE = re.compile(r"^\s*(?:しばらくお待ちください|お待ちください|少々お待ちください|just a moment|one moment|please wait|attention required"
                       r"|checking your browser|verifying you are human|人間であることを確認|ddos-guard|security check|セキュリティ(?:チェック|確認)"
                       r"|access denied|アクセス(?:が)?拒否|403 forbidden|forbidden|robot check|captcha)", re.I)
def is_challenge(t):
    return bool(t) and len(t.strip()) <= 60 and bool(CHALLENGE.search(t))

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
            # 見えないモードのEdgeは名乗りに "Headless" が付き、確認画面で止められやすい。
            # 年齢確認・ログイン用ウィンドウ（普通のEdge）と同じ名乗りにそろえて開き直す
            if not headed:
                try:
                    pg = self.ctx.pages[0] if self.ctx.pages else await self.ctx.new_page()
                    ua = await pg.evaluate("navigator.userAgent")
                    if "Headless" in ua:
                        await self.ctx.close(); self.ctx = None
                        self.ctx = await self.pw.chromium.launch_persistent_context(**base, **extra, user_agent=ua.replace("Headless", ""))
                except Exception:
                    if not self.ctx:
                        self.ctx = await self.pw.chromium.launch_persistent_context(**base, **extra)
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
                # 「しばらくお待ちください」（ロボット確認）なら、自動で本来のページに進むのを少し待つ
                if is_challenge(await page.title()):
                    for _ in range(15):
                        await page.wait_for_timeout(1000)
                        if not is_challenge(await page.title()):
                            try:
                                await page.wait_for_load_state("networkidle", timeout=5000)
                            except Exception:
                                pass
                            break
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

# ===================== hitomi =====================
# 作品ページは中身が空で、表示はあとからJavaScriptで作られる。データは別の場所にあるので直接読む。
HITOMI_PAGE = re.compile(r"^https?://(?:[\w-]+\.)?hitomi\.la/.*?(\d+)\.html", re.I)
HITOMI_LTN = "https://ltn.gold-usergeneratedcontent.net"
HITOMI_TN = re.compile(r"^(https?:)?//[a-z]?tn\.gold-usergeneratedcontent\.net/(?:avif|webp)(?:small|big|smallbig|smallsmall)*tn/(\w/\w\w/[0-9a-f]{64})\.(?:avif|webp)", re.I)

def hitomi_small(img):
    """hitomi の表紙を小さい版（220×300・約10KB）のURLにする"""
    m = HITOMI_TN.match(img or "")
    return f"https://tn.gold-usergeneratedcontent.net/webpsmalltn/{m.group(2)}.webp" if m else img

def get_hitomi(url):
    gid = HITOMI_PAGE.match(url).group(1)
    body, headers, _ = http_get(f"{HITOMI_LTN}/galleries/{gid}.js", referer="https://hitomi.la/", accept="*/*")
    t = body.decode("utf-8", "replace")
    d = json.loads(t[t.index("{"):])
    names = lambda key, sub: "、".join(x.get(sub, "") for x in (d.get(key) or []) if x.get(sub))
    image = ""
    if d.get("files"):
        h = d["files"][0]["hash"]
        image = f"https://tn.gold-usergeneratedcontent.net/webpsmalltn/{h[-1]}/{h[-3:-1]}/{h}.webp"
    return {"title": d.get("japanese_title") or d.get("title") or "", "image": image,
            "author": names("artists", "artist"), "circle": names("groups", "group"),
            "parody": names("parodys", "parody").replace("original", "オリジナル"), "site": "Hitomi.la"}

# ===================== iPhoneでも表示できる表紙 =====================
THUMB_MAX = 45_000
def make_thumb(img, page):
    """表紙が「そのサイトから開いたときだけ表示できる」画像なら、小さいものに限って画像そのものを data URL にして返す。
    iPhoneのページからは直接表示できないため。普通に表示できる画像なら空を返す。"""
    img = hitomi_small(img)
    if not img or not img.startswith("http"):
        return ""
    try:
        body, headers, _ = http_get(img, limit=THUMB_MAX + 1, accept="image/*,*/*;q=0.5")
        if headers.get("Content-Type", "").startswith("image/"):
            return ""   # そのまま表示できる
    except Exception:
        pass
    try:
        body, headers, _ = http_get(img, referer=page, limit=THUMB_MAX + 1, accept="image/webp,image/*,*/*;q=0.5")
    except Exception:
        return ""
    ct = headers.get("Content-Type", "").split(";")[0].strip()
    if not ct.startswith("image/") or len(body) > THUMB_MAX:
        return ""
    return f"data:{ct};base64," + base64.b64encode(body).decode()

def get_meta_best(url):
    m = get_meta_best_inner(url)
    if m.get("parody", "").lower() == "original":
        m["parody"] = "オリジナル"
    if m.get("image"):
        m["image"] = hitomi_small(m["image"])
        m["thumb"] = m.get("thumb") or make_thumb(m["image"], url)
    # hitomi で画像を直接取れなかった（このパソコンからの通信が断られた等）→ Edge で開いてページの中から取る
    if HITOMI_PAGE.match(url) and not m.get("thumb") and BROWSER:
        try:
            b = BROWSER.meta(url)
            if b.get("thumb"):
                m["thumb"] = b["thumb"]
                m["image"] = b.get("image") or m.get("image", "")
            for k in ("title", "author", "circle", "parody"):
                if b.get(k) and not m.get(k):
                    m[k] = b[k]
        except Exception:
            pass
    return m

def diagnose(url):
    """取得テスト：どの段階で失敗しているかを返す"""
    out = {"helperVersion": VERSION, "browserAutomation": bool(BROWSER), "certificates": SSL_NOTE}
    if HITOMI_PAGE.match(url):
        try:
            h = get_hitomi(url)
            out["hitomiData"] = "OK: " + h["title"]
            out["hitomiImage"] = h["image"]
            t = make_thumb(h["image"], url)
            out["hitomiThumb"] = f"OK ({len(t)} 文字)" if t else "取れませんでした"
        except Exception as e:
            out["hitomiData"] = "失敗: " + repr(e)[:300]
    if BROWSER:
        try:
            b = BROWSER.meta(url)
            out["browser"] = {"title": b.get("title"), "image": b.get("image"), "thumb": f"{len(b.get('thumb') or '')} 文字"}
        except Exception as e:
            out["browser"] = "失敗: " + repr(e)[:300]
    try:
        m = get_meta_best(url)
        out["result"] = {"title": m.get("title"), "image": m.get("image"), "thumb": f"{len(m.get('thumb') or '')} 文字", "author": m.get("author")}
    except Exception as e:
        out["result"] = "失敗: " + repr(e)[:300]
    return out

def get_meta_best_inner(url):
    """まず普通に取得し、表紙・タイトルが取れない／年齢確認ページだったときはブラウザで開いて読む"""
    if HITOMI_PAGE.match(url):
        try:
            return get_hitomi(url)
        except Exception:
            pass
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
                    m["thumb"] = b.get("thumb") or ""
                # 実際に表示されたタイトル（Safariのタブと同じもの）を優先。ただし年齢確認画面のタイトルは使わない
                if b.get("title") and not (GATE.search(b["title"]) and m.get("title") and not GATE.search(m["title"])):
                    m["title"] = b["title"].strip()
                for k in ("author", "circle", "parody"):
                    if b.get(k) and not m.get(k):
                        m[k] = b[k]
                m["via"] = "browser"
        except Exception as e:
            err = err or e
    if not m:
        raise err or RuntimeError("取得できませんでした")
    if is_challenge(m.get("title", "")):
        m["title"] = ""          # 確認画面の見出しはタイトルにしない
        m["blocked"] = True
        m["image"] = m["thumb"] = ""   # 確認画面の画像も作品のものではない
    return m

STATIC_FILES = {"apple-touch-icon.png": "image/png", "icon-192.png": "image/png", "icon-512.png": "image/png",
                "favicon.png": "image/png", "icon.svg": "image/svg+xml", "manifest.webmanifest": "application/manifest+json"}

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
        elif u.path.lstrip("/") in STATIC_FILES:   # アイコンなど
            name = u.path.lstrip("/")
            try:
                with open(os.path.join(HERE, name), "rb") as f:
                    data = f.read()
                self.send_response(200)
                self.send_header("Content-Type", STATIC_FILES[name])
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except OSError:
                self.send_json(404, {"error": "not found"})
        elif u.path == "/api/ping":
            self.send_json(200, {"ok": True, "version": VERSION, "browser": HAS_PW, "browserError": BROWSER.error if BROWSER else ""})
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
        elif u.path == "/api/diag":
            self.send_json(200, diagnose((q.get("url") or [""])[0]))
        elif u.path == "/api/thumb":
            self.send_json(200, {"thumb": make_thumb((q.get("url") or [""])[0], (q.get("ref") or [""])[0] or None)})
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
