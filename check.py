#!/usr/bin/env python3
"""补货君 server-side checker: writes status.json for the share page.

Runs on a schedule (GitHub Actions). Read-only public pages only.

Targets come from targets.json. Each target has a watch type:
  - restock : 缺货→有货 (schema availability or card sold-out words)
  - price   : 降价提醒 (price <= threshold, or any drop vs previous run)
  - keyword : 关键词出现 (e.g. 预售 / 开售) on the page

status.json items carry: type, status, price (display), price_num,
hit (this run satisfies the watch condition), prev_price_num, msg.
"""
import gzip
import json
import os
import re
import urllib.request
from datetime import datetime, timezone, timedelta

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"

SOLD_WORDS = ["已售罄", "售罄", "缺货", "Out of stock", "out of stock", "売り切れ", "在庫なし"]

FALLBACK_TARGETS = [
    {"name": "千寻 · 蓝霍本", "url": "https://www.ribenqianxun.com/categories/c-mujgldjz", "keyword": "蓝霍本", "mode": "card", "type": "restock"},
    {"name": "千寻 · 黄霍本", "url": "https://www.ribenqianxun.com/categories/c-mujgldjz", "keyword": "黄霍本", "mode": "card", "type": "restock"},
    {"name": "银座 · 蓝霍本 Original 25g", "url": "https://www.yinzuoshop.com/product/old-holborn-original-25g%e8%a3%85/", "keyword": "", "mode": "schema", "type": "restock"},
    {"name": "银座 · 黄霍本 Yellow 25g", "url": "https://www.yinzuoshop.com/product/old-holborn-yellow-25g%e8%a3%85/", "keyword": "", "mode": "schema", "type": "restock"},
]


def load_targets():
    try:
        with open("targets.json", encoding="utf-8") as f:
            data = json.load(f)
        ts = data.get("targets") if isinstance(data, dict) else data
        if isinstance(ts, list) and ts:
            return ts
    except Exception:
        pass
    return FALLBACK_TARGETS


def load_prev():
    """Previous status.json, keyed by (url, keyword, type) for price-drop compare."""
    prev = {}
    try:
        with open("status.json", encoding="utf-8") as f:
            data = json.load(f)
        for it in data.get("items", []):
            prev[(it.get("url", ""), it.get("keyword", ""), it.get("type", "restock"))] = it
    except Exception:
        pass
    return prev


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


def price_num(price_str):
    if not price_str:
        return None
    m = re.search(r"([\d,]+\.?\d*)", price_str)
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return None


def page_price(t, html):
    """Best-effort price for the target: segment near keyword first, else page."""
    kw = (t.get("keyword") or "").strip()
    if kw:
        idx = html.find(kw)
        if idx >= 0:
            seg = html[idx:idx + 4000]
            p = extract_price(strip_tags(seg)) or extract_price(seg)
            if p:
                return p
    return extract_price(html) or extract_price(strip_tags(html))


def check_restock(t, html):
    sm = re.search(r'"availability"\s*:\s*"https?://schema\.org/(\w+)"', html)
    mode = t.get("mode") or "auto"
    if mode == "schema" or (mode == "auto" and sm):
        if not sm:
            return {"status": "err", "price": "", "msg": "没读到库存标记"}
        return {"status": "in" if sm.group(1) == "InStock" else "out", "price": page_price(t, html), "msg": ""}
    kw = (t.get("keyword") or "").strip()
    idx = html.find(kw) if kw else -1
    if idx < 0:
        if sm:
            return {"status": "in" if sm.group(1) == "InStock" else "out", "price": extract_price(html), "msg": ""}
        return {"status": "err", "price": "", "msg": "没找到「%s」" % kw}
    seg = strip_tags(html[idx:idx + 4000])
    sold = any(w in seg for w in SOLD_WORDS)
    return {"status": "out" if sold else "in", "price": extract_price(seg), "msg": ""}


def check(t, html, prev_item):
    wtype = t.get("type") or "restock"
    if wtype == "keyword":
        kw = (t.get("watch_keyword") or t.get("keyword") or "").strip()
        if not kw:
            return {"status": "err", "price": "", "hit": False, "msg": "没填要等的关键词"}
        found = kw in strip_tags(html)
        return {"status": "found" if found else "waiting", "price": page_price(t, html),
                "hit": found, "msg": ("已出现「%s」" % kw) if found else ("还没出现「%s」" % kw)}
    if wtype == "price":
        price = page_price(t, html)
        num = price_num(price)
        if num is None:
            return {"status": "err", "price": price, "hit": False, "msg": "没读到价格"}
        threshold = t.get("threshold")
        prev_num = (prev_item or {}).get("price_num")
        if threshold not in (None, ""):
            hit = num <= float(threshold)
            msg = "已降到目标价" if hit else "还没降到目标价"
        else:
            hit = prev_num is not None and num < prev_num
            msg = "比上次便宜了" if hit else "价格没降"
        return {"status": "hit" if hit else "watching", "price": price, "price_num": num,
                "prev_price_num": prev_num, "hit": hit, "msg": msg}
    res = check_restock(t, html)
    res["hit"] = res["status"] == "in"
    return res


def main():
    targets = load_targets()
    prev = load_prev()
    cache = {}
    items = []
    for t in targets:
        wtype = t.get("type") or "restock"
        key = (t.get("url", ""), t.get("keyword", ""), wtype)
        try:
            if t["url"] not in cache:
                cache[t["url"]] = fetch(t["url"])
            res = check(t, cache[t["url"]], prev.get(key))
        except Exception:  # noqa: BLE001 - record honestly, never fake stock
            res = {"status": "err", "price": "", "hit": False, "msg": "抓取失败"}
        item = {"name": t.get("name", ""), "url": t.get("url", ""), "keyword": t.get("keyword", ""),
                "type": wtype, "status": res.get("status", "err"), "price": res.get("price", ""),
                "price_num": res.get("price_num", price_num(res.get("price", ""))),
                "hit": bool(res.get("hit")), "msg": res.get("msg", "")}
        if "prev_price_num" in res:
            item["prev_price_num"] = res["prev_price_num"]
        if t.get("threshold") not in (None, ""):
            item["threshold"] = t["threshold"]
        items.append(item)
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
    print(now, [(i["name"], i["type"], i["status"], i["price"]) for i in items])


if __name__ == "__main__":
    main()
