import hashlib
import json
import re
from uuid import uuid4

from app.memory.temporal import epoch, infer_temporal_bounds, revise

SLOTS = {
    "residence.arrangement": ("居住格局", "居住关系"),
    "residence.primary": ("常住地", "长期居住地"),
    "residence.temporary": ("当前住处", "临时住处"),
    "location.last_confirmed": ("所在地", "当前所在地"),
    "address.preference": ("称呼偏好", "称呼"),
    "interaction.preference": ("相处方式", "互动方式"),
}
SINGLE = {k for k in SLOTS if k.startswith("residence.")}


def canonical(slot, category="stable"):
    if category == "boundary":
        return "boundary." + slot
    return next((k for k, v in SLOTS.items() if slot in v), slot)


def factual(text, quote):
    return bool(
        quote
        and any(
            quote in clause
            and not re.search(
                r"如果|假如|假设|打算|可能|以后|要是|希望|并未|不|没有|没在|并非|别|[?？]|的话|"
                r"举例|比如|例如|打比方|你猜|我猜|猜错|假装|扮演|只是个例子", clause
            )
            for clause in re.split(r"[。！!；;\n]", text)
        )
    )


def explicit_statement(row, text, quote):
    return row.get("explicit") is True and factual(text, quote)


def unsupported_home(text, quote):
    return bool(
        re.search("同居|同住|住在一起|一起住|共同居住", text)
        and not re.search("同居|同住|住在一起|一起住|共同居住", quote)
    )


def _dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _rows(db, world):
    cursor = 0
    while rows := db.query(
        "SELECT * FROM claims WHERE world_id=? AND id>? ORDER BY id LIMIT 256", (world, cursor)
    ):
        cursor = rows[-1]["id"]
        yield from map(dict, rows)


def preview_hygiene(db, world_id, now):
    stamp = epoch(now)
    batch = uuid4().hex
    counts = dict.fromkeys("ABCD", 0)
    items = []
    seen = {}
    latest = {}
    explicit_ids = {
        r[0]
        for r in db.query(
            "SELECT claim_id FROM evidence WHERE world_id=? AND evidence_kind='explicit' AND length(trim(evidence_quote))>=2",
            (world_id,),
        )
    }
    evidence_quotes: dict[str, list[str]] = {}
    for cid, quote in db.query(
        "SELECT claim_id, evidence_quote FROM evidence WHERE world_id=? AND trim(evidence_quote)<>''",
        (world_id,),
    ):
        evidence_quotes.setdefault(cid, []).append(quote)
    evidence = set(evidence_quotes)
    rows = list(_rows(db, world_id))
    for r in sorted(rows, key=lambda r: (r["last_seen"], r["id"]), reverse=True):
        slot = canonical(r["slot_key"], r["category"])
        scope = (
            r["category"],
            r["slot_key"],
            r["persona_scope"],
            r["context_key"],
            r["subject_key"],
            r["status"],
        )
        key = (*scope, " ".join(r["text"].split()))
        expiry = r["expires_at"]
        if expiry is None and r["recorded_at"] is not None:
            expiry = infer_temporal_bounds(
                r["category"], r["slot_key"], r["text"], anchor_now=r["recorded_at"]
            )["expires_at"]
        sensitive = bool(
            slot.startswith(("residence.", "boundary.", "address."))
            or r["category"] == "relationship"
            or re.search("同住|同居|住处|亲密|称呼|边界|恋人|宿舍|居住", r["slot_key"] + r["text"])
        )
        cautious = sensitive or bool(r["pinned"])
        quotes_joined = " ".join(evidence_quotes.get(r["claim_id"], ()))
        is_expired_recent = bool(
            r["category"] == "recent"
            and expiry is not None
            and expiry <= stamp
            and (
                r["expires_at"] is not None
                or re.search(
                    r"(?<!\d)\d{4}[-年/.]\d{1,2}[-月/.]\d{1,2}|\d{1,2}月\d{1,2}|(?<![A-Za-z0-9./-])\d{1,2}[-/]\d{1,2}(?![A-Za-z0-9./-])|今天|今晚|明天|后天",
                    r["text"],
                )
            )
        )
        is_exact_dup = bool(
            key in seen
            and (expiry is None or expiry > stamp)
            and (r["event_at"], r["valid_until"], r["expires_at"])
            == tuple(seen[key][k] for k in ("event_at", "valid_until", "expires_at"))
        )
        is_older_same_scope = bool(scope in latest and latest[scope]["last_seen"] > r["last_seen"])
        patch = {"status": "superseded"}
        keeper = None
        if (
            r["status"] not in ("confirmed", "candidate")
            or r["retracted_at"] is not None
            or r["superseded_by"]
            or r["claim_id"].startswith("user_residence_clarification_")
            or r["confirmed_reason"].startswith("user_residence_clarification_")
        ):
            tier, reason, patch = "D", "历史保护", {}
        elif unsupported_home(r["text"], quotes_joined):
            tier, reason = "C", "缺少原话依据的同住推断"
        elif r["claim_id"] not in evidence:
            tier, reason = "C", "缺少原话证据"
        elif is_expired_recent:
            tier = "C" if cautious else "A"
            reason = "敏感或置顶的过期近期断言" if cautious else "近期事项已过期"
            patch["expires_at"] = expiry
        elif is_exact_dup:
            tier = "C" if cautious else "A"
            reason = "敏感或置顶的重复断言" if cautious else "同范围完全重复"
            keeper = seen[key]
            patch["superseded_by"] = keeper["claim_id"]
        elif is_older_same_scope:
            tier = "C" if cautious else "B"
            reason = "敏感或置顶断言已有更新说法" if cautious else "较新的明确原话"
            keeper = latest[scope]
            patch["superseded_by"] = keeper["claim_id"]
        else:
            if (
                r["claim_id"] in explicit_ids
                and r["status"] == "confirmed"
                and slot not in SLOTS
                and r["slot_key"] not in ("未分类", "模型自报")
                and not re.search("偏好|爱好|喜欢|兴趣", slot)
            ):
                latest.setdefault(scope, r)
            seen[key] = r
            if slot not in SLOTS or r["canonical_slot"] == slot:
                continue
            tier, reason, patch = "B", "同义槽位对齐", {"canonical_slot": slot}
        counts[tier] += 1
        items.append(dict(id=r["id"], tier=tier, reason=reason, before=r, changes=patch, keeper=keeper))
    digest = hashlib.sha256(_dump(rows).encode()).hexdigest()
    db.execute(
        "INSERT INTO memory_batches(batch_id,world_id,operation,input_hash,created_at,before_json) VALUES(?,?,'hygiene',?,?,?)",
        (batch, world_id, digest, stamp, _dump(items)),
    )
    return dict(batch_id=batch, input_hash=digest, counts=counts, items=items)


