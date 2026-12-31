"""分镜 AI 生成：商品事实 + 爆款结构参考 → LLM → 可出片的分镜表。

职责边界：
- 本模块只负责「生成 + 结构归一化」，不做合规改写；
  合规判定统一交给 validator（门禁必须先看见问题，不能被静默修补掩盖）。
- 未配 Key 时抛 LLMNotConfigured，由 API 层转成明确错误，绝不返回假分镜。
"""
from __future__ import annotations

import base64
from io import BytesIO
import json
import logging
from typing import Any

import httpx
from PIL import Image

from app.config import settings
from app.services import llm, rag

logger = logging.getLogger(__name__)

MIN_SHOTS = 3
MAX_SHOTS = 8
MIN_DURATION = 1.5        # 单镜下限：低于 1.5s 观众读不完字幕
MAX_DURATION = 7.0        # 单镜上限：超过 7s 完播率显著下滑
DEFAULT_DURATION = 3.0
CHARS_PER_SEC = 4.5       # 中文 TTS 实测约 4.5 字/秒；按此校准估时，避免出片后时长暴涨 40%
TARGET_SECONDS = 24       # 建议总时长，仅作提示，超了由门禁报
MAX_NARRATION = 26        # 口播上限（26/4.5 ≈ 5.8s，配合 5–6 镜守住 28s 总长）
MAX_CAPTION = 18
MAX_VISUAL = 280          # 导演级画面指令上限（支持完整景别/主角锚点/场景光影/起落幅动作）

CAMERAS = ("全景", "中景", "近景", "特写", "俯拍", "推镜", "拉镜")
TRANSITIONS = ("硬切", "淡入淡出", "叠化", "划像", "黑场")
SHOT_TYPES = ("image", "video")

DEFAULT_REALISM_STYLE = (
    "35mm 商业纪录片实拍质感，自然窗光与真实环境阴影，浅景深光学虚化，"
    "真实人物皮肤纹理与衣服自然褶皱，轻微手持呼吸感，严禁AI塑料磨皮感与影楼假棚拍光"
)

