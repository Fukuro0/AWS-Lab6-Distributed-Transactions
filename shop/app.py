
import os
import json
import uuid
import time
import threading

import boto3
import requests
import pymysql

from flask import Flask, request, jsonify

app = Flask(__name__)

WAREHOUSE_URL = "http://172.31.29.139:8081"
BANK_URL = "http://172.31.22.89:8082"

BUCKET_NAME = "lab6-shop-receipts-894307217785"

DECISION_DELAY = int(os.getenv("DECISION_DELAY", "0"))
RETRY_INTERVAL = 3
REQUEST_TIMEOUT = 5

s3 = boto3.client("s3", region_name="us-east-1")

delivery_lock = threading.Lock()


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


def db_execute(sql, params=(), fetch=False):
    connection = get_db()

    try:
        with connection.cursor() as cursor:
            cursor.execute(sql, params)

            if fetch:
                return cursor.fetchall()
    finally:
        connection.close()


def log(message):
    print(f"[2PC] {message}", flush=True)


def init_db():
    db_execute("""
        CREATE TABLE IF NOT EXISTS orders (
            order_id VARCHAR(36) PRIMARY KEY,
            user VARCHAR(20) NOT NULL,
            product VARCHAR(20) NOT NULL,
            qty INT NOT NULL,
            status VARCHAR(20) NOT NULL
        ) ENGINE=InnoDB
    """)

    db_execute("""
        CREATE TABLE IF NOT EXISTS tx_log (
            tx_id VARCHAR(64) PRIMARY KEY,
            user_id VARCHAR(20) NOT NULL,
            product VARCHAR(20) NOT NULL,
            qty INT NOT NULL,
            amount INT NOT NULL DEFAULT 0,
            state ENUM(
                'STARTED',
                'COMMIT',
                'ABORT'
            ) NOT NULL,
            warehouse_done BOOLEAN DEFAULT FALSE,
            bank_done BOOLEAN DEFAULT FALSE,
            receipt_done BOOLEAN DEFAULT FALSE,
            reason VARCHAR(100),
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                ON UPDATE CURRENT_TIMESTAMP
        ) ENGINE=InnoDB
    """)


def start_tx(tx_id, user, product, qty):
    connection = get_db()
    connection.begin()

    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO tx_log
                    (tx_id, user_id, product, qty, state)
                VALUES (%s, %s, %s, %s, 'STARTED')
            """, (tx_id, user, product, qty))

            cursor.execute("""
                INSERT INTO orders
                    (order_id, user, product, qty, status)
                VALUES (%s, %s, %s, %s, 'PENDING')
            """, (tx_id, user, product, qty))

        connection.commit()

    except Exception:
        connection.rollback()
        raise

    finally:
        connection.close()

    log(f"{tx_id}: STARTED")


def log_decision(tx_id, decision, amount, reason=None):
    status = (
        "CONFIRMED"
        if decision == "COMMIT"
        else "FAILED"
    )

    connection = get_db()
    connection.begin()

    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE tx_log
                SET state = %s,
                    amount = %s,
                    reason = %s
                WHERE tx_id = %s
                  AND state = 'STARTED'
            """, (decision, amount, reason, tx_id))

            if cursor.rowcount != 1:
                raise RuntimeError("Decision already recorded")

            cursor.execute("""
                UPDATE orders
                SET status = %s
                WHERE order_id = %s
            """, (status, tx_id))

        connection.commit()

    except Exception:
        connection.rollback()
        raise

    finally:
        connection.close()

    log(f"{tx_id}: decision {decision}")


def get_tx(tx_id):
    rows = db_execute("""
        SELECT * FROM tx_log
        WHERE tx_id = %s
    """, (tx_id,), fetch=True)

    return rows[0] if rows else None


def send_prepare(url, tx_id, payload):
    response = requests.post(
        f"{url}/tx/{tx_id}/prepare",
        json=payload,
        timeout=REQUEST_TIMEOUT
    )

    response.raise_for_status()

    result = response.json()

    log(f"{tx_id}: PREPARE {url} -> {result}")

    return result


