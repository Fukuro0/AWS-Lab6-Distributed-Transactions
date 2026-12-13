import os
import pymysql
from flask import Flask, request, jsonify

app = Flask(__name__)


def get_db():
    return pymysql.connect(
        host=os.environ["DB_HOST"],
        port=3306,
        user="bank_user",
        password=os.environ["DB_PASSWORD"],
        database="bank",
        cursorclass=pymysql.cursors.DictCursor,
        charset="utf8mb4",
        autocommit=False
    )


def init_db():
    connection = get_db()

    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS accounts (
                    id VARCHAR(20) PRIMARY KEY,
                    balance INT NOT NULL
                ) ENGINE=InnoDB
            """)

            cursor.executemany("""
                INSERT IGNORE INTO accounts (id, balance)
                VALUES (%s, %s)
            """, [(f"u{i}", 1500) for i in range(1, 21)])

        connection.commit()

    finally:
        connection.close()


@app.route("/debit", methods=["POST"])
def debit():
    data = request.get_json(silent=True) or {}
    user = data.get("user")
    amount = data.get("amount")

    if not user or type(amount) is not int or amount <= 0:
        return jsonify(error="invalid_request"), 400

    connection = get_db()

    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE accounts
                SET balance = balance - %s
                WHERE id = %s AND balance >= %s
            """, (amount, user, amount))

            if cursor.rowcount == 0:
                connection.rollback()
                return jsonify(error="insufficient_funds"), 402

        connection.commit()
        return jsonify(status="ok")

    finally:
        connection.close()


@app.route("/credit", methods=["POST"])
def credit():
    data = request.get_json(silent=True) or {}
    user = data.get("user")
    amount = data.get("amount")

    if not user or type(amount) is not int or amount <= 0:
        return jsonify(error="invalid_request"), 400

    connection = get_db()

    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE accounts
                SET balance = balance + %s
                WHERE id = %s
            """, (amount, user))

            if cursor.rowcount == 0:
                connection.rollback()
                return jsonify(error="account_not_found"), 404

        connection.commit()
        return jsonify(status="ok")

    finally:
        connection.close()


@app.route("/state", methods=["GET"])
def state():
    connection = get_db()

    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT id, balance FROM accounts")
            rows = cursor.fetchall()

        return jsonify(balances={
            row["id"]: row["balance"] for row in rows
        })

    finally:
        connection.close()


@app.route("/admin/reset", methods=["POST"])
def reset():
    connection = get_db()

    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE accounts
                SET balance = 1500
            """)

        connection.commit()
        return jsonify(status="ok")

    finally:
        connection.close()


if __name__ == "__main__":
    init_db()
    app.run(host="0.0.0.0", port=8082)