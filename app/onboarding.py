"""Fictional relationship background kept separate from observed memories."""

import json

PRESETS = {
    "greenhouse": {
        "label": "放学后的温室",
        "meeting": "放学后，你们常在同一间温室旁遇见。",
        "bond": "你有时留下来帮她收拾水壶。她后来愿意留在你身边安静地待一会儿。",
        "affection": "你喜欢她关心人时的细心，她和你相处时觉得自在，也会惦记你。你们还没有说破。",
    },
    "practice": {
        "label": "练习室门口",
        "meeting": "你路过放学后的练习室，听见她在慢慢练一小段吉他。",
        "bond": "你记得她反复练的那几拍。后来她愿意弹给你听，也会问你最近在听什么。",
        "affection": "你喜欢听她弹琴，她也在意你是否会来。你们还没有明说彼此的心意。",
    },
}


def key(world: str) -> str:
    return f"relationship_opening:{world}"


def background(db, world: str) -> str:
    raw = db.get_meta(key(world))
    if not raw:
        return ""
    data = json.loads(raw)
    if data.get("preset") == "none":
        return ""
    return (
        "【共同前情】这是用户选定的虚构关系设定，供理解当下关系。"
        "核心人设沿用原有规则。没有实际对话依据时，不把这些内容写入真实记忆或当作已经验证的经历。\n"
        + "\n".join(f"{label}：{data[field]}" for field, label in (
            ("meeting", "相识"), ("bond", "熟悉"), ("affection", "彼此在意")
        ) if data.get(field))
    )
