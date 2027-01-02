"""Compare x2b against Redis on fresh Linux loopback servers."""

import os
import resource
import select
import shutil
import signal
import socket
import subprocess
import tempfile
import time
from contextlib import contextmanager


if not __debug__:
    raise RuntimeError("Run with Python assertions enabled")


def _wait_for_port(process, port):
    for _ in range(600):
        if process.poll() is not None:
            raise RuntimeError(f"Server on port {port} exited during startup")
        listener = subprocess.check_output(
            ["ss", "-Hltnp", "sport", "=", f":{port}"], text=True)
        if "pid=" in listener:
            pid = int(listener.split("pid=")[1].split(",")[0])
            if os.getpgid(pid) != process.pid:
                raise RuntimeError(f"Port {port} belongs to another process")
            return pid
        time.sleep(0.05)
    raise TimeoutError(f"Timed out waiting for port {port}")


def _wait_for_pid_exit(pid, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.01)


def _clean_env(overrides=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("X2B_")}
    if overrides:
        env.update(overrides)
    return env


@contextmanager
def server(redis, env=None, aof_args=None, port=None, binary=None):
    port = port or (16380 if redis else 6380)
    with tempfile.TemporaryDirectory() as directory:
        command = [binary] if (binary and not redis) else ["blood", "run", "--release"]
        if redis:
            command = [shutil.which("redis-server") or "/usr/sbin/redis-server",
                       "--bind", "127.0.0.1", "--port", str(port),
                       "--save", "", "--appendonly", "no", "--dir", directory]
            if aof_args:
                command.extend(aof_args)
        process = subprocess.Popen(
            command, start_new_session=True, stdout=subprocess.DEVNULL, env=_clean_env(env))
        pid = None
        try:
            pid = _wait_for_port(process, port)
            with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
                with sock.makefile("rb") as reader:
                    yield sock, reader, pid
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                process.wait()
            if pid is not None and pid != process.pid:
                _wait_for_pid_exit(pid)


def frame(*args):
    return b"*%d\r\n" % len(args) + b"".join(
        b"$%d\r\n" % len(arg) + arg + b"\r\n" for arg in args)


def admission(sock, reader, pid):
    # Force EMFILE on the server child only, then let the pending client in.
    limit = resource.prlimit(pid, resource.RLIMIT_NOFILE)
    with socket.socket() as waiting:
        waiting.settimeout(3)
        resource.prlimit(pid, resource.RLIMIT_NOFILE, (3, limit[1]))
        try:
            # Consume an already-prepared io_uring accept SQE whose nofile predates prlimit.
            with socket.create_connection(sock.getpeername(), timeout=3) as probe:
                probe.sendall(frame(b"PING"))
                if select.select([probe], [], [], 0.1)[0]:
                    with probe.makefile("rb") as stream:
                        assert reply(stream) == b"+PONG\r\n"
            waiting.connect(sock.getpeername())
            waiting.sendall(frame(b"PING"))
            assert not select.select([waiting], [], [], 0.25)[0]
            sock.sendall(frame(b"GET", b"alive"))
            assert reply(reader) == b"$1\r\n1\r\n"
        finally:
            resource.prlimit(pid, resource.RLIMIT_NOFILE, limit)
        with waiting.makefile("rb") as stream:
            assert reply(stream) == b"+PONG\r\n"


def reply(reader):
    line = reader.readline()
    assert line.endswith(b"\r\n")
    if line.startswith(b"$") and line != b"$-1\r\n":
        size = int(line[1:])
        body = reader.read(size + 2)
        assert len(body) == size + 2 and body.endswith(b"\r\n")
        return line + body
    if line.startswith(b"*") or line.startswith(b">"):
        count = int(line[1:])
        return line + b"".join(reply(reader) for _ in range(count))
    return line


