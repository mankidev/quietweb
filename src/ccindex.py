#!/usr/bin/env python3
import argparse
import gzip
import json
import os
import re
import sys
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from urllib.request import Request, urlopen

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import crawl
import duckdb

CC = "https://data.commoncrawl.org/"
TAG_SQL = (r"^/(category|categories|kategori|kategoriler|tag|tags|etiket|etiketler|genre|genres|tur|turler|topics?|"
           r"konu|konular|forums?|collections|koleksiyon|seri|series|niche|niches|channel|channels|categorie|"
           r"kategorie)/[^/]+/?$")


def latest_crawl():
    info = json.load(urlopen(Request("https://index.commoncrawl.org/collinfo.json", headers={"User-Agent": crawl.UA}),
                             timeout=60))
    return info[0]["id"]


def index_files(crawl_id):
    raw = urlopen(Request(CC + "crawl-data/%s/cc-index-table.paths.gz" % crawl_id,
                          headers={"User-Agent": crawl.UA}), timeout=60).read()
    return [CC + p for p in gzip.decompress(raw).decode().split() if "/subset=warc/" in p]


def patient(call, tries=6):
    for attempt in range(tries):
        try:
            return call()
        except Exception as e:
            if attempt == tries - 1 or not re.search(r"50[0-9]|429|slow down|timed? ?out|reset|connection|http|pending query",
                                                     str(e), re.I):
                raise
            time.sleep(20 * (attempt + 1))


def record(row):
    url, name, offset, length = row
    req = Request(CC + name, headers={"Range": "bytes=%d-%d" % (offset, offset + length - 1), "User-Agent": crawl.UA})
    raw = gzip.decompress(patient(lambda: urlopen(req, timeout=60).read()))
    parts = raw.split(b"\r\n\r\n", 2)
    if len(parts) < 3:
        return url, ""
    head = parts[1].decode("latin-1", "replace")
    m = re.search(r"charset=([\w-]+)", head, re.I) or re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", parts[2][:4000], re.I)
    charset = m.group(1) if m else "utf-8"
    if isinstance(charset, bytes):
        charset = charset.decode("ascii", "replace")
    try:
        body = parts[2].decode(charset, "replace")
    except LookupError:
        body = parts[2].decode("utf-8", "replace")
    return url, body


def pick(rows, max_tags):
    hosts = {}
    for host, kind, path, url, name, offset, length, fetched in rows:
        h = hosts.setdefault(crawl.base(host), {"kind": kind, "home": None, "tags": {}})
        if kind == "adult":
            h["kind"] = "adult"
        item = (fetched, url, name, offset, length)
        if path == "/":
            if h["home"] is None or (url.startswith("https"), fetched) > (h["home"][1].startswith("https"), h["home"][0]):
                h["home"] = item
        elif len(h["tags"]) < max_tags and path not in h["tags"]:
            h["tags"][path] = item
    return {k: v for k, v in hosts.items() if v["home"] is not None}


def process(db, adult_path, big, host, info, crawl_id, lock):
    try:
        url, body = record(info["home"][1:])
    except Exception:
        return "fail"
    if not body:
        return "fail"
    final, title, desc, lang, text, links, anchors, tags = crawl.extract(url, body)
    head = crawl.fold(title + " " + desc + " " + text[:600])
    if crawl.PARKED.search(head) or len(text) < 200:
        status = "parked"
    else:
        status = "ok"
    extra = []
    for item in info["tags"].values():
        try:
            sub_url, sub = record(item[1:])
        except Exception:
            continue
        if sub:
            _, sub_title, _, _, sub_text, _, _, _ = crawl.extract(sub_url, sub)
            extra.append((sub_title, sub_text[:6000]))
    terms = crawl.count_terms(host, title, desc, text, anchors, extra)
    fresh = [(l, "link") for l in links if not crawl.SKIP.search(l) and not crawl.is_big(l, big)
             and not crawl.is_adult(l, adult_path)][:30]
    adult = info["kind"] == "adult" or crawl.is_adult(host, adult_path) or crawl.ADULT_TEXT.search(title + " " + desc)
    now = int(time.time())
    with lock:
        if adult:
            if status == "ok":
                db.execute("insert or replace into adult_site values (?, ?, ?, ?, ?)",
                           (host, crawl_id, now, lang, zlib.compress(json.dumps(terms).encode())))
            if info["kind"] != "adult":
                db.execute("update site set status='adult', checked=?, via='cc' where host=?", (now, host))
        else:
            if status == "ok" and fresh:
                db.execute("begin")
                db.executemany("insert or ignore into site (host, src) values (?, ?)", fresh)
                db.execute("commit")
            db.execute("update site set status=?, checked=?, via='cc', title=?, descr=?, lang=?, terms=? "
                       "where host=? and (status is null or status in ('dead','blocked') or checked < ?)",
                       (status, now, title, desc, lang,
                        zlib.compress(json.dumps(terms).encode()) if status == "ok" else None, host, now - 7 * crawl.DAY))
    return "adult" if adult else status