SYSTEM_PROMPT = (
    "你是资深商业TVC广告片导演兼AI视频（通义万相 Wan2.6/3.0）分镜总监。"
    "你的任务是为商品设计一套「像真实实拍广告片、镜与镜丝滑连贯、人物与场景高度一致、极具真实感」的专业分镜剧本。\n\n"
    "一、先制定全片「导演视觉圣经（directorBible）」（所有镜头必须死守，杜绝跳戏与塑料感）：\n"
    "- characterAnchor：锁定唯一主角的固定视觉特征（精确到性别、年龄、发型、上衣颜色款式、自然淡妆/神态，如「26岁中国年轻女白领，齐肩黑发低马尾，穿米白色针织开衫配浅灰棉T，自然日常妆」）；全片每个有人物的镜头必须保持同一主角，绝不换人换衣服。\n"
    "- sceneAnchor：锁定唯一连续实拍空间与光影（具体场所、核心固定道具、固定主光方向与时间段，如「现代明亮办公室靠窗原木工位，桌上有银色笔记本、白陶瓷杯、小绿植，午后暖阳从左侧百叶窗斜射，背景浅景深虚化」）；绝不跨镜乱跳背景。\n"
    "- productAnchor：提炼商品真实物理形态（颜色、材质、尺寸比例），供使用镜与特写镜保持一致。\n"
    "- realismStyle：明确去AI塑料感的实拍质感（如「35mm胶片自然光实拍、真实皮肤纹理、衣物自然褶皱、轻微手持呼吸感、真实物理接触无穿模、拒绝3D塑料光与过度磨皮」）。\n"
    "- storyArc：一句话说明 5–6 个镜头如何按「痛点引入 → 自然出场 → 上手体验 → 细节实证 → 状态反差种草」连成一条流畅故事。\n\n"
    "二、每镜画面描述（visual，必须 80–170 字，严禁只写十几字提纲！）严格按 5 维导演公式编写：\n"
    "  [景别与运镜] + [主角固定外貌穿搭] + [承接上一镜的画面/动作位置] + [本镜起幅状态 → 核心细腻动作与微表情 → 落幅定格] + [固定场景光线与真实肌理细节]。\n"
    "  * 单镜头连续叙事（Single continuous shot），禁止在一个镜头里写两次场景切换。\n"
    "  * 第 1 镜痛点引入（还没拿出商品）须设 needsProduct=false，专注刻画真实痛点状态与情绪。\n"
    "  * 镜 2 以后自然引入商品（needsProduct=true），所有动作必须符合物理规律（真实拿取、按压回弹、贴合使用、自然微笑）。\n"
    "  * chainFromPrev 标记：如果本镜与上一镜属于同一空间同一主角的动作顺接（例如镜2放下商品→镜3上手体验、镜3使用→镜4抬头微笑），设为 true；若为第1镜、大跨度切景、或商品首次出场镜，设为 false。\n\n"
    "三、真实口播对话与节奏（narration & caption）：\n"
    "1) 用第一人称真实生活口语/朋友安利语气写整段连贯台词，上下镜语气承接自然（例如「每次午休趴硬桌胳膊麻到抬不起来？」「同事安利了这个…」「你看手直接从下面穿过去…」「贴脸凉丝丝的夏天也不闷」「睡醒下午精神直接拉满，打工人赶紧备一个」），严禁生硬堆砌说明书词。\n"
    "2) 只使用给定商品事实与参考结构，严禁编造参数、价格、销量、资质、认证；禁用广告法极限词（最、第一、顶级、国家级、唯一、全网最好、史上最低、永久）。\n"
    "3) 价格只能等于给定事实中的价格；事实未写明活动时禁止承诺「限时、秒杀、立减、前 N 名、买一送一」。\n"
    "4) 严禁把采购/批发平台（如 1688、批发网）写成消费者下单入口，结尾用「点击下方链接」「进店看看」「赶紧备一个」等自然引导。\n"
    "5) 口播每镜 ≤ 22 字、字幕 ≤ 16 字；镜头 5–6 个，单镜 3–6 秒，总时长 20–28 秒；duration 按「口播字数 ÷ 4.5」估算。\n"
    "6) 画面中严禁要求出现文字、价格标签、logo、水印。\n"
    "7) 只输出标准 JSON，不要任何解释。"
)


def _facts_text(facts: list) -> str:
    """facts 可能是 [{id,text}] 或纯字符串，统一成可读行；过滤仅供内部参考的货源平台字段。"""
    lines: list[str] = []
    for f in facts or []:
        if isinstance(f, dict):
            t = str(f.get("text") or f.get("value") or "").strip()
        else:
            t = str(f).strip()
        if not t:
            continue
        # 1688 等货源采集来源不要直接当 C 端下单平台喂给口播编剧
        if "1688" in t and any(k in t for k in ("平台", "来源", "渠道", "货源")):
            continue
        lines.append(f"- {t}")
    return "\n".join(lines) or "（无）"


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip().replace("\n", " ")
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def _normalize_bible(raw_bible: Any, product_title: str) -> dict[str, str]:
    b = raw_bible if isinstance(raw_bible, dict) else {}
    return {
        "characterAnchor": _clip(str(b.get("characterAnchor") or ""), 120),
        "sceneAnchor": _clip(str(b.get("sceneAnchor") or ""), 140),
        "productAnchor": _clip(str(b.get("productAnchor") or product_title), 100),
        "realismStyle": _clip(str(b.get("realismStyle") or DEFAULT_REALISM_STYLE), 140),
        "storyArc": _clip(str(b.get("storyArc") or ""), 120),
    }


