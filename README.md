# Price-Tracker

A self-hosted price tracker for one user. Add a product URL and it records the price and stock status. A daily job re-checks every product, and the dashboard charts each product's price history. Products you've already bought can be moved to Past Products, where they're checked weekly instead.

**Supported stores:** PB Tech, Computer Lounge, Foot Locker (NZ), Connor (NZ), Briscoes, ExtremePC

Built with Flask, SQLite and a plain HTML/JS frontend.

## Features

- **Dashboard:** products checked daily, shown as a grid (up to 4 columns) or a list. Phones get compact one-column layouts
- **Past Products:** products you've bought, checked weekly. When the dashboard is empty, they're shown there instead
- **Organising:** pin products to the top, drag to reorder, and sort products into named groups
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

Reading endpoints (`/api/session`, `GET /api/products`, `GET /api/products/<id>/history`, `/api/stores`, `GET /api/groups`) are public, and logged-out visitors don't see hidden products or purchase details. Add `?view=public` to any of them while logged in to get the logged-out version (the dashboard's **Visitor view** button does this). Everything that changes data, plus CSV export, requires you to be logged in (session cookie).

| Method | Path | Description |
|---|---|---|
| `POST` | `/api/login` | `{"username", "password"}`, limited to 5 per minute |
| `POST` | `/api/logout` | End the session |
| `GET` | `/api/stores` | Supported stores with the number of products tracked from each |
| `GET` | `/api/export.csv` | Download every recorded price check as a CSV file |
| `POST` | `/api/import` | Upload an exported CSV (`file` field). Products are matched by URL, rows already present are skipped, and nothing is imported if any row is invalid |
| `GET` | `/api/products` | All products with their latest price and stock status |
| `POST` | `/api/products` | `{"url"}`: scrape and start tracking a product |
| `PUT` | `/api/products/order` | `{"ids": [3, 1, 2]}`: save the dashboard order (pinned products still come first) |
| `GET` | `/api/session` | `{"logged_in": true/false}` |
| `POST` | `/api/products/<id>/hidden` | `{"hidden": true}` or `false`: hide a product from logged-out visitors |
| `POST` | `/api/products/<id>/past` | `{"past": true}` or `false`: move a product to or from Past Products, which are checked weekly instead of daily |
| `PUT` | `/api/products/<id>/purchase` | `{"date": "2026-03-14", "price": 199.0}`: mark when you bought it (price optional, `{"date": null}` clears it). Shown as a line on the price chart |
| `PUT` | `/api/products/<id>/group` | `{"group_id": 2}` or `null`: put a product in a group, or take it out |
| `GET` | `/api/groups` | Product groups in dashboard order |
| `POST` | `/api/groups` | `{"name"}`: create a group |
| `PATCH` | `/api/groups/<id>` | `{"name"}`: rename a group |
| `DELETE` | `/api/groups/<id>` | Delete a group (its products are kept, just ungrouped) |
| `POST` | `/api/groups/<id>/past` | `{"past": true}` or `false`: move every product in a group to or from Past Products |
| `PUT` | `/api/groups/order` | `{"ids": [2, 1]}`: save the group order |
| `POST` | `/api/products/<id>/pin` | `{"pinned": true}` or `false`: pinned products are listed first |
| `DELETE` | `/api/products/<id>` | Stop tracking a product and delete its history |
| `GET` | `/api/products/<id>/history` | The product plus every recorded price check |
| `POST` | `/api/products/<id>/refresh` | Scrape the product now |

## Adding a store

Add a `scrape_<store>(url)` function to `backend/scraper.py` that returns `name`, `store`, `price`, `stock_status` and `image_url`. Then add it to the `STORES` list at the bottom of that file. The scraper and the Stores page both read from that list.
