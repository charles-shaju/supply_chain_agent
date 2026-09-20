# Component Sourcing Agent

A Flask web application that reads a bill of materials (BOM), searches supported electronics vendors, compares component-only purchase costs, and presents the results in an interactive dashboard.

## Hosted application

Use the deployed application here:

**https://supply-chain-agent-mmf3.onrender.com/**

Upload a CSV or Excel BOM, wait for the live analysis to finish, review the selected products and alternatives, and download the results as an Excel file.

## Features

- CSV, XLS, and XLSX BOM uploads.
- Flexible column-name matching for common BOM formats.
- Live product searches across:
  - Robu.in
  - Robocraze
  - ET Store
  - Amazon India
  - Flyrobo
  - Sunrom
- Groq-powered product normalization and specification matching.
- Deterministic safeguards for common mismatches such as:
  - Breakout boards when the requested item is an ESP32.
  - Heat sinks when the requested item is a motor driver.
  - Wrong numeric variants, sizes, or model numbers.
- Pack-aware purchase calculations.
- Shipping costs excluded from all totals.
- High-confidence vendor selection based on purchase cost.
- Expandable vendor alternatives.
- Manual confirmation for specification-review items.
- Out-of-stock highlighting.
- Progress updates after each BOM item is processed.
- Excel export of the dashboard results.
- Upload size, BOM row, concurrency, and result-expiration limits.

## BOM format

The file must contain:

1. A part/item/name/product/part-number column.
2. A quantity/qty column.

Optional columns include specifications, description, price, rate, and amount. Existing price or amount values are accepted as BOM information but are not used as authoritative vendor prices.

Example:

| Items | Qty | Specifications | Rate | Amount |
|---|---:|---|---:|---:|
| NEMA 17 Stepper Motor | 2 | 1.5A, 42mm |  |  |
| 512GB NVMe SSD | 1 | M.2 PCIe Gen3 |  |  |
| Watertight Enclosure | 3 | IP65 |  |  |

Common accepted headers include:

| Purpose | Examples |
|---|---|
| Part | `Part`, `Part Name`, `PartNumber`, `Items`, `Name`, `Product`, `SKU` |
| Quantity | `Quantity`, `Qty`, `QTY`, `Q`, `RequiredQty`, `Count`, `Nos` |
| Specifications | `Spec`, `Specs`, `Specifications`, `Description`, `Details` |
| Price information | `Price`, `Rate`, `Amount`, `Cost` |

Headers are matched case-insensitively. Spaces, underscores, hyphens, and camelCase differences are ignored.

## Result calculations

For every usable match, the dashboard displays:

- Part number
- Matched product description
- Required quantity
- Vendor
- Effective unit price
- Total purchase price
- Availability status
- Confidence
- Clickable purchase link

Shipping, taxes, and checkout charges are intentionally excluded.

For a product sold in packs, the application calculates the number of packs required. For example, if the BOM requires 10 pieces and a vendor sells a pack of 20 for ₹403:

```text
Packs required: 1
Purchase total: ₹403
Effective unit price: ₹40.30
```

The vendor page should always be checked before placing an order because prices and stock can change.

## Local setup

### Requirements

- Python 3.10 or newer.
- Chromium dependencies supported by Playwright.
- A Groq API key.

### Install

```bash
git clone https://github.com/charles-shaju/supply_chain_agent.git
cd supply_chain_agent

python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
PLAYWRIGHT_BROWSERS_PATH=0 python -m playwright install chromium
```

On Windows, activate the environment with:

```powershell
venv\Scripts\activate
```

### Environment variables

Create a `.env` file locally:

```env
GROQ_API_KEY=your_groq_api_key
GROQ_MODEL=openai/gpt-oss-120b
```

Use [.env.example](./.env.example) as a template. Never commit `.env` or an API key to Git.

Optional settings:

```env
MAX_UPLOAD_BYTES=10485760
MAX_BOM_ROWS=1000
JOB_TTL_SECONDS=3600
RESULT_TTL_SECONDS=3600
MAX_CONCURRENT_JOBS=1
SCRAPER_TIMEOUT_MS=10000
SCRAPER_ATTEMPTS=1
SCRAPER_SETTLE_MS=200
SCRAPER_CONCURRENCY=1
```