def _normalize(raw_shots: list, bible: dict[str, str] | None = None) -> list[dict]:
    """按 seq 递增、start 累加、时长夹紧，产出结构自洽且携带跨镜一致性锚点的分镜表。"""
    shots: list[dict] = []
    cursor = 0.0
    clean_bible = bible or {}
    for i, s in enumerate(raw_shots[:MAX_SHOTS], 1):
        if not isinstance(s, dict):
            continue
        try:
            dur = float(s.get("duration") or 0)
        except (TypeError, ValueError):
            dur = 0.0
        # 口播字数决定真实配音长度；模型给的 duration 常偏短，取两者较大值
        narration = _clip(str(s.get("narration") or ""), MAX_NARRATION)
        speech_sec = len(narration) / CHARS_PER_SEC if narration else DEFAULT_DURATION
        dur = round(max(MIN_DURATION, min(MAX_DURATION, max(dur, speech_sec))), 2)
        camera = str(s.get("camera") or "中景").strip()
        transition = str(s.get("transition") or "硬切").strip()
        shot_type = str(s.get("type") or "image").strip()
        needs_prod = s.get("needsProduct")
        if not isinstance(needs_prod, bool):
            needs_prod = i > 1
        chain_prev = s.get("chainFromPrev")
        if not isinstance(chain_prev, bool):
            # 第1镜与商品首次出场镜不承接尾帧；后续同场景使用/反差镜头可顺接上一镜尾帧
            chain_prev = i >= 3 and needs_prod
        if i == 1:
            chain_prev = False

        continuity = {
            "characterAnchor": clean_bible.get("characterAnchor", ""),
            "sceneAnchor": clean_bible.get("sceneAnchor", ""),
            "productAnchor": clean_bible.get("productAnchor", ""),
            "realismStyle": clean_bible.get("realismStyle", DEFAULT_REALISM_STYLE),
            "storyArc": clean_bible.get("storyArc", ""),
            "bridge": _clip(str(s.get("bridge") or ""), 80),
            "actionArc": _clip(str(s.get("actionArc") or ""), 120),
            "needsProduct": needs_prod,
            "chainFromPrev": chain_prev,
        }
        shots.append(
            {
                "seq": i,
                "start": round(cursor, 2),
                "duration": dur,
                "visual": _clip(str(s.get("visual") or ""), MAX_VISUAL),
                "image": "",
                "narration": narration,
                "caption": _clip(str(s.get("caption") or s.get("narration") or ""), MAX_CAPTION),
                "camera": camera if camera in CAMERAS else "中景",
                "transition": transition if transition in TRANSITIONS else "硬切",
                "type": shot_type if shot_type in SHOT_TYPES else "image",
                "params": {"continuity": continuity},
            }
        )
        cursor += dur
    return shots


