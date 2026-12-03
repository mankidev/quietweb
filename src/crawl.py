#!/usr/bin/env python3
import argparse
import datetime
import glob
import gzip
import html
import io
import json
import math
import os
import re
import shutil
import sqlite3
import ssl
import subprocess
import tarfile
import threading
import time
import unicodedata
import zipfile
import zlib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

UA = "Mozilla/5.0 (compatible; quietweb/1.0; +https://github.com/mankidev/quietweb)"
DAY = 86400
CHALLENGE = re.compile(r"just a moment|bir dakika|attention required|checking your browser|verify you are human|"
                       r"ddos-guard|please wait|one more step", re.I)
PARKED = re.compile(r"domain (is )?for sale|buy this domain|satilik alan adi|alan adi satilik|parked|hugedomains|sedo|"
                    r"default page|index of /|apache2? .*default|it works!|account suspended|hesap askiya|"
                    r"yapim asamasinda|under construction|coming soon|cpanel|plesk|welcome to nginx|bu alan adi|"
                    r"godaddy|domain expired|suspendedpage", re.I)
SKIP = re.compile(r"(^|\.)(google|facebook|twitter|x|instagram|discord|discordapp|youtube|youtu|tiktok|reddit|telegram|t|"
                  r"whatsapp|linkedin|pinterest|wordpress|cloudflare|github|gitlab|patreon|ko-fi|paypal|wikipedia|"
                  r"wikimedia|apple|microsoft|amazon|gravatar|jsdelivr|bootstrapcdn|jquery|gstatic|doubleclick|addtoany|"
                  r"disqus|blogger|bit|ddos-guard|yandex|vk|ok|spotify|twitch|linktr|buymeacoffee|w3|schema|"
                  r"creativecommons|googleapis|googletagmanager|cloudfront|akamaihd|fbcdn|wa|goo|tinyurl|"
                  r"addthis|sharethis|hotjar|recaptcha|gov|mail|outlook|live|office|skype|zoom|play)\.[a-z.]+$", re.I)
STOP = set("""ve ile bir bu da de icin gibi daha cok en ama veya ya ne o su her mi mu ki olan olarak kadar sonra once tum hem
diger bize biz siz sizin bizim size ben sen onun bunun buna bunu sayfa site sitesi web anasayfa ana iletisim hakkimizda
giris kayit uye ol yap tikla devam detay detaylar tumu hepsi yeni son ilk tr com www http https html php asp the and for
with you your are this that from our all not have has was can will more about home contact menu search login sign up
privacy policy terms cookie cookies copyright reserved rights page click here read view get new site of to in on is it by
at or as be an we us if no yes de la le el en et des les du un une der die das und mit von zu ist""".split())

ADULT_HOST = re.compile(r"porn|xxx|hentai|nsfw|escort|fuck|nude|milf|camgirl|erotic|bdsm|fetish|sexcam|onlyfans|"
                        r"(^|[.-])sex|seks|sikis|jav[.-]|tube8|xhamster|xvideos|redtube|chaturbate", re.I)
ADULT_TEXT = re.compile(r"\b(porn\w*|xxx|hentai|nsfw|escort|fuck\w*|nude|milf|erotic|bdsm|fetish|sex videos?|"
                        r"free sex|sex cams?|live cams?|seks|sikis|18\+ only|adults? only|onlyfans)\b", re.I)
UT1 = "https://dsi.ut-capitole.fr/blacklists/download/adult.tar.gz"
adult_local = threading.local()

TAGPATH = re.compile(r"/(category|categories|kategori|kategoriler|tag|tags|etiket|etiketler|genre|genres|tur|turler|"
                     r"topics?|konu|konular|forums?|c|t|collections|koleksiyon|seri|series|archive|arsiv)(/|$)", re.I)

ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE


def base(host):
    h = host.lower().split(":")[0].strip(".")
    return h[4:] if h.startswith("www.") else h


def fold(s):
    s = s.lower().replace("ı", "i")
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")


def words(s):
    return [w for w in re.split(r"[^\w]+", fold(s))
            if 2 <= len(w) <= 30 and not w.isdigit() and w not in STOP and "_" not in w]


