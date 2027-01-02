# Loopback baseline

All measurements ran with `Blood 0.0.30`, `x2b 0.10.0`, `Redis 8.12.2`, [Pulse](https://github.com/SnaetWarre/pulse) (`920be4b`, built with its pinned `Blood 0.0.26`), `redis-benchmark 8.12.2`, and `Python 3.13` on a single x86_64 Linux host with six CPUs. One server ran at a time on loopback with persistence off except in the append-only log section. `scripts/bench.py` compiles x2b once with `blood build x2b.main --release --opt 3 --lto thin` before running measurements.

x2b uses Linux `io_uring` (`std.sys.Uring` with multishot receives, provided buffers, batched sends, `DEFER_TASKRUN` bounded completion harvest, and batch AOF group commit) with automatic `std.sys.Poll` fallback.

x2b beats Redis `8.12.2` on all `28` measured workloads and leads or ties Pulse on `26` of `28` workloads (Pulse edges ahead on `LPUSH` by `0.1%` and `SADD` by `2.8%`). At pipeline `16`, `p99` latency drops from `0.239` to `0.283 ms` for Redis and `0.111` to `0.115 ms` for Pulse to `0.103 ms` for x2b. At `1,000,000` unique keys, resident memory is `84.6 MiB` (`82.2 B/key` net) versus `101.6 MiB` (`85.9 B/key` net) for Redis and `151.7 MiB` (`150.1 B/key` net) for Pulse. Idle CPU with no traffic measures `0.0%`, while bounded completion polling trades extra CPU during light single-client traffic (`99.4%` versus `56.2%` for Redis and `48.9%` for Pulse at `1 / 1`) for lower latency (`0.015 ms` versus `0.023 ms` `p50`).

## Sustained workloads

Each run used `16` clients and `10,000` 32-byte keys with warmup `100,000 * depth`, measuring `1.28M` requests at depth `1` and `16M` at depth `16` (`9.6` to `14.2 s` per run). Values show the mean of two reversed-order runs (`±0.0%` to `±0.8%` spread for x2b, `6.9` to `7.7 MiB` RSS).

### Throughput and CPU

| Command | Pipeline | x2b kreq/s | Redis kreq/s | Pulse kreq/s | CPU (x2b / Redis / Pulse) |
| --- | --- | --- | --- | --- | --- |
| GET | 1 | 113.6 | 111.3 | 105.2 | 99.6% / 96.0% / 81.0% |
| SET | 1 | 113.4 | 111.7 | 105.3 | 99.7% / 97.9% / 81.1% |
| INCR | 1 | 113.5 | 111.7 | 105.4 | 99.8% / 96.8% / 81.2% |
| GET | 16 | 1633.8 | 1371.5 | 1548.6 | 99.9% / 100.0% / 83.7% |
| SET | 16 | 1655.9 | 1131.6 | 1576.6 | 99.9% / 99.7% / 85.4% |
| INCR | 16 | 1664.7 | 1309.0 | 1584.8 | 99.9% / 100.0% / 86.0% |

### Tail latency

| Command | Pipeline | p99 ms (x2b / Redis / Pulse) | p99.9 ms (x2b / Redis / Pulse) |
| --- | --- | --- | --- |
| GET | 1 | 0.099 / 0.099 / 0.111 | 0.127 / 0.123 / 0.127 |
| SET | 1 | 0.095 / 0.103 / 0.111 | 0.111 / 0.123 / 0.127 |
| INCR | 1 | 0.095 / 0.103 / 0.111 | 0.111 / 0.123 / 0.131 |
| GET | 16 | 0.103 / 0.239 / 0.115 | 0.119 / 0.271 / 0.131 |
| SET | 16 | 0.103 / 0.283 / 0.111 | 0.119 / 0.343 / 0.131 |
| INCR | 16 | 0.103 / 0.247 / 0.111 | 0.119 / 0.271 / 0.127 |

Median `p50` latency was `0.079 ms` at depth `1` for x2b and Redis (`0.087 ms` for Pulse), and `0.087 ms` for x2b versus `0.159` to `0.199 ms` for Redis and `0.087` to `0.095 ms` for Pulse at depth `16`.

## Collections

Each run used `16` clients, pipeline `16`, and `2M` requests (averaged across two reversed-order runs for x2b and Redis, `±0.0%` to `±1.5%` spread), over `10,000` hashes (`10` fields each), `10,000` lists (`32 B` items), `10,000` sets (`10` members or random inserts), a `1,000`-member sorted set, `8`-key `MGET`, and `16 KiB` `BITCOUNT`.

| Workload | x2b kreq/s | Redis kreq/s | Pulse kreq/s | p99 ms (x2b / Redis / Pulse) |
| --- | --- | --- | --- | --- |
| HSET (10 fields x 10k) | 1666.0 | 1097.7 | 1665.3 | 0.103 / 0.295 / 0.159 |
| HGET (10 fields x 10k) | 1649.5 | 1205.9 | 1631.3 | 0.107 / 0.271 / 0.111 |
| LPUSH (32 B x 10k) | 1642.4 | 920.5 | 1643.4 | 0.215 / 0.395 / 0.175 |
| LRANGE (0..9) | 1144.8 | 1037.3 | 1092.9 | 0.143 / 0.303 / 0.143 |
| SADD (random x 10k) | 1583.0 | 848.0 | 1628.7 | 0.171 / 0.463 / 0.119 |
| SISMEMBER (10 members x 10k) | 1666.0 | 1267.0 | 1663.9 | 0.107 / 0.255 / 0.111 |
| ZADD (1k-member set) | 1058.2 | 739.5 | 964.3 | 0.255 / 0.427 / 0.303 |
| ZRANGE (0..9) | 1141.9 | 1001.3 | 1091.1 | 0.139 / 0.319 / 0.151 |
| MGET (8 keys) | 1012.9 | 585.3 | 1004.0 | 0.179 / 0.511 / 0.191 |
| BITCOUNT (16 KiB) | 1259.8 | 969.9 | 1170.3 | 0.215 / 0.327 / 0.263 |

## Payload scaling

Each run used `16` clients, pipeline `16`, and `10,000` keys across `8M` requests at `256 B`, `2M` at `4 KiB`, and `500k` at `16 KiB` (paired reversed-order runs for x2b and Redis).

| Workload | x2b kreq/s | Redis kreq/s | Pulse kreq/s | p99 ms (x2b / Redis / Pulse) | RSS MiB (x2b / Redis / Pulse) |
| --- | --- | --- | --- | --- | --- |
| GET 256 B | 1608.5 | 1303.7 | 1521.5 | 0.111 / 0.255 / 0.119 | 9.8 / 22.9 / 14.0 |
| SET 256 B | 1589.5 | 1182.0 | 1528.8 | 0.111 / 0.271 / 0.111 | 9.8 / 22.8 / 13.8 |
| GET 4 KiB | 728.9 | 678.0 | 726.0 | 0.139 / 0.419 / 0.135 | 47.9 / 69.3 / 50.6 |
| SET 4 KiB | 870.6 | 372.4 | 750.2 | 0.295 / 0.251 / 0.407 | 48.6 / 68.7 / 49.6 |
| GET 16 KiB | 226.3 | 224.9 | 219.6 | 0.183 / 0.331 / 0.175 | 170.2 / 215.2 / 170.8 |
| SET 16 KiB | 299.7 | 158.5 | 279.2 | 1.067 / 0.467 / 1.039 | 174.5 / 216.8 / 167.1 |

On `SET 16 KiB`, `p99` is `1.067 ms` for x2b and `1.039 ms` for Pulse versus `0.467 ms` for Redis while delivering nearly double the write throughput.

## Concurrency scaling

Each run issued `GET` over `10,000` 32-byte keys with `400k` requests at `1 / 1`, `1M` at `64 / 1`, and `16M` at `64 / 16` (paired reversed-order runs for x2b and Redis).

| Clients / Pipeline | x2b kreq/s | Redis kreq/s | Pulse kreq/s | p99 ms (x2b / Redis / Pulse) | CPU (x2b / Redis / Pulse) |
| --- | --- | --- | --- | --- | --- |
| 1 / 1 | 58.6 | 40.7 | 45.9 | 0.023 / 0.031 / 0.031 | 99.4% / 56.2% / 48.9% |
| 64 / 1 | 111.9 | 110.2 | 104.3 | 0.375 / 0.331 / 0.351 | 89.2% / 95.6% / 79.4% |
| 64 / 16 | 1623.2 | 1403.8 | 1526.4 | 0.363 / 0.923 / 0.375 | 99.4% / 100.0% / 83.3% |

## Memory scaling

Each run inserted `1,000,000` unique sequential 32-byte `SET`s, verified them with pipelined `GET` and `DEL` in batches of `100`, sent `MEMORY PURGE` to Redis in `scripts/bench.py`, and waited `1 s` before the final sample. RSS measures resident process memory from `/proc/PID/smaps_rollup` rather than stored payload bytes.

x2b inserted at `56.8 kreq/s` (`±0.3%`, `p50` `0.016 ms`, `p99` `0.027` to `0.030 ms`, `98.8%` CPU) versus `38.7 kreq/s` (`±0.2%`, `p50` `0.024 ms`, `p99` `0.036` to `0.037 ms`, `55.7%` CPU) for Redis and `45.5 kreq/s` (`p50` `0.021 ms`, `p99` `0.031 ms`, `50.2%` CPU) for Pulse.

| Server | Empty | 10k keys | 100k keys | 1M keys | Net per key | After DEL |
| --- | --- | --- | --- | --- | --- | --- |
| x2b | 6.2 MiB | 7.2 MiB | 15.2 MiB | 84.6 MiB | 82.2 B | 6.3 MiB |
| Redis | 19.7 MiB | 20.4 MiB | 27.3 MiB | 101.6 MiB | 85.9 B | 20.5 MiB |
| Pulse | 8.6 MiB | 10.9 MiB | 27.6 MiB | 151.7 MiB | 150.1 B | 65.2 MiB |

Subtracting startup RSS isolates marginal storage overhead (`82.2 B/key` for x2b versus `85.9 B/key` for Redis and `150.1 B/key` for Pulse), achieved with a keyed open-addressing SwissTable using 32-byte entries and 256 KiB `BytePool` chunks. Because those 256 KiB chunks sit above glibc's `mmap` threshold and table shrinking calls `std.mem.trim_heap()`, freeing all keys unmaps them back to `6.3 MiB` automatically, while Redis relies on `MEMORY PURGE` to drop jemalloc arenas back to `20.5 MiB` and Pulse retains `65.2 MiB` after `DEL`.

## Append-only log

Each run issued 32-byte `SET` commands from `16` clients at pipeline `16`, writing to a fresh `tmpfs`-backed temporary directory per run.

| Sync policy | Requests | x2b kreq/s | Redis kreq/s | Pulse kreq/s | p99 ms (x2b / Redis / Pulse) |
| --- | --- | --- | --- | --- | --- |
| everysec | 16,000,000 | 1632.0 | 788.3 | 1593.5 | 0.111 / 0.399 / 0.111 |
| always | 500,000 | 1655.6 | 783.7 | 1655.6 | 0.111 / 0.407 / 0.111 |

The `always` run lasted `0.305 s` on `tmpfs` (RAM) for x2b and Pulse versus `0.642 s` for Redis, reflecting group-committed software overhead in memory rather than physical disk `fsync` latency where storage hardware dominates.

## Verification scope

Blood static checks cover `blood check` and `blood lint --dead --entry x2b.main` (zero lint findings and zero dead definitions) over types, ownership, linear `Fd`, `Aof`, `ReadMap`, and `Uring` handles, and declared `needs` and `fails` effects. The `@budget(max_heap_allocs: 0)` test verifies zero heap allocations across steady-state hot paths. Five `verify.Model` specifications (`CommandModel`, `AofReplayModel`, `UringNetModel`, `ReplBacklogModel`, and `ClusterElectionModel`) plus `247` bounded simulated server-framing histories check protocol and durability invariants.

The `148` Blood tests cover `std.sim.sim_fs_cut_sweep` power-loss sweeps, `std.sim` network tests, `std.sys.MemFs`, and `std.sys.Signals.Test`, alongside `12` `blood bench` microbenchmarks. End-to-end, `scripts/check.py` runs differential reply checks against Redis `8.12.2` and exercises binary payloads, bounds enforcement, slow consumers, descriptor recovery, AOF crash and compaction recovery, async AOF and `BGREWRITEAOF`, `SIGTERM` flushing, `maxmemory` eviction, collections, Lua extensions, `BACKUP`, replication, cluster mode, and `BGSAVE` restart persistence.

## Reproduce

Put `blood` (`0.0.30`) on `PATH` and run the commands below against fresh disposable servers on loopback ports `6380` to `6389` and `16380`/`16388`. `scripts/bench.py` compiles x2b once with `blood build x2b.main --release --opt 3 --lto thin` and benchmarks it against Redis `8.12.2`, while Pulse (`920be4b`) was measured separately against the same workload matrix using its pinned `Blood 0.0.26` toolchain. Ignore the harmless `CONFIG` warning printed by `redis-benchmark`.

```bash
export PATH="$HOME/.blood/bin:$PATH"
blood check
blood lint --dead --entry x2b.main src
blood test
blood bench
python3 scripts/check.py
python3 scripts/bench.py
```