def check_x2b(sock, reader):
    def read_item():
        line = reader.readline()
        assert line.endswith(b"\r\n")
        if line.startswith(b"$") and line != b"$-1\r\n":
            size = int(line[1:])
            body = reader.read(size + 2)
            assert len(body) == size + 2 and body.endswith(b"\r\n")
            return body[:-2]
        if line.startswith(b":"):
            return int(line[1:])
        if line == b"*0\r\n":
            return []
        raise AssertionError(f"unexpected item: {line!r}")

    sock.sendall(frame(b"HELLO", b"2", b"SETNAME", b"app"))
    assert reader.readline() == b"*14\r\n"
    items = [read_item() for _ in range(14)]
    info = dict(zip(items[::2], items[1::2], strict=True))
    assert info[b"server"] == b"x2b", info
    assert info[b"version"] == b"0.10.0", info
    assert info[b"proto"] == 2, info
    assert info[b"mode"] == b"standalone", info
    assert info[b"role"] == b"master", info
    assert info[b"modules"] == [], info
    session_id = info[b"id"]
    assert isinstance(session_id, int), info

    sock.sendall(frame(b"CLIENT", b"GETNAME"))
    assert reply(reader) == b"$3\r\napp\r\n"
    sock.sendall(frame(b"CLIENT", b"ID"))
    assert reply(reader) == b":%d\r\n" % session_id

    sock.sendall(frame(b"HELLO", b"3"))
    assert reader.readline() == b"%7\r\n"
    h3_items = [read_item() for _ in range(14)]
    h3 = dict(zip(h3_items[::2], h3_items[1::2], strict=True))
    assert h3[b"server"] == b"x2b", h3
    assert h3[b"proto"] == 3, h3
    sock.sendall(frame(b"GET", b"missing_resp3"))
    assert reply(reader) == b"_\r\n"
    sock.sendall(frame(b"HELLO", b"2"))
    assert reader.readline() == b"*14\r\n"
    _ = [read_item() for _ in range(14)]
    sock.sendall(frame(b"HELLO", b"4"))
    assert reply(reader) == b"-NOPROTO unsupported protocol version\r\n"
    sock.sendall(frame(b"SELECT", b"16"))
    assert reply(reader) == b"-ERR DB index is out of range\r\n"

    # Inline command check
    sock.sendall(b"PING\r\n")
    assert reply(reader) == b"+PONG\r\n"

    # TIME, TYPE, KEYS, RENAME/RENAMENX, INCRBYFLOAT, GETRANGE/SETRANGE
    sock.sendall(frame(b"TIME"))
    time_rep = reply(reader)
    assert time_rep.startswith(b"*2\r\n"), time_rep
    sock.sendall(frame(b"TYPE", b"missing_type"))
    assert reply(reader) == b"+none\r\n"
    sock.sendall(frame(b"SET", b"basic:a", b"HelloWorld"))
    assert reply(reader) == b"+OK\r\n"
    sock.sendall(frame(b"TYPE", b"basic:a"))
    assert reply(reader) == b"+string\r\n"
    sock.sendall(frame(b"KEYS", b"basic:*"))
    assert b"basic:a" in reply(reader)
    sock.sendall(frame(b"GETRANGE", b"basic:a", b"0", b"4"))
    assert reply(reader) == b"$5\r\nHello\r\n"
    sock.sendall(frame(b"SETRANGE", b"basic:a", b"5", b"X2B"))
    assert reply(reader) == b":10\r\n"
    sock.sendall(frame(b"RENAME", b"basic:a", b"basic:b"))
    assert reply(reader) == b"+OK\r\n"
    sock.sendall(frame(b"RENAMENX", b"basic:b", b"basic:b"))
    assert reply(reader) == b":0\r\n"
    sock.sendall(frame(b"GET", b"basic:b"))
    assert reply(reader) == b"$10\r\nHelloX2Bld\r\n"
    sock.sendall(frame(b"INCRBYFLOAT", b"basic:f", b"0.1"))
    assert reply(reader) == b"$3\r\n0.1\r\n"
    sock.sendall(frame(b"INCRBYFLOAT", b"basic:f", b"0.2"))
    assert reply(reader) == b"$3\r\n0.3\r\n"
    sock.sendall(frame(b"DEL", b"basic:b", b"basic:f"))
    assert reply(reader) == b":2\r\n"

    # MULTI / EXEC / DISCARD / WATCH
    sock.sendall(frame(b"MULTI"))
    assert reply(reader) == b"+OK\r\n"
    sock.sendall(frame(b"SET", b"basic:tx", b"1"))
    assert reply(reader) == b"+QUEUED\r\n"
    sock.sendall(frame(b"INCR", b"basic:tx"))
    assert reply(reader) == b"+QUEUED\r\n"
    sock.sendall(frame(b"EXEC"))
    assert reply(reader) == b"*2\r\n+OK\r\n:2\r\n"
    sock.sendall(frame(b"MULTI"))
    assert reply(reader) == b"+OK\r\n"
    sock.sendall(frame(b"SET", b"basic:tx", b"99"))
    assert reply(reader) == b"+QUEUED\r\n"
    sock.sendall(frame(b"DISCARD"))
    assert reply(reader) == b"+OK\r\n"
    sock.sendall(frame(b"WATCH", b"basic:tx"))
    assert reply(reader) == b"+OK\r\n"
    with socket.create_connection(sock.getpeername(), timeout=3) as other:
        other.sendall(frame(b"SET", b"basic:tx", b"50"))
        with other.makefile("rb") as os_r:
            assert reply(os_r) == b"+OK\r\n"
    sock.sendall(frame(b"MULTI"))
    assert reply(reader) == b"+OK\r\n"
    sock.sendall(frame(b"SET", b"basic:tx", b"60"))
    assert reply(reader) == b"+QUEUED\r\n"
    sock.sendall(frame(b"EXEC"))
    assert reply(reader) == b"*-1\r\n"
    sock.sendall(frame(b"DEL", b"basic:tx"))
    assert reply(reader) == b":1\r\n"

    # QUIT closes connection after flushing +OK
    with socket.create_connection(sock.getpeername(), timeout=3) as qc:
        qc.sendall(frame(b"QUIT"))
        with qc.makefile("rb") as qr:
            assert reply(qr) == b"+OK\r\n"
            assert qr.read(16) == b""

    # Collections: Hash, List, Set, ZSet, WRONGTYPE, and RESP3
    sock.sendall(frame(b"HSET", b"types:h", b"a", b"1", b"b", b"2"))
    assert reply(reader) == b":2\r\n"
    sock.sendall(frame(b"GET", b"types:h"))
    assert reply(reader).startswith(b"-WRONGTYPE")
    sock.sendall(frame(b"RPUSH", b"types:l", b"x", b"y"))
    assert reply(reader) == b":2\r\n"
    sock.sendall(frame(b"LMOVE", b"types:l", b"types:l", b"RIGHT", b"LEFT"))
    assert reply(reader) == b"$1\r\ny\r\n"
    sock.sendall(frame(b"SADD", b"types:s", b"10", b"20"))
    assert reply(reader) == b":2\r\n"
    sock.sendall(frame(b"ZADD", b"types:z", b"1.5", b"a", b"2.5", b"b"))
    assert reply(reader) == b":2\r\n"
    sock.sendall(frame(b"HELLO", b"3"))
    assert reader.readline() == b"%7\r\n"
    _ = [read_item() for _ in range(14)]
    sock.sendall(frame(b"HGETALL", b"types:h"))
    assert reader.readline() == b"%2\r\n"
    _ = [read_item() for _ in range(4)]
    sock.sendall(frame(b"SMEMBERS", b"types:s"))
    assert reader.readline() == b"~2\r\n"
    _ = [read_item() for _ in range(2)]
    sock.sendall(frame(b"ZSCORE", b"types:z", b"b"))
    assert reply(reader) == b",2.5\r\n"
    sock.sendall(frame(b"HELLO", b"2"))
    assert reader.readline() == b"*14\r\n"
    _ = [read_item() for _ in range(14)]
    sock.sendall(frame(b"DEL", b"types:h", b"types:l", b"types:s", b"types:z"))
    assert reply(reader) == b":4\r\n"

    sock.sendall(frame(b"SET", b"ovf", b"1", b"PX", b"9223372036854775000"))
    assert reply(reader).startswith(b"-ERR invalid expire time")
    sock.sendall(frame(b"PING"))
    assert reply(reader) == b"+PONG\r\n"

    payload = b"\x00\xffa\r" * 16384
    with socket.create_connection(sock.getpeername(), timeout=3) as writer:
        writer.sendall(frame(b"SET", b"big64k", payload))
        with writer.makefile("rb") as stream:
            assert reply(stream) == b"+OK\r\n"
    sock.sendall(frame(b"GET", b"big64k"))
    assert reply(reader) == b"$65536\r\n" + payload + b"\r\n"
    sock.sendall(frame(b"MGET", b"big64k"))
    assert reply(reader) == b"*1\r\n$65536\r\n" + payload + b"\r\n"
    sock.sendall(frame(b"MGET", b"big64k", b"big64k"))
    assert reply(reader) == b"*2\r\n$65536\r\n" + payload + b"\r\n$65536\r\n" + payload + b"\r\n"

    slow = socket.create_connection(sock.getpeername(), timeout=3)
    slow.sendall(frame(b"GET", b"big64k") * 8)
    sock.sendall(frame(b"PING"))
    assert reply(reader) == b"+PONG\r\n"
    slow.close()
    time.sleep(0.05)

    oversized = socket.create_connection(sock.getpeername(), timeout=3)
    try:
        oversized.sendall(b"*1\r\n$2097152\r\n" + b"a" * 200000)
        oversized.settimeout(2)
        # Server must close the connection without blocking the main client.
        try:
            assert oversized.recv(64) == b""
        except ConnectionResetError:
            pass
    finally:
        oversized.close()
    sock.sendall(frame(b"PING"))
    assert reply(reader) == b"+PONG\r\n"

    sock.sendall(frame(b"DEL", b"big64k"))
    assert reply(reader) == b":1\r\n"

    p16k = b"\x01\xfe" * 8192
    keys16 = [b"p16k:%d" % i for i in range(16)]
    with socket.create_connection(sock.getpeername(), timeout=3) as pipe:
        pipe.sendall(b"".join(frame(b"SET", k, p16k) for k in keys16))
        with pipe.makefile("rb") as stream:
            for _ in range(16):
                assert reply(stream) == b"+OK\r\n"
    sock.sendall(frame(b"GET", keys16[-1]))
    assert reply(reader) == b"$16384\r\n" + p16k + b"\r\n"
    sock.sendall(frame(b"DEL", *keys16))
    assert reply(reader) == b":16\r\n"

    with socket.create_connection(sock.getpeername(), timeout=3) as hc:
        hc.sendall(frame(b"INCR", b"halfclose") * 65)
        hc.shutdown(socket.SHUT_WR)
        with hc.makefile("rb") as stream:
            for i in range(1, 66):
                assert reply(stream) == b":%d\r\n" % i
            assert stream.read(64) == b""
    sock.sendall(frame(b"DEL", b"halfclose"))
    assert reply(reader) == b":1\r\n"

    scan_keys = [b"scan:a", b"scan:b", b"scan:c", b"other:1"]
    for k in scan_keys:
        sock.sendall(frame(b"SET", k, b"1"))
        assert reply(reader) == b"+OK\r\n"
    cursor = b"0"
    found = set()
    for _ in range(100):
        sock.sendall(frame(b"SCAN", cursor, b"MATCH", b"scan:*", b"COUNT", b"2"))
        assert reader.readline() == b"*2\r\n"
        cursor = read_item()
        arr_header = reader.readline()
        assert arr_header.startswith(b"*") and arr_header.endswith(b"\r\n")
        count = int(arr_header[1:])
        for _ in range(count):
            found.add(read_item())
        if cursor == b"0":
            break
    assert cursor == b"0"
    assert found == {b"scan:a", b"scan:b", b"scan:c"}, found
    sock.sendall(frame(b"DEL", *scan_keys))
    assert reply(reader) == b":4\r\n"

    sock.sendall(frame(b"INFO", b"server"))
    info_server = reply(reader)
    assert b"# Server" in info_server and b"# Memory" not in info_server
    sock.sendall(frame(b"INFO", b"memory"))
    info_memory = reply(reader)
    assert b"# Memory" in info_memory and b"# Server" not in info_memory
    sock.sendall(frame(b"INFO", b"persistence"))
    info_persistence = reply(reader)
    assert b"# Persistence" in info_persistence and b"# Clients" not in info_persistence

    # Live SIMD bitmap checks
    sock.sendall(frame(b"SET", b"bm:full", b"\xff" * 4096))
    assert reply(reader) == b"+OK\r\n"
    sock.sendall(frame(b"BITCOUNT", b"bm:full"))
    assert reply(reader) == b":32768\r\n"
    sock.sendall(frame(b"SETBIT", b"bm:s", b"15", b"1"))
    assert reply(reader) == b":0\r\n"
    sock.sendall(frame(b"GETBIT", b"bm:s", b"15"))
    assert reply(reader) == b":1\r\n"
    sock.sendall(frame(b"BITPOS", b"bm:full", b"0"))
    assert reply(reader) == b":32768\r\n"
    sock.sendall(frame(b"BITOP", b"XOR", b"bm:x", b"bm:full", b"bm:full"))
    assert reply(reader) == b":4096\r\n"
    sock.sendall(frame(b"BITCOUNT", b"bm:x"))
    assert reply(reader) == b":0\r\n"
    sock.sendall(frame(b"DEL", b"bm:full", b"bm:s", b"bm:x"))
    assert reply(reader) == b":3\r\n"

    # Edge-case compatibility checks
    sock.sendall(frame(b"HSET", b"edge:h", b"f", b"v"))
    assert reply(reader) == b":1\r\n"
    sock.sendall(frame(b"SET", b"edge:h", b"x", b"GET"))
    assert reply(reader).startswith(b"-WRONGTYPE")
    sock.sendall(frame(b"HGET", b"edge:h", b"f"))
    assert reply(reader) == b"$1\r\nv\r\n"
    sock.sendall(frame(b"ZADD", b"edge:missing_z", b"XX", b"1", b"a"))
    assert reply(reader) == b":0\r\n"
    sock.sendall(frame(b"EXISTS", b"edge:missing_z"))
    assert reply(reader) == b":0\r\n"
    sock.sendall(frame(b"ZADD", b"edge:z", b"GT", b"LT", b"1", b"a"))
    assert reply(reader).startswith(b"-ERR")
    sock.sendall(frame(b"SET", b"edge:s", b"ok"))
    assert reply(reader) == b"+OK\r\n"
    sock.sendall(frame(b"MGET", b"edge:s", b"edge:nope", b"edge:h"))
    assert reply(reader) == b"*3\r\n$2\r\nok\r\n$-1\r\n$-1\r\n"
    sock.sendall(frame(b"SETRANGE", b"edge:empty_k", b"6", b""))
    assert reply(reader) == b":0\r\n"
    sock.sendall(frame(b"EXISTS", b"edge:empty_k"))
    assert reply(reader) == b":0\r\n"
    sock.sendall(frame(b"INCRBYFLOAT", b"edge:flt", b"1.0000000000004"))
    assert reply(reader) == b"$15\r\n1.0000000000004\r\n"
    sock.sendall(frame(b"MULTI"))
    assert reply(reader) == b"+OK\r\n"
    sock.sendall(frame(b"SUBSCRIBE", b"edge:ch"))
    assert reply(reader).startswith(b"-ERR")
    sock.sendall(frame(b"EXEC"))
    assert reply(reader).startswith(b"-EXECABORT")
    sock.sendall(frame(b"ZADD", b"edge:zr", b"1.5", b"a", b"2", b"b"))
    assert reply(reader) == b":2\r\n"
    sock.sendall(frame(b"HELLO", b"3"))
    assert reader.readline() == b"%7\r\n"
    for _ in range(14):
        reply(reader)
    sock.sendall(frame(b"ZRANGE", b"edge:zr", b"0", b"-1", b"WITHSCORES"))
    assert reply(reader) == b"*2\r\n*2\r\n$1\r\na\r\n,1.5\r\n*2\r\n$1\r\nb\r\n,2\r\n"
    sock.sendall(frame(b"HELLO", b"2"))
    assert reader.readline() == b"*14\r\n"
    for _ in range(14):
        reply(reader)
    sock.sendall(frame(b"DEL", b"edge:h", b"edge:s", b"edge:flt", b"edge:zr"))
    assert reply(reader) == b":4\r\n"


