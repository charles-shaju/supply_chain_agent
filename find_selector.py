from bs4 import BeautifulSoup
from collections import Counter

# Load the HTML Playwright just saved
with open("robu_debug.html", "r", encoding="utf-8") as f:
    soup = BeautifulSoup(f, "html.parser")

# Find all anchor tags that link to a product page
links = soup.find_all('a', href=True)
product_links = [link for link in links if '/product/' in link['href']]

print(f"Found {len(product_links)} product links on the page.")

# Trace upwards from the links to find the wrapper 'div' class
classes = []
for link in product_links:
    parent = link.parent
    for _ in range(4): # Check the 4 closest parent containers
        if parent and parent.name != 'html':
            if parent.get('class'):
                classes.extend(parent.get('class'))
            parent = parent.parent

print("\nMost common CSS classes wrapping these products:")
for cls, count in Counter(classes).most_common(10):
    print(f".{cls} ({count} occurrences)")