"""A consistent copy of a service's data directory as tar.gz on stdout (deploy/vm/backup.sh).

Runs inside the service's own container, passed as -c (the containers are read-only, nothing is written there):
    docker compose exec -T group-watcher python3 -I -c "$(cat snapshot.py)" /data [--skip NAME ...] > data.tgz
Every SQLite database is copied with SQLite's backup API, so a write in progress cannot tear it; its -wal and -shm
files are left out (the copy already holds what they had). Other files go as they are. Each entry keeps the file's
owner and mode: the services run as different users (root, 10001, 65534), and tar run as root on restore puts them
back. --skip drops files by name (the Telegram login, which is a secret like the WhatsApp session). Stdlib only.
"""
import io, os, sqlite3, sys, tarfile

root, skip = sys.argv[1], set()
args = sys.argv[2:]
while args:
    if args[0] == "--skip":
        skip.add(args[1])
        args = args[2:]
    else:
        sys.exit(f"unknown argument {args[0]}")


def is_sqlite(path):
    with open(path, "rb") as f:
        return f.read(16) == b"SQLite format 3\x00"


def add(tar, name, data, st):
    info = tarfile.TarInfo(name)
    info.size, info.mtime, info.mode = len(data), int(st.st_mtime), st.st_mode & 0o7777
    info.uid, info.gid = st.st_uid, st.st_gid
    tar.addfile(info, io.BytesIO(data))


with tarfile.open(fileobj=sys.stdout.buffer, mode="w|gz") as tar:
    for dirpath, _, files in os.walk(root):
        for f in sorted(files):
            path = os.path.join(dirpath, f)
            name = os.path.relpath(path, root)
            if f in skip or f.endswith(("-wal", "-shm", "-journal")) or not os.path.isfile(path):
                continue
            if is_sqlite(path):
                src, mem = sqlite3.connect(path, timeout=30), sqlite3.connect(":memory:")
                src.backup(mem)
                src.close()
                add(tar, name, mem.serialize(), os.stat(path))
            else:
                with open(path, "rb") as fh:
                    add(tar, name, fh.read(), os.stat(path))
