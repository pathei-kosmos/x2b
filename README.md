<h1 align="center">
  <img alt="x2b" src="assets/x2b_logo.png" width="220">
</h1>

<p align="center"><strong>Standalone in-memory key-value server written in Blood.</strong></p>

<p align="center"><code>RESP2 / RESP3</code> · <code>io_uring(7)</code> · <code>TLS 1.3</code> · <code>AVX2 SIMD</code> · <code>Blood 0.0.30</code></p>

x2b is a Redis-compatible server written in [Blood](https://blood-lang.org/), with zero C FFI and no external runtime dependencies. It listens on `127.0.0.1:6380` by default, with optional native TLS 1.3 support.

> [!CAUTION]
> x2b is not production-ready. Blood is still in pre-alpha, with unaudited cryptography and known ownership-checker gaps.

## 📦 Getting started

You need Blood `0.0.30` (pinned in [package.blood](package.blood), requiring Clang 16+) and any RESP2/RESP3 client such as `redis-cli`, `valkey-cli`, `redis-py`, `ioredis`, or `go-redis`.

```bash
# Run directly
blood run --release

# Build an optimized binary
blood build --release --opt 3 --lto thin

# Optional Linux PGO build
./scripts/build_pgo.sh ./x2b

# Start with defaults, a config file, or CLI flags
./x2b
./x2b x2b.conf
./x2b --host 127.0.0.1 --port 6380 --aof x2b.aof --aof-sync everysec --requirepass secret

# Print CLI options
./x2b --help
```

x2b speaks RESP2, RESP3 (`HELLO 3` with typed maps, sets, doubles, nulls, and push messages), and inline commands.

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
127.0.0.1:6380> ZRANGE scores 0 -1 REV
1) "bob"
2) "alice"
127.0.0.1:6380> EVAL "return redis.call('INCR', KEYS[1])" 1 counter
(integer) 43
127.0.0.1:6380> SETBIT flags 7 1
(integer) 0
127.0.0.1:6380> BITCOUNT flags
(integer) 1
```

## 📊 Performance

### vs Redis 8.12.2

![x2b throughput benchmark versus Redis 8.12.2](assets/redis_benchmark_chart.png)

**x2b beats Redis across all 28 measured workloads**, reaching **1.63M to 1.66M req/s** at pipeline 16 while cutting `p99` latency **by more than half** (`0.103 ms` versus `0.239` to `0.283 ms`).

![x2b memory benchmark versus Redis 8.12.2](assets/redis_memory_chart.png)

**x2b uses less memory than Redis at every measured key count** (`84.6 MiB` versus `101.6 MiB` at `1M` unique keys, `82.2` versus `85.9 B/key` net) and unmaps freed chunks back to `6.3 MiB` after `DEL` (versus `20.5 MiB` for Redis after `MEMORY PURGE`).

### vs Pulse

![x2b throughput benchmark versus Pulse](assets/pulse_benchmark_chart.png)

**x2b leads or ties [Pulse](https://github.com/SnaetWarre/pulse)** (another Redis-compatible server in Blood) **on 26 of 28 measured workloads**, ahead by **+5% to +16%** across core KV, `4 KiB` writes, sorted sets, and SIMD bitmaps, and **+28%** on single-client `GET`.

![x2b memory benchmark versus Pulse](assets/pulse_memory_chart.png)

**x2b uses 44% less memory than Pulse at `1M` keys** (`84.6 MiB` versus `151.7 MiB`, `82.2` versus `150.1 B/key` net), inserts `1M` unique keys **25% faster**, and drops back to `6.3 MiB` after `DEL` (versus `65.2 MiB` for Pulse).

See [BENCHMARK.md](BENCHMARK.md) for collection benchmarks, latency percentiles, payload and concurrency scaling, and reproduction steps.

## ⚡ Features

| Area | Highlights |
| --- | --- |
| **Data types** | Strings, Hashes (with field expiry), Lists, Sets (with member expiry), Sorted Sets, Arrays (with linear-time regex `ARGREP`), Streams (`IDMP`, `CLAIM`, `XACKDEL`), Vector Sets (HNSW with `FILTER`), HyperLogLog, Geo, and AVX2 SIMD Bitmaps |
| **Protocol & I/O** | RESP2, RESP3, and inline framing over Linux `io_uring` (automatic `std.sys.Poll` fallback), Unix domain sockets, blocking pops, Pub/Sub and sharded Pub/Sub, client-side tracking, and `MONITOR` |
| **Scripting & Transactions** | Pure-Blood Lua 5.1 VM (`64 MiB` cap) with `cjson`, `cmsgpack`, `struct`, `bit`, `FUNCTION LOAD`/`DUMP`/`RESTORE`, and optimistic `MULTI`/`EXEC`/`WATCH` transactions |
| **Persistence & Memory** | Binary CRC32C AOF with `TAG_TX` atomic commits and `BGREWRITEAOF`, RDB snapshots (`SAVE`/`BGSAVE`/`DUMP`/`RESTORE`), online incremental `BACKUP`, 256 KiB `BytePool` reclamation, and eight `maxmemory` eviction policies |
| **Security & Topology** | Pure-Blood TLS 1.3 for clients, replication, and cluster bus, constant-time `AUTH`, ACL rules with `ACL SAVE`/`LOAD`/`LOG`, protected mode, primary/replica `PSYNC` with `WAIT`/`WAITAOF`, `MIGRATE`, and Redis Cluster mode |

Per-connection bounds are configurable and checked before allocation (`1024` args, `1 MiB` bulk string up to `512 MiB`, `4 MiB` request/reply/transaction buffer, `64 KiB` read chunk, `64` commands per turn, `16` accepts per tick, `512 KiB` Pub/Sub slow-subscriber cap, and `1024` queued commands by default).

<details>
<summary>Full command reference</summary>

Standard commands follow the [Redis command reference](https://redis.io/docs/latest/commands/).

| Group | Commands |
| --- | --- |
| **Strings & Keys** | `SET` (`NX`/`XX`/`GET`/`EX`/`PX`/`EXAT`/`PXAT`/`KEEPTTL`), `SETNX`, `SETEX`, `PSETEX`, `GET`, `GETSET`, `GETDEL`, `GETEX`, `GETRANGE` (`SUBSTR`), `SETRANGE`, `APPEND`, `STRLEN`, `LCS`, `MGET`, `MSET`, `MSETNX`, `MSETEX`, `INCR`, `DECR`, `INCRBY`, `DECRBY`, `INCRBYFLOAT`, `INCREX`, `DEL`, `DELEX`, `UNLINK`, `EXISTS`, `TYPE`, `KEYS`, `SCAN` (`MATCH`/`COUNT`/`TYPE`), `SORT`, `SORT_RO`, `RANDOMKEY`, `TOUCH`, `COPY` (`REPLACE`), `RENAME`, `RENAMENX`, `MOVE`, `MIGRATE`, `EXPIRE`, `PEXPIRE`, `EXPIREAT`, `PEXPIREAT` (`NX`/`XX`/`GT`/`LT`), `EXPIRETIME`, `PEXPIRETIME`, `PERSIST`, `TTL`, `PTTL` |
| **Hashes** | `HSET`, `HIMPORT`, `HMSET`, `HGET`, `HDEL`, `HEXISTS`, `HLEN`, `HSTRLEN`, `HGETALL`, `HMGET`, `HKEYS`, `HVALS`, `HRANDFIELD`, `HINCRBY`, `HINCRBYFLOAT`, `HSETNX`, `HGETDEL`, `HGETEX`, `HSETEX`, `HEXPIRE`, `HPEXPIRE`, `HEXPIREAT`, `HPEXPIREAT`, `HTTL`, `HPTTL`, `HEXPIRETIME`, `HPEXPIRETIME`, `HPERSIST`, `HSCAN` |
| **Lists** | `LPUSH`, `RPUSH`, `LPUSHX`, `RPUSHX`, `LPOP`, `RPOP`, `LMPOP`, `BLPOP`, `BRPOP`, `BLMOVE`, `BLMPOP`, `LLEN`, `LRANGE`, `LINDEX`, `LSET`, `LINSERT`, `LPOS`, `LTRIM`, `LMOVE`, `LMOVEM`, `LREM` |
| **Sets** | `SADD`, `SADDEX`, `SEXPIRE`, `SPEXPIRE`, `SEXPIREAT`, `SPEXPIREAT`, `STTL`, `SPTTL`, `SEXPIRETIME`, `SPEXPIRETIME`, `SPERSIST`, `SREM`, `SMOVE`, `SISMEMBER`, `SMISMEMBER`, `SCARD`, `SMEMBERS`, `SPOP`, `SRANDMEMBER`, `SUNION`, `SINTER`, `SDIFF`, `SINTERCARD`, `SUNIONCARD`, `SUNIONSTORE`, `SINTERSTORE`, `SDIFFSTORE`, `SSCAN` |
| **Sorted Sets** | `ZADD` (`NX`/`XX`/`GT`/`LT`/`CH`), `ZREM`, `ZSCORE`, `ZMSCORE`, `ZCARD`, `ZCOUNT`, `ZLEXCOUNT`, `ZRANK`, `ZREVRANK`, `ZRANGE` (`BYSCORE`/`BYLEX`/`REV`/`LIMIT`/`WITHSCORES`), `ZREVRANGE`, `ZRANGEBYSCORE`, `ZRANGEBYLEX`, `ZREVRANGEBYLEX`, `ZRANGESTORE`, `ZREMRANGEBYRANK`, `ZREMRANGEBYSCORE`, `ZREMRANGEBYLEX`, `ZRANDMEMBER`, `ZINCRBY`, `ZPOPMIN`, `ZPOPMAX`, `ZMPOP`, `ZMOVE`, `ZMOVEMEMBER`, `BZMOVE`, `BZPOPMIN`, `BZPOPMAX`, `BZMPOP`, `ZUNION`, `ZINTER`, `ZDIFF`, `ZINTERCARD`, `ZUNIONSTORE`, `ZINTERSTORE`, `ZDIFFSTORE`, `ZSCAN` |
| **Arrays** | `ARSET`, `ARGET`, `ARMSET`, `ARMGET`, `ARLEN`, `ARCOUNT`, `ARDEL`, `ARDELRANGE`, `ARGETRANGE`, `ARINSERT`, `ARLASTITEMS`, `ARSCAN`, `ARSEEK`, `ARNEXT`, `ARRING`, `ARGREP` (`RE`/`NOCASE`/`COUNT`), `ARINFO`, `AROP` |
| **Streams** | `XADD` (`IDMP`/`IDMPAUTO`), `XLEN`, `XRANGE`, `XREVRANGE`, `XREAD` (`BLOCK`), `XTRIM`, `XDEL`, `XDELEX`, `XACKDEL`, `XSETID`, `XINFO`, `XGROUP`, `XREADGROUP` (`BLOCK`/`NOACK`/`CLAIM`), `XACK`, `XPENDING`, `XCLAIM` (`LASTID`), `XAUTOCLAIM` |
| **Vector Sets** | `VADD` (`Q8`/`NOQUANT`/`BIN`/`SETATTR`), `VSIM` (`FILTER`/`TRUTH`/`EPSILON`/`WITHSCORES`/`WITHATTRIBS`), `VREM`, `VCARD`, `VDIM`, `VISMEMBER`, `VEMB`, `VINFO`, `VLINKS`, `VRANDMEMBER`, `VGETATTR`, `VSETATTR` |
| **HyperLogLog** | `PFADD`, `PFCOUNT`, `PFMERGE`, `PFDEBUG`, `PFSELFTEST` |
| **Geo** | `GEOADD` (`NX`/`XX`/`CH`), `GEOPOS`, `GEODIST`, `GEOHASH`, `GEOSEARCH`, `GEOSEARCHSTORE`, `GEORADIUS`, `GEORADIUS_RO`, `GEORADIUSBYMEMBER`, `GEORADIUSBYMEMBER_RO` |
| **SIMD Bitmaps** | `GETBIT`, `SETBIT`, `BITCOUNT` (`BYTE`/`BIT`), `BITPOS` (`BYTE`/`BIT`), `BITOP` (`AND`/`OR`/`XOR`/`NOT`/`DIFF`/`DIFF1`/`ANDOR`/`ONE`), `BITFIELD`, `BITFIELD_RO` |
| **Scripting & Functions** | `EVAL`, `EVALSHA`, `EVAL_RO`, `EVALSHA_RO`, `SCRIPT` (`LOAD`/`EXISTS`/`FLUSH`/`KILL`), `FUNCTION` (`LOAD`/`LIST`/`DELETE`/`FLUSH`/`DUMP`/`RESTORE`), `FCALL`, `FCALL_RO` (pure-Blood Lua 5.1 VM with 64 MiB memory cap and `string`, `table`, `math`, `bit`, `cjson`, `cmsgpack`, `struct`, `redis`) |
| **Transactions** | `MULTI`, `EXEC`, `DISCARD`, `WATCH`, `UNWATCH` (atomic single-CRC32C `TAG_TX` AOF record) |
| **Pub/Sub** | `SUBSCRIBE`, `UNSUBSCRIBE`, `PSUBSCRIBE`, `PUNSUBSCRIBE`, `SSUBSCRIBE`, `SUNSUBSCRIBE`, `PUBLISH`, `SPUBLISH`, `PUBSUB` (`CHANNELS`/`NUMSUB`/`NUMPAT`/`SHARDCHANNELS`/`SHARDNUMSUB`) |
| **Replication & Cluster** | `REPLICAOF` (`SLAVEOF`), `REPLCONF`, `PSYNC`, `SYNC`, `ROLE`, `WAIT`, `WAITAOF`, `FAILOVER`, `CLUSTER` (`INFO`/`NODES`/`SLOTS`/`SHARDS`/`LINKS`/`KEYSLOT`/`COUNTKEYSINSLOT`/`GETKEYSINSLOT`/`ADDSLOTS`/`ADDSLOTSRANGE`/`DELSLOTS`/`DELSLOTSRANGE`/`FLUSHSLOTS`/`SETSLOT`/`BUMPEPOCH`/`SET-CONFIG-EPOCH`/`RESET`/`SAVECONFIG`/`MEET`/`FORGET`/`REPLICATE`/`REPLICAS`/`FAILOVER`/`SLOT-STATS`/`MYID`/`MYSHARDID`/`HELP`), `ASKING`, `READONLY`, `READWRITE`, `RESTORE-ASKING` |
| **Auth / ACL / Conn** | `AUTH`, `ACL` (`WHOAMI`/`USERS`/`LIST`/`GETUSER`/`SETUSER`/`DELUSER`/`CAT`/`GENPASS`/`SAVE`/`LOAD`/`LOG`/`DRYRUN`), `HELLO` (`2`/`3`/`AUTH`/`SETNAME`), `RESET`, `PING`, `ECHO`, `SELECT 0..15`, `SWAPDB`, `CLIENT` (`SETINFO`/`SETNAME`/`GETNAME`/`ID`/`LIST`/`KILL`/`PAUSE`/`UNPAUSE`/`UNBLOCK`/`REPLY`/`NO-EVICT`/`NO-TOUCH`/`TRACKING`/`TRACKINGINFO`/`CACHING`), `MONITOR`, `QUIT` |
| **Server / Ops / Persistence** | `COMMAND` (`COUNT`/`LIST`/`INFO`/`DOCS`/`GETKEYS`), `CONFIG` (`GET`/`SET`/`RESETSTAT`/`REWRITE`), `SLOWLOG` (`GET`/`LEN`/`RESET`), `LATENCY` (`LATEST`/`HISTORY`/`RESET`/`DOCTOR`/`HISTOGRAM`), `HOTKEYS` (`START`/`GET`/`STOP`/`RESET`), `OBJECT` (`ENCODING`/`FREQ`/`IDLETIME`), `MEMORY` (`USAGE`/`STATS`/`DOCTOR`/`PURGE`), `MODULE` (`LIST`), `DEBUG` (`SLEEP`/`POPULATE`/`OBJECT`/`SET-ACTIVE-EXPIRE`/`ERROR`/`RELOAD`), `BACKUP` (`START`/`STATUS`/`SEAL`/`LIST`/`ABORT`/`CLEANUP`), `SHUTDOWN` (`SAVE`/`NOSAVE`), `TIME`, `INFO` (incl. `commandstats`/`latencystats`/`cluster`/`replication`/`keysizes`), `DBSIZE`, `FLUSHDB`, `FLUSHALL`, `BGREWRITEAOF`, `SAVE`, `BGSAVE`, `LASTSAVE`, `DUMP`, `RESTORE` |

</details>

<details>
<summary>x2b command extensions</summary>

Syntax for commands specific to x2b that are not part of the Redis command reference.

| Command | Syntax |
| --- | --- |
| **Arrays (read/write)** | `ARSET key index value [value ...]`, `ARGET key index`, `ARMSET key index value [index value ...]`, `ARMGET key index [index ...]`, `ARINSERT key index value [value ...]`, `ARDEL key index [index ...]`, `ARDELRANGE key start end [COMPACT]` |
| **Arrays (ranges/meta)** | `ARGETRANGE key start end`, `ARLASTITEMS key count`, `ARLEN key`, `ARCOUNT key [start end]`, `ARINFO key` |
| **Arrays (cursor/ring/search)** | `ARSCAN key cursor [MATCH pattern] [COUNT count]`, `ARSEEK key offset [START\|END\|CUR]`, `ARNEXT key [COUNT count]`, `ARRING key maxlen value [value ...]`, `ARGREP key pattern [RE [NOCASE]] [COUNT count]` |
| **Arrays (ops)** | `AROP COPY src dst`, `AROP CONCAT dst src [src ...]`, `AROP TRIM key start end`, `AROP CLEAR key` |
| **Set member expiry** | `SADDEX key [MNX\|MXX] [EX s\|PX ms\|EXAT ts\|PXAT ts\|KEEPTTL] MEMBERS n member [member ...]`, `SEXPIRE\|SPEXPIRE\|SEXPIREAT\|SPEXPIREAT key ttl_or_ts [NX\|XX\|GT\|LT] MEMBERS n member [member ...]`, `STTL\|SPTTL\|SEXPIRETIME\|SPEXPIRETIME\|SPERSIST key MEMBERS n member [member ...]` |
| **Incremental backups** | `BACKUP START\|STATUS\|SEAL\|LIST\|ABORT\|CLEANUP` (requires AOF) |
| **Bounded counters** | `INCREX key [BYINT n\|BYFLOAT f] [LBOUND v] [UBOUND v] [SATURATE] [EX s\|PX ms\|EXAT ts\|PXAT ts\|PERSIST] [ENX]` |
| **Hash bulk import** | `HIMPORT key [NX\|XX] [EX s\|PX ms\|EXAT ts\|PXAT ts] [FIELDS n] field value [field value ...]` |
| **Multi-element list move** | `LMOVEM src dst LEFT\|RIGHT LEFT\|RIGHT [COUNT n\|EXACTLY n] [OBO\|BULK]` |
| **Sorted set moves** | `ZMOVE src dst MIN\|MAX [COUNT n]`, `ZMOVE src dst BYSCORE min max [COUNT n]`, `ZMOVEMEMBER src dst member [member ...]`, `BZMOVE src dst MIN\|MAX timeout` |
| **Set union cardinality** | `SUNIONCARD numkeys key [key ...] [LIMIT n]` |

</details>

<details>
<summary>CLI flags, config directives, and environment variables</summary>

CLI flags override matching environment variables and config file entries.

| Flag / Directive | Env variable | Default | Purpose |
| --- | --- | --- | --- |
| `--host` / `--port` / `--addr` | `X2B_ADDR` | `127.0.0.1:6380` | Primary listen address (`localhost` maps to `127.0.0.1`) |
| `--bind` | `X2B_BIND` | none | Additional IPv4/IPv6 listen address (repeatable, space-separated in env/conf) |
| `--unixsocket` | `X2B_UNIXSOCKET` | disabled | Unix domain socket path |
| `--unixsocketperm` | `X2B_UNIXSOCKETPERM` | `0700` | Octal permissions for the Unix socket |
| `--protected-mode` | `X2B_PROTECTED_MODE` | `yes` | Refuse non-auth commands on non-loopback binds when no password or ACL is active |
| `--tls-port` | `X2B_TLS_PORT` | `0` | Pure-Blood TLS 1.3 listen port (`0` disables) |
| `--tls-cert-file` | `X2B_TLS_CERT_FILE` | - | PEM certificate chain for TLS listener |
| `--tls-key-file` | `X2B_TLS_KEY_FILE` | - | PEM private key for TLS listener |
| `tls-replication` / `tls-ca-cert-file` | - | `no` / empty | Pure-Blood TLS 1.3 client for replication and cluster bus links |
| `--dir` | `X2B_DIR` | `.` | Directory for RDB snapshots and cluster config |
| `--dbfilename` | `X2B_DBFILENAME` | empty | RDB snapshot filename (empty disables auto-save) |
| `--save` | `X2B_SAVE` | none | RDB save rule `<secs> <changes>` (repeatable, empty clears) |
| `backupdirname` / `backup-sealed-ttl` | - | `backups` / `0` | Incremental backup directory and sealed backup retention in seconds |
| `--aclfile` | `X2B_ACLFILE` | empty | ACL rule file loaded on startup and used by `ACL SAVE`/`LOAD` |
| `--maxclients` | `X2B_MAX_CLIENTS` | `1024` | Concurrent client cap |
| `--max-args` | `X2B_MAX_ARGS` | `1024` | Maximum arguments per command (`16..65536`) |
| `--max-bulk-size` | `X2B_MAX_BULK_SIZE` | `1M` | Maximum bulk string size (`1024..536870912`, up to `512 MiB` via `proto-max-bulk-len`) |
| `--max-req-size` | `X2B_MAX_REQ_SIZE` | `4M` | Maximum request, reply, and transaction buffer size (`4096..67108864`) |
| `--pubsub-buffer` | `X2B_PUBSUB_BUFFER` | `512K` | Maximum Pub/Sub subscriber output buffer (`4096..67108864`) |
| `--aof` | `X2B_AOF` | disabled | Binary AOF file path |
| `--aof-sync` | `X2B_AOF_SYNC` | `everysec` | Sync policy (`everysec`, `always`, or `no`) |
| `--aof-auto-compact` | `X2B_AOF_AUTO_COMPACT` | `67108864` | Auto-compaction threshold in bytes (`0` disables) |
| `--maxmemory` | `X2B_MAX_MEMORY` | `0` | Memory cap (bytes or `K`/`M`/`G` suffixes, `0` disables) |
| `--eviction` / `--maxmemory-policy` | `X2B_EVICTION` | `noeviction` | `noeviction`, `allkeys-lru`, `volatile-lru`, `allkeys-lfu`, `volatile-lfu`, `allkeys-random`, `volatile-random`, or `volatile-ttl` |
| `--requirepass` | `X2B_PASSWORD` | disabled | Require constant-time `AUTH` password |
| `--timeout` | `X2B_TIMEOUT` | `0` | Idle client timeout in seconds (`0` disables, `0..86400`) |
| `cluster-enabled` / `cluster-port` | - | `no` / `0` | Enable cluster mode and bus port (defaults to `port + 10000`) |
| `cluster-config-file` | - | `nodes.conf` | Cluster state file persisted atomically |
| `cluster-node-timeout` | - | `15000` | Node failure detection timeout in milliseconds |
| `cluster-require-full-coverage` | - | `yes` | Fail writes/reads when any slot is uncovered |
| `cluster-allow-reads-when-down` | - | `no` | Permit read-only commands when cluster state is fail |
| `cluster-bus-port-protected-mode` | - | `yes` | Refuse startup with cluster enabled unless `tls-cluster yes` |
| `tls-cluster` (`cluster-tls`) | - | `no` | Encrypt cluster bus traffic with pure-Blood TLS 1.3 |
| `cluster-migration-barrier` | - | `1` | Minimum donor replicas kept during automatic migration |
| `cluster-allow-replica-migration` | - | `yes` | Enable automatic replica migration to orphaned masters |
| `cluster-slot-stats-enabled` | - | `yes` | Collect per-slot stats for `CLUSTER SLOT-STATS` |
| `--poll` | - | off | Force `std.sys.Poll` instead of `io_uring` |
| `-V`, `--version` / `-h`, `--help` | - | - | Print version or help and exit |

</details>

## 🧪 Development

```bash
blood check
blood lint --dead --entry x2b.main src
blood test
blood bench
python3 scripts/check.py
python3 scripts/bench.py
```

The test suite includes `148` Blood tests, `@budget(max_heap_allocs: 0)` steady-state hot-path checks, five `verify.Model` specifications alongside `247` simulated server-framing histories, simulated power-loss AOF sweeps, `12` `blood bench` microbenchmarks, and end-to-end differential checks against Redis `8.12.2` (see [Verification scope](BENCHMARK.md#verification-scope)).

Both [scripts/check.py](scripts/check.py) and [scripts/bench.py](scripts/bench.py) manage disposable servers on loopback ports `6380` to `6389` and `16380`/`16388` and require `blood` (`0.0.30`), Python 3, `redis-server`, and `redis-benchmark` on `PATH`.

---

x2b is an experimental Blood server for local development and disposable data. Contributions are welcome under [CONTRIBUTING.md](CONTRIBUTING.md) and the [MIT License](LICENSE).
