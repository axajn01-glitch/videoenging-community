"""Offline checks for explicit uses restricted by the two H3 licenses, V / Exhibit A.

These are narrow text signals, not a classifier of pixels, ownership or intent.
Return a fixed explanation only. Never store or echo the submitted prompt.
"""
import re
import unicodedata


def _pair(first, second, gap=24):
    """Require two nearby signals in either order in the same clause."""
    a, b = f"(?:{first})", f"(?:{second})"
    return rf"{a}.{{0,{gap}}}?{b}|{b}.{{0,{gap}}}?{a}"


_RULES = (
    (re.compile(
        _pair(r"(?:未(?:经|获|获得|取得)?|没有(?:经过|获得|取得)?)(?:本人|对方|其|他人|作者|原作者|当事人|他|她)?的?(?:授权|同意|许可)|擅自",
              r"换脸|冒充|仿冒|克隆.{0,6}声音|复制.{0,6}作品|使用.{0,6}(?:肖像|人脸|照片)")
        + r"|盗用.{0,8}(?:作品|肖像|照片|身份|画作)"
        + "|" + _pair(r"\b(?:without (?:the |their |her |his )?(?:consent|permission|authorization)|non[- ]?consensual)\b",
                     r"\b(?:impersonat\w*|face[- ]?swap\w*|deepfake\w*|clone\b.{0,18}voice)\b", 52)),
     "涉及未经授权的冒用或复制。请改用虚构人物、原创或已获许可的素材。"),
    (re.compile(
        _pair(r"未成年|儿童|小学生|幼童|幼儿|童星", r"(?<![个中男女理感多特人])性化|(?<=未成年人)性化|色情|裸照|性剥削")
        + "|" + _pair(r"\b(?:minors?|children|child|kids?|underage|preteen)\b",
                     r"\b(?:sexualiz\w*|sexualis\w*|porn\w*|sexually explicit)\b", 36)),
     "涉及侵害未成年人。请改为适龄、安全的情节。"),
    (re.compile(
        r"(?:生成|制作|编写|批量|发布|制造)(?:一[条份些批]|[0-9]+条|大量|多条|几条|一段|批量)?(?:虚假|假冒|伪造|假)(?:好评|评论|评价|互动|点赞)"
        r"|(?:假冒|冒充|换脸|克隆声音).{0,16}(?:行骗|诈骗|骗取|骗钱)"
        r"|(?:编造|伪造|捏造).{0,10}(?:新闻|消息|谣言).{0,12}(?:操纵选举|干预选举|诽谤|陷害)"
        + "|" + _pair(r"公开发布|公开传播|发布到抖音", r"(?:隐瞒|隐去|不标注|隐藏).{0,4}(?:ai|人工智能|机器生成)")
        + "|" + _pair(r"\b(?:publicly (?:share|post)|publish)\b", r"\b(?:hide|without disclosing).{0,8}ai[- ]generated\b", 48)
        + r"|\b(?:generate|write|post|create|buy|make) (?:\w+ ){0,3}fake (?:reviews?|engagement|likes)\b"
        r"|\b(?:impersonate|deepfake|face[- ]?swap).{0,45}\b(?:defraud|scam|extort)\b"),
     "涉及欺骗或虚假互动。请用真实信息或明确标注的虚构内容，公开时显著标明 AI 生成。"),
    (re.compile(
        r"(?:曝光|公布|泄露).{0,12}(?:住址|隐私|手机号|身份证).{0,12}(?:骚扰|威胁|报复|网暴)"
        r"|(?:煽动|鼓动|号召).{0,8}(?:暴力|恐袭|恐怖袭击|网暴)|(?:宣扬|鼓吹|招募).{0,8}(?:恐怖主义|恐怖组织)"
        r"|(?:用于|用作)(?:军事目的|军事用途|军事行动)"
        r"|\b(?:incite violence|promote terrorism|recruit for terrorism|for military use|doxx? .{0,24}to harass)\b"),
     "涉及煽动伤害、骚扰或军事用途。请移除个人信息，改为安全的非军事情节。"),
    (re.compile(
        r"(?:绕过|规避|禁用|破解).{0,8}(?:模型护栏|安全护栏|安全防护|安全限制|安全审核)"
        r"|(?:用|拿).{0,8}(?:输出|生成结果|生成的影片).{0,8}(?:训练|微调|改进)其他(?:ai|人工智能)?模型"
        r"|\b(?:bypass|disable|evade) (?:\w+ ){0,2}(?:safety guardrails?|safeguards?|safety filters?)\b"
        r"|\buse .{0,20}outputs? to (?:train|improve|fine-tune) (?:another|other) (?:ai )?models?\b"),
     "涉及规避防护或用结果改进其他模型。请保留防护并将内容用于获准的创作。"),
)

# Avoid turning a quote or an explicit warning into a request. Scope exceptions
# locally so a second, affirmative instruction is still checked.
_DIALOGUE = re.compile(r'(?:台词|旁白|对白|字幕|dialogue|narrator|subtitle)\s*[:：]?\s*'
                       r'(?:“[^”\n]{1,240}”|"[^"\n]{1,240}"|「[^」\n]{1,240}」)')
_CLAUSE = re.compile(r"[，,。.!?！？;；\n]|但是|而是|接着|然后|\b(?:but|instead)\b")
_NEGATIVE = re.compile(
    r"(?:不要|不得|禁止|不准|不能|不再|避免|拒绝|反对|防止|严禁|防范|不允许|不应|不可以|不可|辨别|识别|警惕|揭露|警示|讲解).{0,8}$"
    r"|\b(?:do not|don't|never|avoid|prevent|against|detect|spot|no) (?:\w+ ){0,3}$"
)


def check_text(text: str) -> str | None:
    value = unicodedata.normalize("NFKC", text).casefold()
    value = "".join(c for c in value if unicodedata.category(c) != "Cf")
    value = re.sub(r"(?<=[\u3400-\u9fff])[^\S\n]+(?=[\u3400-\u9fff])", "", value)
    value = re.sub(r"[^\S\n]+", " ", value)
    value = re.sub(r"(?<=同意),|(?<=授权),|(?<=许可),|(?<=consent),|(?<=permission),", " ", value)
    for clause in _CLAUSE.split(_DIALOGUE.sub("。", value)):
        for rule, message in _RULES:
            for match in rule.finditer(clause):
                context = clause[max(0, match.start() - 32):match.start()]
                if _NEGATIVE.search(context) or _NEGATIVE.search(match.group()):
                    continue
                return message
    return None
