import os
import json
import uuid
import boto3
import requests
import pymysql

from flask import Flask, request, jsonify

app = Flask(__name__)

WAREHOUSE_URL = "http://172.31.29.139:8081"
BANK_URL = "http://172.31.22.89:8082"

BUCKET_NAME = "lab6-shop-receipts-894307217785"

s3 = boto3.client("s3", region_name="us-east-1")


def get_db():
    return pymysql.connect(
        host=os.environ["DB_HOST"],
        port=3306,
        user="shop_user",
        password=os.environ["DB_PASSWORD"],
        database="shop",
        cursorclass=pymysql.cursors.DictCursor,
        charset="utf8mb4",
        autocommit=True
    )


def init_db():
    connection = get_db()

    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS orders (
                    order_id VARCHAR(36) PRIMARY KEY,
                    user VARCHAR(20) NOT NULL,
                    product VARCHAR(20) NOT NULL,
                    qty INT NOT NULL,
                    status VARCHAR(20) NOT NULL
                ) ENGINE=InnoDB
            """)
    finally:
        connection.close()


def save_order(order_id, user, product, qty, status):
    connection = get_db()

    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO orders
                    (order_id, user, product, qty, status)
                VALUES (%s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE status = %s
            """, (order_id, user, product, qty, status, status))
    finally:
        connection.close()


@app.post("/orders")
def create_order():
    data = request.get_json(silent=True) or {}

    user = data.get("user")
    product = data.get("product")
    qty = data.get("qty")

    if not user or not product or type(qty) is not int or qty <= 0:
        return jsonify(error="invalid_request"), 400

    order_id = str(uuid.uuid4())

    save_order(order_id, user, product, qty, "PENDING")

    try:
        reserve = requests.post(
            WAREHOUSE_URL + "/reserve",
            json={"product": product, "qty": qty},
            timeout=10
        )

        if reserve.status_code != 200:
            save_order(order_id, user, product, qty, "FAILED")

            if reserve.status_code == 409:
                return jsonify(error="out_of_stock"), 409

            return jsonify(error="service_unavailable"), 503

        amount = reserve.json()["amount"]

        debit = requests.post(
            BANK_URL + "/debit",
            json={"user": user, "amount": amount},
            timeout=10
        )

        if debit.status_code != 200:
            release = requests.post(
                WAREHOUSE_URL + "/release",
                json={"product": product, "qty": qty},
                timeout=10
            )
            release.raise_for_status()

            save_order(order_id, user, product, qty, "FAILED")

            if debit.status_code == 402:
                return jsonify(error="insufficient_funds"), 402

            return jsonify(error="service_unavailable"), 503

        receipt = {
            "order_id": order_id,
            "user": user,
            "product": product,
            "qty": qty,
            "amount": amount,
            "status": "CONFIRMED"
        }

        s3.put_object(
            Bucket=BUCKET_NAME,
            Key=f"receipts/{order_id}.json",
            Body=json.dumps(
                receipt,
                ensure_ascii=False,
                indent=2
            ).encode("utf-8"),
            ContentType="application/json"
        )

        save_order(order_id, user, product, qty, "CONFIRMED")

        return jsonify(
            order_id=order_id,
            status="CONFIRMED"
        ), 201

    except Exception:
        app.logger.exception("Order processing failed")
        return jsonify(error="service_unavailable"), 503


@app.get("/orders/<order_id>")
def get_order(order_id):
    connection = get_db()

    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT order_id, user, product, qty, status
                FROM orders
                WHERE order_id = %s
            """, (order_id,))

            order = cursor.fetchone()
    finally:
        connection.close()

    if order is None:
        return jsonify(error="order_not_found"), 404

    return jsonify(order), 200


@app.get("/state")
def get_state():
    try:
        warehouse = requests.get(
            WAREHOUSE_URL + "/state",
            timeout=10
        )
        warehouse.raise_for_status()

        bank = requests.get(
            BANK_URL + "/state",
            timeout=10
        )
        bank.raise_for_status()

        orders = {
            "CONFIRMED": 0,
            "FAILED": 0,
            "PENDING": 0
        }

        connection = get_db()

        try:
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT status, COUNT(*) AS total
                    FROM orders
                    GROUP BY status
                """)

                for row in cursor.fetchall():
                    orders[row["status"]] = row["total"]
        finally:
            connection.close()

        return jsonify(
            stock=warehouse.json()["stock"],
            balances=bank.json()["balances"],
            orders=orders
        ), 200

    except Exception:
        app.logger.exception("State request failed")
        return jsonify(error="service_unavailable"), 503


@app.post("/admin/reset")
def reset():
    try:
        warehouse = requests.post(
            WAREHOUSE_URL + "/admin/reset",
            timeout=10
        )
        warehouse.raise_for_status()

        bank = requests.post(
            BANK_URL + "/admin/reset",
            timeout=10
        )
        bank.raise_for_status()

        connection = get_db()

        try:
            with connection.cursor() as cursor:
                cursor.execute("DELETE FROM orders")
        finally:
            connection.close()

        paginator = s3.get_paginator("list_objects_v2")

        for page in paginator.paginate(
            Bucket=BUCKET_NAME,
            Prefix="receipts/"
        ):
            objects = [
                {"Key": item["Key"]}
                for item in page.get("Contents", [])
            ]

            if objects:
                s3.delete_objects(
                    Bucket=BUCKET_NAME,
                    Delete={"Objects": objects}
                )

        return jsonify(status="ok"), 200

    except Exception:
        app.logger.exception("Reset failed")
        return jsonify(error="service_unavailable"), 503


if __name__ == "__main__":
    init_db()
    app.run(host="0.0.0.0", port=8080)