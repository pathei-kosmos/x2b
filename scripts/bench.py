"""Reproduce the loopback benchmark measurements with fresh servers."""

import os
import re
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from check import frame, reply, server

KEYS = 10000
INSERT_VALUE = b"x" * 32
RESULTS = []


def record_result(label, engine, workload, rps, p50, p99, p999, wall, cpu_pct, rss):
    RESULTS.append((label, engine, workload, rps, p50, p99, p999, wall, cpu_pct, rss))


def print_summary():
    grouped = {}
    for label, engine, workload, rps, p50, p99, p999, wall, cpu_pct, rss in RESULTS:
        grouped.setdefault((label, workload, engine), []).append(rps)
    pairs = {}
    for (label, workload, engine), vals in grouped.items():
        if label in ("core", "collections", "payload", "conc", "insert"):
            pairs.setdefault((label, workload), {})[engine] = vals
    if not pairs:
        return
    print("\nSummary (paired avg rps, ±spread):", flush=True)
    for (label, workload), by_eng in pairs.items():
        parts = []
        for eng in ("x2b", "Redis"):
            vals = by_eng.get(eng)
            if not vals:
                continue
            avg = sum(vals) / len(vals)
            spread = (max(vals) - min(vals)) / (2.0 * avg) * 100.0 if len(vals) > 1 and avg > 0 else 0.0
            parts.append(f"{eng}={avg:.0f} (±{spread:.1f}%)")
        if parts:
            print(f"  {label} {workload}: " + "  ".join(parts), flush=True)


@contextmanager
def x2b_binary():
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, "x2b")
        subprocess.check_call([
            "blood", "build", "x2b.main", "--release",
            "--opt", "3", "--lto", "thin", "-o", path,
        ], stdout=subprocess.DEVNULL)
        yield path


def cpu_seconds(pid):
    stat = Path(f"/proc/{pid}/stat").read_text()
    fields = stat.rsplit(")", 1)[1].split()
    return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")


def rss_kib(pid):
    for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines():
        if line.startswith("Rss:"):
            return int(line.split()[1])
    raise ValueError("Missing server RSS")


def parse_benchmark(text):
    rps_match = re.search(r"throughput summary:\s*([0-9.]+)\s+requests per second", text)
    if rps_match is None:
        raise ValueError("Missing throughput summary in redis-benchmark output")
    rps = float(rps_match.group(1))

    lines = text.splitlines()
    p50 = p99 = None
    for i, line in enumerate(lines):
        if re.search(r"\bavg\s+min\s+p50\s+p95\s+p99\s+max\b", line) and i + 1 < len(lines):
            cols = lines[i + 1].split()
            p50 = float(cols[2])
            p99 = float(cols[4])
            break
    if p50 is None or p99 is None:
        raise ValueError("Missing latency summary table in redis-benchmark output")

    p999 = p99
    for line in lines:
        match = re.match(r"^\s*([0-9.]+)%\s*<=\s*([0-9.]+)\s*milliseconds", line)
        if match and float(match.group(1)) >= 99.9:
            p999 = float(match.group(2))
            break

    return rps, p50, p99, p999


