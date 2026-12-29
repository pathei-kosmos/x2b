<h1 align="center">
  <img alt="x2b" src="assets/x2b_logo.png" width="220">
</h1>

<p align="center"><strong>Standalone in-memory key-value server in Blood.</strong></p>

<p align="center"><code>RESP2 / RESP3</code> · <code>io_uring(7)</code> · <code>AVX2 SIMD</code> · <code>Binary AOF</code> · <code>Blood 0.0.26</code></p>

x2b is a compact standalone Redis-compatible server written in [Blood](https://blood-lang.org/), with zero external runtime dependencies and zero C FFI. It listens on `127.0.0.1:6380` by default.

```bash
blood run --release
```

> [!CAUTION]
> x2b is not production-ready. Blood is still in pre-alpha, with unaudited cryptography and known ownership-checker gaps.

## 📦 Getting started

You need Blood `0.0.26` (pinned in [package.blood](package.blood), requiring Clang 16+) and a RESP2/RESP3 client such as `redis-cli`. The `verify` dependency in [package.lock](package.lock) is test-only.

```bash
blood build --release --opt 3 --lto thin
./x2b
./x2b --host 127.0.0.1 --port 6380 --aof x2b.aof --aof-sync everysec --requirepass secret
# Optional Linux PGO build:
./scripts/build_pgo.sh ./x2b
```

CLI flags override matching environment variables:

| Flag | Env variable | Default | Purpose |
| --- | --- | --- | --- |
| `--host` / `--port` / `--addr` | `X2B_ADDR` | `127.0.0.1:6380` | Listen address (`localhost` maps to `127.0.0.1`) |
| `--maxclients` | `X2B_MAX_CLIENTS` | `1024` | Concurrent client cap |
| `--aof` | `X2B_AOF` | disabled | Binary AOF file path |
| `--aof-sync` | `X2B_AOF_SYNC` | `everysec` | Sync policy (`everysec`, `always`, or `no`) |
| `--aof-auto-compact` | `X2B_AOF_AUTO_COMPACT` | `67108864` | Auto-compaction threshold in bytes (`0` disables) |
| `--maxmemory` | `X2B_MAX_MEMORY` | `0` | Memory cap (bytes or `K`/`M`/`G` suffixes, `0` disables) |
| `--eviction` / `--maxmemory-policy` | `X2B_EVICTION` | `noeviction` | `noeviction`, `allkeys-lru`, `volatile-lru`, or `volatile-ttl` |
| `--requirepass` | `X2B_PASSWORD` | disabled | Require constant-time `AUTH` password |
| `--poll` | - | off | Force `std.sys.Poll` instead of `io_uring` |
| `-V`, `--version` / `-h`, `--help` | - | - | Print version or help and exit |

## ⚡ Usage

Supports RESP2 bulk-string arrays, **RESP3** (`HELLO 3`, typed maps `%`, sets `~`, doubles `,`, nulls `_`, pushes `>`), and zero-copy **inline commands**.

```console
$ redis-cli -3 -h 127.0.0.1 -p 6380
127.0.0.1:6380> PING
PONG
127.0.0.1:6380> SET counter 41 EX 60
OK
127.0.0.1:6380> INCR counter
(integer) 42
127.0.0.1:6380> HSET user:1 name alice role dev
(integer) 2
127.0.0.1:6380> ZADD scores 100 alice 200 bob
(integer) 2
```

| Group | Commands |
| --- | --- |
| **Strings & Keys** | `SET` (`NX`/`XX`/`GET`/`EX`/`PX`/`EXAT`/`PXAT`/`KEEPTTL`), `SETNX`, `GET`, `GETDEL`, `GETEX`, `GETRANGE` (`SUBSTR`), `SETRANGE`, `APPEND`, `STRLEN`, `MGET`, `MSET`, `MSETNX`, `INCR`, `DECR`, `INCRBY`, `DECRBY`, `INCRBYFLOAT`, `DEL`, `UNLINK`, `EXISTS`, `TYPE`, `KEYS`, `SCAN`, `RENAME`, `RENAMENX`, `EXPIRE`, `PEXPIRE`, `EXPIREAT`, `PEXPIREAT`, `EXPIRETIME`, `PEXPIRETIME`, `PERSIST`, `TTL`, `PTTL` |
| **Hashes** | `HSET`, `HMSET`, `HGET`, `HDEL`, `HEXISTS`, `HLEN`, `HGETALL`, `HMGET`, `HKEYS`, `HVALS`, `HINCRBY`, `HINCRBYFLOAT`, `HSETNX`, `HSCAN` |
| **Lists** | `LPUSH`, `RPUSH`, `LPOP`, `RPOP`, `LLEN`, `LRANGE`, `LINDEX`, `LSET`, `LTRIM`, `LMOVE`, `LREM` |
| **Sets** | `SADD`, `SREM`, `SISMEMBER`, `SMISMEMBER`, `SCARD`, `SMEMBERS`, `SPOP`, `SRANDMEMBER`, `SUNION`, `SINTER`, `SDIFF`, `SSCAN` |
| **Sorted Sets** | `ZADD` (`NX`/`XX`/`GT`/`LT`/`CH`), `ZREM`, `ZSCORE`, `ZCARD`, `ZCOUNT`, `ZRANK`, `ZREVRANK`, `ZRANGE` (`BYSCORE`/`REV`/`LIMIT`/`WITHSCORES`), `ZREVRANGE`, `ZRANGEBYSCORE`, `ZINCRBY`, `ZPOPMIN`, `ZPOPMAX`, `ZSCAN` |
| **SIMD Bitmaps** | `GETBIT`, `SETBIT`, `BITCOUNT` (`BYTE`/`BIT`), `BITPOS` (`BYTE`/`BIT`), `BITOP` (`AND`/`OR`/`XOR`/`NOT`) |
| **Transactions** | `MULTI`, `EXEC`, `DISCARD`, `WATCH`, `UNWATCH` (atomic single-CRC32C `TAG_TX` AOF record) |
| **Pub/Sub** | `SUBSCRIBE`, `UNSUBSCRIBE`, `PSUBSCRIBE`, `PUNSUBSCRIBE`, `PUBLISH`, `PUBSUB` (`CHANNELS`/`NUMSUB`/`NUMPAT`) |
| **Auth / Conn / Server** | `AUTH`, `HELLO` (`2`/`3`/`AUTH`/`SETNAME`), `RESET`, `PING`, `ECHO`, `SELECT 0`, `CLIENT` (`SETINFO`/`SETNAME`/`GETNAME`/`ID`), `QUIT`, `SHUTDOWN` (`SAVE`/`NOSAVE`), `TIME`, `INFO`, `DBSIZE`, `FLUSHDB`, `BGREWRITEAOF` |

Not yet implemented: Streams, Geo, Lua scripting, replication, and clustering.

Per-connection bounds apply before allocation (`64` args, `64 KiB` bulk string, `128 KiB` input/output buffers, `64 KiB` read chunk, `64` commands per turn, `16` accepts per tick, `512 KiB` Pub/Sub slow-subscriber cap, `1024` cmds / `1 MiB` transaction queue).

## 📊 Performance

![x2b throughput benchmark versus Redis 8.12.2](assets/benchmark_chart.png)

**x2b beats Redis across every pipelined throughput workload** and cuts `p99` latency **by more than half** (pipeline 16).

![x2b memory benchmark versus Redis 8.12.2](assets/memory_chart.png)

**x2b uses less memory than Redis at every measured key count** and immediately unmaps freed chunks back to `4.8 MiB` after `DEL` (versus `20.3 MiB` for Redis even after `MEMORY PURGE`).

See [BENCHMARK.md](BENCHMARK.md) for latency percentiles, payload and concurrency scaling, and reproduction steps.

## 🧬 Design

x2b is written in pure Blood `0.0.26` with zero C FFI. Linear `Fd`, `Aof`, `ReadMap`, and `Uring` handles enforce cleanup through `defer` and `errdefer`, while `needs` declarations keep clock, filesystem, network, random, signal, and poll effects at the server boundary.

Entries are fixed at 32 bytes using `@repr(transparent)` `PoolRef` and `EntryMeta` (`h32`, a 3-bit `ValueKind`, and a 29-bit 4 ms `lru`). The table probes a mirrored `std.simd.u8x32` SwissTable (`cap + 32` control bytes) with contiguous `key + value` allocations inside a `256 KiB` chunked `BytePool`, inline `i64` counters, and single-probe hot paths.

Collection types stay compact in memory. Small hashes pack into the pool as `HashPacked` (up to 32 fields or `4 KiB`) before promoting to arena-backed `HashVal`, lists use a power-of-2 ring buffer (`ListVal`), sets start as a sorted `IntSet` (up to 512 items) before promoting to `SetVal`, and sorted sets pair a hash index with a 2-level chunked B-tree (`ZSetVal`, leaf target 128, split 256).

Bitmaps use `std.simd.u8x32.popcount` with 31-chunk overflow-safe accumulation, 32-byte SIMD skipping in `BITPOS`, and vectorized `BITOP`. Networking runs an event-driven single-syscall `io_uring(7)` loop with an enum state machine (`ConnState`, `RecvState`, `SendState`), `push_poll_mshot` signal wakeups (`UD_SIGNAL`), and dynamic timeouts (`UD_TIMEOUT`), falling back to `std.sys.Poll` when unavailable.

Persistence uses an `X2BAOF\0\x01` binary log with CRC32C-checksummed records, atomic transactions (`TAG_TX` and `TAG_TX_BEGIN`..`TAG_TX_END`), `TAG_RENAME`, and collection tags `11..=24`. Recovery runs over `mmap` with exclusive file locking, and `BGREWRITEAOF` performs synchronous chunked compaction.

## 🔬 Verification

Static and formal checks cover `blood check`, `blood lint --dead --entry x2b.main` (`0` findings, `0` dead definitions), `@budget(max_heap_allocs: 0)` on steady-state hot paths, and three `verify.Model` specifications for command histories, AOF replay histories, and the `UringNetModel` state machine.

Unit, simulation, and crash tests exercise `std.sim.sim_fs_cut_sweep` power-loss sweeps for single writes and `TAG_TX` transactions, `std.sim` slow-consumer and Pub/Sub disconnects, `HashPacked`, `IntSet`, and `ZSetVal` promotions, SIMD bitmap overflow edges, and constant-time auth. `blood bench` tracks `GET`, `SET`, `INCR`, `parse_pipeline16`, table lookups, collection operations, `BITCOUNT 16 KiB`, and `BITOP XOR 16 KiB`.

End-to-end, [scripts/check.py](scripts/check.py) compares differential replies against Redis alongside `HELLO 2/3`, inline commands, CLI flags, transactions, Hashes, Lists, Sets, Sorted Sets, SIMD Bitmaps, Pub/Sub push, `AUTH` and `RESET`, AOF crash and compaction recovery, `SIGTERM` flushing, and `maxmemory` eviction.

## 🧪 Development

```bash
blood check
blood lint --dead --entry x2b.main src/*.blood
blood test
blood bench
python3 scripts/check.py
python3 scripts/bench.py
```

Both [scripts/check.py](scripts/check.py) and [scripts/bench.py](scripts/bench.py) manage disposable servers on loopback ports `6380`/`6381`/`6382`/`6383`/`16380` and require `blood` (`0.0.26`), Python 3, `redis-server`, and `redis-benchmark` on `PATH`.

x2b 0.6.0 is an experimental Blood server for local development and disposable data. Contributions are welcome under [CONTRIBUTING.md](CONTRIBUTING.md) and the [MIT License](LICENSE).