def save_receipt(tx):
    receipt = {
        "order_id": tx["tx_id"],
        "tx_id": tx["tx_id"],
        "user": tx["user_id"],
        "product": tx["product"],
        "qty": tx["qty"],
        "amount": tx["amount"],
        "status": "CONFIRMED"
    }

    s3.put_object(
        Bucket=BUCKET_NAME,
        Key=f"receipts/{tx['tx_id']}.json",
        Body=json.dumps(
            receipt,
            ensure_ascii=False,
            indent=2
        ).encode("utf-8"),
        ContentType="application/json"
    )

    db_execute("""
        UPDATE tx_log
        SET receipt_done = TRUE
        WHERE tx_id = %s
    """, (tx["tx_id"],))

    log(f"{tx['tx_id']}: receipt saved to S3")


def send_decision(tx_id):
    with delivery_lock:
        tx = get_tx(tx_id)

        if not tx or tx["state"] == "STARTED":
            return

        decision = tx["state"]
        operation = decision.lower()

        expected_state = (
            "COMMITTED"
            if decision == "COMMIT"
            else "ABORTED"
        )

        participants = [
            (WAREHOUSE_URL, "warehouse_done"),
            (BANK_URL, "bank_done")
        ]

        for url, field in participants:
            if tx[field]:
                continue

            try:
                response = requests.post(
                    f"{url}/tx/{tx_id}/{operation}",
                    timeout=REQUEST_TIMEOUT
                )

                response.raise_for_status()

                result = response.json()

                if result.get("state") != expected_state:
                    raise RuntimeError(
                        f"Unexpected state: {result}"
                    )

                db_execute(f"""
                    UPDATE tx_log
                    SET {field} = TRUE
                    WHERE tx_id = %s
                """, (tx_id,))

                log(
                    f"{tx_id}: {decision} delivered "
                    f"to {url}"
                )

            except Exception as error:
                log(
                    f"{tx_id}: {url} unavailable, "
                    f"retry required: {error}"
                )

        if decision == "COMMIT" and not tx["receipt_done"]:
            try:
                save_receipt(tx)

            except Exception as error:
                log(
                    f"{tx_id}: receipt retry required: "
                    f"{error}"
                )


def recover_started():
    rows = db_execute("""
        SELECT tx_id
        FROM tx_log
        WHERE state = 'STARTED'
    """, fetch=True)

    for row in rows:
        tx_id = row["tx_id"]

        log(f"Recovery: {tx_id} STARTED -> ABORT")

        log_decision(
            tx_id,
            "ABORT",
            0,
            "coordinator_recovery"
        )


def recovery_worker():
    while True:
        try:
            rows = db_execute("""
                SELECT tx_id
                FROM tx_log
                WHERE state IN ('COMMIT', 'ABORT')
                  AND (
                      warehouse_done = FALSE
                      OR bank_done = FALSE
                      OR (
                          state = 'COMMIT'
                          AND receipt_done = FALSE
                      )
                  )
            """, fetch=True)

            for row in rows:
                send_decision(row["tx_id"])

        except Exception as error:
            log(f"Recovery worker error: {error}")

        time.sleep(RETRY_INTERVAL)


@app.post("/orders")
def create_order():
    data = request.get_json(silent=True) or {}

    user = data.get("user")
    product = data.get("product")
    qty = data.get("qty")

    if not user or not product or type(qty) is not int or qty <= 0:
        return jsonify(error="invalid_request"), 400

    tx_id = str(uuid.uuid4())

    start_tx(tx_id, user, product, qty)

    warehouse_yes = False
    bank_yes = False

    amount = 0
    reason = None
    error_code = 503

    # Phase 1: PREPARE

    try:
        warehouse = send_prepare(
            WAREHOUSE_URL,
            tx_id,
            {"product": product, "qty": qty}
        )

        warehouse_yes = warehouse.get("vote") == "YES"

        if warehouse_yes:
            amount = warehouse["amount"]

            bank = send_prepare(
                BANK_URL,
                tx_id,
                {"user": user, "amount": amount}
            )

            bank_yes = bank.get("vote") == "YES"

            if not bank_yes:
                reason = bank.get(
                    "reason",
                    "insufficient_funds"
                )
                error_code = 402

        else:
            reason = warehouse.get(
                "reason",
                "out_of_stock"
            )
            error_code = 409

    except Exception as error:
        reason = "service_unavailable"
        error_code = 503

        log(f"{tx_id}: PREPARE failed: {error}")

    log(
        f"{tx_id}: votes "
        f"warehouse={warehouse_yes}, bank={bank_yes}"
    )

    # Failure simulation window

    if DECISION_DELAY > 0:
        log(
            f"{tx_id}: decision delay "
            f"{DECISION_DELAY}s"
        )

        time.sleep(DECISION_DELAY)

    # Durable coordinator decision

    decision = (
        "COMMIT"
        if warehouse_yes and bank_yes
        else "ABORT"
    )

    log_decision(tx_id, decision, amount, reason)

    # Phase 2: COMMIT / ABORT

    threading.Thread(
        target=send_decision,
        args=(tx_id,),
        daemon=True
    ).start()

    if decision == "COMMIT":
        return jsonify(
            order_id=tx_id,
            tx_id=tx_id,
            status="CONFIRMED"
        ), 201

    return jsonify(
        order_id=tx_id,
        tx_id=tx_id,
        status="FAILED",
        error=reason or "transaction_aborted"
    ), error_code