def scan(con, chunk, adult_path, queued):
    cursor = con.execute("""
        select url_host_name, url_host_registered_domain, url_path, url, warc_filename, warc_record_offset,
            warc_record_length, epoch(fetch_time)
        from read_parquet(?)
        where fetch_status = 200 and content_mime_detected = 'text/html' and url_query is null
          and (url_path = '/' or regexp_matches(url_path, ?))
    """, [chunk, TAG_SQL])
    kinds, rows = {}, []
    while True:
        part = cursor.fetchmany(20000)
        if not part:
            return rows
        for host, domain, *rest in part:
            if host not in kinds:
                if crawl.is_adult(host, adult_path) or crawl.is_adult(domain or host, adult_path):
                    kinds[host] = "adult"
                elif queued(crawl.base(host)):
                    kinds[host] = "general"
                else:
                    kinds[host] = None
            if kinds[host]:
                rows.append((host, kinds[host], *rest))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default="/var/lib/quietweb")
    ap.add_argument("--crawl")
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--chunk", type=int, default=1)
    ap.add_argument("--max-tags", type=int, default=3)
    ap.add_argument("--files", type=int, default=0)
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    state_db = os.path.join(args.state, "state.db")
    db = crawl.open_db(state_db)
    db.execute("create table if not exists adult_site (host text primary key, crawl text, checked integer, lang text, "
               "terms blob)")
    db.commit()
    crawl_id = args.crawl or latest_crawl()
    if crawl.meta(db, "cc_crawl") == crawl_id and not args.force:
        print("already read", crawl_id, flush=True)
        return
    adult_path = crawl.adult_list(args.state)
    if adult_path is None:
        raise SystemExit("adult list unavailable")
    big = crawl.big_sites(args.state, 20000)
    files = index_files(crawl_id)
    if args.files:
        files = files[:args.files]
    con = duckdb.connect()
    con.execute("set memory_limit='350MB'; set threads=2; set preserve_insertion_order=false")
    con.execute("install httpfs; load httpfs")
    print("crawl", crawl_id, "files", len(files), flush=True)
    queued = lambda h: db.execute("select 1 from site where host=? and (status is null or status in ('dead','blocked'))",
                                  (h,)).fetchone() is not None
    lock = threading.Lock()
    totals = {}
    t0 = time.time()
    done = int(crawl.meta(db, "cc_file:" + crawl_id) or 0) if not args.files else 0
    for i in range(done, len(files), args.chunk):
        chunk = files[i:i + args.chunk]
        rows = patient(lambda: scan(con, chunk, adult_path, queued))
        hosts = pick(rows, args.max_tags)
        with ThreadPoolExecutor(args.threads) as ex:
            for result in ex.map(lambda kv: process(db, adult_path, big, kv[0], kv[1], crawl_id, lock), hosts.items()):
                totals[result] = totals.get(result, 0) + 1
        with lock:
            db.commit()
        if not args.files:
            crawl.meta(db, "cc_file:" + crawl_id, str(i + len(chunk)))
        print("files %d/%d hosts %d in %.0fs %s" % (min(i + args.chunk, len(files)), len(files), len(hosts),
                                                     time.time() - t0, totals), flush=True)
    if not args.files:
        crawl.meta(db, "cc_crawl", crawl_id)
        db.commit()


if __name__ == "__main__":
    main()
