#!/usr/bin/env python3
"""Prevod Mergado XML feedu LARA BAGS (Upgates) na produktový feed pre ChatGPT.

Výstup: JSONL komprimovaný gzipom (jeden produkt = jeden riadok), podľa
OpenAI Product feed schema:
https://developers.openai.com/commerce/specs/file-upload/products

Použitie:
    FEED_SOURCE_URL=https://... python3 convert.py out/feed.jsonl.gz
    python3 convert.py --source mergado.xml out/feed.jsonl.gz

Iba štandardná knižnica Pythonu (3.9+). Ak vstup vyzerá pokazený (málo
produktov alebo veľa chybných riadkov), skript skončí chybou a nič nezapíše,
aby sa v ChatGPT nezverejnil prázdny alebo polovičný katalóg.
"""

import argparse
import gzip
import html
import io
import json
import os
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation

# --- Nastavenia obchodu ------------------------------------------------------
SELLER_NAME = "LARA BAGS"
SELLER_URL = "https://www.larabags.sk/"
RETURN_POLICY_URL = "https://www.larabags.sk/vratenie-tovaru"
RETURN_DAYS = 14
TARGET_COUNTRIES = ["SK"]
STORE_COUNTRY = "SK"

# --- Poistky -----------------------------------------------------------------
MIN_ITEMS = 500          # menej produktov vo výstupe = pravdepodobne chyba zdroja
MAX_REJECT_RATIO = 0.05  # viac ako 5 % zahodených riadkov = chyba mapovania

NS = "{http://www.mergado.com/ns/1.4}"
AVAILABILITY_MAP = {
    "in stock": "in_stock",
    "out of stock": "out_of_stock",
    "preorder": "pre_order",
    "pre-order": "pre_order",
    "backorder": "backorder",
}
OPTION_KEYS = {"Farba": "color", "Veľkosť": "size"}
DIMENSION_PARAMS = {"Výška (cm)": "height", "Šírka (cm)": "width", "Hĺbka (cm)": "length"}
GENDER_BY_CATEGORY = {"DÁMSKY SORTIMENT": "female", "PÁNSKY SORTIMENT": "male"}
PRICE_RE = re.compile(r"^\d+\.\d{2} [A-Z]{3}$")


def text(item, tag):
    return (item.findtext(NS + tag) or "").strip()


def params(item):
    out = defaultdict(list)
    for p in item.findall(NS + "PARAM"):
        name = (p.findtext(NS + "NAME") or "").strip()
        value = (p.findtext(NS + "VALUE") or "").strip()
        if name and value and value not in out[name]:
            out[name].append(value)
    return out


def dec(value):
    try:
        d = Decimal(value.replace(",", ".").replace(" ", ""))
    except (InvalidOperation, AttributeError):
        return None
    return d if d.is_finite() else None


def money(value, currency):
    d = dec(value)
    if d is None or d <= 0:
        return None
    return f"{d.quantize(Decimal('0.01'))} {currency}"


def plain_decimal(d):
    s = format(d.normalize(), "f")
    return s


def clean_text(raw):
    s = re.sub(r"<\s*br\s*/?>|</p>|</li>|</div>", "\n", raw, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s).replace("\r\n", "\n").replace("\xa0", " ")
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n\s*\n\s*\n+", "\n\n", s)
    return s.strip()


def category_path(product_type, category):
    raw = product_type or category.replace(" | ", " > ")
    parts = []
    for seg in (s.strip() for s in raw.split(">")):
        if seg and (not parts or parts[-1].lower() != seg.lower()):
            parts.append(seg)
    return " > ".join(p[:1].upper() + p[1:].lower() for p in parts)


def dimensions(p):
    dims = {}
    for name, axis in DIMENSION_PARAMS.items():
        values = {dec(v) for v in p.get(name, [])}
        values.discard(None)
        if len(values) == 1:  # pri protichodných hodnotách os vynecháme
            v = values.pop()
            if v > 0:
                dims[axis] = plain_decimal(v)
    if len(dims) >= 2:
        dims["unit"] = "cm"
        return dims
    return None


