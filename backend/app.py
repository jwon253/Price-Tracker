import csv
import io
import os
import sqlite3
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv
from flask import Flask, Response, g, jsonify, request, send_file
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_login import current_user, login_required, login_user, logout_user
from werkzeug.middleware.proxy_fix import ProxyFix

from auth import User, login_manager, verify_credentials
from models import DB_PATH, init_db, insert_price_check, top_position, update_product_image
from scraper import STORES, scrape_product, store_domain

load_dotenv()

FRONTEND_FILE = Path(__file__).parent.parent / "prototype" / "dashboard.html"

app = Flask(__name__)
app.secret_key = os.environ["SECRET_KEY"]
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024  # caps CSV import uploads
# Browsers won't send the login cookie on requests started by other sites.
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

# Set BEHIND_PROXY=true when the app is published through an HTTPS proxy such
# as Tailscale Funnel or Cloudflare Tunnel. Leave it unset for local testing.
if os.environ.get("BEHIND_PROXY", "").lower() in ("1", "true", "yes"):
    # Every request then reaches gunicorn from the proxy on the Pi itself, so
    # take the visitor's address from the X-Forwarded-For header the proxy
    # adds. Otherwise the login limit below would be shared by all visitors,
    # letting one stranger lock you out. Only the last (proxy-added) entry is
    # trusted, so visitors can't fake an address.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1)
    # The site is only reached over HTTPS, so never send the login cookie
    # over plain HTTP.
    app.config["SESSION_COOKIE_SECURE"] = True
    app.config["REMEMBER_COOKIE_SECURE"] = True

login_manager.init_app(app)

limiter = Limiter(key_func=get_remote_address, app=app)