def open_db(path):
    db = sqlite3.connect(path, timeout=300, isolation_level=None, check_same_thread=False)
    db.execute("pragma journal_mode=wal")
    db.execute("pragma synchronous=normal")
    db.execute("""create table if not exists site (
        host text primary key, src text, status text, checked integer default 0, via text,
        title text, descr text, lang text, terms blob)""")
    db.execute("create index if not exists site_pick on site(status, checked)")
    db.execute("create table if not exists meta (k text primary key, v text)")
    return db


def meta(db, k, v=None):
    if v is None:
        row = db.execute("select v from meta where k=?", (k,)).fetchone()
        return row[0] if row else None
    db.execute("insert or replace into meta values (?, ?)", (k, v))


def load_seeds(db, seed_dir):
    n = 0
    for path in sorted(glob.glob(os.path.join(seed_dir, "*.txt"))):
        src = os.path.splitext(os.path.basename(path))[0]
        rows = [(base(h), src) for h in open(path, encoding="utf-8").read().split() if "." in h]
        db.execute("begin")
        n += db.executemany("insert or ignore into site (host, src) values (?, ?)", rows).rowcount
        db.execute("commit")
    return n


def big_sites(state_dir, top):
    path = os.path.join(state_dir, "tranco.txt")
    if not os.path.exists(path) or time.time() - os.path.getmtime(path) > 30 * DAY:
        try:
            raw = urlopen(Request("https://tranco-list.eu/top-1m.csv.zip", headers={"User-Agent": UA}), timeout=60).read()
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                lines = z.read(z.namelist()[0]).decode().splitlines()
            with open(path + ".tmp", "w") as f:
                f.write("\n".join(l.split(",")[1] for l in lines if "," in l))
            os.replace(path + ".tmp", path)
        except Exception as e:
            print("tranco", type(e).__name__, flush=True)
    if not os.path.exists(path):
        return set()
    return set(open(path).read().split()[:top])


def adult_list(state_dir):
    path = os.path.join(state_dir, "adult.db")
    if os.path.exists(path) and time.time() - os.path.getmtime(path) < 30 * DAY:
        return path
    tmp, db_tmp = path + ".tar.gz", path + ".tmp"
    try:
        with urlopen(Request(UT1, headers={"User-Agent": UA}), timeout=120) as r, open(tmp, "wb") as f:
            shutil.copyfileobj(r, f)
        if os.path.exists(db_tmp):
            os.remove(db_tmp)
        db = sqlite3.connect(db_tmp)
        db.execute("create table adult (host text primary key) without rowid")
        with tarfile.open(tmp) as t:
            member = next(m for m in t.getmembers() if m.name.endswith("/domains"))
            batch = []
            for line in t.extractfile(member):
                h = line.decode("utf-8", "replace").strip().lower()
                if h:
                    batch.append((h,))
                if len(batch) >= 50000:
                    db.executemany("insert or ignore into adult values (?)", batch)
                    batch = []
            db.executemany("insert or ignore into adult values (?)", batch)
        db.commit()
        db.close()
        os.replace(db_tmp, path)
    except Exception as e:
        print("adult list", type(e).__name__, flush=True)
    finally:
        for p in (tmp, db_tmp):
            if os.path.exists(p):
                os.remove(p)
    return path if os.path.exists(path) else None


def is_adult(host, path):
    if ADULT_HOST.search(host):
        return True
    if path is None:
        return False
    db = getattr(adult_local, "db", None)
    if db is None:
        db = adult_local.db = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
        db.execute("pragma cache_size=-256")
    parts = host.split(".")
    names = [".".join(parts[i:]) for i in range(len(parts) - 1)]
    q = "select 1 from adult where host in (%s) limit 1" % ",".join("?" * len(names))
    return db.execute(q, names).fetchone() is not None


def is_big(host, big):
    parts = host.split(".")
    return any(".".join(parts[i:]) in big for i in range(len(parts) - 1))


def get(url, limit=1_500_000, timeout=6):
    r = urlopen(Request(url, headers={"User-Agent": UA, "Accept-Language": "tr,en;q=0.8", "Accept-Encoding": "gzip",
                                      "Accept": "text/html,*/*;q=0.8"}), timeout=timeout, context=ctx)
    raw = r.read(limit)
    if r.headers.get("Content-Encoding") == "gzip":
        raw = gzip.decompress(raw)
    return r, raw.decode("utf-8", "replace")


