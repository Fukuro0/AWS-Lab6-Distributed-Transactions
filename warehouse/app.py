
import os
import pymysql
from flask import Flask, request, jsonify

app = Flask(__name__)


def get_db():
    return pymysql.connect(
        host=os.environ["DB_HOST"],
        port=3306,
        user="warehouse_user",
        password=os.environ["DB_PASSWORD"],
        database="warehouse",
        cursorclass=pymysql.cursors.DictCursor,
        charset="utf8mb4",
        autocommit=False
    )


def init_db():
    connection = get_db()

    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS products (
                    id VARCHAR(20) PRIMARY KEY,
                    name VARCHAR(100) NOT NULL,
                    stock INT NOT NULL,
                    price INT NOT NULL
                ) ENGINE=InnoDB
            """)

            cursor.execute("""
                INSERT IGNORE INTO products
                    (id, name, stock, price)
                VALUES (%s, %s, %s, %s)
            """, ("p1", "Зарядна станція", 10, 1000))

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS warehouse_tx (
                    tx_id VARCHAR(64) PRIMARY KEY,
                    product VARCHAR(20),
                    qty INT NOT NULL DEFAULT 0,
                    amount INT NOT NULL DEFAULT 0,
                    state ENUM(
                        'PREPARED',
                        'COMMITTED',
                        'ABORTED'
                    ) NOT NULL,
                    reason VARCHAR(50),
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                        ON UPDATE CURRENT_TIMESTAMP
                ) ENGINE=InnoDB
            """)

        connection.commit()

    finally:
        connection.close()


# Level 1

@app.route("/reserve", methods=["POST"])
def reserve():
    data = request.get_json(silent=True) or {}
    product = data.get("product")
    qty = data.get("qty")

    if not product or type(qty) is not int or qty <= 0:
        return jsonify(error="invalid_request"), 400

    connection = get_db()

    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE products
                SET stock = stock - %s
                WHERE id = %s AND stock >= %s
            """, (qty, product, qty))

            if cursor.rowcount == 0:
                connection.rollback()
                return jsonify(error="out_of_stock"), 409

            cursor.execute(
                "SELECT price FROM products WHERE id = %s",
                (product,)
            )
            price = cursor.fetchone()["price"]

        connection.commit()
        return jsonify(status="ok", amount=price * qty)

    finally:
        connection.close()


@app.route("/release", methods=["POST"])
def release():
    data = request.get_json(silent=True) or {}
    product = data.get("product")
    qty = data.get("qty")

    if not product or type(qty) is not int or qty <= 0:
        return jsonify(error="invalid_request"), 400

    connection = get_db()

    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE products
                SET stock = stock + %s
                WHERE id = %s
            """, (qty, product))

            if cursor.rowcount == 0:
                connection.rollback()
                return jsonify(error="product_not_found"), 404

        connection.commit()
        return jsonify(status="ok")

    finally:
        connection.close()


# Level 2: Two-Phase Commit