init_db()


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(exception=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


@app.route("/")
def index():
    return send_file(FRONTEND_FILE)


@app.route("/api/login", methods=["POST"])
@limiter.limit("5 per minute")
def login():
    data = request.get_json(silent=True) or {}
    if verify_credentials(data.get("username"), data.get("password")):
        login_user(User())
        return jsonify({"ok": True})
    return jsonify({"error": "Invalid username or password"}), 401


@app.route("/api/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    return jsonify({"ok": True})


@app.route("/api/session", methods=["GET"])
def session_status():
    return jsonify({"logged_in": current_user.is_authenticated})


# Reading products is public; logged-out visitors don't see hidden products.
# Everything that changes data still requires login.
def sees_private():
    """True when the reader may see hidden products and purchase details.
    The owner can add ?view=public to a read request to get exactly what a
    logged-out visitor gets (the dashboard's "Visitor view" button)."""
    return current_user.is_authenticated and request.args.get("view") != "public"


def visible_filter(alias="p"):
    return "" if sees_private() else f"WHERE {alias}.hidden = 0"


@app.route("/api/products", methods=["GET"])
def list_products():
    db = get_db()
    rows = db.execute(f"""
        SELECT p.id, p.name, p.url, p.store, p.image_url, p.pinned, p.hidden, p.past, p.group_id,
               ph.price, ph.regular_price, ph.stock_status, ph.checked_at
        FROM products p
        LEFT JOIN price_history ph ON ph.id = (
            SELECT id FROM price_history
            WHERE product_id = p.id
            ORDER BY checked_at DESC
            LIMIT 1
        )
        {visible_filter()}
        ORDER BY p.pinned DESC, p.position, p.added_at DESC
    """).fetchall()
    return jsonify([dict(row) for row in rows])


@app.route("/api/products/order", methods=["PUT"])
@login_required
def reorder_products():
    data = request.get_json(silent=True) or {}
    ids = data.get("ids")
    if not valid_id_list(ids):
        return jsonify({"error": "ids must be a list of unique product ids"}), 400

    db = get_db()
    db.executemany("UPDATE products SET position = ? WHERE id = ?", list(enumerate(ids)))
    db.commit()
    return jsonify({"ok": True})


GROUP_NAME_MAX_LENGTH = 60


def valid_id_list(ids):
    return (
        isinstance(ids, list)
        and all(isinstance(i, int) and not isinstance(i, bool) for i in ids)
        and len(set(ids)) == len(ids)
    )


def clean_group_name(data):
    """Returns (name, error)."""
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        return None, "name is required"
    name = " ".join(name.split())
    if len(name) > GROUP_NAME_MAX_LENGTH:
        return None, f"name must be at most {GROUP_NAME_MAX_LENGTH} characters"
    return name, None


@app.route("/api/groups", methods=["GET"])
def list_groups():
    db = get_db()
    rows = db.execute("SELECT id, name, position FROM product_groups ORDER BY position, id").fetchall()
    return jsonify([dict(row) for row in rows])


@app.route("/api/groups", methods=["POST"])
@login_required
def create_group():
    name, error = clean_group_name(request.get_json(silent=True) or {})
    if error:
        return jsonify({"error": error}), 400

    db = get_db()
    # New groups go last, just above "Other products".
    position = db.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM product_groups").fetchone()[0]
    cursor = db.execute("INSERT INTO product_groups (name, position) VALUES (?, ?)", (name, position))
    db.commit()
    return jsonify({"id": cursor.lastrowid, "name": name, "position": position}), 201


@app.route("/api/groups/order", methods=["PUT"])
@login_required
def reorder_groups():
    ids = (request.get_json(silent=True) or {}).get("ids")
    if not valid_id_list(ids):
        return jsonify({"error": "ids must be a list of unique group ids"}), 400

    db = get_db()
    db.executemany("UPDATE product_groups SET position = ? WHERE id = ?", list(enumerate(ids)))
    db.commit()
    return jsonify({"ok": True})


@app.route("/api/groups/<int:group_id>", methods=["PATCH"])
@login_required
def rename_group(group_id):
    name, error = clean_group_name(request.get_json(silent=True) or {})
    if error:
        return jsonify({"error": error}), 400

    db = get_db()
    cursor = db.execute("UPDATE product_groups SET name = ? WHERE id = ?", (name, group_id))
    if cursor.rowcount == 0:
        return jsonify({"error": "Group not found"}), 404
    db.commit()
    return jsonify({"id": group_id, "name": name})


@app.route("/api/groups/<int:group_id>", methods=["DELETE"])
@login_required
def delete_group(group_id):
    db = get_db()
    if db.execute("SELECT id FROM product_groups WHERE id = ?", (group_id,)).fetchone() is None:
        return jsonify({"error": "Group not found"}), 404

    # The products themselves are kept; they just leave the group.
    db.execute("UPDATE products SET group_id = NULL WHERE group_id = ?", (group_id,))
    db.execute("DELETE FROM product_groups WHERE id = ?", (group_id,))
    db.commit()
    return jsonify({"ok": True})


@app.route("/api/groups/<int:group_id>/past", methods=["POST"])
@login_required
def move_group_to_past(group_id):
    """Move every product in a group to Past Products ({"past": true}) or
    back to the dashboard ({"past": false}). They stay in the group."""
    past = (request.get_json(silent=True) or {}).get("past")
    if not isinstance(past, bool):
        return jsonify({"error": "past must be true or false"}), 400

    db = get_db()
    if db.execute("SELECT id FROM product_groups WHERE id = ?", (group_id,)).fetchone() is None:
        return jsonify({"error": "Group not found"}), 404

    # Unpinned like a single move, and only products that actually change.
    cursor = db.execute(
        "UPDATE products SET past = ?, pinned = 0 WHERE group_id = ? AND past != ?",
        (int(past), group_id, int(past)),
    )
    db.commit()
    return jsonify({"id": group_id, "past": past, "moved": cursor.rowcount})


@app.route("/api/products/<int:product_id>/group", methods=["PUT"])
@login_required
def set_product_group(product_id):
    data = request.get_json(silent=True) or {}
    if "group_id" not in data:
        return jsonify({"error": "group_id is required (null for no group)"}), 400
    group_id = data["group_id"]
    if group_id is not None and (not isinstance(group_id, int) or isinstance(group_id, bool)):
        return jsonify({"error": "group_id must be a group id or null"}), 400

    db = get_db()
    if group_id is not None and db.execute(
        "SELECT id FROM product_groups WHERE id = ?", (group_id,)
    ).fetchone() is None:
        return jsonify({"error": "Group not found"}), 404

    # The product goes first in its new group.
    cursor = db.execute(
        "UPDATE products SET group_id = ?, position = ? WHERE id = ?",
        (group_id, top_position(db), product_id),
    )
    if cursor.rowcount == 0:
        return jsonify({"error": "Product not found"}), 404
    db.commit()
    return jsonify({"id": product_id, "group_id": group_id})


@app.route("/api/products/<int:product_id>/pin", methods=["POST"])
@login_required
def pin_product(product_id):
    data = request.get_json(silent=True) or {}
    pinned = data.get("pinned")
    if not isinstance(pinned, bool):
        return jsonify({"error": "pinned must be true or false"}), 400

    db = get_db()
    cursor = db.execute("UPDATE products SET pinned = ? WHERE id = ?", (int(pinned), product_id))
    if cursor.rowcount == 0:
        return jsonify({"error": "Product not found"}), 404
    db.commit()

    return jsonify({"id": product_id, "pinned": pinned})


@app.route("/api/products/<int:product_id>/hidden", methods=["POST"])
@login_required
def hide_product(product_id):
    data = request.get_json(silent=True) or {}
    hidden = data.get("hidden")
    if not isinstance(hidden, bool):
        return jsonify({"error": "hidden must be true or false"}), 400

    db = get_db()
    cursor = db.execute("UPDATE products SET hidden = ? WHERE id = ?", (int(hidden), product_id))
    if cursor.rowcount == 0:
        return jsonify({"error": "Product not found"}), 404
    db.commit()

    return jsonify({"id": product_id, "hidden": hidden})


@app.route("/api/products/<int:product_id>/past", methods=["POST"])
@login_required
def move_product_to_past(product_id):
    data = request.get_json(silent=True) or {}
    past = data.get("past")
    if not isinstance(past, bool):
        return jsonify({"error": "past must be true or false"}), 400

    db = get_db()
    # Moving either way unpins the product and puts it first in its new list.
    cursor = db.execute(
        "UPDATE products SET past = ?, pinned = 0, position = ? WHERE id = ?",
        (int(past), top_position(db), product_id),
    )
    if cursor.rowcount == 0:
        return jsonify({"error": "Product not found"}), 404
    db.commit()

    return jsonify({"id": product_id, "past": past})


@app.route("/api/products/<int:product_id>/purchase", methods=["PUT"])
@login_required
def set_purchase(product_id):
    """Record when a product was bought. {"date": null} clears it."""
    data = request.get_json(silent=True) or {}
    raw_date = data.get("date")
    raw_price = data.get("price")

    purchased_at = purchase_price = None
    if raw_date is not None:
        try:
            purchased_at = date.fromisoformat(raw_date).isoformat()
        except (TypeError, ValueError):
            return jsonify({"error": "date must be YYYY-MM-DD"}), 400
        # A day of slack, since "today" depends on your time zone.
        if purchased_at > (date.today() + timedelta(days=1)).isoformat():
            return jsonify({"error": "The purchase date can't be in the future"}), 400

        if raw_price is not None:
            if isinstance(raw_price, bool) or not isinstance(raw_price, (int, float)) or raw_price < 0:
                return jsonify({"error": "price must be a positive number"}), 400
            purchase_price = round(float(raw_price), 2)

    db = get_db()
    cursor = db.execute(
        "UPDATE products SET purchased_at = ?, purchase_price = ? WHERE id = ?",
        (purchased_at, purchase_price, product_id),
    )
    if cursor.rowcount == 0:
        return jsonify({"error": "Product not found"}), 404
    db.commit()

    return jsonify({"id": product_id, "purchased_at": purchased_at, "purchase_price": purchase_price})


@app.route("/api/stores", methods=["GET"])
def list_stores():
    # Count by URL domain rather than the stored store name, since that name
    # comes from each site's own markup and isn't guaranteed to match.
    db = get_db()
    rows = db.execute(f"SELECT p.url FROM products p {visible_filter()}")
    counts = Counter(store_domain(row["url"]) for row in rows)
    return jsonify([
        {
            "name": store["name"],
            "domain": store["domain"],
            "url": store["url"],
            "product_count": counts.get(store["domain"], 0),
        }
        for store in STORES
    ])


def csv_safe(value):
    """Scraped text ends up in a spreadsheet, so stop a value that starts
    with a formula character from being run as a formula when opened."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@"):
        return "'" + value
    return value


@app.route("/api/export.csv", methods=["GET"])
@login_required
def export_csv():
    db = get_db()
    rows = db.execute("""
        SELECT p.id, p.name, p.store, p.url, ph.checked_at, ph.price, ph.stock_status, ph.regular_price
        FROM price_history ph
        JOIN products p ON p.id = ph.product_id
        ORDER BY p.id, ph.checked_at
    """).fetchall()

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["product_id", "name", "store", "url", "checked_at", "price", "stock_status", "regular_price"])
    for row in rows:
        writer.writerow([csv_safe(value) for value in row])

    filename = f"price-history-{datetime.now().date().isoformat()}.csv"
    # The BOM makes Excel open the file as UTF-8, so names with special
    # characters display correctly.
    return Response(
        "﻿" + buffer.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


IMPORT_COLUMNS = ("name", "store", "url", "checked_at", "price", "stock_status")
STOCK_STATUSES = {"in_stock", "low_stock", "out_of_stock", "unknown"}


def csv_unsafe(value):
    """Reverse csv_safe() so re-imported names match the originals."""
    if value.startswith("'") and value[1:2] in ("=", "+", "-", "@"):
        return value[1:]
    return value


def parse_import_rows(text):
    """Validate every row of an exported CSV before anything is written.
    Returns (records, errors); errors are human-readable with line numbers."""
    reader = csv.DictReader(io.StringIO(text))
    missing = [col for col in IMPORT_COLUMNS if col not in (reader.fieldnames or [])]
    if missing:
        return [], [f"Missing column(s): {', '.join(missing)}"]

    records, errors = [], []
    for line, row in enumerate(reader, start=2):
        url = (row["url"] or "").strip()
        name = csv_unsafe((row["name"] or "").strip())
        store = csv_unsafe((row["store"] or "").strip())
        if not url or not name or not store:
            errors.append(f"Line {line}: name, store and url are required")
            continue
        parsed_url = urlparse(url)
        if parsed_url.scheme not in ("http", "https") or not parsed_url.netloc:
            errors.append(f"Line {line}: url must start with http:// or https://")
            continue

        try:
            price = float(row["price"])
            if price < 0:
                raise ValueError
        except (TypeError, ValueError):
            errors.append(f"Line {line}: invalid price '{row['price']}'")
            continue

        try:
            checked = datetime.fromisoformat((row["checked_at"] or "").strip())
        except ValueError:
            errors.append(f"Line {line}: invalid checked_at '{row['checked_at']}'")
            continue
        if checked.tzinfo is None:
            checked = checked.replace(tzinfo=timezone.utc)
        checked_at = checked.astimezone(timezone.utc).isoformat(timespec="seconds")

        stock_status = (row["stock_status"] or "").strip()
        if stock_status not in STOCK_STATUSES:
            stock_status = "unknown"

        # Optional column: files exported before it existed don't have it.
        raw_regular = (row.get("regular_price") or "").strip()
        regular_price = None
        if raw_regular:
            try:
                regular_price = float(raw_regular)
                if regular_price < 0:
                    raise ValueError
            except ValueError:
                errors.append(f"Line {line}: invalid regular_price '{raw_regular}'")
                continue

        records.append({
            "url": url, "name": name, "store": store, "checked_at": checked_at,
            "price": price, "regular_price": regular_price, "stock_status": stock_status,
        })

    return records, errors


@app.route("/api/import", methods=["POST"])
@login_required
def import_csv():
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        return jsonify({"error": "Choose a CSV file to import"}), 400

    try:
        text = upload.read().decode("utf-8-sig")
    except UnicodeDecodeError:
        return jsonify({"error": "The file isn't a UTF-8 CSV"}), 400

    records, errors = parse_import_rows(text)
    if errors:
        return jsonify({"error": "Nothing was imported. Fix these rows and try again.", "details": errors[:10]}), 400
    if not records:
        return jsonify({"error": "The file has no rows to import"}), 400

    db = get_db()
    # Products are matched by URL (ignoring a trailing slash), not by
    # product_id, because ids differ between databases.
    product_ids = {
        row["url"].rstrip("/"): row["id"]
        for row in db.execute("SELECT id, url FROM products")
    }
    existing_checks = {
        (row["product_id"], row["checked_at"])
        for row in db.execute("SELECT product_id, checked_at FROM price_history")
    }

    first_seen = {}
    for record in records:
        key = record["url"].rstrip("/")
        first_seen[key] = min(first_seen.get(key, record["checked_at"]), record["checked_at"])

    products_created = rows_added = rows_skipped = 0
    for record in records:
        key = record["url"].rstrip("/")
        product_id = product_ids.get(key)
        if product_id is None:
            cursor = db.execute(
                "INSERT INTO products (name, url, store, added_at, position) VALUES (?, ?, ?, ?, ?)",
                (record["name"], record["url"], record["store"], first_seen[key], top_position(db)),
            )
            product_id = product_ids[key] = cursor.lastrowid
            products_created += 1

        if (product_id, record["checked_at"]) in existing_checks:
            rows_skipped += 1
            continue

        db.execute(
            "INSERT INTO price_history (product_id, price, regular_price, stock_status, checked_at) VALUES (?, ?, ?, ?, ?)",
            (product_id, record["price"], record["regular_price"], record["stock_status"], record["checked_at"]),
        )
        existing_checks.add((product_id, record["checked_at"]))
        rows_added += 1

    db.commit()
    return jsonify({
        "products_created": products_created,
        "rows_added": rows_added,
        "rows_skipped": rows_skipped,
    })


@app.route("/api/products", methods=["POST"])
@login_required
def add_product():
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    if not url:
        return jsonify({"error": "url is required"}), 400

    db = get_db()
    existing = db.execute(
        "SELECT id, past FROM products WHERE rtrim(url, '/') = rtrim(?, '/')", (url,)
    ).fetchone()
    if existing is not None:
        where = "in Past products" if existing["past"] else "being tracked"
        return jsonify({"error": f"This product is already {where}"}), 409

    try:
        scraped = scrape_product(url)
    except Exception as exc:
        return jsonify({"error": f"Could not scrape product: {exc}"}), 400

    if scraped["price"] is None:
        return jsonify({"error": "Could not find a price on that page"}), 400

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")

    cursor = db.execute(
        "INSERT INTO products (name, url, store, added_at, image_url, position) VALUES (?, ?, ?, ?, ?, ?)",
        (scraped["name"], url, scraped["store"], now, scraped["image_url"], top_position(db)),
    )
    product_id = cursor.lastrowid
    insert_price_check(db, product_id, scraped, now)

    return jsonify({"id": product_id, "url": url, **scraped}), 201


@app.route("/api/products/<int:product_id>", methods=["DELETE"])
@login_required
def delete_product(product_id):
    db = get_db()
    product = db.execute("SELECT id FROM products WHERE id = ?", (product_id,)).fetchone()
    if product is None:
        return jsonify({"error": "Product not found"}), 404

    db.execute("DELETE FROM price_history WHERE product_id = ?", (product_id,))
    db.execute("DELETE FROM products WHERE id = ?", (product_id,))
    db.commit()

    return jsonify({"ok": True})


@app.route("/api/products/<int:product_id>/history", methods=["GET"])
def product_history(product_id):
    db = get_db()
    product = db.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    # A hidden product looks the same as a missing one to logged-out visitors.
    if product is None or (product["hidden"] and not sees_private()):
        return jsonify({"error": "Product not found"}), 404

    rows = db.execute(
        "SELECT price, regular_price, stock_status, checked_at FROM price_history WHERE product_id = ? ORDER BY checked_at",
        (product_id,),
    ).fetchall()

    product = dict(product)
    if not sees_private():
        # What you bought and paid stays private.
        product["purchased_at"] = product["purchase_price"] = None

    return jsonify({
        "product": product,
        "history": [dict(row) for row in rows],
    })


@app.route("/api/products/<int:product_id>/refresh", methods=["POST"])
@login_required
def refresh_product(product_id):
    db = get_db()
    product = db.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    if product is None:
        return jsonify({"error": "Product not found"}), 404

    try:
        scraped = scrape_product(product["url"])
    except Exception as exc:
        return jsonify({"error": f"Could not scrape product: {exc}"}), 400

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    insert_price_check(db, product_id, scraped, now)
    update_product_image(db, product_id, scraped["image_url"])

    return jsonify({"id": product_id, "checked_at": now, **scraped})


if __name__ == "__main__":
    app.run(debug=True)