def unreachable(e):
    if isinstance(e, HTTPError):
        return False
    if isinstance(e, URLError):
        return not isinstance(e.reason, ssl.SSLError)
    return isinstance(e, (TimeoutError, ConnectionError, OSError)) and not isinstance(e, ssl.SSLError)


def robots_rules(host):
    try:
        _, body = get("https://" + host + "/robots.txt", 200_000, 5)
    except Exception as e:
        return None if unreachable(e) else []
    groups, agents, rules, last_ua = {}, [], [], False
    for line in body.splitlines():
        line = line.split("#")[0].strip()
        if ":" not in line:
            continue
        k, v = [x.strip() for x in line.split(":", 1)]
        k = k.lower()
        if k == "user-agent":
            if not last_ua:
                agents, rules = [], []
            agents.append(v.lower())
            last_ua = True
            for a in agents:
                groups[a] = rules
        elif k in ("disallow", "allow"):
            last_ua = False
            rules.append((k, v))
    return groups.get("quietweb", groups.get("*", []))


def allowed(rules, path):
    best, verdict = -1, True
    for kind, prefix in rules:
        if not prefix:
            continue
        pat = re.escape(prefix).replace(r"\*", ".*")
        if pat.endswith(r"\$"):
            pat = pat[:-2] + "$"
        if re.match(pat, path) and len(prefix) > best:
            best, verdict = len(prefix), kind == "allow"
    return verdict


def plain(host):
    last = "fail"
    for scheme in ("https://", "http://"):
        try:
            r, body = get(scheme + host + "/")
            if "html" not in (r.headers.get("Content-Type") or "html"):
                return None, "nothtml"
            return r.geturl(), body
        except HTTPError as e:
            if e.code in (403, 429, 503):
                return None, "blocked"
            return None, "http%d" % e.code
        except Exception as e:
            last = type(e).__name__
            if unreachable(e):
                return None, last
    return None, last


def chrome(host, slot):
    try:
        out = subprocess.run(["timeout", "30", "google-chrome", "--headless=new", "--no-sandbox", "--disable-gpu",
                              "--user-agent=" + UA, "--user-data-dir=/tmp/quietweb-chrome%d" % slot,
                              "--virtual-time-budget=10000", "--dump-dom", "https://" + host + "/"],
                             capture_output=True, timeout=40)
        body = out.stdout.decode("utf-8", "replace")
        return ("https://" + host + "/", body) if len(body) > 500 else (None, "chrome-empty")
    except Exception as e:
        return None, "chrome-" + type(e).__name__


def extract(url, body):
    final = base(urlparse(url).netloc)
    m = re.search(r"<title[^>]*>(.*?)</title>", body, re.S | re.I)
    title = html.unescape(re.sub(r"\s+", " ", m.group(1))).strip()[:120] if m else ""
    m = re.search(r"<meta[^>]+name=[\"']description[\"'][^>]*content=[\"']([^\"']*)", body, re.I) or \
        re.search(r"<meta[^>]+content=[\"']([^\"']*)[\"'][^>]*name=[\"']description", body, re.I)
    desc = html.unescape(re.sub(r"\s+", " ", m.group(1))).strip()[:300] if m else ""
    m = re.search(r"<html[^>]*\blang=[\"']?([a-zA-Z-]+)", body, re.I)
    lang = m.group(1).lower()[:2] if m else ""
    t = re.sub(r"<(script|style|noscript|svg|template)\b.*?</\1>", " ", body, flags=re.S | re.I)
    links, anchors, tags = [], [], []
    for href, inner in re.findall(r"<a\b[^>]*?href=[\"']([^\"'#]+)[\"'][^>]*>(.*?)</a>", t, re.I | re.S):
        try:
            p = urlparse(urljoin(url, href))
        except ValueError:
            continue
        if p.scheme not in ("http", "https") or not p.netloc:
            continue
        b = base(p.netloc)
        if b == final or b.endswith("." + final):
            label = html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", inner))).strip()
            if 2 < len(label) < 40:
                anchors.append(label)
            path = p.path or "/"
            if TAGPATH.search(path) and not p.query and len(tags) < 12 and path not in [x[0] for x in tags]:
                tags.append((path, p.scheme + "://" + p.netloc + path))
        elif "." in b and b not in links:
            links.append(b)
    text = html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", t))).strip()[:8000]
    return final, title, desc, lang, text, links[:60], anchors[:200], tags


