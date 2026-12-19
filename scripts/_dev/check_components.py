"""检查 .vue 模板里用到的 n-* 组件是否都已注册。

Vue 对未注册的组件只会在控制台警告、然后渲染成空标签——后台界面里一个
静默消失的按钮比报错更难发现。所以在提交前机械地核一遍。
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # scripts/_dev/ -> 项目根

main_js = (ROOT / "web/src/main.js").read_text(encoding="utf-8")
# 组件名里可能带数字（NH3、NH1、NH2…），所以字符类要包含 0-9
registered = set(re.findall(r"\bN[A-Z][A-Za-z0-9]*\b", main_js.split("const components")[1]))


def to_pascal(tag: str) -> str:
    """n-button -> NButton"""
    return "".join(part.capitalize() for part in tag.split("-"))


used: dict[str, set[str]] = {}
for path in sorted((ROOT / "web/src").rglob("*.vue")):
    text = path.read_text(encoding="utf-8")
    # 组件也可以在各 .vue 里单独 import，那样不需要全局注册
    local = set(re.findall(r"\b(N[A-Z][A-Za-z0-9]*)\b", text))
    for tag in set(re.findall(r"<(n-[a-z0-9-]+)", text)):
        name = to_pascal(tag)
        if name in local:
            continue
        used.setdefault(name, set()).add(path.name)

missing = {name: files for name, files in used.items() if name not in registered}
print(f"全局注册 {len(registered)} 个；模板用到（且未局部导入）{len(used)} 个")
if missing:
    print("!! 未注册（会静默渲染成空）:")
    for name, files in sorted(missing.items()):
        print(f"   {name:22} <- {', '.join(sorted(files))}")
else:
    print("OK：模板用到的组件全部已注册或已局部导入")