def _get(db, world, batch, status):
    row = db.query_one(
        "SELECT * FROM memory_batches WHERE world_id=? AND batch_id=? AND operation='hygiene' AND status=?",
        (world, batch, status),
    )
    if not row:
        raise ValueError("批次不存在或状态已改变")
    return row


def _same(db, world, row):
    current = db.query_one("SELECT * FROM claims WHERE world_id=? AND id=?", (world, row["id"]))
    return current and dict(current) == row


def apply_hygiene_batch(db, world_id, batch_id, *, tiers=("A",), item_ids=None, expected_hash=None, now=None):
    row = _get(db, world_id, batch_id, "preview")
    if expected_hash is not None and expected_hash != row["input_hash"]:
        raise ValueError("预览摘要不匹配")
    if not set(tiers) <= set("ABC") or ("C" in tiers and not item_ids):
        raise ValueError("C 级需逐条选择，D 级禁止修改")
    ids = None if item_ids is None else set(map(str, item_ids))
    jobs = [
        i
        for i in json.loads(row["before_json"])
        if i["tier"] in tiers and (ids is None or str(i["id"]) in ids or i["before"]["claim_id"] in ids)
    ]
    return _run(db, world_id, batch_id, jobs, epoch(now), False)


def rollback_hygiene_batch(db, world_id, batch_id, *, now=None):
    row = _get(db, world_id, batch_id, "applied")
    return _run(db, world_id, batch_id, json.loads(row["after_json"]), epoch(now), True)


def _run(db, world, batch, jobs, stamp, rollback):
    action = uuid4().hex if rollback else batch
    done = []
    status = "applied" if rollback else "preview"
    for offset in range(0, max(len(jobs), 1), 75):
        with db.write():
            record = _get(db, world, batch, status)
            if offset and json.loads(record["after_json"]) != done and not rollback:
                raise ValueError("批次已改变")
            if rollback and not offset:
                db.execute(
                    "INSERT INTO memory_batches(batch_id,world_id,operation,created_at,rollback_of,before_json) VALUES(?,?,'rollback',?,?,?)",
                    (action, world, stamp, batch, _dump(jobs)),
                )
            for job in jobs[offset : offset + 75]:
                before = job["after" if rollback else "before"]
                if not _same(db, world, before) or (
                    job.get("keeper") and not _same(db, world, job["keeper"])
                ):
                    continue
                if rollback:
                    changes = {k: job["before"][k] for k in job["fields"]}
                    reason = "rollback"
                else:
                    changes = job["changes"]
                    reason = job["reason"]
                    if changes.get("status") == "superseded":
                        changes.update(retracted_at=stamp, invalidated_reason=reason)
                after = revise(db, "claim", before["id"], changes, batch=action, reason=reason, now=stamp)
                done.append(dict(before=before, after=after, fields=list(changes)))
            db.execute(
                "UPDATE memory_batches SET status='applied',applied_at=?,after_json=? WHERE batch_id=?",
                (stamp, _dump(done), action),
            )
            if rollback and offset + 75 >= len(jobs):
                db.execute("UPDATE memory_batches SET status='rolled_back' WHERE batch_id=?", (batch,))
            status = "applied"
            if done:
                db.bump_revision()
    return dict(batch_id=action, applied=len(done), skipped=len(jobs) - len(done))