def convert_item(item):
    p = params(item)
    currency = text(item, "CURRENCY") or "EUR"
    title = text(item, "NAME_EXACT") or text(item, "NAME_COMMERCIAL")

    desc_parts = [clean_text(text(item, "DESCRIPTION")), clean_text(text(item, "DESCRIPTION_SHORT"))]
    description = "\n\n".join(d for d in desc_parts if d) or title

    image = text(item, "IMAGE")
    extra = []
    for el in item.findall(NS + "IMAGE_ALTERNATIVE"):
        u = (el.text or "").strip()
        if u and u != image and u not in extra:
            extra.append(u)

    row = {
        "item_id": text(item, "ITEM_ID"),
        "title": title[:150],
        "description": description[:5000],
        "url": text(item, "URL"),
        "brand": text(item, "BRAND"),
        "seller_name": SELLER_NAME,
        "seller_url": SELLER_URL,
        "image_url": image,
        "availability": AVAILABILITY_MAP.get(text(item, "AVAILABILITY").lower(), "unknown"),
        "price": money(text(item, "PRICE_VAT"), currency),
        "target_countries": TARGET_COUNTRIES,
        "store_country": STORE_COUNTRY,
    }

    sale = money(text(item, "PRICE_DISCOUNT_VAT"), currency)
    if sale and row["price"] and dec(sale.split()[0]) < dec(row["price"].split()[0]):
        row["sale_price"] = sale

    if extra:
        row["additional_image_urls"] = extra[:10]

    cond = text(item, "CONDITION").lower()
    if cond in ("new", "used", "refurbished"):
        row["condition"] = cond

    cat = category_path(text(item, "PRODUCT_TYPE"), text(item, "CATEGORY"))
    if cat:
        row["product_category"] = cat
        gender = GENDER_BY_CATEGORY.get(cat.split(" > ")[0].upper())
        if gender:
            row["gender"] = gender

    if p.get("Materiál"):
        row["material"] = ", ".join(p["Materiál"])
    if len(p.get("Farba", [])) == 1:
        row["color"] = p["Farba"][0]
    if len(p.get("Veľkosť", [])) == 1:
        row["size"] = p["Veľkosť"][0]

    dims = dimensions(p)
    if dims:
        row["dimensions"] = dims
    weights = {dec(v) for v in p.get("Hmotnosť (kg)", [])} - {None}
    if len(weights) == 1:
        w = weights.pop()
        if w > 0:
            row["weight"] = plain_decimal(w)
            row["item_weight_unit"] = "kg"

    mpn = text(item, "PRODUCTNO")
    if mpn:
        row["mpn"] = mpn

    row["accepts_returns"] = True
    row["return_deadline_in_days"] = RETURN_DAYS
    row["return_policy"] = RETURN_POLICY_URL
    return row, p, text(item, "ITEMGROUP_ID")


def apply_variants(rows):
    """Varianty: rovnaký group_id, listing_has_variations a variant_dict.

    Skupinu označíme ako varianty len vtedy, keď sa jej členovia líšia
    jednoznačnými parametrami (napr. jedna farba na riadok) a kombinácie
    sú unikátne. Inak riadky zostanú samostatné produkty.
    """
    groups = defaultdict(list)
    for row, p, gid in rows:
        if gid:
            groups[gid].append((row, p))
    grouped = 0
    for gid, members in groups.items():
        if len(members) < 2 or any(gid == r["item_id"] for r, _ in members):
            continue
        keys = set().union(*(p.keys() for _, p in members))
        diff = sorted(k for k in keys if len({tuple(p.get(k, [])) for _, p in members}) > 1)
        if not diff or any(len(p.get(k, [])) != 1 for _, p in members for k in diff):
            continue
        combos = [tuple(p[k][0] for k in diff) for _, p in members]
        if len(set(combos)) != len(combos):
            continue
        for (row, p), combo in zip(members, combos):
            row["group_id"] = gid
            row["listing_has_variations"] = True
            row["variant_dict"] = {OPTION_KEYS.get(k, k): v for k, v in zip(diff, combo)}
        grouped += len(members)
    return grouped


def validate(row):
    errors = []
    for f in ("item_id", "title", "description", "url", "brand", "seller_name", "image_url", "availability", "price"):
        if not row.get(f):
            errors.append(f"chýba {f}")
    for f in ("url", "image_url"):
        if row.get(f) and not row[f].startswith(("https://", "http://")):
            errors.append(f"{f} nie je URL")
    if row.get("price") and not PRICE_RE.match(row["price"]):
        errors.append("zlý formát ceny")
    return errors


def load_source(source):
    if re.match(r"^https?://", source):
        req = urllib.request.Request(source, headers={"User-Agent": "chatgpt-feed-converter/1.0"})
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.read()
    with open(source, "rb") as fh:
        return fh.read()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("output", help="cieľový súbor .jsonl.gz")
    ap.add_argument("--source", default=os.environ.get("FEED_SOURCE_URL"), help="URL alebo cesta k Mergado XML")
    args = ap.parse_args()
    if not args.source:
        sys.exit("Chýba zdroj: nastav FEED_SOURCE_URL alebo --source.")

    root = ET.parse(io.BytesIO(load_source(args.source))).getroot()
    items = root.findall(NS + "ITEM")

    converted = [convert_item(it) for it in items]
    grouped = apply_variants(converted)

    good, rejected, seen = [], Counter(), set()
    for row, _, _ in converted:
        errs = validate(row)
        if row["item_id"] in seen:
            errs.append("duplicitné item_id")
        if errs:
            rejected.update(errs)
            continue
        seen.add(row["item_id"])
        good.append(row)

    print(f"Vstup: {len(items)} položiek, výstup: {len(good)}, varianty v skupinách: {grouped}")
    if rejected:
        print("Zahodené:", dict(rejected))
    if len(good) < MIN_ITEMS:
        sys.exit(f"STOP: iba {len(good)} produktov (minimum {MIN_ITEMS}). Feed nezapisujem.")
    if items and (len(items) - len(good)) / len(items) > MAX_REJECT_RATIO:
        sys.exit("STOP: priveľa chybných riadkov. Feed nezapisujem.")

    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    tmp = args.output + ".tmp"
    with open(tmp, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0, filename="") as gz:
        for row in good:
            gz.write((json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
    os.replace(tmp, args.output)
    print(f"Zapísané: {args.output} ({os.path.getsize(args.output)} B)")


if __name__ == "__main__":
    main()