def trace(redis, key):
    with server(redis) as (sock, reader, pid):
        with socket.create_connection(sock.getpeername(), timeout=3) as writer:
            writer.sendall(frame(b"SET", key, b"\x00\xff\r\n"))
            with writer.makefile("rb") as stream:
                assert reply(stream) == b"+OK\r\n"
        commands = [
            (b"PING",), (b"PING", b"hi"), (b"ECHO", b"\x00hi"),
            (b"SELECT", b"0"), (b"CLIENT", b"SETNAME", b"app"),
            (b"CLIENT", b"GETNAME"), (b"CLIENT", b"SETNAME", b""),
            (b"CLIENT", b"GETNAME"), (b"CLIENT", b"SETINFO", b"LIB-NAME", b"check"),
            (b"CLIENT", b"SETINFO", b"LIB-VER", b"0.2"),
            (b"CLIENT", b"SETINFO", b"BAD", b"val"),
            (b"CLIENT", b"NOPE"), (b"HELLO", b"4"),
            (b"GET", key), (b"SET", key, b""), (b"GET", key),
            (b"SET", key, b"9223372036854775807", b"EX", b"600"),
            (b"INCR", key), (b"GET", key), (b"TTL", key),
            (b"SET", key, b"3"), (b"TTL", key), (b"EXISTS", key, key),
            (b"DEL", key, key), (b"GET", key), (b"DECR", key),
            (b"DECRBY", key, b"1"),
            (b"EXPIRE", key, b"300"), (b"INCRBY", key, b"-2"),
            (b"INCRBY", key, b"01"), (b"GET", key), (b"TTL", key),
            (b"SET", key, b"1", b"PX", b"0"), (b"GET", key),
            (b"EXPIRE", key, b"0"), (b"TTL", key),
            (b"SET", key, b"first", b"NX"),
            (b"SET", key, b"second", b"NX"),
            (b"SET", key, b"third", b"XX", b"GET"),
            (b"SET", key, b"fourth", b"EX", b"300"),
            (b"SET", key, b"fifth", b"KEEPTTL"),
            (b"PERSIST", key), (b"TTL", key),
            (b"PEXPIRE", key, b"0"), (b"PTTL", key),
            (b"MSET", key, b"a", b"m2", b"b"),
            (b"MGET", key, b"m2", b"missing"),
            (b"UNLINK", key, b"m2"),
            (b"DBSIZE",),
            (b"SET", b"ext", b"hello"), (b"STRLEN", b"ext"), (b"APPEND", b"ext", b"!"), (b"GET", b"ext"),
            (b"SETNX", b"ext", b"no"), (b"SETNX", b"nx1", b"yes"), (b"GET", b"nx1"),
            (b"MSETNX", b"nx1", b"no", b"nx2", b"no"), (b"MSETNX", b"nx2", b"ok", b"nx3", b"ok"), (b"MGET", b"nx2", b"nx3"),
            (b"GETEX", b"ext", b"EX", b"300"), (b"EXPIREAT", b"ext", b"2000000000"), (b"EXPIRETIME", b"ext"),
            (b"PEXPIREAT", b"ext", b"2000000000500"), (b"PEXPIRETIME", b"ext"), (b"EXPIRETIME", b"ext"),
            (b"GETEX", b"ext", b"PERSIST"), (b"EXPIRETIME", b"ext"),
            (b"GETDEL", b"ext"), (b"GETDEL", b"ext"), (b"STRLEN", b"ext"),
            (b"INFO", b"nosuchsection"),
            (b"FLUSHDB",),
            (b"DBSIZE",),
        ]
        sock.sendall(b"".join(frame(*args) for args in commands))
        replies = [reply(reader) for _ in commands]
        if not redis:
            sock.sendall(frame(b"SET", b"alive", b"1"))
            assert reply(reader) == b"+OK\r\n"
            check_x2b(sock, reader)
            admission(sock, reader, pid)
        return replies


