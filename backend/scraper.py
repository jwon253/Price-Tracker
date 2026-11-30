import json
import re
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}


def scrape_product(url):
    """Dispatch to a store-specific scraper based on the URL's domain.

    Each store renders and structures its product data differently (some
    embed schema.org JSON-LD, others are JS-rendered SPAs backed by a
    GraphQL API), so each gets its own dedicated scraper rather than one
    generalized parser trying to handle every shape.
    """
    domain = store_domain(url)
    store = STORES_BY_DOMAIN.get(domain)
    if store is None:
        raise ValueError(f"No scraper available for '{domain}'")
    return store["scraper"](url)


def store_domain(url):
    return urlparse(url).netloc.lower().removeprefix("www.")


def parse_price(value):
    """Prices arrive as strings or numbers depending on the store."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def extract_image_url(image):
    """JSON-LD "image" can be a URL string, a list of URL strings, an
    ImageObject dict, or a list of those — normalize to a single URL."""
    if isinstance(image, list):
        image = image[0] if image else None
    if isinstance(image, dict):
        return image.get("url")
    if isinstance(image, str):
        return image
    return None


# ---------- PB Tech ----------

PBTECH_AVAILABILITY_TO_STOCK_STATUS = {
    "https://schema.org/InStock": "in_stock",
    "http://schema.org/InStock": "in_stock",
    "https://schema.org/LimitedAvailability": "low_stock",
    "http://schema.org/LimitedAvailability": "low_stock",
    "https://schema.org/OutOfStock": "out_of_stock",
    "http://schema.org/OutOfStock": "out_of_stock",
    "https://schema.org/Discontinued": "out_of_stock",
    "http://schema.org/Discontinued": "out_of_stock",
}


def scrape_pbtech(url):
    """PB Tech pages embed their product details as schema.org JSON-LD."""
    response = requests.get(url, headers=HEADERS)
    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")

    product = None
    for script in soup.find_all("script", {"type": "application/ld+json"}):
        try:
            data = json.loads(script.string)
        except (TypeError, ValueError):
            continue
        entries = data if isinstance(data, list) else [data]
        for entry in entries:
            if entry.get("@type") == "Product":
                product = entry
                break
        if product is not None:
            break

    if product is None:
        raise ValueError(f"No Product JSON-LD found at {url}")

    offers = product.get("offers")
    if isinstance(offers, list):
        offers = offers[0] if offers else None

    seller = offers.get("seller") if offers else None
    store = seller.get("name") if isinstance(seller, dict) else None

    availability = offers.get("availability") if offers else None
    stock_status = PBTECH_AVAILABILITY_TO_STOCK_STATUS.get(availability, "unknown")

    # PB Tech shows discounts two ways:
    # - "Special price": the JSON-LD price is the sale price, and the price
    #   label reads "Normally $976.35".
    # - "With promo code": the JSON-LD price is the normal price, and the
    #   label shows the lower promo-code price.
    listed_price = parse_price(offers.get("price") if offers else None)
    promo_price, normal_price = extract_pbtech_label_prices(soup)
    price = promo_price if promo_price is not None else listed_price
    regular_price = normal_price if normal_price is not None else listed_price

    return {
        "name": product.get("name"),
        "store": store,
        "price": price,
        "regular_price": regular_price,
        "stock_status": stock_status,
        "image_url": extract_image_url(product.get("image")),
    }


def extract_pbtech_label_prices(soup):
    """Read the GST-inclusive prices from PB Tech's price label (the "ginc"
    part; "gex" is the price without GST). Returns (promo_price, normal_price),
    either of which is None when the page doesn't show it:
    - promo_price: the "With promo code $239.00" amount. Without a promo,
      the banner just reads "PB Tech price" with no amount.
    - normal_price: the "Normally $976.35" amount shown on special prices."""
    promo_price = normal_price = None
    for label in soup.find_all("div", class_="item-price-label"):
        ginc = label.find("div", class_="ginc")
        if ginc is None:
            continue
        if promo_price is None:
            amount = ginc.find("span", class_="fw-semibold")
            if amount is not None:
                promo_price = parse_price(amount.get_text(strip=True).replace("$", "").replace(",", ""))
        if normal_price is None:
            rrp = ginc.find("span", class_="rrp_price")
            if rrp is not None:
                normal_price = parse_price(rrp.get_text(strip=True).replace("$", "").replace(",", ""))
    return promo_price, normal_price


# ---------- Connor ----------

CONNOR_GRAPHQL_URL = "https://mcprod2.connor.com.au/graphql"

# Connor's site is a JS-rendered SPA with no server-rendered product data,
# so instead of a headless browser we call the Magento GraphQL API it uses
# internally. Store code is derived from the locale segment of the URL
# (e.g. /nz/... -> "cr_nz"); add more locales here as they're confirmed.
CONNOR_LOCALE_STORE_CODES = {
    "nz": "cr_nz",
}

CONNOR_STOCK_STATUS = {
    "IN_STOCK": "in_stock",
    "OUT_OF_STOCK": "out_of_stock",
}

CONNOR_PRODUCT_QUERY = """
query GetProduct($urlKey: String!) {
    products(filter: { url_key: { eq: $urlKey } }) {
        items {
            name
            stock_status
            small_image { url }
            price_range {
                minimum_price {
                    final_price { value }
                    regular_price { value }
                }
            }
        }
    }
}
"""


def scrape_connor(url):
    """Connor renders product pages client-side with no server-rendered
    data, so this queries the Magento GraphQL API the storefront itself
    calls, instead of scraping HTML."""
    path_parts = [part for part in urlparse(url).path.split("/") if part]
    if len(path_parts) < 2:
        raise ValueError(f"Could not parse a product URL from {url}")

    locale, url_key = path_parts[0], path_parts[-1]
    store_code = CONNOR_LOCALE_STORE_CODES.get(locale)
    if store_code is None:
        raise ValueError(f"Unsupported Connor locale '{locale}' in {url}")

    response = requests.post(
        CONNOR_GRAPHQL_URL,
        json={"query": CONNOR_PRODUCT_QUERY, "variables": {"urlKey": url_key}},
        headers={"Content-Type": "application/json", "Store": store_code},
        timeout=20,
    )
    response.raise_for_status()

    items = response.json().get("data", {}).get("products", {}).get("items") or []
    if not items:
        raise ValueError(f"No product found for {url}")

    product = items[0]
    minimum_price = product.get("price_range", {}).get("minimum_price", {})
    price = (minimum_price.get("final_price") or {}).get("value")
    regular_price = (minimum_price.get("regular_price") or {}).get("value")

    return {
        "name": product.get("name"),
        "store": "Connor",
        "price": price,
        "regular_price": parse_price(regular_price),
        "stock_status": CONNOR_STOCK_STATUS.get(product.get("stock_status"), "unknown"),
        "image_url": product.get("small_image", {}).get("url"),
    }


# ---------- Foot Locker ----------

FOOTLOCKER_AVAILABILITY_TO_STOCK_STATUS = {
    "https://schema.org/InStock": "in_stock",
    "http://schema.org/InStock": "in_stock",
    "https://schema.org/LimitedAvailability": "low_stock",
    "http://schema.org/LimitedAvailability": "low_stock",
    "https://schema.org/OutOfStock": "out_of_stock",
    "http://schema.org/OutOfStock": "out_of_stock",
    "https://schema.org/Discontinued": "out_of_stock",
    "http://schema.org/Discontinued": "out_of_stock",
}


def scrape_footlocker(url):
    """Foot Locker embeds a schema.org ProductGroup (not a plain Product)
    with one "offers"-bearing variant per colour in hasVariant. The URL
    always points at one specific variant, identified by its sku, so we
    have to pick that variant out rather than reading a single top-level
    offer like a normal Product page."""
    response = requests.get(url, headers=HEADERS)
    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")

    product_group = None
    for script in soup.find_all("script", {"type": "application/ld+json"}):
        try:
            data = json.loads(script.string)
        except (TypeError, ValueError):
            continue
        if isinstance(data, dict) and data.get("@type") == "ProductGroup":
            product_group = data
            break

    if product_group is None:
        raise ValueError(f"No ProductGroup JSON-LD found at {url}")

    variants = product_group.get("hasVariant") or []
    target_sku = product_group.get("sku")
    variant = next((v for v in variants if v.get("sku") == target_sku), None)
    if variant is None:
        variant = variants[0] if variants else None
    if variant is None:
        raise ValueError(f"No product variant found at {url}")

    offers = variant.get("offers")
    seller = offers.get("seller") if offers else None
    store = seller.get("name") if isinstance(seller, dict) else "Foot Locker"

    availability = offers.get("availability") if offers else None
    stock_status = FOOTLOCKER_AVAILABILITY_TO_STOCK_STATUS.get(availability, "unknown")

    name = product_group.get("name")
    if variant.get("color"):
        name = f"{name} ({variant['color']})"

    return {
        "name": name,
        "store": store,
        "price": offers.get("price") if offers else None,
        "regular_price": None,  # not exposed in Foot Locker's JSON-LD
        "stock_status": stock_status,
        "image_url": extract_image_url(variant.get("image") or product_group.get("image")),
    }


# ---------- Computer Lounge ----------

COMPUTERLOUNGE_AVAILABILITY_TO_STOCK_STATUS = {
    "https://schema.org/InStock": "in_stock",
    "http://schema.org/InStock": "in_stock",
    "https://schema.org/LimitedAvailability": "low_stock",
    "http://schema.org/LimitedAvailability": "low_stock",
    "https://schema.org/OutOfStock": "out_of_stock",
    "http://schema.org/OutOfStock": "out_of_stock",
    "https://schema.org/Discontinued": "out_of_stock",
    "http://schema.org/Discontinued": "out_of_stock",
}


def scrape_computerlounge(url):
    """Computer Lounge (Shopify) embeds schema.org Product JSON-LD, but
    unlike PB Tech's single offer, Shopify lists "offers" as an array (one
    per variant) — the first entry matches the base product URL."""
    response = requests.get(url, headers=HEADERS)
    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")

    product = None
    for script in soup.find_all("script", {"type": "application/ld+json"}):
        try:
            data = json.loads(script.string)
        except (TypeError, ValueError):
            continue
        if isinstance(data, dict) and data.get("@type") == "Product":
            product = data
            break

    if product is None:
        raise ValueError(f"No Product JSON-LD found at {url}")

    offers = product.get("offers")
    if isinstance(offers, list):
        offers = offers[0] if offers else None

    seller = offers.get("seller") if offers else None
    store = seller.get("name") if isinstance(seller, dict) else "Computer Lounge"

    availability = offers.get("availability") if offers else None
    stock_status = COMPUTERLOUNGE_AVAILABILITY_TO_STOCK_STATUS.get(availability, "unknown")

    return {
        "name": product.get("name"),
        "store": store,
        "price": offers.get("price") if offers else None,
        "regular_price": None,  # Shopify's JSON-LD has no compare-at price
        "stock_status": stock_status,
        "image_url": extract_image_url(product.get("image")),
    }


# ---------- Briscoes ----------

# Standard schema.org availability values, shared by Briscoes and ExtremePC.
SCHEMA_AVAILABILITY_TO_STOCK_STATUS = {
    "https://schema.org/InStock": "in_stock",
    "http://schema.org/InStock": "in_stock",
    "https://schema.org/LimitedAvailability": "low_stock",
    "http://schema.org/LimitedAvailability": "low_stock",
    "https://schema.org/OutOfStock": "out_of_stock",
    "http://schema.org/OutOfStock": "out_of_stock",
    "https://schema.org/Discontinued": "out_of_stock",
    "http://schema.org/Discontinued": "out_of_stock",
}


def scrape_briscoes(url):
    """Briscoes (Magento PWA) embeds schema.org Product JSON-LD. Its
    offers.price is the current selling price including any sale; the
    pre-sale price sits separately in offers.priceSpecification as a
    ListPrice. Club (member) prices aren't included."""
    response = requests.get(url, headers=HEADERS, timeout=20)
    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")

    product = None
    for script in soup.find_all("script", {"type": "application/ld+json"}):
        try:
            data = json.loads(script.string)
        except (TypeError, ValueError):
            continue
        if isinstance(data, dict) and data.get("@type") == "Product":
            product = data
            break

    if product is None:
        raise ValueError(f"No Product JSON-LD found at {url}")

    offers = product.get("offers")
    if isinstance(offers, list):
        offers = offers[0] if offers else None

    seller = offers.get("seller") if offers else None
    store = seller.get("name") if isinstance(seller, dict) else "Briscoes"

    availability = offers.get("availability") if offers else None
    stock_status = SCHEMA_AVAILABILITY_TO_STOCK_STATUS.get(availability, "unknown")

    price = offers.get("price") if offers else None
    # On sale, the pre-sale price is given as a ListPrice; when there's no
    # ListPrice the selling price is the regular price.
    list_price = None
    specs = offers.get("priceSpecification") if offers else None
    for spec in specs if isinstance(specs, list) else [specs]:
        if isinstance(spec, dict) and str(spec.get("priceType", "")).endswith("ListPrice"):
            list_price = parse_price(spec.get("price"))
            break

    return {
        "name": product.get("name"),
        "store": store or "Briscoes",
        "price": price,
        "regular_price": list_price if list_price is not None else parse_price(price),
        "stock_status": stock_status,
        "image_url": extract_image_url(product.get("image")),
    }


