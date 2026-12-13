#!/bin/bash

RESULTS=$(mktemp -d)

for i in $(seq 1 20); do
    (
        curl -s --max-time 120 \
        -o "$RESULTS/body_$i.json" \
        -w "%{http_code} %{time_total}\n" \
        -X POST http://127.0.0.1:8080/orders \
        -H "Content-Type: application/json" \
        -d "{\"user\":\"u$i\",\"product\":\"p1\",\"qty\":1}" \
        > "$RESULTS/result_$i.txt"
    ) &
done

wait

for i in $(seq 1 20); do
    echo "User u$i: $(cat "$RESULTS/result_$i.txt")"
done

echo "HTTP status summary:"
cat "$RESULTS"/result_*.txt | awk '{print $1}' | sort | uniq -c

echo "Average request time:"
awk '{sum+=$2} END {printf "%.4f seconds\n", sum/NR}' "$RESULTS"/result_*.txt

rm -rf "$RESULTS"
