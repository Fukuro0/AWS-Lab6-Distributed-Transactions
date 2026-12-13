import os
import time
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

        connection.commit()

    finally:
        connection.close()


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
                SELECT stock, price
                FROM products
                WHERE id = %s
            """, (product,))

            row = cursor.fetchone()

            if row is None or row["stock"] < qty:
                connection.rollback()
                return jsonify(error="out_of_stock"), 409

            time.sleep(0.2)

            cursor.execute("""
                UPDATE products
                SET stock = stock - %s
                WHERE id = %s
            """, (qty, product))

            price = row["price"]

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