# ---------- ExtremePC ----------

def scrape_extremepc(url):
    """ExtremePC (BigCommerce) embeds schema.org Product JSON-LD whose
    offers.price is the current selling price including any sale. The page
    has two Product blocks for the same item and also lists related
    products' prices in the HTML, so read only the first Product JSON-LD.
    No seller name is included, so the store name is fixed."""
    response = requests.get(url, headers=HEADERS, timeout=20)
    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")

    product = None
    for script in soup.find_all("script", {"type": "application/ld+json"}):
        try:
            data = json.loads(script.string)
        except (TypeError, ValueError):
            continue
        if isinstance(data, dict) and data.get("@type") == "Product":
            product = data
            break

    if product is None:
        raise ValueError(f"No Product JSON-LD found at {url}")

    offers = product.get("offers")
    if isinstance(offers, list):
        offers = offers[0] if offers else None

    availability = offers.get("availability") if offers else None
    price = offers.get("price") if offers else None

    # The JSON-LD has only the selling price. BigCommerce's page data (one
    # object for the main product) also carries the pre-sale price.
    match = re.search(r'"non_sale_price_with_tax"\s*:\s*\{[^}]*"value"\s*:\s*([\d.]+)', response.text)
    regular_price = parse_price(match.group(1)) if match else parse_price(price)

    return {
        "name": product.get("name"),
        "store": "ExtremePC",
        "price": price,
        "regular_price": regular_price,
        "stock_status": SCHEMA_AVAILABILITY_TO_STOCK_STATUS.get(availability, "unknown"),
        "image_url": extract_image_url(product.get("image")),
    }