def check_aof():
    with tempfile.TemporaryDirectory() as directory:
        aof_path = os.path.join(directory, "x2b.aof")
        env = _clean_env({"X2B_AOF": aof_path, "X2B_AOF_SYNC": "always"})

        def start(proc_env=env):
            return subprocess.Popen(
                ["blood", "run", "--release"],
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                env=proc_env,
            )

        def stop(process, sig=signal.SIGTERM, srv_pid=None):
            if process.poll() is None:
                os.killpg(process.pid, sig)
                process.wait()
            if srv_pid is not None and srv_pid != process.pid:
                _wait_for_pid_exit(srv_pid)

        process = start()
        srv_pid = None
        try:
            srv_pid = _wait_for_port(process, 6380)
            with socket.create_connection(("127.0.0.1", 6380), timeout=10) as sock:
                with sock.makefile("rb") as reader:
                    writes = [
                        ((b"SET", b"bin\x00", b"\x00\xff\r\n"), b"+OK\r\n"),
                        ((b"SET", b"cnt", b"10", b"EX", b"60"), b"+OK\r\n"),
                        ((b"INCR", b"cnt"), b":11\r\n"),
                        ((b"SET", b"short", b"gone", b"PX", b"150"), b"+OK\r\n"),
                        ((b"SET", b"pa", b"v", b"PX", b"150"), b"+OK\r\n"),
                        ((b"SET", b"pb", b"v", b"PX", b"150"), b"+OK\r\n"),
                        ((b"PERSIST", b"pa"), b":1\r\n"),
                        ((b"EXPIRE", b"pb", b"60"), b":1\r\n"),
                        ((b"SET", b"delme", b"x"), b"+OK\r\n"),
                        ((b"DEL", b"delme"), b":1\r\n"),
                        ((b"SET", b"tail", b"dropme"), b"+OK\r\n"),
                    ]
                    for args, expected in writes:
                        sock.sendall(frame(*args))
                        assert reply(reader) == expected
            time.sleep(0.25)
            stop(process, signal.SIGKILL, srv_pid)
        finally:
            stop(process, signal.SIGKILL, srv_pid)

        size = os.path.getsize(aof_path)
        assert size > 5
        with open(aof_path, "r+b") as aof_file:
            aof_file.truncate(size - 5)

        process = start()
        srv_pid = None
        try:
            srv_pid = _wait_for_port(process, 6380)
            with socket.create_connection(("127.0.0.1", 6380), timeout=10) as sock:
                with sock.makefile("rb") as reader:
                    sock.sendall(frame(b"GET", b"bin\x00"))
                    assert reply(reader) == b"$4\r\n\x00\xff\r\n\r\n"
                    sock.sendall(frame(b"GET", b"cnt"))
                    assert reply(reader) == b"$2\r\n11\r\n"
                    sock.sendall(frame(b"TTL", b"cnt"))
                    ttl_reply = reply(reader)
                    assert ttl_reply.startswith(b":")
                    ttl = int(ttl_reply[1:])
                    assert 0 < ttl <= 60, ttl
                    sock.sendall(frame(b"GET", b"short"))
                    assert reply(reader) == b"$-1\r\n"
                    sock.sendall(frame(b"MGET", b"pa", b"pb"))
                    assert reply(reader) == b"*2\r\n$1\r\nv\r\n$1\r\nv\r\n"
                    sock.sendall(frame(b"GET", b"delme"))
                    assert reply(reader) == b"$-1\r\n"
                    sock.sendall(frame(b"GET", b"tail"))
                    assert reply(reader) == b"$-1\r\n"
                    sock.sendall(frame(b"SET", b"after", b"ok"))
                    assert reply(reader) == b"+OK\r\n"
            stop(process, signal.SIGTERM, srv_pid)
        finally:
            stop(process, signal.SIGTERM, srv_pid)

        process = start()
        srv_pid = None
        try:
            srv_pid = _wait_for_port(process, 6380)
            with socket.create_connection(("127.0.0.1", 6380), timeout=10) as sock:
                with sock.makefile("rb") as reader:
                    sock.sendall(frame(b"GET", b"after"))
                    assert reply(reader) == b"$2\r\nok\r\n"
        finally:
            stop(process, signal.SIGTERM, srv_pid)

        everysec_path = os.path.join(directory, "everysec.aof")
        everysec_env = _clean_env({"X2B_AOF": everysec_path, "X2B_AOF_SYNC": "everysec"})
        process = start(everysec_env)
        srv_pid = None
        try:
            srv_pid = _wait_for_port(process, 6380)
            with socket.create_connection(("127.0.0.1", 6380), timeout=10) as sock:
                with sock.makefile("rb") as reader:
                    sock.sendall(frame(b"SET", b"sigterm", b"ok"))
                    assert reply(reader) == b"+OK\r\n"
            os.kill(srv_pid, signal.SIGTERM)
            assert process.wait() == 0
        finally:
            stop(process, signal.SIGTERM, srv_pid)

        def assert_aof_locked(path, sock, reader):
            dup = start(_clean_env({
                "X2B_ADDR": "127.0.0.1:6381",
                "X2B_AOF": path,
                "X2B_AOF_SYNC": "always",
            }))
            try:
                assert dup.wait(timeout=5) != 0
            finally:
                stop(dup, signal.SIGTERM)
            sock.sendall(frame(b"PING"))
            assert reply(reader) == b"+PONG\r\n"

        compact_val = b"c" * 1024
        with server(False, env={"X2B_AOF": everysec_path, "X2B_AOF_SYNC": "everysec"}) as (sock, reader, _):
            sock.sendall(frame(b"GET", b"sigterm"))
            assert reply(reader) == b"$2\r\nok\r\n"
            assert_aof_locked(everysec_path, sock, reader)
            for _ in range(200):
                sock.sendall(frame(b"SET", b"compact_key", compact_val))
                assert reply(reader) == b"+OK\r\n"
            before = os.path.getsize(everysec_path)
            os.chmod(everysec_path, 0o600)
            decoy = f"{everysec_path}.tmp"
            with open(decoy, "wb") as f:
                f.write(b"keep-me")
            sock.sendall(frame(b"BGREWRITEAOF"))
            assert reply(reader) == b"+OK\r\n"
            deadline = time.monotonic() + 5.0
            after = os.path.getsize(everysec_path)
            while after >= before // 10 and time.monotonic() < deadline:
                time.sleep(0.02)
                after = os.path.getsize(everysec_path)
            assert after < before // 10, (before, after)
            assert (os.stat(everysec_path).st_mode & 0o777) == 0o600
            with open(decoy, "rb") as f:
                assert f.read() == b"keep-me"
            assert_aof_locked(everysec_path, sock, reader)

        with server(False, env={"X2B_AOF": everysec_path, "X2B_AOF_SYNC": "everysec"}) as (sock, reader, _):
            sock.sendall(frame(b"GET", b"compact_key"))
            assert reply(reader) == b"$1024\r\n" + compact_val + b"\r\n"

        with server(False, env={"X2B_ADDR": "127.0.0.1:6381"}, port=6381) as (sock, reader, _):
            sock.sendall(frame(b"PING"))
            assert reply(reader) == b"+PONG\r\n"

        # CLI flags (--port, --aof) + MULTI/EXEC TAG_TX truncation atomicity
        tx_aof_path = os.path.join(directory, "tx_cli.aof")
        cli_proc = subprocess.Popen(
            ["blood", "run", "--release", "--", "--port", "6382", "--aof", tx_aof_path, "--aof-sync", "always"],
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            env=_clean_env(),
        )
        cli_pid = None
        try:
            cli_pid = _wait_for_port(cli_proc, 6382)
            with socket.create_connection(("127.0.0.1", 6382), timeout=10) as sock:
                with sock.makefile("rb") as reader:
                    sock.sendall(frame(b"SET", b"txbase", b"1"))
                    assert reply(reader) == b"+OK\r\n"
                    sock.sendall(frame(b"MULTI"))
                    assert reply(reader) == b"+OK\r\n"
                    sock.sendall(frame(b"SET", b"txk1", b"a"))
                    assert reply(reader) == b"+QUEUED\r\n"
                    sock.sendall(frame(b"SET", b"txk2", b"b"))
                    assert reply(reader) == b"+QUEUED\r\n"
                    sock.sendall(frame(b"EXEC"))
                    assert reply(reader) == b"*2\r\n+OK\r\n+OK\r\n"
            stop(cli_proc, signal.SIGTERM, cli_pid)
        finally:
            stop(cli_proc, signal.SIGTERM, cli_pid)
        tx_sz = os.path.getsize(tx_aof_path)
        with open(tx_aof_path, "r+b") as f:
            f.truncate(tx_sz - 3)
        with server(False, env={"X2B_AOF": tx_aof_path, "X2B_AOF_SYNC": "always"}) as (sock, reader, _):
            sock.sendall(frame(b"MGET", b"txbase", b"txk1", b"txk2"))
            assert reply(reader) == b"*3\r\n$1\r\n1\r\n$-1\r\n$-1\r\n"
            sock.sendall(frame(b"HSET", b"ph", b"k", b"v"))
            assert reply(reader) == b":1\r\n"
            sock.sendall(frame(b"RPUSH", b"pl", b"a", b"b"))
            assert reply(reader) == b":2\r\n"
            sock.sendall(frame(b"SADD", b"ps", b"m1", b"m2"))
            assert reply(reader) == b":2\r\n"
            sock.sendall(frame(b"ZADD", b"pz", b"3.5", b"z1"))
            assert reply(reader) == b":1\r\n"
            sock.sendall(frame(b"BGREWRITEAOF"))
            assert reply(reader) == b"+OK\r\n"
        with server(False, env={"X2B_AOF": tx_aof_path, "X2B_AOF_SYNC": "always"}) as (sock, reader, _):
            sock.sendall(frame(b"HGET", b"ph", b"k"))
            assert reply(reader) == b"$1\r\nv\r\n"
            sock.sendall(frame(b"LRANGE", b"pl", b"0", b"-1"))
            assert reply(reader) == b"*2\r\n$1\r\na\r\n$1\r\nb\r\n"
            sock.sendall(frame(b"SCARD", b"ps"))
            assert reply(reader) == b":2\r\n"
            sock.sendall(frame(b"ZSCORE", b"pz", b"z1"))
            assert reply(reader) == b"$3\r\n3.5\r\n"
            # Mid-replay expiry: persisted hash survives, expired list stays gone.
            sock.sendall(frame(b"HSET", b"exp_h", b"f", b"1"))
            assert reply(reader) == b":1\r\n"
            sock.sendall(frame(b"PEXPIRE", b"exp_h", b"200"))
            assert reply(reader) == b":1\r\n"
            sock.sendall(frame(b"HSET", b"exp_h", b"g", b"2"))
            assert reply(reader) == b":1\r\n"
            sock.sendall(frame(b"PERSIST", b"exp_h"))
            assert reply(reader) == b":1\r\n"
            sock.sendall(frame(b"RPUSH", b"exp_l", b"a"))
            assert reply(reader) == b":1\r\n"
            sock.sendall(frame(b"PEXPIRE", b"exp_l", b"150"))
            assert reply(reader) == b":1\r\n"
            sock.sendall(frame(b"RPUSH", b"exp_l", b"b"))
            assert reply(reader) == b":2\r\n"
        time.sleep(0.25)
        with server(False, env={"X2B_AOF": tx_aof_path, "X2B_AOF_SYNC": "always"}) as (sock, reader, _):
            sock.sendall(frame(b"HLEN", b"exp_h"))
            assert reply(reader) == b":2\r\n"
            sock.sendall(frame(b"EXISTS", b"exp_l"))
            assert reply(reader) == b":0\r\n"

        # SHUTDOWN NOSAVE still flushes durable AOF state on graceful shutdown.
        nosave_aof = os.path.join(directory, "nosave.aof")
        ns_proc = subprocess.Popen(
            ["blood", "run", "--release", "--", "--port", "6384", "--aof", nosave_aof, "--aof-sync", "always"],
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            env=_clean_env(),
        )
        ns_pid = None
        try:
            ns_pid = _wait_for_port(ns_proc, 6384)
            with socket.create_connection(("127.0.0.1", 6384), timeout=5) as sock:
                with sock.makefile("rb") as reader:
                    sock.sendall(frame(b"SET", b"ns1", b"keep") + frame(b"SHUTDOWN", b"NOSAVE"))
                    assert reply(reader) == b"+OK\r\n"
            assert ns_proc.wait(timeout=5) == 0
        finally:
            stop(ns_proc, signal.SIGTERM, ns_pid)
        with server(False, env={"X2B_ADDR": "127.0.0.1:6384", "X2B_AOF": nosave_aof, "X2B_AOF_SYNC": "always"}, port=6384) as (sock, reader, _):
            sock.sendall(frame(b"GET", b"ns1"))
            assert reply(reader) == b"$4\r\nkeep\r\n"

        # Durable WRONGTYPE isolation and expiry-recreate AOF replay.
        dur_aof = os.path.join(directory, "dur.aof")
        with server(False, env={"X2B_AOF": dur_aof, "X2B_AOF_SYNC": "always"}) as (sock, reader, _):
            sock.sendall(frame(b"SET", b"dur_str", b"v"))
            assert reply(reader) == b"+OK\r\n"
            sock.sendall(frame(b"HDEL", b"dur_str", b"f1", b"f2"))
            assert reply(reader).startswith(b"-WRONGTYPE")
            sock.sendall(frame(b"SET", b"dur_after", b"ok"))
            assert reply(reader) == b"+OK\r\n"
            sock.sendall(frame(b"SET", b"dur_x", b"old"))
            assert reply(reader) == b"+OK\r\n"
            sock.sendall(frame(b"PEXPIRE", b"dur_x", b"100"))
            assert reply(reader) == b":1\r\n"
            time.sleep(0.18)
            sock.sendall(frame(b"GET", b"dur_x"))
            assert reply(reader) == b"$-1\r\n"
            sock.sendall(frame(b"SADD", b"dur_x", b"m1"))
            assert reply(reader) == b":1\r\n"
        with server(False, env={"X2B_AOF": dur_aof, "X2B_AOF_SYNC": "always"}) as (sock, reader, _):
            sock.sendall(frame(b"GET", b"dur_after"))
            assert reply(reader) == b"$2\r\nok\r\n"
            sock.sendall(frame(b"TYPE", b"dur_x"))
            assert reply(reader) == b"+set\r\n"
            sock.sendall(frame(b"SCARD", b"dur_x"))
            assert reply(reader) == b":1\r\n"

        process = start(_clean_env())
        srv_pid = None
        stalled = None
        try:
            srv_pid = _wait_for_port(process, 6380)
            stalled = socket.create_connection(("127.0.0.1", 6380), timeout=3)
            stalled.sendall(frame(b"SET", b"big64k", b"z" * 65536))
            assert stalled.recv(5) == b"+OK\r\n"
            stalled.settimeout(0.5)
            try:
                stalled.sendall(frame(b"GET", b"big64k") * 200)
            except (OSError, TimeoutError):
                pass
            time.sleep(0.1)
            os.kill(srv_pid, signal.SIGTERM)
            assert process.wait(timeout=2) == 0
        finally:
            if stalled is not None:
                stalled.close()
            stop(process, signal.SIGTERM, srv_pid)


