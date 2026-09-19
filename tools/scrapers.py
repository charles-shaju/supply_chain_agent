import asyncio
from bs4 import BeautifulSoup
from playwright.async_api import async_playwright
from typing import List, Dict
from urllib.parse import quote_plus

async def fetch_page_html(url: str) -> str:
    """Uses a headless browser to fetch HTML."""
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        )
        page = await context.new_page()
        
        try:
            # Load initial DOM structure rather than waiting for background network traffic to stop
            await page.goto(url, wait_until="domcontentloaded", timeout=15000)
            # Give dynamic scripts 2 seconds to render products
            await page.wait_for_timeout(2000)
            html = await page.content()
            return html
        except Exception as e:
            print(f"Error fetching {url}: {e}")
            return ""
        finally:
            await browser.close()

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

async def scrape_robu(search_query: str) -> List[Dict]:
    formatted_query = quote_plus(search_query)
    url = f"https://robu.in/?s={formatted_query}&post_type=product"
    print(f"Scraping Robu.in for: {search_query}")
    html = await fetch_page_html(url)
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
async def scrape_robocraze(search_query: str) -> List[Dict]:
    formatted_query = quote_plus(search_query)
    url = f"https://robocraze.com/search?q={formatted_query}"
    print(f"Scraping Robocraze for: {search_query}")
    html = await fetch_page_html(url)
    return parse_robocraze_results(html, search_query) if html else []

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