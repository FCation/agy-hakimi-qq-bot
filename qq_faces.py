"""QQ system face (小黄脸) ID <-> name mapping and OneBot segment helpers."""

import re

# Standard QQ classic & modern high-frequency system face IDs
FACE_ID_TO_NAME = {
    "0": "惊讶",
    "1": "撇嘴",
    "2": "色",
    "3": "发呆",
    "4": "得意",
    "5": "流泪",
    "6": "害羞",
    "7": "闭嘴",
    "8": "睡",
    "9": "大哭",
    "10": "尴尬",
    "11": "发怒",
    "12": "调皮",
    "13": "呲牙",
    "14": "微笑",
    "15": "难过",
    "16": "酷",
    "18": "抓狂",
    "19": "吐",
    "20": "偷笑",
    "21": "可爱",
    "22": "白眼",
    "23": "傲慢",
    "24": "饥饿",
    "25": "困",
    "26": "惊恐",
    "27": "流汗",
    "28": "憨笑",
    "29": "悠闲",
    "30": "奋斗",
    "31": "咒骂",
    "32": "疑问",
    "33": "嘘",
    "34": "晕",
    "36": "衰",
    "37": "骷髅",
    "38": "敲打",
    "39": "再见",
    "46": "猪头",
    "49": "拥抱",
    "53": "蛋糕",
    "63": "玫瑰",
    "66": "爱心",
    "74": "太阳",
    "75": "月亮",
    "76": "赞",
    "77": "踩",
    "78": "握手",
    "79": "胜利",
    "85": "飞吻",
    "96": "冷汗",
    "97": "擦汗",
    "98": "抠鼻",
    "99": "鼓掌",
    "100": "糗大了",
    "101": "坏笑",
    "102": "左哼哼",
    "103": "右哼哼",
    "104": "哈欠",
    "105": "鄙视",
    "106": "委屈",
    "107": "快哭了",
    "108": "阴险",
    "109": "左亲亲",
    "110": "吓",
    "111": "可怜",
    "144": "喝彩",
    "146": "爆筋",
    "147": "棒棒糖",
    "172": "眨眼睛",
    "173": "泪奔",
    "174": "无奈",
    "175": "卖萌",
    "176": "小纠结",
    "177": "喷血",
    "178": "斜眼笑",
    "179": "doge",
    "180": "惊喜",
    "181": "戳一戳",
    "182": "笑哭",
    "183": "我最美",
    "212": "托腮",
    "262": "脑阔疼",
    "264": "捂脸",
    "265": "辣眼睛",
    "266": "哦哟",
    "267": "头秃",
    "268": "问号脸",
    "269": "暗中观察",
    "270": "emm",
    "271": "吃瓜",
    "272": "呵呵哒",
    "277": "汪汪",
    "281": "无眼笑",
    "282": "敬礼",
    "283": "狂笑",
    "284": "面无表情",
    "285": "摸鱼",
    "287": "哦",
    "289": "睁眼",
    "293": "摸锦鲤",
    "294": "期待",
    "297": "拜谢",
    "298": "元宝",
    "299": "牛啊",
    "305": "右亲亲",
    "306": "牛气冲天",
    "307": "喵喵",
    "311": "打call",
    "312": "变形",
    "314": "仔细分析",
    "315": "加油",
    "317": "菜汪",
    "318": "崇拜",
    "319": "比心",
    "320": "庆祝",
    "322": "拒绝",
    "323": "嫌弃",
    "324": "吃糖",
    "325": "惊吓",
    "326": "生气",
    "332": "举牌",
    "333": "烟花",
    "334": "虎虎生威",
    "336": "豹富",
    "337": "花朵脸",
    "338": "我想开了",
    "339": "舔屏",
    "341": "打招呼",
    "342": "酸Q",
    "343": "我方了",
    "344": "大怨种",
    "345": "红包多多",
    "346": "你真棒棒",
    "347": "大展宏兔",
    "350": "贴贴",
    "351": "敲敲",
    "352": "咦",
    "353": "拜托",
    "354": "尊嘟假嘟",
    "355": "耶",
    "356": "666",
    "357": "裂开",
}

_EXTRA_ALIASES = {
    "狗头": "179",
    "滑稽": "178",
    "斜眼": "178",
    "点赞": "76",
    "强": "76",
    "弱": "77",
    "心": "66",
    "亲亲": "109",
    "哭": "5",
    "哈哈": "182",
    "大笑": "182",
    "笑死": "182",
    "捂脸哭": "264",
    "观察": "269",
    "无语": "284",
    "猫猫": "307",
    "喵": "307",
    "谢谢": "297",
    "抱抱": "49",
    "好的": "76",
    "ok": "124",
    "OK": "124",
    "smile": "14",
    "cry": "5",
    "laugh": "182",
    "like": "76",
    "heart": "66",
    "angry": "11",
    "shy": "6",
    "salute": "282",
    "fish": "285",
}

FACE_NAME_TO_ID = {}
for _fid, _name in FACE_ID_TO_NAME.items():
    FACE_NAME_TO_ID[_name.lower()] = _fid
for _alias, _fid in _EXTRA_ALIASES.items():
    FACE_NAME_TO_ID.setdefault(_alias.lower(), _fid)

_FACE_ID_RE = re.compile(r"^\d{1,4}$")


def face_label(face_id, raw_text=""):
    """Return a readable Chinese/alias label for a QQ face segment."""
    txt = str(raw_text or "").strip().lstrip("/").strip("[] ")
    if txt:
        return txt
    fid = str(face_id if face_id is not None else "").strip()
    if fid in FACE_ID_TO_NAME:
        return FACE_ID_TO_NAME[fid]
    if fid and _FACE_ID_RE.match(fid):
        return f"id={fid}"
    return ""


def format_face_tag(face_id, raw_text=""):
    label = face_label(face_id, raw_text)
    return f"[QQ表情:{label}]" if label else "[QQ表情]"


def resolve_face_id(expr):
    """Resolve a face name, alias, or numeric ID into a validated QQ face ID string."""
    s = str(expr or "").strip().strip("[]()（）\"' ").lstrip("/").strip()
    if not s:
        return ""
    if _FACE_ID_RE.match(s) and 0 <= int(s) <= 999:
        return str(int(s))
    return FACE_NAME_TO_ID.get(s.lower(), "")


def extract_face_tags_from_segments(segments):
    """Extract formatted [QQ表情:...] tags from an OneBot message segment list."""
    if not isinstance(segments, list):
        return []
    out = []
    for seg in segments:
        if not isinstance(seg, dict) or seg.get("type") != "face":
            continue
        data = seg.get("data") or {}
        raw_face = data.get("raw")
        raw_text = str(raw_face.get("faceText") or "").strip() if isinstance(raw_face, dict) else ""
        out.append(format_face_tag(data.get("id"), raw_text))
    return out