def count_terms(host, title, desc, text, anchors, extra):
    tf = Counter()
    for a in anchors:
        for w in words(a):
            tf[w] += 2
    for page_title, page_text in extra:
        for w in words(page_title):
            tf[w] += 3
        for w in words(page_text):
            tf[w] += 1
    for w in words(title):
        tf[w] += 4
    for w in words(desc):
        tf[w] += 2
    for w in words(text):
        tf[w] += 1
    for w in words(host.split(".")[0]):
        tf[w] += 4
    return dict(tf.most_common(150))


class Crawler:
    def __init__(self, db, big, adult, args):
        self.db, self.big, self.adult, self.args = db, big, adult, args
        self.lock = threading.Lock()
        self.found = []
        self.stats = Counter()

    def save(self, host, status, via=None, title=None, desc=None, lang=None, terms=None):
        with self.lock:
            self.db.execute("update site set status=?, checked=?, via=?, title=?, descr=?, lang=?, terms=? where host=?",
                            (status, int(time.time()), via, title, desc, lang,
                             zlib.compress(json.dumps(terms).encode()) if terms else None, host))
            self.stats[status] += 1

    def accept(self, host, url, body, via, rules):
        final, title, desc, lang, text, links, anchors, tags = extract(url, body)
        head = fold(title + " " + desc + " " + text[:600])
        if is_adult(final, self.adult) or ADULT_TEXT.search(title + " " + desc):
            self.save(host, "adult")
            return
        if PARKED.search(head) or len(text) < 200:
            self.save(host, "parked")
            return
        extra = []
        if via == "plain":
            for path, page in tags:
                if len(extra) >= self.args.tag_pages:
                    break
                if not allowed(rules, path):
                    continue
                try:
                    _, sub = get(page, 800_000, 5)
                except Exception:
                    continue
                _, sub_title, _, _, sub_text, sub_links, _, _ = extract(page, sub)
                extra.append((sub_title, sub_text[:6000]))
                links += [l for l in sub_links if l not in links]
        self.save(host, "ok", via, title, desc, lang, count_terms(final, title, desc, text, anchors, extra))
        fresh = [l for l in links if not SKIP.search(l) and not is_big(l, self.big) and not is_adult(l, self.adult)][:30]
        with self.lock:
            self.found.extend(fresh)

    def one(self, host):
        try:
            if is_adult(host, self.adult):
                self.save(host, "adult")
                return None
            rules = robots_rules(host)
            if rules is None:
                self.save(host, "dead")
                return None
            if not allowed(rules, "/"):
                self.save(host, "optout")
                return None
            url, body = plain(host)
            if url is None:
                if body == "blocked":
                    return host
                self.save(host, "dead")
                return None
            if CHALLENGE.search(body[:3000]) or len(re.sub(r"<[^>]+>", "", body)) < 600:
                return host
            self.accept(host, url, body, "plain", rules)
        except Exception as e:
            self.save(host, "dead")
            print("crash", host, type(e).__name__, flush=True)
        return None

    def rendered(self, item):
        slot, host = item
        try:
            url, body = chrome(host, slot)
            if url is None or CHALLENGE.search(body[:3000]):
                self.save(host, "blocked")
            else:
                self.accept(host, url, body, "chrome", [])
        except Exception as e:
            self.save(host, "blocked")
            print("crash", host, type(e).__name__, flush=True)

    def batch(self, hosts):
        with ThreadPoolExecutor(self.args.threads) as ex:
            retry = [h for h in ex.map(self.one, hosts) if h]
        with ThreadPoolExecutor(self.args.browsers) as ex:
            list(ex.map(self.rendered, [(i % self.args.browsers, h) for i, h in enumerate(retry)]))
        pending = self.db.execute("select count(*) from site where status is null").fetchone()[0]
        if pending < self.args.queue:
            rows = [(h, "link") for h in dict.fromkeys(self.found)]
            with self.lock:
                self.db.execute("begin")
                self.db.executemany("insert or ignore into site (host, src) values (?, ?)", rows)
                self.db.execute("commit")
        self.found = []
        self.db.commit()