def preload(sock, reader, count, value):
    batch = max(1, min(100, 65536 // max(len(value), 1)))
    for base in range(0, count, batch):
        end = min(base + batch, count)
        sock.sendall(b"".join(frame(b"SET", b"k%012d" % i, value) for i in range(base, end)))
        expected = b"+OK\r\n" * (end - base)
        assert reader.read(len(expected)) == expected


def get(sock, reader, index):
    sock.sendall(frame(b"GET", b"k%012d" % index))
    data = reply(reader)
    assert data.startswith(b"$") and data != b"$-1\r\n"
    return data.split(b"\r\n", 1)[1][:-2]


def verify_keys(sock, reader, count, command, expected_value, fallback_value=None):
    batch = max(1, min(100, 65536 // max(len(expected_value), 1)))
    total = 0
    matched = 0
    for base in range(0, count, batch):
        end = min(base + batch, count)
        sock.sendall(b"".join(frame(b"GET", b"k%012d" % i) for i in range(base, end)))
        for _ in range(end - base):
            data = reply(reader)
            assert data.startswith(b"$") and data != b"$-1\r\n"
            body = data.split(b"\r\n", 1)[1][:-2]
            if command == "INCR":
                total += int(body)
            elif fallback_value is not None:
                assert body in (expected_value, fallback_value)
                if body == expected_value:
                    matched += 1
            else:
                assert body == expected_value
    if fallback_value is not None:
        assert matched > int(count * 0.9)
    return total


def benchmark(redis, command, depth, clients, payload, count, label, env=None, aof_args=None, binary=None):
    with server(redis, env=env, aof_args=aof_args, binary=binary) as (sock, reader, pid):
        port = sock.getpeername()[1]
        value = b"x" * payload
        initial = {"INCR": b"0", "GET": value, "SET": b"y" * payload}[command]
        args = [command, "k__rand_int__"]
        if command == "SET":
            args.append(value.decode())

        def run(n):
            return subprocess.check_output([
                "redis-benchmark", "-h", "127.0.0.1", "-p", str(port),
                "-c", str(clients), "-P", str(depth), "-r", str(KEYS), "--seed", "42",
                "-n", str(n), *args], text=True, stderr=subprocess.DEVNULL)

        warmup = max(10000, min(count // 4, 100000 * depth))
        for phase in range(2):
            preload(sock, reader, KEYS, initial)
            if phase == 0:
                run(warmup)
        assert get(sock, reader, 0) == initial
        assert get(sock, reader, KEYS - 1) == initial
        verify_keys(sock, reader, KEYS, "GET", initial)

        cpu_start = cpu_seconds(pid)
        t0 = time.monotonic()
        output = run(count)
        wall = time.monotonic() - t0
        cpu_pct = (cpu_seconds(pid) - cpu_start) / wall * 100.0
        rss = rss_kib(pid)
        rps, p50, p99, p999 = parse_benchmark(output)

        fallback = initial if (command == "SET" and count < KEYS * 16) else None
        total = verify_keys(sock, reader, KEYS, command, value, fallback_value=fallback)
        if command == "INCR":
            assert total == count

        print(
            label,
            "Redis" if redis else "x2b",
            command,
            f"c={clients}",
            f"P={depth}",
            f"B={payload}",
            f"{rps:.2f}",
            f"{p50:.3f}",
            f"{p99:.3f}",
            f"{p999:.3f}",
            f"{wall:.3f}",
            f"{cpu_pct:.1f}",
            rss,
            flush=True,
        )
        record_result(
            label,
            "Redis" if redis else "x2b",
            f"{command} c={clients} P={depth} B={payload}",
            rps, p50, p99, p999, wall, cpu_pct, rss,
        )


def bench_collection(redis, name, args, preload_fn, verify_fn, count=2000000, clients=16, depth=16, binary=None):
    with server(redis, binary=binary) as (sock, reader, pid):
        port = sock.getpeername()[1]

        def run(n):
            return subprocess.check_output([
                "redis-benchmark", "-h", "127.0.0.1", "-p", str(port),
                "-c", str(clients), "-P", str(depth), "-r", str(KEYS), "--seed", "42",
                "-n", str(n), *args], text=True, stderr=subprocess.DEVNULL)

        preload_fn(sock, reader)
        run(min(count // 10, 100000))
        preload_fn(sock, reader)

        cpu_start = cpu_seconds(pid)
        t0 = time.monotonic()
        output = run(count)
        wall = time.monotonic() - t0
        cpu_pct = (cpu_seconds(pid) - cpu_start) / wall * 100.0
        rss = rss_kib(pid)
        rps, p50, p99, p999 = parse_benchmark(output)
        verify_fn(sock, reader)

        print(
            "collections",
            "Redis" if redis else "x2b",
            name,
            f"c={clients}",
            f"P={depth}",
            f"{rps:.2f}",
            f"{p50:.3f}",
            f"{p99:.3f}",
            f"{p999:.3f}",
            f"{wall:.3f}",
            f"{cpu_pct:.1f}",
            rss,
            flush=True,
        )
        record_result(
            "collections",
            "Redis" if redis else "x2b",
            f"{name} c={clients} P={depth}",
            rps, p50, p99, p999, wall, cpu_pct, rss,
        )


def run_collections(binary):
    val32 = b"v" * 32
    bmp = b"\xaa" * 16384

    def preload_hash(sock, reader):
        fields = []
        for fi in range(10):
            fields.append(b"f%d" % fi)
            fields.append(val32)
        for base in range(0, KEYS, 50):
            end = min(base + 50, KEYS)
            sock.sendall(b"".join(frame(b"HSET", b"h%012d" % i, *fields) for i in range(base, end)))
            for _ in range(end - base):
                assert reply(reader).startswith(b":")

    def verify_hash(sock, reader):
        sock.sendall(frame(b"HGET", b"h000000000000", b"f5"))
        assert reply(reader) == b"$32\r\n" + val32 + b"\r\n"

    def preload_list(sock, reader):
        sock.sendall(frame(b"DEL", b"lst"))
        assert reply(reader).startswith(b":")
        sock.sendall(frame(b"LPUSH", b"lst", *[b"m%03d" % i for i in range(100)]))
        assert reply(reader) == b":100\r\n"

    def verify_lpush(sock, reader):
        sock.sendall(frame(b"LLEN", b"l000000000000"))
        assert int(reply(reader)[1:-2]) >= 1

    def verify_lrange(sock, reader):
        sock.sendall(frame(b"LRANGE", b"lst", b"0", b"9"))
        assert reply(reader).startswith(b"*10\r\n")

    def preload_set(sock, reader):
        members = [b"m%d" % mi for mi in range(10)]
        for base in range(0, KEYS, 50):
            end = min(base + 50, KEYS)
            sock.sendall(b"".join(frame(b"SADD", b"s%012d" % i, *members) for i in range(base, end)))
            for _ in range(end - base):
                assert reply(reader).startswith(b":")

    def verify_sadd(sock, reader):
        sock.sendall(frame(b"SCARD", b"s000000000000"))
        assert int(reply(reader)[1:-2]) >= 1

    def verify_sismember(sock, reader):
        sock.sendall(frame(b"SISMEMBER", b"s000000000000", b"m5"))
        assert reply(reader) == b":1\r\n"

    def preload_zset(sock, reader):
        sock.sendall(frame(b"DEL", b"zs"))
        assert reply(reader).startswith(b":")
        for base in range(0, 1000, 100):
            members = []
            for i in range(base, base + 100):
                members.append(str(i).encode())
                members.append(b"m%04d" % i)
            sock.sendall(frame(b"ZADD", b"zs", *members))
            assert reply(reader).startswith(b":")

    def verify_zset(sock, reader):
        sock.sendall(frame(b"ZCARD", b"zs"))
        assert int(reply(reader)[1:-2]) >= 1000

    def preload_mget(sock, reader):
        preload(sock, reader, KEYS, val32)

    def verify_mget(sock, reader):
        sock.sendall(frame(b"MGET", *[b"k%012d" % i for i in range(8)]))
        assert reply(reader).startswith(b"*8\r\n")

    def preload_bmp(sock, reader):
        sock.sendall(frame(b"SET", b"bm", bmp))
        assert reply(reader) == b"+OK\r\n"

    def verify_bmp(sock, reader):
        sock.sendall(frame(b"BITCOUNT", b"bm"))
        assert int(reply(reader)[1:-2]) == 16384 * 4

    def noop(sock, reader):
        pass

    specs = [
        ("HSET", ["HSET", "h__rand_int__", "f5", val32.decode()], preload_hash, verify_hash),
        ("HGET", ["HGET", "h__rand_int__", "f5"], preload_hash, verify_hash),
        ("LPUSH", ["LPUSH", "l__rand_int__", val32.decode()], noop, verify_lpush),
        ("LRANGE", ["LRANGE", "lst", "0", "9"], preload_list, verify_lrange),
        ("SADD", ["SADD", "s__rand_int__", "m__rand_int__"], noop, verify_sadd),
        ("SISMEMBER", ["SISMEMBER", "s__rand_int__", "m5"], preload_set, verify_sismember),
        ("ZADD", ["ZADD", "zs", "__rand_int__", "m__rand_int__"], preload_zset, verify_zset),
        ("ZRANGE", ["ZRANGE", "zs", "0", "9"], preload_zset, verify_zset),
        ("MGET8", ["MGET", *["k__rand_int__" for _ in range(8)]], preload_mget, verify_mget),
        ("BITCOUNT16K", ["BITCOUNT", "bm"], preload_bmp, verify_bmp),
    ]
    for order in [(False, True), (True, False)]:
        for name, args, pre, ver in specs:
            for redis in order:
                bench_collection(redis, name, args, pre, ver, binary=binary)


def insert(redis, binary=None):
    # Unique keys need a sequential generator. redis-benchmark samples with replacement.
    with server(redis, binary=binary) as (sock, reader, pid):
        for _ in range(1000):
            sock.sendall(frame(b"SET", b"warm", INSERT_VALUE) + frame(b"DEL", b"warm"))
            assert reader.read(9) == b"+OK\r\n:1\r\n"
        rss = [rss_kib(pid)]
        latencies = []
        prefix = b"*3\r\n$3\r\nSET\r\n$13\r\n"
        suffix = b"\r\n$32\r\n" + INSERT_VALUE + b"\r\n"
        cpu_start = cpu_seconds(pid)
        start = time.monotonic_ns()
        for i in range(1000000):
            packet = prefix + (b"k%012d" % i) + suffix
            sent = time.monotonic_ns()
            sock.sendall(packet)
            assert reader.readline() == b"+OK\r\n"
            latencies.append(time.monotonic_ns() - sent)
            if i + 1 in (10000, 100000, 1000000):
                rss.append(rss_kib(pid))
        elapsed = (time.monotonic_ns() - start) / 1e9
        cpu_pct = (cpu_seconds(pid) - cpu_start) / elapsed * 100.0

        for cmd, expected in [(b"GET", b"$32\r\n" + INSERT_VALUE + b"\r\n"), (b"DEL", b":1\r\n")]:
            for base in range(0, 1000000, 100):
                sock.sendall(b"".join(frame(cmd, b"k%012d" % i) for i in range(base, base + 100)))
                assert reader.read(len(expected) * 100) == expected * 100
        if redis:
            sock.sendall(frame(b"MEMORY", b"PURGE"))
            assert reader.readline() == b"+OK\r\n"
        time.sleep(1)
        rss.append(rss_kib(pid))

        sorted_lat = sorted(latencies)
        p50 = sorted_lat[499999] / 1e6
        p99 = sorted_lat[989999] / 1e6
        p999 = sorted_lat[998999] / 1e6
        print(
            "insert",
            "Redis" if redis else "x2b",
            f"{1000000 / elapsed:.2f}",
            f"{p50:.3f}",
            f"{p99:.3f}",
            f"{p999:.3f}",
            f"{elapsed:.3f}",
            f"{cpu_pct:.1f}",
            rss,
            flush=True,
        )
        record_result(
            "insert",
            "Redis" if redis else "x2b",
            "SET-1M-unique",
            1000000 / elapsed, p50, p99, p999, elapsed, cpu_pct, rss,
        )


def run_core(binary):
    for order in [(False, True), (True, False)]:
        for depth in (1, 16):
            for cmd in ("GET", "SET", "INCR"):
                for redis in order:
                    benchmark(redis, cmd, depth, 16, 32, 1280000 if depth == 1 else 16000000, "core", binary=binary)


def run_matrix(binary):
    for order in [(False, True), (True, False)]:
        for payload, count in [(256, 8000000), (4096, 2000000), (16384, 500000)]:
            for cmd in ("GET", "SET"):
                for redis in order:
                    benchmark(redis, cmd, 16, 16, payload, count, "payload", binary=binary)
    for order in [(False, True), (True, False)]:
        for clients, depth, count in [(1, 1, 400000), (64, 1, 1000000), (64, 16, 16000000)]:
            for redis in order:
                benchmark(redis, "GET", depth, clients, 32, count, "conc", binary=binary)


def run_insert(binary):
    for redis in (False, True, True, False):
        insert(redis, binary=binary)


def run_aof(binary):
    for sync, count in [("everysec", 16000000), ("always", 500000)]:
        label = f"aof-{sync}-tmpfs"
        with tempfile.TemporaryDirectory() as directory:
            aof_path = os.path.join(directory, "x2b.aof")
            benchmark(
                False,
                "SET",
                16,
                16,
                32,
                count,
                label,
                env={"X2B_AOF": aof_path, "X2B_AOF_SYNC": sync},
                binary=binary,
            )
        with tempfile.TemporaryDirectory():
            benchmark(
                True,
                "SET",
                16,
                16,
                32,
                count,
                label,
                aof_args=["--appendonly", "yes", "--appendfsync", sync],
                binary=binary,
            )


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "all"
    if mode not in ("core", "collections", "matrix", "insert", "aof", "all"):
        raise SystemExit(f"Unknown mode: {mode}")
    with x2b_binary() as binary:
        if mode == "core":
            run_core(binary)
        elif mode == "collections":
            run_collections(binary)
        elif mode == "matrix":
            run_matrix(binary)
        elif mode == "insert":
            run_insert(binary)
        elif mode == "aof":
            run_aof(binary)
        else:
            run_core(binary)
            run_collections(binary)
            run_matrix(binary)
            run_insert(binary)
            run_aof(binary)
    print_summary()
