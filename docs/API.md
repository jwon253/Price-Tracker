# API reference

The dashboard (`prototype/dashboard.html`) is the only client, but every endpoint can also be called directly, e.g. with `curl`. All request and response bodies are JSON unless noted.

## Access

- **Public:** the reading endpoints (`GET /api/session`, `GET /api/products`, `GET /api/products/<id>/history`, `GET /api/stores`, `GET /api/groups`). Logged-out visitors don't see hidden products or purchase details, and a hidden product's history returns 404.
- **`?view=public`:** add it to any reading endpoint while logged in to get exactly the logged-out response. The dashboard's **Visitor view** button uses this.
- **Login required:** everything that changes data, plus CSV export. Log in with `POST /api/login`; the session is kept in a cookie.

## Session

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/session` | `{"logged_in": true/false}` |
| `POST` | `/api/login` | `{"username", "password"}`, limited to 5 per minute |
| `POST` | `/api/logout` | End the session |

## Products

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/products` | All products with their latest price and stock status |
| `POST` | `/api/products` | `{"url"}`: scrape and start tracking a product |
| `PUT` | `/api/products/order` | `{"ids": [3, 1, 2]}`: save the dashboard order (pinned products still come first) |
| `GET` | `/api/products/<id>/history` | The product plus every recorded price check |
| `POST` | `/api/products/<id>/refresh` | Scrape the product now |
| `POST` | `/api/products/<id>/pin` | `{"pinned": true}` or `false`: pinned products are listed first |
| `POST` | `/api/products/<id>/hidden` | `{"hidden": true}` or `false`: hide a product from logged-out visitors |
| `POST` | `/api/products/<id>/past` | `{"past": true}` or `false`: move a product to or from Past Products, which are checked weekly instead of daily |
| `PUT` | `/api/products/<id>/purchase` | `{"date": "2026-03-14", "price": 199.0}`: mark when you bought it (price optional, `{"date": null}` clears it). Shown as a line on the price chart |
| `PUT` | `/api/products/<id>/group` | `{"group_id": 2}` or `null`: put a product in a group, or take it out |
| `DELETE` | `/api/products/<id>` | Stop tracking a product and delete its history |

## Groups

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/groups` | Product groups in dashboard order |
| `POST` | `/api/groups` | `{"name"}`: create a group |
| `PUT` | `/api/groups/order` | `{"ids": [2, 1]}`: save the group order |
| `PATCH` | `/api/groups/<id>` | `{"name"}`: rename a group |
| `DELETE` | `/api/groups/<id>` | Delete a group (its products are kept, just ungrouped) |
| `POST` | `/api/groups/<id>/past` | `{"past": true}` or `false`: move every product in a group to or from Past Products |

## Stores and data

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/stores` | Supported stores with the number of products tracked from each |
| `GET` | `/api/export.csv` | Download every recorded price check as a CSV file |
| `POST` | `/api/import` | Upload an exported CSV (`file` form field). Products are matched by URL, rows already present are skipped, and nothing is imported if any row is invalid |
