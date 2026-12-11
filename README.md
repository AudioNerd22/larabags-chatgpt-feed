# LARA BAGS – produktový feed pre ChatGPT

Prevádza Mergado XML feed z Upgates (larabags.sk) do formátu OpenAI
[Product feed schema](https://developers.openai.com/commerce/specs/file-upload/products)
a každú hodinu ho zverejní ako `feed.jsonl.gz` na GitHub Pages.

- `convert.py` – prevodník, iba štandardná knižnica Pythonu.
- `.github/workflows/feed.yml` – hodinové spustenie a zverejnenie na vetvu `gh-pages`.
- Zdrojová URL Mergado feedu je uložená v tajnom údaji `FEED_SOURCE_URL`, nie v kóde:
  zdrojový feed obsahuje aj nákupné ceny (`COST_VAT`), ktoré prevodník nepreberá.

Ručné spustenie: `FEED_SOURCE_URL=... python3 convert.py out/feed.jsonl.gz`

Poistka: ak má výstup menej ako 500 produktov alebo viac ako 5 % chybných riadkov,
skript skončí chybou a zostane zverejnený posledný dobrý feed.

Mapovanie (Mergado → OpenAI):

| OpenAI | Mergado |
| --- | --- |
| item_id | ITEM_ID |
| title | NAME_EXACT |
| description | DESCRIPTION + DESCRIPTION_SHORT (bez HTML) |
| url, image_url, additional_image_urls | URL, IMAGE, IMAGE_ALTERNATIVE |
| price / sale_price | PRICE_VAT / PRICE_DISCOUNT_VAT + CURRENCY |
| availability | AVAILABILITY |
| brand, condition, mpn | BRAND, CONDITION, PRODUCTNO |
| product_category, gender | PRODUCT_TYPE (dámsky → female, pánsky → male) |
| group_id, variant_dict | ITEMGROUP_ID + parameter, ktorým sa varianty líšia (Farba → color) |
| material, color, size | PARAM Materiál, Farba, Veľkosť |
| dimensions, weight | PARAM Výška/Šírka/Hĺbka (cm), Hmotnosť (kg) |
| seller_name, returns, target_countries | konštanty v `convert.py` |