def check_memory():
    val = b"m" * 200
    with server(False, env={"X2B_MAX_MEMORY": "2048", "X2B_EVICTION": "noeviction"}) as (sock, reader, _):
        stored = 0
        hit_oom = False
        for i in range(30):
            sock.sendall(frame(b"SET", b"mem:%d" % i, val))
            res = reply(reader)
            if res == b"-OOM command not allowed when used memory > 'maxmemory'\r\n":
                hit_oom = True
                break
            assert res == b"+OK\r\n", res
            stored += 1
        assert hit_oom and stored >= 1, (hit_oom, stored)

        sock.sendall(frame(b"INFO"))
        info_reply = reply(reader)
        assert b"maxmemory:2048\r\n" in info_reply
        assert b"maxmemory_policy:noeviction\r\n" in info_reply
        assert b"used_memory:" in info_reply

        sock.sendall(frame(b"DEL", b"mem:0"))
        assert reply(reader) == b":1\r\n"
        sock.sendall(frame(b"SET", b"mem:after", val))
        assert reply(reader) == b"+OK\r\n"

    with tempfile.TemporaryDirectory() as directory:
        mem_aof = os.path.join(directory, "mem.aof")
        env = {"X2B_MAX_MEMORY": "2048", "X2B_EVICTION": "allkeys-lru",
               "X2B_AOF": mem_aof, "X2B_AOF_SYNC": "always"}
        with server(False, env=env) as (sock, reader, _):
            for i in range(30):
                sock.sendall(frame(b"SET", b"lru:%d" % i, val))
                assert reply(reader) == b"+OK\r\n"

            sock.sendall(frame(b"INFO"))
            info_reply = reply(reader)
            evicted = None
            for line in info_reply.splitlines():
                if line.startswith(b"evicted_keys:"):
                    evicted = int(line.split(b":", 1)[1])
                    break
            assert evicted is not None and evicted > 0, evicted

            missing = []
            for i in range(30):
                sock.sendall(frame(b"GET", b"lru:%d" % i))
                if reply(reader) == b"$-1\r\n":
                    missing.append(i)
            assert len(missing) >= 1
            assert 29 not in missing

        with server(False, env={"X2B_AOF": mem_aof, "X2B_AOF_SYNC": "always"}) as (sock, reader, _):
            for i in missing:
                sock.sendall(frame(b"GET", b"lru:%d" % i))
                assert reply(reader) == b"$-1\r\n", i
            sock.sendall(frame(b"GET", b"lru:29"))
            assert reply(reader) == b"$200\r\n" + val + b"\r\n"


def check_pubsub():
    with server(False) as (pub, pub_r, _):
        with socket.create_connection(("127.0.0.1", 6380), timeout=5) as s2:
            with s2.makefile("rb") as s2_r:
                with socket.create_connection(("127.0.0.1", 6380), timeout=5) as s3:
                    with s3.makefile("rb") as s3_r:
                        s2.sendall(frame(b"SUBSCRIBE", b"alpha"))
                        assert reply(s2_r) == b"*3\r\n$9\r\nsubscribe\r\n$5\r\nalpha\r\n:1\r\n"
                        s3.sendall(frame(b"HELLO", b"3"))
                        assert s3_r.readline() == b"%7\r\n"
                        for _ in range(14):
                            reply(s3_r)
                        s3.sendall(frame(b"PSUBSCRIBE", b"al*"))
                        assert reply(s3_r) == b">3\r\n$10\r\npsubscribe\r\n$3\r\nal*\r\n:1\r\n"
                        pub.sendall(frame(b"PUBLISH", b"alpha", b"hello"))
                        assert reply(pub_r) == b":2\r\n"
                        assert reply(s2_r) == b"*3\r\n$7\r\nmessage\r\n$5\r\nalpha\r\n$5\r\nhello\r\n"
                        assert reply(s3_r) == b">4\r\n$8\r\npmessage\r\n$3\r\nal*\r\n$5\r\nalpha\r\n$5\r\nhello\r\n"
                        s2.sendall(frame(b"UNSUBSCRIBE", b"alpha"))
                        assert reply(s2_r) == b"*3\r\n$11\r\nunsubscribe\r\n$5\r\nalpha\r\n:0\r\n"
                        s3.sendall(frame(b"PUNSUBSCRIBE", b"al*"))
                        assert reply(s3_r) == b">3\r\n$12\r\npunsubscribe\r\n$3\r\nal*\r\n:0\r\n"


