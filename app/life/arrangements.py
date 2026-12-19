"""只给明确的角色日常自动模拟权限，共同约定和工具任务保留证据门槛。"""
import re


def classify_arrangement(action: str) -> str:
    if re.search(r'查.{0,12}(?:资料|方法|追肥|天气|新闻|信息)|查(?:一下)?怎么|查一下|搜索|上网|下载|新闻|查天气|查询|发(?:送消息|语音|消息|邮件)|打开(?:网页|软件)|调用|运行程序', action):
        return 'tool'
    if re.search(r'一起|陪|用户|玩家|约定|约会|见面|给他|给你|和他|和你', action):
        return 'pending_review'
    if re.search(r'练琴|练吉他|弹琴|弹钢琴|上课|上学|通学|排练|浇水|黄瓜|看书|读书|整理琴|擦琴|洗漱|睡觉|吃(?:早|午|晚)饭|芭蕾', action):
        return 'simulated'
    return 'pending_review'