async def write_shots(
    product_title: str,
    facts: list,
    hits: list[dict],
    ratio: str = "9:16",
    extra: str = "",
) -> dict:
    """生成专业导演级连贯分镜。返回 {shots, directorBible, rationale, seconds}；失败抛 LLM 异常。"""
    context = rag.build_context(hits, limit=4)
    user_prompt = (
        f"【商品】{product_title}\n"
        f"【画面比例】{ratio}\n"
        f"【可用事实】\n{_facts_text(facts)}\n\n"
        f"【爆款结构参考】\n{context or '（无）'}\n"
        f"{('【补充要求】' + extra) if extra else ''}\n"
        '请先锁定全片唯一主角与唯一实拍空间，再按 5 维导演公式逐镜输出连贯剧本 JSON：\n'
        '{"directorBible":{'
        '"characterAnchor":"固定主角性别年龄发型穿搭神态",'
        '"sceneAnchor":"固定真实生活/办公空间道具与主光方向",'
        '"productAnchor":"商品真实颜色材质轮廓比例",'
        '"realismStyle":"35mm自然光胶片真实质感与反塑料要求",'
        '"storyArc":"一句话起承转合故事弧线"},'
        '"shots":[{'
        '"duration":3.5,'
        '"camera":"中景",'
        '"transition":"淡入淡出",'
        '"needsProduct":false,'
        '"chainFromPrev":false,'
        '"bridge":"与上一镜的画面/动作衔接点",'
        '"actionArc":"起幅状态→核心动作变化→落幅表情/构图",'
        '"visual":"80-170字专业导演级分镜画面描述（含景别运镜、固定主角穿搭、场景光线、连贯动作与真实肌理）",'
        '"narration":"第一人称自然口语台词（≤22字，与上下镜语气连贯）",'
        '"caption":"精简屏幕字幕（≤16字）",'
        '"type":"image"}],'
        '"rationale":"导演节奏、视觉一致性与转化逻辑说明"}'
    )
    data = await llm.chat_json(
        [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        temperature=0.65,
        max_tokens=2800,
    )
    bible = _normalize_bible(data.get("directorBible"), product_title)
    raw = data.get("shots") if isinstance(data.get("shots"), list) else []
    shots = _normalize(raw, bible=bible)
    if len(shots) < MIN_SHOTS:
        raise llm.LLMError(
            f"模型只返回 {len(shots)} 个可用镜头（需 ≥{MIN_SHOTS}），请重试或检查事实与素材"
        )
    rationale = _clip(str(data.get("rationale") or bible.get("storyArc") or ""), 240)
    return {
        "shots": shots,
        "directorBible": bible,
        "rationale": rationale,
        "seconds": round(sum(s["duration"] for s in shots), 2),
    }


ONE_SHOT_SYSTEM_PROMPT = (
    "你是国际一线品牌 TVC 商业广告片总导演（对标 Apple、戴森、无印良品、亚朵星球、蕉内 官方旗舰宣传大片），"
    "专精为最新一代支持「15 秒原生多镜头 + AI 原生配音/口播」的旗舰视频大模型（通义万相 Wan2.7-R2V / Wan2.7-I2V / Wan2.6 Multi / Wan3.0）编写电影级商品商业宣传片剧本。\n\n"
    "【顶级商业大片导演 5 大硬标准（必须 100% 遵守）】：\n"
    "1) **因品制宜决定最佳表现形态，不强绑「必须真人坐桌前」**：\n"
    "   - 深入剖析商品本身的真实品类、材质工艺、结构巧思与目标使用情境，选择最显高级的拍摄路线（若用户指定了风格则严格遵从用户要求）：\n"
    "     • **高端产品视觉大片 + 局部手部优雅演示**：适合保温杯、数码、小家电、家居器物、箱包等（电影级光影雕塑开场 → 材质纹理微距高光 → 纤手优雅操作演示核心功能 → 氛围定格）；\n"
    "     • **电影感生活实景 + 真人自然使用多镜头大片**：适合午睡枕、服饰、鞋履、美妆、耳机等（自然真实场景代入 → 真实人物舒适使用/按压体验 → 材质结构近景特写 → 治愈情绪收尾）；\n"
    "     • **亲切种草博主面对面实测**：0 秒见人见品、面对镜头微笑拿起演示核心卖点。\n"
    "2) **用时间戳编写原生多镜头商业分镜脚本（一条 15 秒/10 秒大片由 1 次模型调用完成丝滑多镜头剪辑！）**：\n"
    "   - 15 秒大片规划 **3–4 个节奏利落的电影镜头**（例如：`多镜头商业大片。镜头1[0-4秒] ...；镜头2[4-9秒] ...；镜头3[9-13秒] ...；镜头4[13-15秒] ...`）；\n"
    "   - 10 秒大片规划 **2–3 个紧凑电影镜头**（`镜头1[0-3秒] ...；镜头2[3-7秒] ...；镜头3[7-10秒] ...`）；\n"
    "   - 5 秒精简版采用 **1 个高冲击力连贯长镜头**；\n"
    "   - 每个镜头都要紧扣**商品本身最硬核的卖点与真实使用动作**（如热气升腾、慢回弹形变、细腻面料光泽、磁吸/开合结构），彻底拒绝无聊空洞的假剧情。\n"
    "3) **电影级摄影美学与真实物理质感**：\n"
    "   - 写清莱卡/阿莱电影机视角、柔和自然窗光或雕塑级商业布光、真实物理接触投影与动作（无穿模）、细腻表面肌理与浅景深；\n"
    "   - **严禁照抄固定模板人设**（绝不千篇一律写「26岁女白领、米白针织开衫、银色笔记本」）；**严禁要求画面出现任何文字、字幕条、价格标签、角标或水印**。\n"
    "4) **强制自带清晰完整的中文商品语音讲解（绝不能拍成没说话的纯音乐哑剧！）**：\n"
    "   - 这是一条**带货商品宣传片**，所有镜头都必须把**要说出来的中文讲解词用中文双引号 `“...”` 直接写进对应镜头里**（一体化写在 `visual` 剧本中，不拆单独旁白框）；\n"
    "   - 整条 15 秒大片累计讲解台词严格控制在 **55–80 字**（10 秒控制在 36–52 字，5 秒控制在 18–26 字），分配到各镜头里，做到**画到哪儿就讲到哪儿**：镜头拍材质就讲材质、拍结构演示就讲它怎么解决痛点、拍使用场景就讲适用人群与真实体验；\n"
    "   - 若为真人面对镜头出镜，写明「面对镜头微笑口播：“……”（口型同步）」；若为产品大片/手部演示/沉浸体验，写明「伴随清澈亲切的中文女声/男声配音讲解：“……”」，**严禁只写钢琴声/环境白噪而不写任何讲解词！**\n"
    "   - 严守广告法（禁用「最/第一/顶级/国家级/唯一」），绝不编造未给出的认证/参数，绝不出现「1688」「库存」「神器」「爆款」等廉价或后台词。\n"
    "5) 只输出标准 JSON，不要任何解释。"
)


def _shrink_image_for_qwen(image_bytes: bytes, fallback_mime: str = "image/jpeg") -> str:
    """将商品参考图压缩到长边 <= 1024 JPEG Data URI，供 Qwen4-Max 多模态直看商品细节。"""
    try:
        img = Image.open(BytesIO(image_bytes)).convert("RGB")
        if max(img.size) > 1024:
            img.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=88, optimize=True)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("utf-8")
    except Exception:  # noqa: BLE001
        return f"data:{fallback_mime or 'image/jpeg'};base64," + base64.b64encode(image_bytes).decode("utf-8")


