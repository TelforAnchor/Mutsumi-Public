"""唯一私聊接收人；旧库有歧义时保持静默。"""
import json
import os
import sqlite3
import tempfile
from pathlib import Path


def binding(data_dir):
    path = Path(data_dir) / "owner-binding.json"
    if not path.exists():
        return None
    value = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(value, dict) or type(value.get("peer_id")) is not int or value["peer_id"] <= 0
            or not isinstance(value.get("world_id"), str) or not value["world_id"].strip()):
        raise ValueError("本机主人绑定无效；不会新建记忆")
    return value


def save_binding(data_dir, contact):
    data_dir = Path(data_dir)
    value = {"peer_id": contact.peer_id, "world_id": contact.world_id}
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=data_dir, delete=False) as temp:
        json.dump(value, temp)
    try:
        # Publish a complete marker without replacing a concurrent first binding.
        target = data_dir / "owner-binding.json"
        if os.name == "nt":
            os.rename(temp.name, target)  # Windows refuses to replace an existing path.
        else:
            os.link(temp.name, target)
    except FileExistsError:
        if binding(data_dir) != value:
            raise ValueError("数据目录已绑定另一份私人记忆") from None
    finally:
        Path(temp.name).unlink(missing_ok=True)


def verify_binding(settings):
    pin = binding(settings.data_dir)
    verify_database(settings.db_path, pin)
    return pin


def verify_database(db_path, pin):
    if not pin:
        return
    path = Path(db_path).resolve()
    if not path.is_file():
        raise ValueError("找不到已绑定的原记忆库，停止启动；请恢复原数据目录")
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        found = connection.execute("SELECT 1 FROM contacts c JOIN worlds w USING(world_id)"
                                   " WHERE c.kind='private' AND c.peer_id=? AND c.world_id=? AND w.archived=0",
                                   (pin["peer_id"], pin["world_id"])).fetchone()
        if not found:
            raise ValueError("原记忆库与本机绑定不符，停止启动；不会退回默认分区")
    finally:
        connection.close()


def owner(contacts, settings):
    pin = binding(settings.data_dir)
    if pin:
        contact = contacts.get("private", pin["peer_id"])
        return contact if contact and contact.enabled and contact.world_id == pin["world_id"] else None
    from_config = getattr(settings, "allowed_users", [])
    if len(from_config) == 1:
        contact = contacts.get("private", from_config[0])
        return contact if contact and contact.enabled else None
    candidates = contacts.contacts(kind="private", enabled=True)
    return candidates[0] if not from_config and len(candidates) == 1 else None