def check_auth():
    proc = subprocess.Popen(
        ["blood", "run", "--release", "--", "--port", "6383", "--requirepass", "secret"],
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        env=_clean_env(),
    )
    srv_pid = None
    try:
        srv_pid = _wait_for_port(proc, 6383)
        with socket.create_connection(("127.0.0.1", 6383), timeout=5) as sock:
            with sock.makefile("rb") as reader:
                sock.sendall(frame(b"PING"))
                assert reply(reader) == b"-NOAUTH Authentication required.\r\n"
                sock.sendall(frame(b"AUTH", b"wrong"))
                assert reply(reader) == b"-WRONGPASS invalid username-password pair or user is disabled.\r\n"
                sock.sendall(frame(b"AUTH", b"secret"))
                assert reply(reader) == b"+OK\r\n"
                sock.sendall(frame(b"PING"))
                assert reply(reader) == b"+PONG\r\n"
                sock.sendall(frame(b"RESET"))
                assert reply(reader) == b"+RESET\r\n"
                sock.sendall(frame(b"PING"))
                assert reply(reader) == b"-NOAUTH Authentication required.\r\n"
                sock.sendall(frame(b"HELLO", b"3", b"AUTH", b"default", b"secret"))
                assert reader.readline() == b"%7\r\n"
                for _ in range(14):
                    reply(reader)
                sock.sendall(frame(b"PING"))
                assert reply(reader) == b"+PONG\r\n"
        # Pre-auth strict bounds close connections sending >10 args or >16 KiB bulk before AUTH.
        with socket.create_connection(("127.0.0.1", 6383), timeout=5) as sock:
            sock.sendall(b"*11\r\n" + b"$1\r\na\r\n" * 11)
            assert sock.recv(64) == b""
        with socket.create_connection(("127.0.0.1", 6383), timeout=5) as sock:
            sock.sendall(b"*1\r\n$17000\r\n")
            assert sock.recv(64) == b""
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait()
        if srv_pid is not None and srv_pid != proc.pid:
            _wait_for_pid_exit(srv_pid)


def check_expiry_and_limits():
    def run_cmds(is_redis):
        with server(is_redis) as (sock, reader, _):
            out = []
            cmds = [
                frame(b"FLUSHDB", b"ASYNC"),
                frame(b"SET", b"ek", b"val"),
                frame(b"OBJECT", b"ENCODING", b"ek"),
                frame(b"PEXPIRE", b"ek", b"1000", b"XX"),
                frame(b"PEXPIRE", b"ek", b"1000", b"NX"),
                frame(b"PEXPIRE", b"ek", b"500", b"GT"),
                frame(b"PEXPIRE", b"ek", b"3000", b"GT"),
                frame(b"PEXPIRE", b"ek", b"5000", b"LT"),
                frame(b"PEXPIRE", b"ek", b"1500", b"XX", b"LT"),
                frame(b"PEXPIRE", b"ek", b"1000", b"NX", b"XX"),
                frame(b"PEXPIRE", b"ek", b"1000", b"GT", b"LT"),
                frame(b"COPY", b"ek", b"ek2"),
                frame(b"COPY", b"ek", b"ek2"),
                frame(b"COPY", b"ek", b"ek2", b"REPLACE"),
                frame(b"TOUCH", b"ek", b"ek2", b"missing"),
                frame(b"HSETEX", b"h", b"FNX", b"EX", b"60", b"FIELDS", b"2", b"a", b"alpha", b"b", b"beta"),
                frame(b"HSTRLEN", b"h", b"a"),
                frame(b"HPERSIST", b"h", b"FIELDS", b"1", b"b"),
                frame(b"HTTL", b"h", b"FIELDS", b"2", b"b", b"missing"),
                frame(b"HGETDEL", b"h", b"FIELDS", b"1", b"b"),
                frame(b"LPUSHX", b"no_list", b"x"),
                frame(b"RPUSH", b"l", b"a", b"c", b"a", b"d"),
                frame(b"LPUSHX", b"l", b"z"),
                frame(b"RPUSHX", b"l", b"e"),
                frame(b"LINSERT", b"l", b"BEFORE", b"c", b"b"),
                frame(b"LPOS", b"l", b"a", b"COUNT", b"0"),
                frame(b"LMPOP", b"2", b"empty", b"l", b"RIGHT", b"COUNT", b"2"),
                frame(b"SADD", b"sa", b"1", b"2", b"3"),
                frame(b"SADD", b"sb", b"2", b"3", b"4"),
                frame(b"SMOVE", b"sa", b"sc", b"1"),
                frame(b"SINTERCARD", b"2", b"sa", b"sb", b"LIMIT", b"1"),
                frame(b"SUNIONSTORE", b"su", b"sa", b"sb", b"sc"),
                frame(b"SINTERSTORE", b"si", b"sa", b"sb"),
                frame(b"SDIFFSTORE", b"sd", b"sb", b"sa"),
                frame(b"ZADD", b"z1", b"0", b"a", b"0", b"b", b"0", b"c", b"0", b"d"),
                frame(b"ZMSCORE", b"z1", b"a", b"nope", b"d"),
                frame(b"ZLEXCOUNT", b"z1", b"[b", b"[d"),
                frame(b"ZRANGE", b"z1", b"[b", b"[c", b"BYLEX"),
                frame(b"ZRANGEBYLEX", b"z1", b"(a", b"[c"),
                frame(b"ZRANGESTORE", b"zs", b"z1", b"[b", b"[c", b"BYLEX"),
                frame(b"ZREMRANGEBYLEX", b"z1", b"(b", b"[d"),
                frame(b"ZADD", b"za", b"1", b"x", b"2", b"y", b"3", b"z"),
                frame(b"ZADD", b"zb", b"10", b"y", b"20", b"z", b"30", b"w"),
                frame(b"ZINTERCARD", b"2", b"za", b"zb", b"LIMIT", b"1"),
                frame(b"ZUNION", b"2", b"za", b"zb", b"WEIGHTS", b"2", b"1", b"WITHSCORES"),
                frame(b"ZINTER", b"2", b"za", b"zb", b"AGGREGATE", b"MAX", b"WITHSCORES"),
                frame(b"ZDIFF", b"2", b"za", b"zb"),
                frame(b"ZMPOP", b"2", b"missing", b"za", b"MAX", b"COUNT", b"1"),
                frame(b"ZREMRANGEBYRANK", b"zb", b"0", b"0"),
                frame(b"ZREMRANGEBYSCORE", b"zb", b"25", b"100"),
                frame(b"PFADD", b"pf1", b"a", b"b", b"c"),
                frame(b"PFCOUNT", b"pf1"),
                frame(b"PFMERGE", b"pf2", b"pf1"),
                frame(b"PFCOUNT", b"pf2"),
                frame(b"GEOADD", b"geo", b"13.361389", b"38.115556", b"Palermo", b"15.087269", b"37.502669", b"Catania"),
                frame(b"GEOHASH", b"geo", b"Palermo", b"Catania"),
                frame(b"GEODIST", b"geo", b"Palermo", b"Catania", b"km"),
                frame(b"GEOSEARCH", b"geo", b"FROMLONLAT", b"15", b"37", b"BYRADIUS", b"200", b"km", b"ASC"),
                frame(b"GEOSEARCHSTORE", b"gnear", b"geo", b"FROMLONLAT", b"15", b"37", b"BYRADIUS", b"100", b"km", b"STOREDIST"),
            ]
            for c in cmds:
                sock.sendall(c)
                out.append(reply(reader))
            # Check MEMORY USAGE, RANDOMKEY, HRANDFIELD, ZRANDMEMBER, GEOPOS shape.
            sock.sendall(frame(b"MEMORY", b"USAGE", b"ek"))
            mem_r = reply(reader)
            assert mem_r.startswith(b":") and int(mem_r[1:-2]) > 0, mem_r
            sock.sendall(frame(b"RANDOMKEY"))
            assert reply(reader).startswith(b"$")
            sock.sendall(frame(b"HRANDFIELD", b"h", b"1", b"WITHVALUES"))
            assert reply(reader).startswith(b"*2\r\n")
            sock.sendall(frame(b"ZRANDMEMBER", b"zs", b"1", b"WITHSCORES"))
            assert reply(reader).startswith(b"*2\r\n")
            sock.sendall(frame(b"GEOPOS", b"geo", b"Palermo"))
            assert reply(reader).startswith(b"*1\r\n*2\r\n")
            if not is_redis:
                big = b"Z" * 1048576
                sock.sendall(frame(b"SET", b"big1m", big))
                assert reply(reader) == b"+OK\r\n"
                sock.sendall(frame(b"GET", b"big1m"))
                assert reply(reader) == b"$1048576\r\n" + big + b"\r\n"
                pairs = []
                for i in range(100):
                    pairs.extend([b"m%d" % i, b"v%d" % i])
                sock.sendall(frame(b"MSET", *pairs))
                assert reply(reader) == b"+OK\r\n"
                sock.sendall(frame(b"GET", b"m99"))
                assert reply(reader) == b"$3\r\nv99\r\n"
            return out

    expected = run_cmds(True)
    actual = run_cmds(False)
    for i, (exp, obs) in enumerate(zip(expected, actual, strict=True)):
        if exp.startswith(b"-ERR ") and obs.startswith(b"-ERR "):
            continue
        assert exp == obs, (i, exp, obs)


