"""按库隔离、按内容寻址的脱敏证据。仅接受自身生成的单层相对路径。"""

import hashlib
import json
import re
from contextlib import contextmanager
from uuid import uuid4

THRESHOLD = 64 * 1024
MAX_BYTES = 64 * 1024 * 1024
KEY = "$evidence"


class EvidenceError(ValueError):
    pass


def root(path):
    return path.with_name(path.name + ".evidence")


def location(path, digest):
    folder = root(path)
    if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
        raise EvidenceError("无效的证据摘要。")
    target = folder / (digest + ".json")
    if (
        folder.is_symlink()
        or folder.is_junction()
        or target.is_symlink()
        or target.is_junction()
    ):
        raise EvidenceError("拒绝读取证据链接。")
    return target


def resolve(path, data):
    if not isinstance(data, dict) or KEY not in data:
        return data
    ref = data[KEY]
    if set(data) != {KEY} or not isinstance(ref, dict) or ref.get("format") != 1:
        raise EvidenceError("证据文件版本不兼容。")
    digest = ref.get("sha256")
    target = location(path, digest)
    if (
        ref.get("path") != target.name
        or type(ref.get("bytes")) is not int
        or not 0 < ref["bytes"] <= MAX_BYTES
    ):
        raise EvidenceError("证据路径或长度无效。")
    try:
        if not target.is_file() or target.stat().st_size != ref["bytes"]:
            raise EvidenceError("证据文件缺失或长度不符。")
        raw = target.read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise EvidenceError("证据文件内容损坏。")
        decoded = json.loads(raw)
    except (OSError, json.JSONDecodeError, UnicodeError, RecursionError) as exc:
        raise EvidenceError("无法读取证据文件。") from exc
    if not isinstance(decoded, dict) or KEY in decoded:
        raise EvidenceError("证据文件格式无效。")
    return decoded


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def save(path, encoded, created):
    raw = encoded.encode("utf8")
    if len(raw) <= THRESHOLD:
        return encoded
    if len(raw) > MAX_BYTES:
        raise EvidenceError("证据超过单文件上限。")
    digest = hashlib.sha256(raw).hexdigest()
    target = location(path, digest)
    ref = {KEY: {"format": 1, "path": target.name, "bytes": len(raw), "sha256": digest}}
    target.parent.mkdir(exist_ok=True)
    if target.exists():
        resolve(path, ref)
    else:
        temporary = target.with_suffix("." + uuid4().hex + ".tmp")
        try:
            with temporary.open("xb") as out:
                out.write(raw)
            if hashlib.sha256(temporary.read_bytes()).hexdigest() != digest:
                raise EvidenceError("证据写入校验失败。")
            temporary.replace(target)
            created.append(digest)
        finally:
            temporary.unlink(missing_ok=True)
    return encode(ref)


def prune(db, path, digests):
    if not digests:
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        for digest in set(digests):
            if not db.execute(
                "SELECT 1 FROM evidence_files WHERE digest=? LIMIT 1", (digest,)
            ).fetchone():
                location(path, digest).unlink(missing_ok=True)


@contextmanager
def staged(db, path):
    created = []
    try:
        yield created
    except BaseException:
        prune(db, path, created)
        raise


def index(db, event_id, encoded):
    data = json.loads(encoded)
    if isinstance(data, dict) and KEY in data:
        db.execute(
            "INSERT INTO evidence_files VALUES (?,?)", (event_id, data[KEY]["sha256"])
        )


def inline_copy(db, source):
    # 可移植副本不依赖原目录。再次导入时按目标库策略分流。
    for event_id, payload in db.execute(
        "SELECT id,payload FROM events WHERE kind='tool_result'"
    ).fetchall():
        data = json.loads(payload)
        if isinstance(data, dict) and KEY in data:
            db.execute(
                "UPDATE events SET payload=? WHERE id=?",
                (encode(resolve(source, data)), event_id),
            )
    db.execute("DELETE FROM evidence_files")
