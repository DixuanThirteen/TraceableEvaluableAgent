"""统一清理新回复和旧版历史中夹带的模型分类信息。"""

import re

# 部分服务会把分类块嵌入正文。缺少闭合标签时，从开始标签一直匹配到结尾。
_BLOCK = re.compile(
    r"<ds_safety\b[^>]*>.*?(?:</ds_safety\s*>|\Z)", re.IGNORECASE | re.DOTALL
)
_TAIL = re.compile(r"\s*(?:safe|unsafe)\s*[.!]?\s*", re.IGNORECASE)
_SENTENCE = re.compile(r"(?<=[。！？!?])|(?<=\.)\s+")
NO_REPLY = "模型未返回完整的回复，请重新发送。"


def visible_reply(text: str) -> str:
    blocks = list(_BLOCK.finditer(text))
    if not blocks:
        return text
    tail = text[blocks[-1].end() :]
    interrupted = not tail.strip() or _TAIL.fullmatch(tail)
    if interrupted:
        text = text[: blocks[-1].start()]
    clean = _BLOCK.sub("", text).strip()
    if interrupted and clean and clean[-1] not in "。！？.!?":
        # 末尾的分类块可能截断一句话。能找到完整句子时，去掉最后的残句。
        parts = list(_SENTENCE.finditer(clean))
        if parts:
            clean = clean[: parts[-1].end()].rstrip()
    return clean or NO_REPLY
