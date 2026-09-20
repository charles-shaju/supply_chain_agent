import asyncio
import os
import re
from bs4 import BeautifulSoup
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from playwright.async_api import async_playwright
from typing import List, Dict
from urllib.parse import quote_plus

FETCH_TIMEOUT_MS = int(os.getenv("SCRAPER_TIMEOUT_MS", "10000"))
FETCH_ATTEMPTS = int(os.getenv("SCRAPER_ATTEMPTS", "1"))
FETCH_SETTLE_MS = int(os.getenv("SCRAPER_SETTLE_MS", "200"))
SCRAPER_CONCURRENCY = max(1, int(os.getenv("SCRAPER_CONCURRENCY", "1")))
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


class BrowserSession:
    """Own one Chromium process and close every request resource deterministically."""

    def __init__(self, max_concurrency: int = SCRAPER_CONCURRENCY):
        self.max_concurrency = max(1, max_concurrency)
        self._semaphore = asyncio.Semaphore(self.max_concurrency)
        self._playwright = None
        self.browser = None

    async def __aenter__(self):
        self._playwright = await async_playwright().start()
        try:
            self.browser = await self._playwright.chromium.launch(headless=True)
        except Exception:
            await self._playwright.stop()
            self._playwright = None
            raise
        return self

    async def __aexit__(self, exc_type, exc, tb):
        try:
            if self.browser is not None:
                await self.browser.close()
        finally:
            self.browser = None
            if self._playwright is not None:
                await self._playwright.stop()
                self._playwright = None

    async def fetch_page_html(self, url: str, attempts: int = FETCH_ATTEMPTS) -> str:
        if self.browser is None:
            raise RuntimeError("BrowserSession must be used as an async context manager")

        async with self._semaphore:
            context = None
            page = None

            async def handle_route(route):
                if route.request.resource_type in {"image", "font", "media"}:
                    await route.abort()
                else:
                    await route.continue_()

            try:
                context = await self.browser.new_context(user_agent=DEFAULT_USER_AGENT)
                page = await context.new_page()
                await page.route("**/*", handle_route)
                for attempt in range(1, attempts + 1):
                    try:
                        await page.goto(
                            url,
                            wait_until="domcontentloaded",
                            timeout=FETCH_TIMEOUT_MS,
                        )
                        await page.wait_for_timeout(FETCH_SETTLE_MS)
                        return await page.content()
                    except PlaywrightTimeoutError as exc:
                        if attempt == attempts:
                            try:
                                html = await page.content()
                                if html and len(html) > 500:
                                    print(
                                        f"Timeout loading {url}; using partial page content"
                                    )
                                    return html
                            except Exception:
                                pass
                            print(f"Timeout loading {url} after {attempts} attempts: {exc}")
                        else:
                            print(f"Retrying {url} after timeout ({attempt}/{attempts})")
            except Exception as exc:
                print(f"Error fetching {url}: {exc}")
            finally:
                try:
                    if page is not None:
                        await page.close()
                finally:
                    if context is not None:
                        await context.close()
            return ""


async def fetch_page_html(
    url: str,
    attempts: int = FETCH_ATTEMPTS,
    session: BrowserSession | None = None,
) -> str:
    """Fetch HTML, optionally using a browser shared by an analysis/job."""
    if session is not None:
        return await session.fetch_page_html(url, attempts)
    async with BrowserSession() as owned_session:
        return await owned_session.fetch_page_html(url, attempts)

# ---------------- ROBU SCRAPER ---------------- #

def parse_robu_results(html: str, search_query: str) -> List[Dict]:
    soup = BeautifulSoup(html, "html.parser")
    products = []
    items = soup.select(".product-block")
    
    for item in items[:10]:
        title_elem = item.select_one(".product-title, .product-details h3, .product-details a")
        price_elem = item.select_one(".price, .woocommerce-Price-amount")
        link_elem = item.select_one("a") 
        
        out_of_stock_badge = item.select_one(".out-of-stock")
        title = title_elem.text.strip() if title_elem else "Unknown Title"
        price = price_elem.text.strip() if price_elem else "0"
        
        link = link_elem["href"] if link_elem and link_elem.has_attr("href") else ""
        if link.startswith("/"):
            link = f"https://robu.in{link}"
            
        # Search cards do not consistently render an add-to-cart control.
        # Treat an explicit out-of-stock badge as authoritative; otherwise
        # leave the priced result eligible for downstream selection.
        in_stock = not bool(out_of_stock_badge)

        products.append({
            "vendor": "robu",
            "search_query": search_query,
            "title": title,
            "raw_price": price,
            "url": link,
            "in_stock": in_stock
        })
        
    return products

