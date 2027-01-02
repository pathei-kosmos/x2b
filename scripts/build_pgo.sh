#!/usr/bin/env bash
set -euo pipefail

OUT="${1:-./x2b}"
PORT=16381
TMPDIR="$(mktemp -d)"
cleanup() {
    if [[ -n "${SRV_PID:-}" ]] && kill -0 "$SRV_PID" 2>/dev/null; then
        kill -TERM "$SRV_PID" 2>/dev/null || true
        wait "$SRV_PID" 2>/dev/null || true
    fi
    rm -rf "$TMPDIR"
}
trap cleanup EXIT

blood build x2b.main --release --opt 3 --lto thin --pgo generate -o "$TMPDIR/x2b-pgo"

env -u X2B_ADDR -u X2B_MAX_CLIENTS -u X2B_AOF -u X2B_AOF_SYNC -u X2B_AOF_AUTO_COMPACT -u X2B_MAX_MEMORY -u X2B_EVICTION -u X2B_PASSWORD \
    LLVM_PROFILE_FILE="$TMPDIR/x2b-%p.profraw" "$TMPDIR/x2b-pgo" --port "$PORT" &
SRV_PID=$!
READY=0
for _ in $(seq 1 50); do
    if python3 -c "import socket; s=socket.create_connection(('127.0.0.1',$PORT),0.1); s.close()" 2>/dev/null; then
        READY=1
        break
    fi
    sleep 0.1
done
if [[ "$READY" -ne 1 ]]; then
    echo "PGO training server failed to listen on 127.0.0.1:$PORT" >&2
    exit 1
fi

redis-benchmark -q -h 127.0.0.1 -p "$PORT" -c 16 -P 16 -n 50000 -r 10000 -t set,get,incr,hset,lpush,sadd,lpop,mset,mget >/dev/null
redis-benchmark -q -h 127.0.0.1 -p "$PORT" -c 1 -P 1 -n 20000 -r 10000 -t get,set,incr >/dev/null
redis-benchmark -q -h 127.0.0.1 -p "$PORT" -c 16 -P 16 -n 20000 -r 100000 GET miss:__rand_int__ >/dev/null
redis-benchmark -q -h 127.0.0.1 -p "$PORT" -c 16 -P 16 -n 20000 -r 50000 SET ex:__rand_int__ value EX 60 >/dev/null
redis-benchmark -q -h 127.0.0.1 -p "$PORT" -c 16 -P 16 -n 20000 -r 50000 GET ex:__rand_int__ >/dev/null
redis-benchmark -q -h 127.0.0.1 -p "$PORT" -c 16 -P 16 -n 50000 -r 250000 -t set,get >/dev/null
redis-benchmark -q -h 127.0.0.1 -p "$PORT" -c 16 -P 16 -n 20000 -r 250000 ZADD zbench __rand_int__ m:__rand_int__ >/dev/null

kill -TERM "$SRV_PID"
wait "$SRV_PID"
SRV_PID=""

llvm-profdata merge -output="$TMPDIR/x2b.profdata" "$TMPDIR"/x2b-*.profraw
blood build x2b.main --release --opt 3 --lto thin --pgo "use=$TMPDIR/x2b.profdata" -o "$OUT"
echo "Built PGO binary at $OUT"