def check_async_aof():
    with tempfile.TemporaryDirectory() as tmp:
        aof_path = os.path.join(tmp, "async.aof")
        proc = subprocess.Popen(
            ["blood", "run", "--release", "--", "--port", "6384", "--aof", aof_path, "--aof-sync", "everysec"],
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            env=_clean_env(),
        )
        srv_pid = None
        try:
            srv_pid = _wait_for_port(proc, 6384)
            with socket.create_connection(("127.0.0.1", 6384), timeout=5) as sock:
                with sock.makefile("rb") as reader:
                    for i in range(100):
                        sock.sendall(frame(b"SET", b"ak:%d" % i, b"av:%d" % i))
                        assert reply(reader) == b"+OK\r\n"
                    sock.sendall(frame(b"BGREWRITEAOF"))
                    assert reply(reader).startswith(b"+")
                    time.sleep(1.3)
                    sock.sendall(frame(b"SET", b"ak:after", b"ok"))
                    assert reply(reader) == b"+OK\r\n"
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait()
            if srv_pid is not None and srv_pid != proc.pid:
                _wait_for_pid_exit(srv_pid)
        proc2 = subprocess.Popen(
            ["blood", "run", "--release", "--", "--port", "6384", "--aof", aof_path, "--aof-sync", "everysec"],
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            env=_clean_env(),
        )
        srv_pid2 = None
        try:
            srv_pid2 = _wait_for_port(proc2, 6384)
            with socket.create_connection(("127.0.0.1", 6384), timeout=5) as sock:
                with sock.makefile("rb") as reader:
                    sock.sendall(frame(b"GET", b"ak:50"))
                    assert reply(reader) == b"$5\r\nav:50\r\n"
                    sock.sendall(frame(b"GET", b"ak:after"))
                    assert reply(reader) == b"$2\r\nok\r\n"
        finally:
            if proc2.poll() is None:
                os.killpg(proc2.pid, signal.SIGTERM)
                proc2.wait()
            if srv_pid2 is not None and srv_pid2 != proc2.pid:
                _wait_for_pid_exit(srv_pid2)


def _spawn_x2b(args, port, env=None):
    proc = subprocess.Popen(
        ["blood", "run", "--release", "--", "--port", str(port), *args],
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        env=_clean_env(env),
    )
    srv_pid = _wait_for_port(proc, port)
    return proc, srv_pid


def _stop_proc(proc, srv_pid):
    if proc.poll() is None:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait()
    if srv_pid is not None and srv_pid != proc.pid:
        _wait_for_pid_exit(srv_pid)


def _send(sock, reader, *args):
    sock.sendall(frame(*args))
    return reply(reader)


