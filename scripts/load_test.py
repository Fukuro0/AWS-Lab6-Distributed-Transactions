import time
import requests
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

URL = "http://127.0.0.1:8080"
BUYERS = 20

barrier = Barrier(BUYERS)


def purchase(user):
    barrier.wait()
    start = time.perf_counter()

    response = requests.post(
        f"{URL}/orders",
        json={
            "user": user,
            "product": "p1",
            "qty": 1
        },
        timeout=60
    )

    elapsed = time.perf_counter() - start

    return user, response.status_code, elapsed


with ThreadPoolExecutor(max_workers=BUYERS) as executor:
    results = list(executor.map(
        purchase,
        [f"u{i}" for i in range(1, BUYERS + 1)]
    ))

for user, status, elapsed in results:
    print(f"{user}: HTTP {status}, {elapsed:.3f} s")

counts = Counter(status for _, status, _ in results)
average = sum(t for _, _, t in results) / BUYERS

print("\n--- Results ---")

for status, count in sorted(counts.items()):
    print(f"HTTP {status}: {count}")

print(f"Average response time: {average:.3f} s")