def _parse_json_object(text: str) -> dict[str, Any]:
    """容错解析模型返回的 JSON 对象（支持 ```json 代码块与首尾说明文字）。"""
    s = (text or "").strip()
    if s.startswith("```"):
        lines = s.splitlines()
        if lines and lines[0].strip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        s = "\n".join(lines).strip()
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    start = s.find("{")
    end = s.rfind("}")
    if start >= 0 and end > start:
        obj = json.loads(s[start : end + 1])
        if isinstance(obj, dict):
            return obj
    raise ValueError("response does not contain a valid JSON object")


async def call_qwen_director_json(
    sys_prompt: str,
    user_prompt: str,
    *,
    image_bytes: bytes | None = None,
    image_mime: str = "image/jpeg",
    temperature: float = 0.65,
    max_tokens: int = 1800,
) -> tuple[dict[str, Any], str]:
    """优先调用阿里云千问 Qwen4-Max（免费试用多模态旗舰，能亲眼看商品图写大片剧本），失败平滑回落通用 LLM。"""
    if settings.dashscope_llm_configured:
        model_id = settings.DASHSCOPE_LLM_MODEL or "qwen4-max"
        base = settings.dashscope_base_url.replace("/api/v1", "/compatible-mode/v1").rstrip("/")
        url = f"{base}/chat/completions"
        if image_bytes:
            user_content: Any = [
                {"type": "image_url", "image_url": {"url": _shrink_image_for_qwen(image_bytes, image_mime)}},
                {"type": "text", "text": user_prompt},
            ]
        else:
            user_content = user_prompt
        payload: dict[str, Any] = {
            "model": model_id,
            "enable_thinking": False,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_content},
            ],
        }
        try:
            async with httpx.AsyncClient(timeout=45.0, follow_redirects=True) as http:
                resp = await http.post(
                    url,
                    headers={
                        "Authorization": f"Bearer {settings.DASHSCOPE_API_KEY}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
                resp.raise_for_status()
                body = resp.json()
            text = (
                ((body.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            ).strip()
            parsed = _parse_json_object(text)
            if isinstance(parsed, dict) and parsed:
                return parsed, model_id
        except Exception as exc:  # noqa: BLE001  千问编剧通道波动时平滑回落通用 LLM
            logger.warning("Qwen4-Max director fallback to default LLM: %s", exc)

    data = await llm.chat_json(
        [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_prompt},
        ],
        temperature=temperature,
        max_tokens=max_tokens,
    )
    return data, (settings.LLM_MODEL or "default-llm")


async def write_one_shot(
    product_title: str,
    product_description: str = "",
    facts: list | None = None,
    ratio: str = "9:16",
    duration: float = 15.0,
    style: str = "",
    reference_image_bytes: bytes | None = None,
    reference_mime: str = "image/jpeg",
) -> dict:
    """生成 15 秒 / 10 秒 / 5 秒高级商业宣传大片剧本（优先 Qwen4-Max 多模态看图编剧，无额外旁白框、无字幕）。"""
    raw_d = float(duration or 15.0)
    dur = 5.0 if raw_d <= 6.0 else (10.0 if raw_d <= 12.0 else 15.0)
    if dur >= 14.0:
        shot_structure_hint = "多镜头商业大片（3-4个时间戳镜头：镜头1[0-4秒]、镜头2[4-9秒]、镜头3[9-13秒]、镜头4[13-15秒]，总计240-420字）"
    elif dur >= 9.0:
        shot_structure_hint = "多镜头商业大片（2-3个时间戳镜头：镜头1[0-3秒]、镜头2[3-7秒]、镜头3[7-10秒]，总计170-300字）"
    else:
        shot_structure_hint = "高质感单镜头商业实拍（120-200字）"

    vision_hint = "【已附商品实拍参考图】请先仔细观察图片中商品的真实外观、配色、材质肌理与独特结构，再把真实看得见的亮点自然写进每个镜头！\n" if reference_image_bytes else ""
    user_prompt = (
        f"{vision_hint}"
        f"【商品名称】{product_title or '精选商品'}\n"
        f"{('【商品简介】' + _clip(product_description, 200) + chr(10)) if (product_description or '').strip() else ''}"
        f"【可用商品事实】\n{_facts_text(facts or [])}\n"
        f"【成片规格】{int(dur)} 秒高端商业宣传大片 · 画幅 {ratio} · 通义万相 Wan2.7/Wan2.6/HappyWan 原生多镜头音画一体（无旁白框、画面纯净无字幕）\n"
        f"{('【指定广告片风格】' + style.strip() + chr(10)) if (style or '').strip() else '【广告片风格】请根据该商品品类自主选择最显高级的表现手法（纯产品光影大片+手部演示 / 电影感真人实景体验 / 博主实测）' + chr(10)}\n"
        '请输出标准 JSON：{"directorBible":{"characterAnchor":"出镜人物或优雅手部风格定位（若为纯产品光影大片则写无真人出镜/极简手部演示，≤45字）",'
        '"sceneAnchor":"全片统一的高级商业拍摄空间与布光美学（≤45字）",'
        '"productAnchor":"参考图同款商品真实外观与最核心的2-3个卖点（≤50字）",'
        '"realismStyle":"电影级商业广告实拍质感与镜头语言（≤40字）",'
        '"storyArc":"一句话概括本条广告片的镜头节奏与卖点打法（≤40字）"},'
        '"shot":{"camera":"中景","transition":"无",'
        f'"visual":"{shot_structure_hint}，紧扣本商品真实外观、核心材质与真实使用动作，且每个镜头必须用双引号“...”直接写出清晰完整的中文语音讲解词（画到哪讲到哪，绝不写无讲解的纯音乐哑剧），画面极度真实高级且绝无任何屏幕字幕"}},'
        '"rationale":"一句话说明本条商业大片的导演创意与卖点打法"}'
    )
    data, used_model = await call_qwen_director_json(
        ONE_SHOT_SYSTEM_PROMPT,
        user_prompt,
        image_bytes=reference_image_bytes,
        image_mime=reference_mime,
        temperature=0.65,
        max_tokens=1800,
    )
    bible = _normalize_bible(data.get("directorBible"), product_title)
    raw_shot = data.get("shot") if isinstance(data.get("shot"), dict) else {}
    if not raw_shot and isinstance(data.get("shots"), list) and data["shots"]:
        raw_shot = data["shots"][0] if isinstance(data["shots"][0], dict) else {}

    visual = _clip(str(raw_shot.get("visual") or ""), 560)
    if not visual:
        raise llm.LLMError("模型未返回有效的商业大片剧本，请重试")

    raw_cam = str(raw_shot.get("camera") or "中景").strip()
    camera = raw_cam if raw_cam in CAMERAS else "中景"
    shot = {
        "seq": 1,
        "start": 0.0,
        "duration": dur,
        "camera": camera,
        "transition": "无",
        "visual": visual,
        "narration": "",
        "caption": "",
        "image": "",
        "type": "ai",
        "params": {
            "continuity": {
                **bible,
                "needsProduct": True,
                "chainFromPrev": False,
                "bridge": f"{int(dur)}秒原生多镜头商业大片",
                "actionArc": bible.get("storyArc") or "高光开场→材质结构演示→真实体验收尾",
            }
        },
    }
    rationale = _clip(str(data.get("rationale") or bible.get("storyArc") or f"{int(dur)}秒原生多镜头高级商业宣传大片"), 220)
    return {
        "shots": [shot],
        "directorBible": bible,
        "rationale": f"[{used_model}] {rationale}",
        "directorModel": used_model,
        "seconds": dur,
    }


# ---------- 只补空字段，不动用户已排好的结构 ----------
FILL_SYSTEM_PROMPT = (
    "你是电商短视频分镜编剧。用户已经排好镜头结构，你只负责补全缺失的文案。硬约束：\n"
    "1) 只输出被要求补全的镜头，不要新增、删除、重排镜头；\n"
    "2) 镜头时长、运镜、转场由用户决定，你不得修改，也不得建议修改；\n"
    "3) 口播字数必须落在该镜时长允许的范围内（每镜上限 = 时长 × 4.5 字），宁可少写也不要超；\n"
    "4) 只使用给定商品事实与参考结构，禁止编造参数、价格、销量、资质、认证；\n"
    "5) 禁用广告法极限词：最、第一、顶级、国家级、唯一、全网最好、史上最低、永久；\n"
    "6) 价格只能等于给定事实中的价格，不得出现第二个价格；\n"
    "7) 事实未写明活动，禁止承诺「限时、秒杀、立减、前 N 名、买一送一」；\n"
    "8) 口播口语化、可直接朗读；字幕是口播的精简版，不要书面语；禁止把 1688 等进货来源平台写成消费者下单入口；\n"
    "9) visual 画面描述要写出真实人物在生活/工作场景中自然使用该商品的动作与表情，不要写纯白底静物展示；\n"
    "10) 只输出 JSON，不要解释。"
)


def _fill_limit(duration: float) -> int:
    """该镜时长能容纳的口播字数上限（中文 TTS 约 4.5 字/秒）。"""
    return max(6, min(MAX_NARRATION, int(float(duration or DEFAULT_DURATION) * CHARS_PER_SEC)))


async def fill_missing(
    shots: list[dict],
    product_title: str,
    facts: list,
    hits: list[dict],
    ratio: str = "9:16",
) -> dict:
    """为缺文案的镜头补 visual / narration / caption。

    **只写空字段**：用户已填的内容一律保留，镜头数量、顺序、时长、运镜、转场全部不动。
    返回 {updates: {seq: {visual,narration,caption}}, rationale, filled}。
    """
    todo = []
    for s in shots:
        raw_seq = s.get("seq")
        if raw_seq is None:
            continue
        try:
            seq = int(raw_seq)
        except (TypeError, ValueError):
            continue
        # 注意：seq 从 0 开始（前端按数组下标提交），不能用 `if not seq` 判断，
        # 否则第 1 个镜头永远被漏掉——曾因此只补全了 5 镜里的 4 镜。
        need = {
            "visual": not str(s.get("visual") or "").strip(),
            "narration": not str(s.get("narration") or "").strip(),
            "caption": not str(s.get("caption") or "").strip(),
        }
        if any(need.values()):
            todo.append((seq, s, need))

    if not todo:
        return {"updates": {}, "rationale": "", "filled": 0}

    skeleton = []
    for seq, s, need in todo:
        duration = float(s.get("duration") or DEFAULT_DURATION)
        skeleton.append(
            {
                "seq": seq,
                "duration": duration,
                "camera": s.get("camera") or "中景",
                "transition": s.get("transition") or "硬切",
                "narrationMaxChars": _fill_limit(duration),
                "已有画面描述": str(s.get("visual") or "").strip() or "（无，需要你写）",
                "已有口播": str(s.get("narration") or "").strip() or "（无，需要你写）",
                "需要补": [k for k, v in need.items() if v],
            }
        )

    context = rag.build_context(hits, limit=4)
    user_prompt = (
        f"【商品】{product_title}\n"
        f"【画面比例】{ratio}\n"
        f"【可用事实】\n{_facts_text(facts)}\n\n"
        f"【爆款结构参考】\n{context or '（无）'}\n\n"
        f"【待补全的镜头】（seq 必须原样返回，只补「需要补」里列出的字段）\n"
        f"{json.dumps(skeleton, ensure_ascii=False, indent=1)}\n\n"
        '输出 JSON：{"shots":[{"seq":1,"visual":"画面构图描述","narration":"口播原文",'
        '"caption":"字幕"}],"rationale":"补全思路"}'
    )
    data = await llm.chat_json(
        [
            {"role": "system", "content": FILL_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        temperature=0.5,
    )

    raw = data.get("shots") if isinstance(data.get("shots"), list) else []
    want = {seq: (s, need) for seq, s, need in todo}
    updates: dict[int, dict] = {}
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            seq = int(item.get("seq") or 0)
        except (TypeError, ValueError):
            continue
        if seq not in want or seq in updates:
            continue  # 模型越界返回的镜头一律丢弃，绝不改动用户结构
        shot, need = want[seq]
        patch: dict[str, str] = {}
        if need["narration"]:
            patch["narration"] = _clip(str(item.get("narration") or ""), _fill_limit(shot.get("duration")))
        if need["visual"]:
            patch["visual"] = _clip(str(item.get("visual") or ""), MAX_VISUAL)
        if need["caption"]:
            caption = str(item.get("caption") or "").strip()
            if not caption:
                caption = patch.get("narration") or str(shot.get("narration") or "")
            patch["caption"] = _clip(caption, MAX_CAPTION)
        if patch:
            updates[seq] = patch

    return {
        "updates": updates,
        "rationale": _clip(str(data.get("rationale") or ""), 200),
        "filled": len(updates),
    }