# ---------- Supported stores ----------

# Single source of truth for which stores can be scraped: scrape_product()
# dispatches on "domain", and the /api/stores endpoint lists these.
STORES = [
    {"name": "PB Tech", "domain": "pbtech.co.nz", "url": "https://www.pbtech.co.nz", "scraper": scrape_pbtech},
    {"name": "Computer Lounge", "domain": "computerlounge.co.nz", "url": "https://www.computerlounge.co.nz", "scraper": scrape_computerlounge},
    {"name": "Foot Locker", "domain": "footlocker.co.nz", "url": "https://www.footlocker.co.nz", "scraper": scrape_footlocker},
    {"name": "Connor", "domain": "connor.com.au", "url": "https://www.connor.com.au/nz", "scraper": scrape_connor},
    {"name": "Briscoes", "domain": "briscoes.co.nz", "url": "https://www.briscoes.co.nz", "scraper": scrape_briscoes},
    {"name": "ExtremePC", "domain": "extremepc.co.nz", "url": "https://extremepc.co.nz", "scraper": scrape_extremepc},
]

STORES_BY_DOMAIN = {store["domain"]: store for store in STORES}


if __name__ == "__main__":
    import sys

    url = sys.argv[1] if len(sys.argv) > 1 else (
        "https://www.pbtech.co.nz/product/AUDROD0010/RODE-NT-USB-Mini-USB-Microphone-35mm-Headphone-Mon"
    )
    print(scrape_product(url))
