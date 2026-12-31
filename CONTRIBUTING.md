# Contributing

Focused bug fixes, compatibility checks, and measured optimizations are welcome.

## Scope

x2b `0.9.0` is a compact RESP2/RESP3 server with replication, cluster mode, zero external runtime dependencies, and zero C FFI. Open an issue before proposing breaking protocol changes or new persistence formats.

## Local setup

Building and running x2b requires Blood `0.0.28` (pinned in [package.blood](package.blood)) and Clang 16+. Running the differential, benchmark, and PGO scripts also requires Python 3, `redis-server`, and `redis-benchmark` on `PATH` (plus `llvm-profdata` for `scripts/build_pgo.sh`).

## Checks

Run these checks before opening a pull request. Run `blood bench` and `python3 scripts/bench.py` when changing hot paths or I/O.

```bash
blood check
blood lint --dead --entry x2b.main src/*.blood
blood test
blood bench
python3 scripts/check.py
python3 scripts/bench.py
```

## Testing and benchmarks

Keep tests proportional to risk and use explicit timestamps instead of sleeps. Run differential and benchmark checks only against disposable loopback instances. When changing performance-sensitive code, include reproducible before and after numbers from the same machine.

## Pull requests

Keep diffs small and focused on one change. Write code, comments, documentation, and commit messages in English. Contributions are licensed under the MIT License in [LICENSE](LICENSE).
