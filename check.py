#!/usr/bin/env python3
"""Server-side stock checker: writes status.json for the share page.

Runs on a schedule (GitHub Actions). Read-only public pages only.
"""
import gzip
import json
import re
import urllib.request
from datetime import datetime, timezone, timedelta

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"

TARGETS = [
    {"name": "千寻 · 蓝霍本", "url": "https://www.ribenqianxun.com/categories/c-mujgldjz", "keyword": "蓝霍本", "mode": "card"},
    {"name": "千寻 · 黄霍本", "url": "https://www.ribenqianxun.com/categories/c-mujgldjz", "keyword": "黄霍本", "mode": "card"},
    {"name": "银座 · 蓝霍本 Original 25g", "url": "https://www.yinzuoshop.com/product/old-holborn-original-25g%e8%a3%85/", "keyword": "", "mode": "schema"},
    {"name": "银座 · 黄霍本 Yellow 25g", "url": "https://www.yinzuoshop.com/product/old-holborn-yellow-25g%e8%a3%85/", "keyword": "", "mode": "schema"},
]

SOLD_WORDS = ["已售罄", "售罄", "缺货", "Out of stock", "out of stock", "売り切れ", "在庫なし"]


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=25) as r:
        data = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            data = gzip.decompress(data)
        return data.decode("utf-8", "ignore")


def strip_tags(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s))


def extract_price(text):
    if not text:
        return ""
    m = re.search(r'"priceCurrency"\s*:\s*"JPY"\s*,\s*"price"\s*:\s*"?([\d,]+\.?\d*)"?', text)
    if m:
        return m.group(1) + " 日元"
    m = re.search(r'"price"\s*:\s*"?([\d,]+\.?\d*)"?', text)
    if m:
        return "¥" + m.group(1)
    m = re.search(r"([\d,]+\.?\d*)\s*日元", text)
    if m:
        return m.group(1) + " 日元"
    m = re.search(r"[¥￥]\s*([\d,]+\.?\d*)", text)
    if m:
        return "¥" + m.group(1)
    return ""


def check(t, html):
    sm = re.search(r'"availability"\s*:\s*"https?://schema\.org/(\w+)"', html)
    if t["mode"] == "schema":
        if not sm:
            return {"status": "err", "price": "", "msg": "没读到库存标记"}
        price = extract_price(html) or extract_price(strip_tags(html))
        return {"status": "in" if sm.group(1) == "InStock" else "out", "price": price, "msg": ""}
    kw = t["keyword"]
    idx = html.find(kw)
    if idx < 0:
        if sm:
            return {"status": "in" if sm.group(1) == "InStock" else "out", "price": extract_price(html), "msg": ""}
        return {"status": "err", "price": "", "msg": "没找到「%s」" % kw}
    seg = strip_tags(html[idx:idx + 4000])
    sold = any(w in seg for w in SOLD_WORDS)
    return {"status": "out" if sold else "in", "price": extract_price(seg), "msg": ""}


def main():
    cache = {}
    items = []
    for t in TARGETS:
        try:
            if t["url"] not in cache:
                cache[t["url"]] = fetch(t["url"])
            res = check(t, cache[t["url"]])
        except Exception as e:  # noqa: BLE001 - record honestly, never fake stock
            res = {"status": "err", "price": "", "msg": "抓取失败"}
        items.append({"name": t["name"], "url": t["url"], "keyword": t["keyword"],
                      "status": res["status"], "price": res["price"], "msg": res["msg"]})
    now = datetime.now(timezone(timedelta(hours=8))).strftime("%m-%d %H:%M")
    with open("status.json", "w", encoding="utf-8") as f:
        json.dump({"updated_at": now, "items": items}, f, ensure_ascii=False, indent=1)
    # purge jsDelivr cache so mainland-China readers get fresh status
    try:
        urllib.request.urlopen(
            "https://purge.jsdelivr.net/gh/yinhongming/restock-watch@main/status.json", timeout=15
        ).read()
    except Exception:
        pass
    print(now, [(i["name"], i["status"], i["price"]) for i in items])


if __name__ == "__main__":
    main()