@app.get("/orders/<order_id>")
def get_order(order_id):
    rows = db_execute("""
        SELECT order_id, user, product, qty, status
        FROM orders
        WHERE order_id = %s
    """, (order_id,), fetch=True)

    if not rows:
        return jsonify(error="order_not_found"), 404

    return jsonify(rows[0]), 200


@app.get("/tx/<tx_id>")
def transaction_state(tx_id):
    tx = get_tx(tx_id)

    if tx is None:
        return jsonify(error="tx_not_found"), 404

    return jsonify(
        tx_id=tx_id,
        state=tx["state"],
        warehouse_done=bool(tx["warehouse_done"]),
        bank_done=bool(tx["bank_done"]),
        receipt_done=bool(tx["receipt_done"]),
        reason=tx["reason"]
    )


@app.get("/state")
def get_state():
    try:
        warehouse = requests.get(
            WAREHOUSE_URL + "/state",
            timeout=REQUEST_TIMEOUT
        )
        warehouse.raise_for_status()

        bank = requests.get(
            BANK_URL + "/state",
            timeout=REQUEST_TIMEOUT
        )
        bank.raise_for_status()

        orders = {
            "CONFIRMED": 0,
            "FAILED": 0,
            "PENDING": 0
        }

        rows = db_execute("""
            SELECT status, COUNT(*) AS total
            FROM orders
            GROUP BY status
        """, fetch=True)

        for row in rows:
            orders[row["status"]] = row["total"]

        transactions = {
            "STARTED": 0,
            "COMMIT": 0,
            "ABORT": 0
        }

        rows = db_execute("""
            SELECT state, COUNT(*) AS total
            FROM tx_log
            GROUP BY state
        """, fetch=True)

        for row in rows:
            transactions[row["state"]] = row["total"]

        pending = db_execute("""
            SELECT COUNT(*) AS total
            FROM tx_log
            WHERE state = 'STARTED'
               OR warehouse_done = FALSE
               OR bank_done = FALSE
               OR (
                   state = 'COMMIT'
                   AND receipt_done = FALSE
               )
        """, fetch=True)[0]["total"]

        return jsonify(
            stock=warehouse.json()["stock"],
            balances=bank.json()["balances"],
            orders=orders,
            transactions=transactions,
            unfinished_transactions=pending
        )

    except Exception:
        app.logger.exception("State request failed")

        return jsonify(
            error="service_unavailable"
        ), 503


@app.post("/admin/reset")
def reset():
    with delivery_lock:
        try:
            pending = db_execute("""
                SELECT COUNT(*) AS total
                FROM tx_log
                WHERE state = 'STARTED'
                   OR warehouse_done = FALSE
                   OR bank_done = FALSE
                   OR (
                       state = 'COMMIT'
                       AND receipt_done = FALSE
                   )
            """, fetch=True)[0]["total"]

            if pending:
                return jsonify(
                    error="unfinished_transactions"
                ), 409

            for url in (WAREHOUSE_URL, BANK_URL):
                response = requests.post(
                    url + "/admin/reset",
                    timeout=REQUEST_TIMEOUT
                )
                response.raise_for_status()

            db_execute("DELETE FROM orders")
            db_execute("DELETE FROM tx_log")

            paginator = s3.get_paginator(
                "list_objects_v2"
            )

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

            return jsonify(
                error="service_unavailable"
            ), 503


if __name__ == "__main__":
    init_db()

    log(f"Coordinator started, DECISION_DELAY={DECISION_DELAY}")

    recover_started()

    threading.Thread(
        target=recovery_worker,
        daemon=True
    ).start()

    app.run(
        host="0.0.0.0",
        port=8080,
        threaded=True,
        use_reloader=False
    )