def _wait_until(fn, timeout=5.0, interval=0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if fn():
            return True
        time.sleep(interval)
    return False


def check_v090_features():
    with tempfile.TemporaryDirectory() as tmp:
        aof_path = os.path.join(tmp, "v090.aof")
        proc, srv_pid = _spawn_x2b(
            ["--dir", tmp, "--dbfilename", "v090.rdb", "--aof", aof_path, "--aof-sync", "everysec"],
            6385,
        )
        try:
            with socket.create_connection(("127.0.0.1", 6385), timeout=5) as sock:
                with sock.makefile("rb") as r:
                    # Arrays including ARGREP RE.
                    assert _send(sock, r, b"ARSET", b"ar", b"0", b"Alpha1", b"beta") == b":2\r\n"
                    assert b"Alpha1" in _send(sock, r, b"ARGET", b"ar", b"0")
                    assert _send(sock, r, b"ARMSET", b"ar", b"5", b"five", b"9", b"nine") == b"+OK\r\n"
                    assert b"Alpha1" in _send(sock, r, b"ARSCAN", b"ar", b"0")
                    assert b"Alpha1" in _send(sock, r, b"ARGREP", b"ar", b"^alpha[0-9]+$", b"RE", b"NOCASE")
                    assert _send(sock, r, b"ARDELRANGE", b"ar", b"5", b"9") == b":2\r\n"

                    # Streams: IDMP, IDMPAUTO, XREADGROUP CLAIM, XACKDEL, XDELEX.
                    id1 = _send(sock, r, b"XADD", b"st", b"IDMP", b"p1", b"i1", b"1-0", b"k", b"v1")
                    assert _send(sock, r, b"XADD", b"st", b"IDMP", b"p1", b"i1", b"2-0", b"k", b"v2") == id1
                    auto1 = _send(sock, r, b"XADD", b"st", b"IDMPAUTO", b"p2", b"2-0", b"k", b"same")
                    assert _send(sock, r, b"XADD", b"st", b"IDMPAUTO", b"p2", b"3-0", b"k", b"same") == auto1
                    assert _send(sock, r, b"XGROUP", b"CREATE", b"st", b"g", b"0") == b"+OK\r\n"
                    assert b"1-0" in _send(sock, r, b"XREADGROUP", b"GROUP", b"g", b"c1", b"COUNT", b"1", b"STREAMS", b"st", b">")
                    assert b"1-0" in _send(sock, r, b"XREADGROUP", b"GROUP", b"g", b"c2", b"CLAIM", b"0", b"COUNT", b"1", b"STREAMS", b"st", b">")
                    assert _send(sock, r, b"XACKDEL", b"st", b"g", b"IDS", b"1", b"1-0") == b"*1\r\n:1\r\n"
                    assert _send(sock, r, b"XDELEX", b"st", b"IDS", b"1", b"2-0") == b"*1\r\n:1\r\n"

                    # Vector Sets with FILTER and VINFO.
                    assert _send(sock, r, b"VADD", b"vs", b"VALUES", b"2", b"1", b"0", b"dog1", b"SETATTR", b'{"cat":"dog","n":10}') == b":1\r\n"
                    assert _send(sock, r, b"VADD", b"vs", b"VALUES", b"2", b"0.9", b"0.1", b"cat1", b"SETATTR", b'{"cat":"cat","n":2}') == b":1\r\n"
                    vs_res = _send(sock, r, b"VSIM", b"vs", b"VALUES", b"2", b"1", b"0", b"FILTER", b'.cat == "dog" and (.n + 1) == 11')
                    assert b"dog1" in vs_res and b"cat1" not in vs_res
                    assert b"vector-dim" in _send(sock, r, b"VINFO", b"vs")

                    # Set member expiry.
                    assert _send(sock, r, b"SADDEX", b"se", b"EX", b"30", b"MEMBERS", b"1", b"m1") == b":1\r\n"
                    assert _send(sock, r, b"SEXPIRE", b"se", b"60", b"MEMBERS", b"1", b"m1") == b"*1\r\n:1\r\n"
                    assert _send(sock, r, b"STTL", b"se", b"MEMBERS", b"1", b"m1").startswith(b"*1\r\n:")

                    # Lua cmsgpack, struct, FUNCTION DUMP/RESTORE.
                    assert _send(sock, r, b"EVAL", b"local u=cmsgpack.unpack(cmsgpack.pack({x=7})) return u.x", b"0") == b":7\r\n"
                    assert _send(sock, r, b"EVAL", b"local n,s=struct.unpack('<I4c2',struct.pack('<I4c2',42,'ok')) return n..':'..s", b"0") == b"$5\r\n42:ok\r\n"
                    assert _send(sock, r, b"FUNCTION", b"LOAD", b"#!lua name=ml\nredis.register_function('inc', function(k,a) return tonumber(a[1])+1 end)") == b"$2\r\nml\r\n"
                    fdump = _send(sock, r, b"FUNCTION", b"DUMP")
                    payload = fdump.split(b"\r\n", 1)[1][:-2]
                    assert _send(sock, r, b"FUNCTION", b"FLUSH") == b"+OK\r\n"
                    assert _send(sock, r, b"FUNCTION", b"RESTORE", payload) == b"+OK\r\n"
                    assert _send(sock, r, b"FCALL", b"inc", b"0", b"4") == b":5\r\n"

                    # Ops, stats, client controls, HIMPORT, SUNIONCARD.
                    assert _send(sock, r, b"HOTKEYS", b"START", b"METRICS", b"2", b"CPU", b"NET", b"COUNT", b"10") == b"+OK\r\n"
                    assert _send(sock, r, b"SET", b"hk", b"val") == b"+OK\r\n"
                    assert b"hk" in _send(sock, r, b"HOTKEYS", b"GET")
                    assert _send(sock, r, b"HOTKEYS", b"STOP") == b"+OK\r\n"
                    assert _send(sock, r, b"HOTKEYS", b"RESET") == b"+OK\r\n"
                    assert b"total.allocated" in _send(sock, r, b"MEMORY", b"STATS")
                    assert b"memory" in _send(sock, r, b"MEMORY", b"DOCTOR").lower()
                    assert _send(sock, r, b"MEMORY", b"PURGE") == b"+OK\r\n"
                    assert b"cmdstat_set:" in _send(sock, r, b"INFO", b"commandstats")
                    assert b"latency_percentiles_usec_set:" in _send(sock, r, b"INFO", b"latencystats")
                    sock.sendall(frame(b"CLIENT", b"REPLY", b"OFF"))
                    sock.sendall(frame(b"PING"))
                    assert _send(sock, r, b"CLIENT", b"REPLY", b"ON") == b"+OK\r\n"
                    assert _send(sock, r, b"CLIENT", b"UNBLOCK", b"99999") == b":0\r\n"
                    assert _send(sock, r, b"HIMPORT", b"hi", b"f1", b"v1", b"f2", b"v2") == b":2\r\n"
                    assert _send(sock, r, b"SADD", b"s1", b"a", b"b") == b":2\r\n"
                    assert _send(sock, r, b"SADD", b"s2", b"b", b"c") == b":2\r\n"
                    assert _send(sock, r, b"SUNIONCARD", b"2", b"s1", b"s2") == b":3\r\n"
                    assert _send(sock, r, b"MODULE", b"LIST").find(b"vectorset") >= 0
                    assert _send(sock, r, b"BACKUP", b"START").startswith(b"$")
                    assert _wait_until(lambda: b"ready" in _send(sock, r, b"BACKUP", b"STATUS"))
                    assert _send(sock, r, b"BACKUP", b"SEAL").startswith(b"+")
                    assert _send(sock, r, b"BACKUP", b"LIST").startswith(b"*")
                    assert _send(sock, r, b"BACKUP", b"CLEANUP").startswith(b"+")

                    # RDB save + restart check.
                    assert _send(sock, r, b"SET", b"rdb_k", b"saved") == b"+OK\r\n"
                    assert _send(sock, r, b"BGSAVE").startswith(b"+")
                    assert _wait_until(lambda: b"rdb_bgsave_in_progress:0" in _send(sock, r, b"INFO", b"persistence"))
        finally:
            _stop_proc(proc, srv_pid)

        # Restart without AOF to verify RDB reload.
        proc2, srv_pid2 = _spawn_x2b(["--dir", tmp, "--dbfilename", "v090.rdb"], 6385)
        try:
            with socket.create_connection(("127.0.0.1", 6385), timeout=5) as sock:
                with sock.makefile("rb") as r:
                    assert _send(sock, r, b"GET", b"rdb_k") == b"$5\r\nsaved\r\n"
        finally:
            _stop_proc(proc2, srv_pid2)


def check_replication_and_migrate():
    m_proc, m_pid = _spawn_x2b([], 6386)
    r_proc, r_pid = _spawn_x2b([], 6387)
    try:
        with socket.create_connection(("127.0.0.1", 6386), timeout=5) as ms, socket.create_connection(("127.0.0.1", 6387), timeout=5) as rs:
            with ms.makefile("rb") as mr, rs.makefile("rb") as rr:
                assert _send(rs, rr, b"REPLICAOF", b"127.0.0.1", b"6386") == b"+OK\r\n"
                assert _wait_until(lambda: b"master_link_status:up" in _send(rs, rr, b"INFO", b"replication"))
                assert _send(ms, mr, b"SET", b"rk", b"rv") == b"+OK\r\n"
                assert _send(ms, mr, b"WAIT", b"1", b"3000") == b":1\r\n"
                assert _send(rs, rr, b"GET", b"rk") == b"$2\r\nrv\r\n"
                assert _send(rs, rr, b"SET", b"rw", b"no").startswith(b"-READONLY")
                assert _send(ms, mr, b"SET", b"migk", b"mv") == b"+OK\r\n"
                assert _send(rs, rr, b"REPLICAOF", b"NO", b"ONE") == b"+OK\r\n"
                assert _send(ms, mr, b"MIGRATE", b"127.0.0.1", b"6387", b"migk", b"0", b"3000", b"COPY", b"REPLACE") == b"+OK\r\n"
                assert _send(rs, rr, b"GET", b"migk") == b"$2\r\nmv\r\n"
    finally:
        _stop_proc(r_proc, r_pid)
        _stop_proc(m_proc, m_pid)


def check_cluster_mode():
    with tempfile.TemporaryDirectory() as tmp:
        conf = os.path.join(tmp, "cluster.conf")
        with open(conf, "w") as f:
            f.write(
                f"dir {tmp}\n"
                "cluster-enabled yes\n"
                "cluster-port 16388\n"
                "cluster-bus-port-protected-mode no\n"
                "cluster-config-file nodes.conf\n"
            )
        proc = subprocess.Popen(
            ["blood", "run", "--release", "--", conf, "--port", "6388"],
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            env=_clean_env(),
        )
        srv_pid = _wait_for_port(proc, 6388)
        try:
            with socket.create_connection(("127.0.0.1", 6388), timeout=5) as sock:
                with sock.makefile("rb") as r:
                    assert _send(sock, r, b"CLUSTER", b"KEYSLOT", b"foo") == b":12182\r\n"
                    assert _send(sock, r, b"CLUSTER", b"ADDSLOTSRANGE", b"0", b"16383") == b"+OK\r\n"
                    assert _send(sock, r, b"SET", b"{t}a", b"1") == b"+OK\r\n"
                    assert _send(sock, r, b"MGET", b"foo", b"bar").startswith(b"-CROSSSLOT")
                    assert _send(sock, r, b"CLUSTER", b"MEET", b"127.0.0.1", b"6389", b"16389") == b"+OK\r\n"
                    nodes = _send(sock, r, b"CLUSTER", b"NODES").decode()
                    peer_id = next(ln.split()[0] for ln in nodes.splitlines() if "6389" in ln).encode()
                    fslot = b"12182"
                    assert _send(sock, r, b"CLUSTER", b"SETSLOT", fslot, b"MIGRATING", peer_id) == b"+OK\r\n"
                    assert _send(sock, r, b"GET", b"foo").startswith(b"-ASK 12182 ")
                    assert _send(sock, r, b"ASKING") == b"+OK\r\n"
                    assert _send(sock, r, b"GET", b"foo") == b"$-1\r\n"
                    assert _send(sock, r, b"CLUSTER", b"SETSLOT", fslot, b"NODE", peer_id) == b"+OK\r\n"
                    assert _send(sock, r, b"GET", b"foo").startswith(b"-MOVED 12182 ")
                    assert _send(sock, r, b"READONLY") == b"+OK\r\n"
                    assert _send(sock, r, b"READWRITE") == b"+OK\r\n"
        finally:
            _stop_proc(proc, srv_pid)


if __name__ == "__main__":
    key = os.urandom(8) + b"\x00\xff"
    reference = trace(True, key)
    actual = trace(False, key)
    for i, (expected, observed) in enumerate(zip(reference, actual, strict=True)):
        assert expected == observed, (i, expected, observed)
    check_aof()
    check_memory()
    check_pubsub()
    check_auth()
    check_expiry_and_limits()
    check_async_aof()
    check_v090_features()
    check_replication_and_migrate()
    check_cluster_mode()
    print(f"{len(actual)} replies matched Redis, 64 KiB binary, slow consumer, FD recovery, AOF crash/compaction, async AOF/BGREWRITEAOF, SIGTERM flush, X2B_ADDR, maxmemory/eviction, pub/sub, auth/pre-auth bounds, 1 MiB/200-arg limits, v0.9.0 features, replication/migrate, and cluster checks passed")