def pick(db, n):
    now = int(time.time())
    rows = db.execute("select host from site where status is null order by random() limit ?", (n,)).fetchall()
    if len(rows) < n:
        rows += db.execute("select host from site where status in ('ok','parked') and checked < ? "
                           "order by checked limit ?", (now - 30 * DAY, n - len(rows))).fetchall()
    if len(rows) < n:
        rows += db.execute("select host from site where status in ('dead','blocked','optout') and checked < ? "
                           "order by checked limit ?", (now - 90 * DAY, n - len(rows))).fetchall()
    return [r[0] for r in rows]


TR_LETTERS = re.compile(r"[ğşıİĞŞ]")


def guess_lang(lang, title, desc):
    if lang:
        return lang
    sample = title + " " + desc
    if len(TR_LETTERS.findall(sample)) >= 2:
        return "tr"
    return "xx"


def build(db, big, adult, out_dir, min_shard):
    df, n, langs = Counter(), 0, Counter()
    for host, title, desc, lang, blob in db.execute(
            "select host, title, descr, lang, terms from site where status='ok' and terms is not null"):
        if is_big(host, big) or is_adult(host, adult) or ADULT_TEXT.search((title or "") + " " + (desc or "")):
            continue
        df.update(json.loads(zlib.decompress(blob)).keys())
        langs[guess_lang(lang, title or "", desc or "")] += 1
        n += 1
    shards = {l for l, c in langs.items() if c >= min_shard and l != "xx"}
    if os.path.isdir(out_dir):
        shutil.rmtree(out_dir)
    os.makedirs(out_dir)
    files, sizes, seen = {}, Counter(), set()
    clean = lambda v, k: re.sub(r"[\t\r\n]+", " ", v or "").strip()[:k]
    for host, title, desc, lang, blob in db.execute(
            "select host, title, descr, lang, terms from site where status='ok' and terms is not null order by host"):
        if is_big(host, big) or host in seen or is_adult(host, adult) or \
                ADULT_TEXT.search((title or "") + " " + (desc or "")):
            continue
        seen.add(host)
        code = guess_lang(lang, title or "", desc or "")
        shard = code if code in shards else "other"
        if shard not in files:
            files[shard] = gzip.open(os.path.join(out_dir, "index-%s.tsv.gz" % shard), "wt", encoding="utf-8",
                                     compresslevel=9)
        tf = json.loads(zlib.decompress(blob))
        sc = {w: (1 + math.log(c)) * math.log(n / df[w]) for w, c in tf.items() if df[w] < n * 0.2}
        top = [w for w, _ in sorted(sc.items(), key=lambda x: -x[1])[:32]]
        files[shard].write("%s\t%s\t%s\t%s\t%s\n" % (host, clean(title, 90), clean(desc, 120), code, " ".join(top)))
        sizes[shard] += 1
    for f in files.values():
        f.close()
    adult_df, adult_n = Counter(), 0
    has_adult = db.execute("select count(*) from sqlite_master where name='adult_site'").fetchone()[0]
    if has_adult:
        for (blob,) in db.execute("select terms from adult_site"):
            adult_df.update(json.loads(zlib.decompress(blob)).keys())
            adult_n += 1
    if adult_n:
        with gzip.open(os.path.join(out_dir, "index-adult.tsv.gz"), "wt", encoding="utf-8", compresslevel=9) as f:
            for host, lang, blob in db.execute("select host, lang, terms from adult_site order by host"):
                if is_big(host, big):
                    continue
                tf = json.loads(zlib.decompress(blob))
                sc = {w: (1 + math.log(c)) * math.log(adult_n / adult_df[w]) for w, c in tf.items()
                      if adult_df[w] < adult_n * 0.2}
                top = [w for w, _ in sorted(sc.items(), key=lambda x: -x[1])[:32]]
                f.write("%s\t\t\t%s\t%s\n" % (host, lang or "", " ".join(top)))
                sizes["adult"] += 1
    counts = dict(db.execute("select coalesce(status,'queued'), count(*) from site group by 1").fetchall())
    stats = {"sites": len(seen), "files": {"index-%s.tsv.gz" % k: v for k, v in sizes.most_common()}, "hosts": counts,
             "built": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    with open(os.path.join(out_dir, "stats.json"), "w") as f:
        json.dump(stats, f, indent=1)
    return stats


def publish(repo, pub, out_dir, stats):
    env = dict(os.environ)
    if not os.path.isdir(os.path.join(pub, ".git")):
        subprocess.run(["git", "clone", "-q", "--no-checkout", repo_url(repo), pub], check=True, env=env)
        for k, v in (("user.name", "quietweb-crawler"), ("user.email", "quietweb-crawler@users.noreply.github.com")):
            subprocess.run(["git", "-C", pub, "config", k, v], check=True)
    git = ["git", "-C", pub]
    subprocess.run(git + ["checkout", "-q", "--orphan", "next"], check=True)
    subprocess.run(git + ["rm", "-rq", "--cached", "--ignore-unmatch", "."], check=True)
    for name in os.listdir(pub):
        if name != ".git":
            p = os.path.join(pub, name)
            shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)
    shutil.copytree(os.path.join(repo, ".github"), os.path.join(pub, ".github"))
    for name in os.listdir(out_dir):
        shutil.copy(os.path.join(out_dir, name), pub)
    tag = "index-" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M")
    subprocess.run(git + ["add", "-A"], check=True)
    subprocess.run(git + ["commit", "-q", "-m", "Index: %d sites" % stats["sites"]], check=True)
    subprocess.run(git + ["branch", "-M", "data"], check=True)
    subprocess.run(git + ["tag", tag], check=True)
    subprocess.run(git + ["push", "-q", "--force", "--atomic", "origin", "data", "refs/tags/" + tag], check=True, env=env)
    print("pushed", tag, stats["sites"], flush=True)