async def scrape_robu(search_query: str, *, session: BrowserSession | None = None) -> List[Dict]:
    formatted_query = quote_plus(search_query)
    url = f"https://robu.in/?s={formatted_query}&post_type=product"
    print(f"Scraping Robu.in for: {search_query}")
    html = await fetch_page_html(url, session=session)
    return parse_robu_results(html, search_query) if html else []

# ---------------- ROBOCRAZE SCRAPER ---------------- #
def parse_robocraze_results(html: str, search_query: str) -> List[Dict]:
    soup = BeautifulSoup(html, "html.parser")
    products = []
    
    items = soup.select(
        ".product-item, .product-card, .card-wrapper, .grid__item, "
        "div[class*='product-grid']"
    )
    if not items:
        items = [a.find_parent("div") for a in soup.find_all("a", href=True) if "/products/" in a["href"]]

    seen_urls = set()
    query_terms = set(search_query.lower().split())

    for item in items:
        # Only grab the most relevant item to prevent excessive API requests.
        if len(products) >= 1 or not item:
            continue

        link_elem = item.select_one("a[href*='/products/']")
        link = link_elem["href"] if link_elem and link_elem.has_attr("href") else ""
        if link.startswith("/"):
            link = f"https://robocraze.com{link}"
            
        if not link or link in seen_urls:
            continue
        seen_urls.add(link)

        title_elem = item.select_one(
            ".card-title, .product-card__title, .card__heading, "
            ".full-unstyled-link, h3, h2"
        )
        title = title_elem.text.strip() if title_elem else (link_elem.text.strip() if link_elem else "")
        if not title:
            slug = link.split("/products/")[-1].split("?")[0].replace("-", " ").title()
            title = slug

        # Relevance check: Ensure title shares at least one keyword with the search query
        title_words = set(title.lower().split())
        if not query_terms.intersection(title_words):
            continue  # Skip irrelevant recommended items

        price_elem = item.select_one(
            ".price-item--sale, .price-item--regular, .price__last, "
            ".price, .money"
        )
        raw_text = price_elem.text if price_elem else item.text
        price_lines = [line.strip() for line in raw_text.splitlines() if line.strip() and ("rs" in line.lower() or "₹" in line)]
        price = price_lines[0] if price_lines else "0"

        sold_out = "sold out" in item.text.lower() or "out of stock" in item.text.lower()

        products.append({
            "vendor": "robocraze",
            "search_query": search_query,
            "title": title,
            "raw_price": price,
            "url": link,
            "in_stock": not sold_out
        })
        
    return products
async def scrape_robocraze(search_query: str, *, session: BrowserSession | None = None) -> List[Dict]:
    formatted_query = quote_plus(search_query)
    url = f"https://robocraze.com/search?q={formatted_query}"
    print(f"Scraping Robocraze for: {search_query}")
    html = await fetch_page_html(url, session=session)
    return parse_robocraze_results(html, search_query) if html else []


def _product_record(
    vendor: str,
    search_query: str,
    title: str,
    raw_price: str,
    url: str,
    in_stock: bool = True,
) -> Dict:
    return {
        "vendor": vendor,
        "search_query": search_query,
        "title": title.strip(),
        "raw_price": raw_price.strip() or "0",
        "url": url,
        "in_stock": in_stock,
    }


def parse_etstore_results(html: str, search_query: str) -> List[Dict]:
    soup = BeautifulSoup(html, "html.parser")
    products = []
    seen_urls = set()
    tokenize = lambda value: set(re.findall(r"[a-z]+|\d+", value.lower()))
    query_terms = tokenize(search_query)

    for link_elem in soup.select("a[href*='/products/']"):
        title = link_elem.get_text(" ", strip=True)
        if not title or not query_terms.intersection(tokenize(title)):
            continue
        url = link_elem.get("href", "")
        if url.startswith("/"):
            url = f"https://www.etstore.in{url}"
        if url in seen_urls:
            continue
        seen_urls.add(url)

        card = link_elem
        price_elem = None
        for _ in range(8):
            if card.parent is None:
                break
            card = card.parent
            price_elem = card.select_one(
                ".price-item--sale, .price-item--regular, .price__last, "
                ".price, .money"
            )
            if price_elem:
                break
        products.append(
            _product_record(
                "etstore",
                search_query,
                title,
                price_elem.get_text(" ", strip=True) if price_elem else "0",
                url,
                "sold out" not in card.get_text(" ", strip=True).lower(),
            )
        )
        if len(products) >= 10:
            break
    return products


async def scrape_etstore(search_query: str, *, session: BrowserSession | None = None) -> List[Dict]:
    url = f"https://www.etstore.in/search?q={quote_plus(search_query)}"
    print(f"Scraping ET Store for: {search_query}")
    html = await fetch_page_html(url, session=session)
    return parse_etstore_results(html, search_query) if html else []


