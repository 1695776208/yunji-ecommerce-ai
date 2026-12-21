"""分镜校验门禁：广告法违禁词 / 价格数字出处 / 促销期 / 时长合理性。

设计承接 brewreel scripts/checks/*：每条发现 = {level, where, problem, fix}，
level=block 即禁止出片，level=warn 交人工确认。
"""
from __future__ import annotations

import re

# 促销词：命中则必须写明活动起止日期（借鉴 brewreel promo-words，保留负向断言防误报）
PROMO_RE = re.compile(
    r"限时|半价|第二[杯件份]|\d(\.\d)?折|买.送|满\d+减|秒杀|活动价|特价"
    r"|今日(?!精选|推荐|更新|头条|话题|看点|新闻|快讯|歌单|书单|概览|新增|转化|待办|任务|日程|数据)"
    r"|倒计时|手慢无|秒空|抢完即止|最后\d+[件个份套]"
)

# 广告法极限词（第九条）。负向断言排除「第一步 / 第一次」等序数用法
LIMIT_WORDS = [
    "国家级", "最高级", "最佳", "最好", "最优", "最强", "唯一", "独家", "首创", "首个",
    "顶级", "极致", "绝无仅有", "史无前例",
    "万能", "全国第一", "世界第一", "销量第一", "第一品牌",
    # 「最+形容词」类：广告法第九条同样禁止。裸「最」会误伤最后/最近/最多，故只列搭配
    "最轻", "最稳", "最省", "最便宜", "最划算", "最实惠", "最值得", "最推荐",
    "最耐用", "最舒服", "最舒适", "最省心", "最惊喜", "最受欢迎", "最热销", "最高级",
]
# 「最大音量 / 最大承重 / 最高功率」是参数口径，不是排他性宣称。
# 曾因把「最大音量实测 4 小时」判成极限词而拦掉整条正常分镜，属于假阳性。
_SPEC_NOUN = (
    r"(?:音量|承重|功率|容量|尺寸|速度|续航|输出|亮度|温度|深度|长度|宽度|高度|"
    r"负载|压力|转速|帧率|码率|水流|风量)"
)
_LIMIT_WITH_SPEC = r"(?:最大|最高|最低|最小|最快)(?!(?:" + _SPEC_NOUN + r"))"
# 「第一」的双重身份：作序数（第一步 / 第一感觉 / 第一时间）不违规，
# 作排他性宣称（第一品牌 / 销量第一）才违规。排除表按常见序数搭配穷举；
# 曾因只排除「步次批名…」而把口播里的「坐上去第一感觉是稳」误判为极限词。
_ORDINAL_TAIL = (
    "步次批名轮个章节天周月年季届期页排行段句字位张条只片集幕场秒分"
    "感印眼时反口回层手线件款代部眼"
)
LIMIT_RE = re.compile(
    "|".join(re.escape(w) for w in LIMIT_WORDS)
    + r"|" + _LIMIT_WITH_SPEC
    + r"|第一(?![" + _ORDINAL_TAIL + r"])"
)

PRICE_RE = re.compile(r"(?:¥|￥)\s*(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)\s*元")

# 计量单位：用于把「2.1 公斤」「1.7 秒」这类度量排除在日期之外。
# 曾用 `\d{1,2}[./-]\d{1,2}` 直接判日期，导致 facts 里的「重量 2.1 公斤」
# 被当成活动期，促销词「限时…」的缺活动期提醒永远不触发（假阴性）。
_MEASURE_UNIT = (
    r"(?:公斤|千克|kg|KG|克|g|米|m|厘米|cm|毫米|mm|寸|英寸|小时|分钟|秒|s|升|毫升|ml|mL|元|件|个|包|条|支|瓶|瓦|W|V)"
)
DATE_RANGE_RE = re.compile(
    r"\d{1,2}\s*月(?:\s*\d{1,2}\s*[日号]?)?"          # 12月11日 / 12月
    r"|(?<!\d)(\d{1,2})\s*[/-]\s*(\d{1,2})(?!\s*" + _MEASURE_UNIT + r")"   # 12/11、12-11
    r"|(?<!\d)(\d{1,2})\s*\.\s*(\d{1,2})(?!\s*" + _MEASURE_UNIT + r")"     # 12.11
    r"|即日起|长期有效|活动期间"
)


def _finding(level: str, where: str, problem: str, fix: str, field: str = "") -> dict:
    return {"level": level, "where": where, "problem": problem, "fix": fix, "field": field}


def _shot_texts(shot: dict) -> list[tuple[str, str]]:
    """返回 [(字段, 文本)]，只取上屏/口播可见文案。"""
    out = []
    for key in ("caption", "narration", "visual"):
        val = str(shot.get(key) or "").strip()
        if val:
            out.append((key, val))
    return out


def _extract_prices(text: str) -> list[float]:
    values = []
    for m in PRICE_RE.finditer(text):
        raw = m.group(1) or m.group(2)
        if raw:
            values.append(float(raw))
    return values