@app.route("/tx/<tx_id>/prepare", methods=["POST"])
def prepare(tx_id):
    data = request.get_json(silent=True) or {}
    product = data.get("product")
    qty = data.get("qty")

    if not product or type(qty) is not int or qty <= 0:
        return jsonify(error="invalid_request"), 400

    connection = get_db()

    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT IGNORE INTO warehouse_tx
                    (tx_id, product, qty, state)
                VALUES (%s, %s, %s, 'ABORTED')
            """, (tx_id, product, qty))

            created = cursor.rowcount == 1

            cursor.execute("""
                SELECT * FROM warehouse_tx
                WHERE tx_id = %s
                FOR UPDATE
            """, (tx_id,))

            tx = cursor.fetchone()

            if not created:
                connection.commit()

                if tx["state"] == "ABORTED":
                    return jsonify(
                        vote="NO",
                        reason=tx["reason"] or "aborted"
                    )

                if tx["product"] != product or tx["qty"] != qty:
                    return jsonify(error="tx_conflict"), 409

                return jsonify(vote="YES", amount=tx["amount"])

            cursor.execute("""
                UPDATE products
                SET stock = stock - %s
                WHERE id = %s AND stock >= %s
            """, (qty, product, qty))

            if cursor.rowcount == 0:
                cursor.execute("""
                    UPDATE warehouse_tx
                    SET reason = 'out_of_stock'
                    WHERE tx_id = %s
                """, (tx_id,))

                connection.commit()
                print(f"[2PC] {tx_id}: vote NO", flush=True)

                return jsonify(
                    vote="NO",
                    reason="out_of_stock"
                )

            cursor.execute("""
                SELECT price FROM products
                WHERE id = %s
            """, (product,))

            amount = cursor.fetchone()["price"] * qty

            cursor.execute("""
                UPDATE warehouse_tx
                SET state = 'PREPARED', amount = %s
                WHERE tx_id = %s
            """, (amount, tx_id))

        connection.commit()

        print(f"[2PC] {tx_id}: PREPARED, vote YES", flush=True)

        return jsonify(vote="YES", amount=amount)

    finally:
        connection.close()


@app.route("/tx/<tx_id>/commit", methods=["POST"])
def commit_tx(tx_id):
    connection = get_db()

    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT state FROM warehouse_tx
                WHERE tx_id = %s
                FOR UPDATE
            """, (tx_id,))

            tx = cursor.fetchone()

            if tx is None:
                connection.rollback()
                return jsonify(error="tx_not_found"), 404

            state = tx["state"]

            if state == "PREPARED":
                cursor.execute("""
                    UPDATE warehouse_tx
                    SET state = 'COMMITTED'
                    WHERE tx_id = %s
                """, (tx_id,))

                state = "COMMITTED"

        connection.commit()

        print(f"[2PC] {tx_id}: {state}", flush=True)

        return jsonify(state=state)

    finally:
        connection.close()


@app.route("/tx/<tx_id>/abort", methods=["POST"])
def abort_tx(tx_id):
    connection = get_db()

    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT IGNORE INTO warehouse_tx
                    (tx_id, state, reason)
                VALUES (%s, 'ABORTED', 'aborted')
            """, (tx_id,))

            cursor.execute("""
                SELECT * FROM warehouse_tx
                WHERE tx_id = %s
                FOR UPDATE
            """, (tx_id,))

            tx = cursor.fetchone()
            state = tx["state"]

            if state == "PREPARED":
                cursor.execute("""
                    UPDATE products
                    SET stock = stock + %s
                    WHERE id = %s
                """, (tx["qty"], tx["product"]))

                cursor.execute("""
                    UPDATE warehouse_tx
                    SET state = 'ABORTED',
                        reason = 'aborted'
                    WHERE tx_id = %s
                """, (tx_id,))

                state = "ABORTED"

        connection.commit()

        print(f"[2PC] {tx_id}: {state}", flush=True)

        return jsonify(state=state)

    finally:
        connection.close()


@app.route("/tx/<tx_id>", methods=["GET"])
def get_tx(tx_id):
    connection = get_db()

    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT state FROM warehouse_tx
                WHERE tx_id = %s
            """, (tx_id,))

            tx = cursor.fetchone()

            if tx is None:
                return jsonify(error="tx_not_found"), 404

        return jsonify(state=tx["state"])

    finally:
        connection.close()


@app.route("/state", methods=["GET"])
def state():
    connection = get_db()

    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT id, stock FROM products")
            rows = cursor.fetchall()

        return jsonify(stock={
            row["id"]: row["stock"] for row in rows
        })

    finally:
        connection.close()


@app.route("/admin/reset", methods=["POST"])
def reset():
    connection = get_db()

    try:
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM warehouse_tx")

            cursor.execute("""
                UPDATE products
                SET stock = 10, price = 1000
                WHERE id = 'p1'
            """)

        connection.commit()
        return jsonify(status="ok")

    finally:
        connection.close()


if __name__ == "__main__":
    init_db()
    app.run(host="0.0.0.0", port=8081)