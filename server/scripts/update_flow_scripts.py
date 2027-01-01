"""更新 5 条 Google Flow 真人实测视频的精准时间轴剧本与原声台词（保留 p-002 原有 0-15 秒详细剧本）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from sqlalchemy import text

from app.db import SessionLocal

SCRIPTS: dict[str, dict[str, str]] = {
    "sb-flow-p-92d72d86a2": {
        "visual": (
            "【9:16 竖屏 · 8秒真人实测原声口播】\n"
            "0-2秒（痛点开场·卧室床边中景）：温暖阳光卧室，穿米色居家针织服的女主播盘腿坐于床边，双手轻按乳胶枕表面展示柔软弹性与蜂窝透气孔，自然口播：“经常落枕、肩颈酸的宝子，一定要试试这款泰国天然乳胶枕！”\n"
            "2-5秒（核心卖点·正面对镜特写）：主播双手托起乳胶枕正面展示千孔蜂窝结构与高低护颈曲线，轻压即刻回弹，口播：“94%高纯天然乳胶，按下去一秒回弹！”\n"
            "5-8秒（体感收尾·贴颊近景）：主播微笑将乳胶枕轻贴脸颊与颈侧，呈现亲肤零压承托感，口播：“刚好托住颈椎，睡一整晚都不累！”"
        ),
        "narration": "经常落枕、肩颈酸的宝子，一定要试试这款泰国天然乳胶枕！94%高纯天然乳胶，按下去一秒回弹，刚好托住颈椎！",
        "video": "/media/flow-video-p-92d72d86a2.mp4",
    },
    "sb-flow-p-032867f3f4": {
        "visual": (
            "【9:16 竖屏 · 8秒真人实测原声口播】\n"
            "0-2秒（痛点开场·复古咖啡馆吧台中景）：明亮咖啡馆木桌前摆着曜石黑涂鸦同款，穿卡其色衬衫的男主播微笑举起米白涂鸦卡罗特随行杯，单手弹开翻盖饮口，自然口播：“早八买咖啡自带这卡罗特随行杯太香了！”\n"
            "2-5秒（材质卖点·手持旋转特写）：主播轻转杯身展示高颜值涂鸦外壳、便携硅胶提绳与顺滑内胆质感，口播：“保温保冷都在线，装拿铁完全不串味！”\n"
            "5-8秒（密封收尾·微笑定格）：主播轻晃杯身演示严实防漏，与桌面曜石黑款呼应呈现情侣双色，口播：“放包里还不漏水，通勤随行闭眼入！”"
        ),
        "narration": "早八买咖啡自带这卡罗特随行杯太香了！保温保冷都在线，装拿铁完全不串味，放包里还不漏水！",
        "video": "/media/flow-video-p-032867f3f4.mp4",
    },
    "sb-flow-p-e7a02b2577": {
        "visual": (
            "【9:16 竖屏 · 8秒真人实测原声口播】\n"
            "0-3秒（种草开场·靠窗木桌中景）：阳光咖啡厅靠窗位，穿奶白色针织开衫的女主播微笑举起粉黄撞色手柄乐扣乐扣小冰霸杯，轻抿一口展示顺滑吸管（桌面陈列银色/奶黄同系列），自然口播：“姐妹们，这个乐扣乐扣小冰霸杯真的太好用了！”\n"
            "3-6秒（保冷卖点·杯身特写）：主播旋转展示大容量宽口径杯身与人体工学撞色握柄，口播：“夏天装冰美式放一下午冰块都不化！”\n"
            "6-8秒（细节收尾·笑颜近景）：特写食品级吸管饮口与粉黄高颜值配色，口播：“吸管直饮还不沾口红，办公室续命必备！”"
        ),
        "narration": "姐妹们，这个乐扣乐扣小冰霸杯真的太好用了！夏天装冰美式放一下午冰块都不化，吸管直饮还不沾口红！",
        "video": "/media/flow-video-p-e7a02b2577.mp4",
    },
    "sb-flow-p-006": {
        "visual": (
            "【9:16 竖屏 · 8秒真人实测原声口播】\n"
            "0-2秒（痛点开场·阳光工作台中景）：明亮极简办公桌前，主播转身轻抚浅灰黑底防泼水通勤双肩包，展示利落挺括轮廓，自然口播：“通勤出差一个包就够了！”\n"
            "2-5秒（功能展示·面料与拉链特写）：主播轻拂高密度防泼水面料并顺滑拉开前仓拉链，展示独立电脑舱与多层有序分区，口播：“高密防泼水面料耐磨抗造，独立电脑舱加上多层收纳！”\n"
            "5-8秒（减负收尾·提手展示）：主播单手提起顶部提手展示轻量化纤薄侧影，口播：“装满也不显臃肿，背一天都轻盈减负！”"
        ),
        "narration": "通勤出差一个包就够了！高密防泼水面料耐磨抗造，独立电脑舱加上多层收纳，装满也不显臃肿，背一天都轻盈减负！",
        "video": "/media/flow-video-p-006.mp4",
    },
    "sb-flow-p-387dc56bad": {
        "visual": (
            "【9:16 竖屏 · 8秒真人实测原声口播】\n"
            "0-2秒（痛点开场·工位木桌中景）：明亮工位木桌前，穿奶白色针织衫的女主播拿起蓝灰人体工学中空午睡枕，自然口播：“上班族午休趴睡总手麻？”\n"
            "2-5秒（材质结构·按压回弹特写）：主播单手轻按高密度慢回弹记忆棉并倾斜展示下方中空透气插手通道，口播：“这款中空护颈午睡枕，慢回弹记忆棉贴合不压脸，手臂轻松穿过不发麻！”\n"
            "5-8秒（场景收尾·微笑定格）：主播轻放午睡枕微笑推荐，口播：“午休一刻钟，精神一下午！”"
        ),
        "narration": "上班族午休趴睡总手麻？这款中空护颈午睡枕，慢回弹记忆棉贴合不压脸，手臂轻松穿过不发麻，午休一刻钟精神一下午！",
        "video": "/media/flow-video-p-387dc56bad.mp4",
    },
}


def main() -> None:
    db = SessionLocal()
    updated = 0
    try:
        for sb_id, meta in SCRIPTS.items():
            row = db.execute(
                text("SELECT id, params FROM storyboard_shots WHERE storyboard_id = :sid AND seq = 1"),
                {"sid": sb_id},
            ).mappings().first()
            if not row:
                print(f"[SKIP] {sb_id} not found")
                continue
            params_obj = {}
            raw_params = row.get("params")
            if isinstance(raw_params, str) and raw_params.strip():
                try:
                    params_obj = json.loads(raw_params)
                except Exception:
                    params_obj = {}
            elif isinstance(raw_params, dict):
                params_obj = dict(raw_params)
            if "aiVideo" in params_obj and "aliyuncs.com" in str(params_obj["aiVideo"]):
                params_obj["aiVideo"] = meta["video"]
            db.execute(
                text(
                    "UPDATE storyboard_shots "
                    "SET visual = :visual, narration = :narration, params = :params "
                    "WHERE id = :id"
                ),
                {
                    "id": row["id"],
                    "visual": meta["visual"],
                    "narration": meta["narration"],
                    "params": json.dumps(params_obj, ensure_ascii=False),
                },
            )
            updated += 1
            print(f"[UPDATED] {sb_id} ({len(meta['visual'])} chars)")
        db.commit()
        print(f"DONE: updated {updated}/{len(SCRIPTS)} storyboard_shots")
    finally:
        db.close()


if __name__ == "__main__":
    main()
