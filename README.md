# Price-Tracker

A self-hosted price tracker for one user. Add a product URL and it records the price and stock status. A daily job re-checks every product, and the dashboard charts each product's price history. Products you've already bought can be moved to Past Products, where they're checked weekly instead.

**Supported stores:** PB Tech, Computer Lounge, Foot Locker (NZ), Connor (NZ), Briscoes, ExtremePC

Built with Flask, SQLite and a plain HTML/JS frontend.

## Features

- **Dashboard:** products checked daily, shown as a grid (up to 4 columns) or a list. Phones get compact one-column layouts
- **Past Products:** products you've bought, checked weekly. When the dashboard is empty, they're shown there instead
- **Organising:** pin products to the top, drag to reorder, and sort products into named groups
- **Refresh now:** check one product's price, or every product on a page, without waiting for the daily job
- **Price chart:** each product's price history, with a line for when you bought it and what you paid
- **Sale indicator:** discounted prices show the regular price and the percentage off
- **Public view:** logged-out visitors get a read-only dashboard. Hide individual products from them, and use **Visitor view** to check what they see
- **CSV export and import** of the full price history

## Project layout

```
backend/
  app.py               Flask app: serves the dashboard and the JSON API
  auth.py              Single-user login (Flask-Login)
  models.py            SQLite schema and helpers (price_tracker.db)
  scraper.py           Store-specific scrapers
  daily_scrape.py      Re-scrapes every tracked product (run by cron)
  generate_password.py Creates the password hash for .env
  deploy/              systemd service and crontab examples
docs/
  API.md               API reference
prototype/
  dashboard.html       The frontend: plain HTML, CSS and JS, no build step
```

## Setup

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r backend/requirements.txt
cp backend/.env.example backend/.env
```

Fill in `backend/.env`:

- `AUTH_PASSWORD_HASH`: run `python backend/generate_password.py`
- `SECRET_KEY`: run `python -c "import secrets; print(secrets.token_hex(32))"`

## Run

```bash
cd backend
python app.py
```

Open http://127.0.0.1:5000. The database is created on first run.

## Deploy

The files in `backend/deploy/` assume the repo is at `/home/jay/Price-Tracker`. Change the paths and user to match your server.

**Web app (systemd + gunicorn):**

```bash
pip install gunicorn
sudo cp backend/deploy/price-tracker.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now price-tracker
```

gunicorn listens on `127.0.0.1:5000`, so it isn't reachable from other devices on its own.

**Making it public (Tailscale Funnel):**

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
sudo tailscale funnel --bg 5000
echo "BEHIND_PROXY=true" >> backend/.env
sudo systemctl restart price-tracker
```

`BEHIND_PROXY=true` makes the login cookie HTTPS-only and gives each visitor their own login limit. Use it with any HTTPS proxy (Cloudflare Tunnel works too), but leave it out for local testing.

**Daily scrape (cron):**

```bash
crontab -e   # paste the line from backend/deploy/crontab.txt
```

The job starts at 6:30am, waits a random 0–90 minutes, then scrapes. Output goes to `backend/daily_scrape.log`.

## API

The dashboard talks to a small JSON API. Reading endpoints are public, but logged-out visitors don't see hidden products or purchase details. Everything that changes data, plus CSV export, requires login.

See [docs/API.md](docs/API.md) for every endpoint and its request body.

## Adding a store

Add a `scrape_<store>(url)` function to `backend/scraper.py` that returns `name`, `store`, `price`, `stock_status` and `image_url`. Then add it to the `STORES` list at the bottom of that file. The scraper and the Stores page both read from that list.