def repo_url(repo):
    return subprocess.run(["git", "-C", repo, "remote", "get-url", "origin"], capture_output=True, text=True,
                          check=True).stdout.strip()


def fingerprint(out_dir):
    mark = 0
    for name in sorted(os.listdir(out_dir)):
        if name.endswith(".tsv.gz"):
            with gzip.open(os.path.join(out_dir, name), "rb") as f:
                mark = zlib.crc32(f.read(), zlib.crc32(name.encode(), mark))
    return str(mark)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default="/var/lib/quietweb")
    ap.add_argument("--repo", default="/var/lib/quietweb/repo")
    ap.add_argument("--batch", type=int, default=3000)
    ap.add_argument("--threads", type=int, default=100)
    ap.add_argument("--browsers", type=int, default=1)
    ap.add_argument("--tag-pages", type=int, default=3)
    ap.add_argument("--min-shard", type=int, default=2000)
    ap.add_argument("--queue", type=int, default=300000)
    ap.add_argument("--big", type=int, default=20000)
    ap.add_argument("--publish-hours", type=float, default=24)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--no-publish", action="store_true")
    args = ap.parse_args()

    os.makedirs(args.state, exist_ok=True)
    db = open_db(os.path.join(args.state, "state.db"))
    out_dir = os.path.join(args.state, "out")
    big = big_sites(args.state, args.big)
    print("seeds", load_seeds(db, os.path.join(args.repo, "src", "seeds")), "big", len(big), flush=True)
    adult = adult_list(args.state)
    if adult is None:
        raise SystemExit("adult list unavailable")
    crawler = Crawler(db, big, adult, args)
    while True:
        hosts = pick(db, args.batch)
        if hosts:
            t0 = time.time()
            crawler.batch(hosts)
            print("batch %d in %.0fs %s" % (len(hosts), time.time() - t0, dict(crawler.stats)), flush=True)
        last = float(meta(db, "built") or 0)
        if args.once or time.time() - last > args.publish_hours * 3600:
            stats = build(db, big, crawler.adult, out_dir, args.min_shard)
            meta(db, "built", str(time.time()))
            db.commit()
            print("built", json.dumps(stats), flush=True)
            mark = fingerprint(out_dir)
            if not args.no_publish and mark != meta(db, "published"):
                subprocess.run(["git", "-C", args.repo, "pull", "-q", "--rebase"])
                load_seeds(db, os.path.join(args.repo, "src", "seeds"))
                big = big_sites(args.state, args.big)
                crawler.big = big
                crawler.adult = adult_list(args.state) or crawler.adult
                publish(args.repo, os.path.join(args.state, "pub"), out_dir, stats)
                meta(db, "published", mark)
                db.commit()
        if args.once:
            break
        if not hosts:
            time.sleep(600)


if __name__ == "__main__":
    main()