The scraper defaults are tuned to finish faster on hosted instances. Increase
`SCRAPER_TIMEOUT_MS` or set `SCRAPER_ATTEMPTS=2` if a vendor frequently needs
more time and occasional missed results are preferable to faster completion.

On the 512 MB Render tier, vendor searches are intentionally processed one at
a time to keep peak Chromium memory usage bounded. This is slower than running
all vendors concurrently, but prevents the service from being killed by the
platform's memory limit.

Each analysis reuses one Chromium browser and creates a short-lived context and
page for each vendor request. `SCRAPER_CONCURRENCY=1` is the memory-safe
default; increase it only when the host has enough memory for concurrent
Playwright pages.

### Run locally

```bash
venv/bin/python -m flask --app app run
```

Open:

```text
http://127.0.0.1:5000
```

For a production-style local run:

```bash
venv/bin/gunicorn --workers 1 --threads 1 --timeout 180 app:app
```

## Deploying to Render

The repository includes [render.yaml](./render.yaml) for Render Blueprint deployment.

1. Push the repository to GitHub.
2. In Render, select **New +** → **Blueprint**.
3. Select this repository.
4. Leave **Root Directory** empty when `app.py` and `requirements.txt` are at the repository top level.
5. Add `GROQ_API_KEY` as a secret environment variable.
6. Deploy.

The deployment installs Chromium into the same Python environment used by the
application. Render's Python runtime supplies the system libraries needed by
the browser, so the build does not use Playwright's `--with-deps` option.

The build is defined in [render-build.sh](./render-build.sh):

```bash
python -m pip install -r requirements.txt
PLAYWRIGHT_BROWSERS_PATH=0 python -m playwright install chromium
```

The service starts with:

```bash
gunicorn --workers 1 --threads 1 --timeout 180 app:app
```

Render health checks use `/`. The `/analyze` endpoint is intentionally
`POST`-only because it expects an uploaded BOM file; opening `/analyze`
directly with a browser or `GET` request returns HTTP 405 by design.

`PLAYWRIGHT_BROWSERS_PATH=0` is intentional. It prevents a mismatch between
the browser installed during the Render build and the browser path used by the
runtime virtual environment.

The single-worker setting is intentional because the current job and result stores are in memory:

```python
JOBS = {}
RESULTS_CACHE = {}
```

Jobs and results can disappear when the service restarts or when their expiration time is reached. A production multi-user deployment should replace these dictionaries with Redis and persistent database storage.

## Project structure

```text
app.py                 Flask routes, background jobs, dashboard, Excel download
main.py                BOM loading, candidate filtering, scraping orchestration
schemas.py             Pydantic models for BOMs, quotes, and optimization plans
nodes/normalizer.py    Groq normalization and deterministic fallback matching
nodes/optimizer.py     Vendor selection, alternatives, pack-aware totals
nodes/exporter.py      Command-line Excel export support
tools/scrapers.py      Vendor browser scrapers and HTML parsers
templates/index.html   Web interface
static/styles.css      Dashboard styling
tests/                 Focused application tests
render.yaml            Render deployment configuration
```

## Testing

Run the focused tests with:

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 venv/bin/python -m pytest -q
```

The tests cover BOM parsing, quantity validation, pack-aware totals, alternative selection, review confirmation, and Excel export.

## Operational limitations

- Vendor websites can change their HTML or block automated requests.
- Amazon and other stores may intermittently return incomplete results.
- Prices and stock availability are live and can change after analysis.
- Playwright browser sessions require more memory than a simple API service.
- The current in-memory job/result storage is intended for a small single-worker deployment.
- Do not use the result as a substitute for checking the vendor product page before purchase.

## Security and privacy

- Keep `GROQ_API_KEY` in environment variables or the hosting provider's secret manager.
- Do not commit `.env`, credentials, uploaded BOMs, or generated reports.
- Uploaded BOMs may contain proprietary procurement information.
- Before operating this as a public service, add authentication, rate limiting, persistent storage, and a documented data-retention policy.

## License

No license has been specified yet. Add a license file before distributing or accepting external contributions.