def normalize_shots(shots: list[dict]) -> list[dict]:
    """统一字段：兼容 type/params 缺失，补齐 seq/start/duration。"""
    result = []
    cursor = 0.0
    for i, s in enumerate(sorted(shots, key=lambda x: int(x.get("seq", 0)))):
        duration = max(float(s.get("duration") or 0), 0.1)
        start = s.get("start")
        start = float(start) if start is not None else cursor
        result.append(
            {
                **s,
                "seq": int(s.get("seq", i)),
                "start": round(start, 1),
                "duration": round(duration, 1),
                "type": s.get("type") or s.get("shot_type") or "image",
                "params": s.get("params") or {},
            }
        )
        cursor = start + duration
    return result


def validate(storyboard: dict) -> list[dict]:
    """storyboard: {facts:[{id,text}], shots:[...]} → findings"""
    facts = storyboard.get("facts") or []
    fact_text = " ".join(str(f.get("text", "")) for f in facts if isinstance(f, dict))
    fact_prices = {round(v, 2) for v in _extract_prices(fact_text)}
    fact_has_period = bool(DATE_RANGE_RE.search(fact_text))

    shots = normalize_shots(storyboard.get("shots") or [])
    findings: list[dict] = []
    seen: set[str] = set()

    def emit(level: str, where: str, problem: str, fix: str, field: str = "") -> None:
        key = f"{where}|{problem}"
        if key in seen:
            return
        seen.add(key)
        findings.append(_finding(level, where, problem, fix, field))

    for idx, shot in enumerate(shots):
        where = f"镜{idx + 1}({shot['type']})"

        # 1) 时长合理性
        if shot["duration"] < 0.8:
            emit("block", where, f"时长 {shot['duration']}s 过短，无法容纳一句口播",
                 "把 duration 调到 ≥1.5s，或合并该镜")
        elif shot["duration"] > 15:
            emit("warn", where, f"时长 {shot['duration']}s 过长，观众易流失",
                 "拆成 2–3 个镜头，单镜建议 2–6s")

        # 2) 口播为空 → 出片会没有配音（render.py 用 narration 拼整段 TTS，全空则整条无声）
        if not str(shot.get("narration") or "").strip():
            emit("warn", where, "该镜没有口播文案，出片时这一段不会有配音",
                 "点「AI 补全话术」自动生成，或手动填一句口播", "narration")

        # 3) 广告法极限词
        for field, text in _shot_texts(shot):
            m = LIMIT_RE.search(text)
            if m:
                emit("block", where, f"「{m.group(0)}」属广告法极限词，不可使用",
                     f"改为可证明的具体表述（如「本地热销」），或删除该词", field)

        # 4) 促销词必须写明活动期
        for field, text in _shot_texts(shot):
            if PROMO_RE.search(text) and not fact_has_period and "活动" not in text:
                emit("warn", where, f"「{text[:18]}…」含促销词但未写活动起止日期",
                     "补上「截至 M月D日」或「即日起至 M月D日」", field)

        # 5) 价格数字必须有出处（facts 原话里找不到即拦）
        for field, text in _shot_texts(shot):
            for price in _extract_prices(text):
                if not fact_prices:
                    emit("block", where,
                         f"文案出现价格 {price} 元，但简报 facts 里没有任何价格依据",
                         "先在 facts 补一条原话（如「领券后 59 元/只」），再写进文案", field)
                elif round(price, 2) not in fact_prices:
                    emit("block", where,
                         f"文案价格 {price} 元与简报 facts 不一致（简报价格：{sorted(fact_prices)}）",
                         f"改为简报原价，或在 facts 补上 {price} 元的原始依据", field)

        # 6) 价格卡必须有 conditions（券后/适用日期不能丢）
        if shot["type"] == "priceCard":
            items = (shot.get("params") or {}).get("items") or []
            if isinstance(items, list):
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    if not item.get("conditions") and fact_text and "券" in fact_text:
                        emit("block", where,
                             f"价格卡「{item.get('name', '')}」未写券后条件，简报里价格需领券",
                             "在 params.items[].conditions 写明「需领取 20 元店铺券」", "params")

    if not shots:
        emit("block", "整片", "没有任何镜头，无法出片", "先生成分镜或手动添加至少 1 个镜头")
    else:
        # 总时长：短视频完播率随长度快速衰减，超 35s 提醒，超 60s 拦截
        total = round(sum(s["duration"] for s in shots), 1)
        if total > 60:
            emit("block", "整片", f"总时长 {total}s 超过 60s，短视频完播率极低",
                 "压缩到 30s 以内：删减镜头或收紧口播字数")
        elif total > 35:
            emit("warn", "整片", f"总时长 {total}s，超过 35s 后完播率明显下滑",
                 "砍掉非核心卖点镜头，或把口播压到每镜 20 字内")

    # 整片无声：render.py 把所有 narration 拼成一段做 TTS，全空 → full_text 为空 → 没有音轨
    if shots and not any(str(s.get("narration") or "").strip() for s in shots):
        emit("warn", "整片", "所有镜头都没有口播文案，成片将完全没有声音",
             "点「AI 补全话术」自动生成，或至少给一个镜头写口播")

    return findings


def blocking(findings: list[dict]) -> bool:
    return any(f["level"] == "block" for f in findings)
