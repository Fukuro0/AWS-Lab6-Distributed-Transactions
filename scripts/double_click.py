import requests
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

URL = "http://127.0.0.1:8080"
barrier = Barrier(2)


def purchase(number):
    barrier.wait()

    response = requests.post(
        f"{URL}/orders",
        json={
            "user": "u1",
            "product": "p1",
            "qty": 1
        },
        timeout=60
    )

    return number, response.status_code, response.text


with ThreadPoolExecutor(max_workers=2) as executor:
    results = list(executor.map(purchase, [1, 2]))

for number, status, body in results:
    print(f"Request {number}: HTTP {status}")
    print(body)