def parse_amazon_results(html: str, search_query: str) -> List[Dict]:
    soup = BeautifulSoup(html, "html.parser")
    products = []
    items = soup.select(
        '[data-component-type="s-search-result"], div[data-asin]'
    )
    for item in items[:10]:
        title_elem = item.select_one("h2 a span, h2 span")
        link_elem = item.select_one(
            "h2 a, a[href*='/dp/'], a[href*='/gp/product/']"
        )
        price_elem = item.select_one(".a-price")
        if not title_elem:
            continue
        asin = item.get("data-asin", "")
        url = f"https://www.amazon.in/dp/{asin}" if asin else ""
        if not url and link_elem:
            url = link_elem.get("href", "")
        if url.startswith("/"):
            url = f"https://www.amazon.in{url}"
        availability = item.select_one(
            "#availability, .a-color-price, .a-color-state"
        )
        availability_text = (
            availability.get_text(" ", strip=True).lower()
            if availability
            else ""
        )
        explicitly_unavailable = any(
            phrase in availability_text
            for phrase in (
                "currently unavailable",
                "out of stock",
                "temporarily out of stock",
                "not available",
            )
        )
        products.append(
            _product_record(
                "amazon",
                search_query,
                title_elem.get_text(" ", strip=True),
                price_elem.get_text(" ", strip=True) if price_elem else "0",
                url,
                not explicitly_unavailable,
            )
        )
    return products


async def scrape_amazon(search_query: str, *, session: BrowserSession | None = None) -> List[Dict]:
    url = f"https://www.amazon.in/s?k={quote_plus(search_query)}"
    print(f"Scraping Amazon.in for: {search_query}")
    html = await fetch_page_html(url, session=session)
    return parse_amazon_results(html, search_query) if html else []

def parse_flyrobo_results(html: str, search_query: str) -> List[Dict]:
    soup = BeautifulSoup(html, "html.parser")
    products = []
    for card in soup.select(".product-layout")[:10]:
        title_elem = card.select_one(".name a, .name")
        price_elem = card.select_one(".price-new, .price-normal, .price")
        link_elem = card.select_one("a[href]")
        if not title_elem or not link_elem:
            continue
        url = link_elem.get("href", "")
        if url.startswith("/"):
            url = f"https://www.flyrobo.in{url}"
        products.append(
            _product_record(
                "flyrobo",
                search_query,
                title_elem.get_text(" ", strip=True),
                price_elem.get_text(" ", strip=True) if price_elem else "0",
                url,
                "out of stock" not in card.get_text(" ", strip=True).lower(),
            )
        )
    return products


async def scrape_flyrobo(search_query: str, *, session: BrowserSession | None = None) -> List[Dict]:
    url = (
        "https://www.flyrobo.in/catalogsearch/result/?q="
        f"{quote_plus(search_query)}"
    )
    print(f"Scraping Flyrobo for: {search_query}")
    html = await fetch_page_html(url, session=session)
    return parse_flyrobo_results(html, search_query) if html else []


def parse_sunrom_results(html: str, search_query: str) -> List[Dict]:
    soup = BeautifulSoup(html, "html.parser")
    products = []
    query_tokens = set(re.findall(r"[a-z]+|\d+", search_query.lower()))
    query_words = {token for token in query_tokens if not token.isdigit()}
    for link_elem in soup.select("a[href^='/p/']")[:10]:
        text = link_elem.get_text(" ", strip=True)
        price_elem = link_elem.select_one(".pprice")
        title_tokens = set(re.findall(r"[a-z]+|\d+", text.lower()))
        if (
            not text
            or not price_elem
            or not query_words.intersection(title_tokens)
            or any(
                token.isdigit() and token not in title_tokens
                for token in query_tokens
            )
        ):
            continue
        url = f"https://www.sunrom.com{link_elem['href']}"
        products.append(
            _product_record(
                "sunrom",
                search_query,
                text,
                price_elem.get_text(" ", strip=True),
                url,
                "out of stock" not in text.lower(),
            )
        )
    return products


async def scrape_sunrom(search_query: str, *, session: BrowserSession | None = None) -> List[Dict]:
    url = f"https://www.sunrom.com/search/index?q={quote_plus(search_query)}"
    print(f"Scraping Sunrom for: {search_query}")
    html = await fetch_page_html(url, session=session)
    return parse_sunrom_results(html, search_query) if html else []


# ---------------- TEST RUN ---------------- #

async def main():
    robu_results = await scrape_robu("Nema 17 Stepper Motor")
    robocraze_results = await scrape_robocraze("Nema 17 Stepper Motor")
    
    all_results = robu_results + robocraze_results
    import json
    print("\n--- COMBINED RESULTS ---")
    print(json.dumps(all_results, indent=2))

if __name__ == "__main__":
    asyncio.run(main())