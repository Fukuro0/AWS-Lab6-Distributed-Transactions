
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

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS bank_tx (
                    tx_id VARCHAR(64) PRIMARY KEY,
                    user_id VARCHAR(20),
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


# Level 2: Two-Phase Commit

@app.route("/tx/<tx_id>/prepare", methods=["POST"])
def prepare(tx_id):
    data = request.get_json(silent=True) or {}
    user = data.get("user")
    amount = data.get("amount")

    if not user or type(amount) is not int or amount <= 0:
        return jsonify(error="invalid_request"), 400

    connection = get_db()

    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT IGNORE INTO bank_tx
                    (tx_id, user_id, amount, state)
                VALUES (%s, %s, %s, 'ABORTED')
            """, (tx_id, user, amount))

            created = cursor.rowcount == 1

            cursor.execute("""
                SELECT * FROM bank_tx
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

                if tx["user_id"] != user or tx["amount"] != amount:
                    return jsonify(error="tx_conflict"), 409

                return jsonify(vote="YES")

            cursor.execute("""
                UPDATE accounts
                SET balance = balance - %s
                WHERE id = %s AND balance >= %s
            """, (amount, user, amount))

            if cursor.rowcount == 0:
                cursor.execute("""
                    UPDATE bank_tx
                    SET reason = 'insufficient_funds'
                    WHERE tx_id = %s
                """, (tx_id,))

                connection.commit()

                print(f"[2PC] {tx_id}: vote NO", flush=True)

                return jsonify(
                    vote="NO",
                    reason="insufficient_funds"
                )

            cursor.execute("""
                UPDATE bank_tx
                SET state = 'PREPARED'
                WHERE tx_id = %s
            """, (tx_id,))

        connection.commit()

        print(f"[2PC] {tx_id}: PREPARED, vote YES", flush=True)

        return jsonify(vote="YES")

    finally:
        connection.close()


@app.route("/tx/<tx_id>/commit", methods=["POST"])
def commit_tx(tx_id):
    connection = get_db()

    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT state FROM bank_tx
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
                    UPDATE bank_tx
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
                INSERT IGNORE INTO bank_tx
                    (tx_id, state, reason)
                VALUES (%s, 'ABORTED', 'aborted')
            """, (tx_id,))

            cursor.execute("""
                SELECT * FROM bank_tx
                WHERE tx_id = %s
                FOR UPDATE
            """, (tx_id,))

            tx = cursor.fetchone()
            state = tx["state"]

            if state == "PREPARED":
                cursor.execute("""
                    UPDATE accounts
                    SET balance = balance + %s
                    WHERE id = %s
                """, (tx["amount"], tx["user_id"]))

                cursor.execute("""
                    UPDATE bank_tx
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
                SELECT state FROM bank_tx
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
            cursor.execute("DELETE FROM bank_tx")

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