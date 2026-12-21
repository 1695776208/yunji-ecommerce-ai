"""初始化：建库 → 建表 → 灌入可演示的真实种子数据。

用法：python -m app.bootstrap
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta

import pymysql
from sqlalchemy import text

from app.config import settings
from app.db import Base, SessionLocal, engine
from app.migrate import migrate
from app.models import (
    ChatMessage,
    KnowledgeAsset,
    Order,
    Product,
    Storyboard,
    StoryboardShot,
)

PRODUCTS = [
    ("便携折叠露营椅 户外轻量座椅", "拼多多", 89.0, 42.0, 320, 1860, "API 采集", "在售"),
    ("316 不锈钢保温杯 500ml", "1688", 45.0, 21.0, 86, 940, "表格导入", "在售"),
    ("冰丝防晒袖套 男女通用", "拼多多", 19.9, 6.5, 12, 5230, "API 采集", "在售"),
    ("厨房多功能切菜神器", "小红书", 39.9, 13.0, 210, 3120, "手动录入", "在售"),
    ("宠物自动饮水机 静音款", "1688", 128.0, 68.0, 45, 690, "表格导入", "在售"),
    ("大容量双肩通勤包 防泼水", "抖音", 159.0, 74.0, 8, 410, "手动录入", "在售"),
    ("天然乳胶枕 护颈助眠", "小红书", 199.0, 96.0, 150, 780, "API 采集", "在售"),
    ("儿童硅胶餐具套装", "拼多多", 69.0, 28.0, 0, 1320, "表格导入", "在售"),
]

ASSETS = [
    {
        "title": "露营椅种草｜打工人的周末自救指南",
        "platform": "小红书",
        "format": "图文笔记",
        "industry": "户外",
        "score": 9.2,
        "tags": ["痛点开头", "场景化", "对比测评"],
        "content": (
            "周末不想挤商场，也不想在家躺尸？我找到了打工人最舒服的周末打开方式。"
            "先说痛点：以前的露营椅坐半小时腰就酸，收起来还占后备箱一半空间。"
            "这把折叠椅只有 2.1 公斤，收起来像一把长伞，单手就能拎。"
            "坐上去的第一感觉是稳，X 型加粗钢管承重 150 公斤，我 180 斤坐上去没有异响。"
            "面料是 600D 牛津布，透气不闷汗，泼了水一擦就干。"
            "最惊喜的是收纳袋可以挂在椅背上当置物袋，手机水杯都有地方放。"
            "89 元的价格，比咖啡店坐一下午还便宜。"
            "姐妹们冲，链接放评论区了。"
        ),
    },
    {
        "title": "保温杯测评｜316 内胆到底值不值",
        "platform": "小红书",
        "format": "图文笔记",
        "industry": "家居",
        "score": 8.7,
        "tags": ["参数对比", "专业背书", "价格锚点"],
        "content": (
            "买保温杯别再只看容量了，内胆材质才是关键。"
            "304 和 316 的差别在于耐腐蚀性，装咖啡、装茶、装柠檬水，316 更不容易串味和生锈。"
            "实测数据：95 度热水倒进去，6 小时后还有 71 度，12 小时后 58 度。"
            "杯口是一体成型没有焊缝，清洗的时候不会藏污纳垢。"
            "单手弹盖设计，开车的时候也能喝。"
            "45 元出厂价，市面上同款卖 129，差价就在品牌溢价。"
            "做批发的朋友可以看下起订量，50 件起。"
        ),
    },
    {
        "title": "切菜神器｜厨房小白也能切出饭店水准",
        "platform": "抖音",
        "format": "短视频脚本",
        "industry": "厨房",
        "score": 9.0,
        "tags": ["黄金3秒", "演示对比", "痛点放大"],
        "content": (
            "切土豆丝切了十年还是粗细不一？问题不在刀工，在工具。"
            "看这个，土豆放进去，一压，出来的丝根根一样粗。"
            "三种刀片随意换，切片、切丝、切花，一个顶三个。"
            "底部带吸盘，用力压也不打滑，安全感拉满。"
            "清洗更简单，水一冲就干净，不藏菜渣。"
            "39 块 9，厨房小白闭眼入。"
        ),
    },
    {
        "title": "防晒袖套｜夏天骑车通勤必备",
        "platform": "小红书",
        "format": "图文笔记",
        "industry": "服饰",
        "score": 8.4,
        "tags": ["场景化", "价格优势", "复购钩子"],
        "content": (
            "每天骑车 20 分钟上班，手臂晒成两截色，这是我去年最痛的教训。"
            "今年换了冰丝防晒袖套，UPF50+，紫外线阻隔率实测 98%。"
            "冰丝面料上手是凉的，骑起来有风更凉快，不像棉质闷汗。"
            "指洞设计，手背也护住了，戴手套也不冲突。"
            "19 块 9 两条，洗了不掉色不变形。"
            "通勤党、外卖小哥、钓鱼佬都适用。"
        ),
    },
    {
        "title": "乳胶枕｜颈椎不舒服的人一定要看",
        "platform": "小红书",
        "format": "图文笔记",
        "industry": "家居",
        "score": 9.1,
        "tags": ["专业背书", "痛点开头", "对比测评"],
        "content": (
            "颈椎不好的人，枕头真的比床垫更重要。"
            "之前睡羽绒枕，早上起来脖子像落枕，换了乳胶枕之后明显改善。"
            "天然乳胶含量 93%，回弹快，按压后 2 秒内恢复原形。"
            "波浪形设计，仰睡托住颈曲，侧睡肩膀不压。"
            "透气孔设计，夏天睡不闷热。"
            "199 元，比医院理疗一次还便宜。"
        ),
    },
    {
        "title": "宠物饮水机｜猫主子终于肯喝水了",
        "platform": "抖音",
        "format": "短视频脚本",
        "industry": "宠物",
        "score": 8.6,
        "tags": ["场景化", "痛点放大", "演示"],
        "content": (
            "猫不喝水，泌尿问题找上门，这是每个铲屎官都怕的事。"
            "换成流动水之后，我家猫一天喝水量翻了三倍。"
            "静音水泵，30 分贝，晚上放卧室也不吵。"
            "三层滤芯，毛发杂质都过滤掉，水质看得见。"
            "2 升大容量，出门两天不用管。"
            "128 元，省下的医药费不止这个数。"
        ),
    },
]


def ensure_database() -> None:
    conn = pymysql.connect(
        host=settings.DB_HOST,
        port=settings.DB_PORT,
        user=settings.DB_USER,
        password=settings.DB_PASSWORD,
        charset="utf8mb4",
    )
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"CREATE DATABASE IF NOT EXISTS `{settings.DB_NAME}` "
                "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
        conn.commit()
    finally:
        conn.close()


def seed() -> None:
    db = SessionLocal()
    try:
        if db.query(Product).count() == 0:
            for i, (title, platform, price, cost, stock, sales, source, status) in enumerate(PRODUCTS):
                db.add(
                    Product(
                        id=f"p-{i + 1:03d}",
                        title=title,
                        image="",
                        platform=platform,
                        price=price,
                        cost=cost,
                        stock=stock,
                        sales=sales,
                        source=source,
                        status=status,
                    )
                )
            print(f"  products: {len(PRODUCTS)}")

        if db.query(KnowledgeAsset).count() == 0:
            for i, a in enumerate(ASSETS):
                db.add(
                    KnowledgeAsset(
                        id=f"k-{i + 1:03d}",
                        title=a["title"],
                        platform=a["platform"],
                        format=a["format"],
                        industry=a["industry"],
                        score=a["score"],
                        content=a["content"],
                        tags=json.dumps(a["tags"], ensure_ascii=False),
                        status="未索引",
                    )
                )
            print(f"  knowledge_assets: {len(ASSETS)}")

        if db.query(Order).count() == 0:
            rows = [
                ("o-001", "林小满", "便携折叠露营椅", 89.0, "已完成", "顺丰 SF1029384756", 6),
                ("o-002", "陈默", "316 不锈钢保温杯", 45.0, "已完成", "中通 ZT8847562310", 5),
                ("o-003", "周雨桐", "冰丝防晒袖套", 39.8, "已发货", "圆通 YT6620118845", 3),
                ("o-004", "王大锤", "厨房多功能切菜神器", 39.9, "已付款", "", 2),
                ("o-005", "苏晚", "宠物自动饮水机", 128.0, "已发货", "顺丰 SF1029384777", 2),
                ("o-006", "赵一一", "天然乳胶枕", 199.0, "退款中", "顺丰 SF1029384788", 1),
                ("o-007", "钱多多", "大容量双肩通勤包", 159.0, "待付款", "", 1),
                ("o-008", "孙悦", "儿童硅胶餐具套装", 69.0, "已退款", "中通 ZT8847562400", 1),
                ("o-009", "李想", "便携折叠露营椅", 178.0, "已完成", "顺丰 SF1029384799", 1),
                ("o-010", "吴迪", "冰丝防晒袖套", 19.9, "已完成", "圆通 YT6620118866", 0),
                ("o-011", "郑好", "天然乳胶枕", 199.0, "已付款", "", 0),
                ("o-012", "冯雨", "316 不锈钢保温杯", 90.0, "已完成", "中通 ZT8847562500", 0),
            ]
            now = datetime.now()
            for oid, customer, product, amount, status, logistics, days_ago in rows:
                o = Order(
                    id=oid,
                    customer=customer,
                    product=product,
                    amount=amount,
                    status=status,
                    logistics=logistics,
                    channel="种子",
                )
                db.add(o)
                db.flush()
                db.execute(
                    text("UPDATE orders SET created_at = :t WHERE id = :id"),
                    {"t": now - timedelta(days=days_ago), "id": oid},
                )
            print(f"  orders: {len(rows)}")

        if db.query(ChatMessage).count() == 0:
            dialogues = [
                ("user", "这个露营椅能承重多少斤？", "09:12", "中性"),
                ("ai", "根据店铺资料，这款折叠椅采用 X 型加粗钢管，承重 150 公斤，约 300 斤。", "09:12", ""),
                ("user", "我 180 斤坐上去会不会晃？", "09:14", "中性"),
                ("ai", "180 斤在承重范围内，实测无异响。建议展开后确认四脚着地再坐。", "09:14", ""),
                ("user", "物流太慢了吧，三天了还没到", "09:20", "负向"),
                ("ai", "抱歉让你久等，我帮你查一下物流状态。如超时可申请运费补偿。", "09:21", ""),
                ("user", "收到货了，质量不错，很满意", "10:02", "正向"),
                ("ai", "感谢认可，欢迎下次再来～", "10:02", ""),
            ]
            for role, content, t, senti in dialogues:
                db.add(
                    ChatMessage(
                        id=f"m-{uuid.uuid4().hex[:8]}",
                        conversation_id="default",
                        role=role,
                        content=content,
                        time=t,
                        sentiment=senti,
                    )
                )
            print(f"  chat_messages: {len(dialogues)}")

        if db.query(Storyboard).count() == 0:
            sb_id = "sb-demo01"
            facts = [
                {"id": "f1", "text": "便携折叠露营椅，售价 89 元，承重 150 公斤，重量 2.1 公斤。"},
                {"id": "f2", "text": "600D 牛津布面料，附收纳袋，可挂椅背。"},
            ]
            sb = Storyboard(
                id=sb_id,
                product_id="p-001",
                product_title="便携折叠露营椅 户外轻量座椅",
                cover="",
                status="分镜就绪",
                facts=json.dumps(facts, ensure_ascii=False),
                notices=json.dumps(["商品以实物为准"], ensure_ascii=False),
                ratio="9:16",
                voice="zh-CN-XiaoxiaoNeural",
            )
            db.add(sb)
            shots = [
                (0, 0.0, 3.0, "露营草地全景，椅子展开", "周末不想挤商场？", "周末不想挤商场？", "全景", "淡入淡出"),
                (1, 3.0, 3.5, "椅子细节特写，钢管结构", "这把椅子只有 2.1 公斤，单手就能拎", "2.1 公斤 单手拎", "特写", "推入"),
                (2, 6.5, 3.5, "坐上去承重演示", "承重 150 公斤，我 180 斤坐上去没有异响", "承重 150 公斤", "中景", "缩放"),
                (3, 10.0, 3.0, "收纳袋挂椅背", "收纳袋能挂椅背，手机水杯都有地方放", "收纳袋挂椅背", "特写", "无"),
                (4, 13.0, 3.0, "价格卡 89 元", "89 元，比咖啡店坐一下午还便宜", "89 元", "中景", "淡入淡出"),
            ]
            for seq, start, dur, visual, narration, caption, camera, transition in shots:
                db.add(
                    StoryboardShot(
                        id=f"sh-demo{seq}",
                        storyboard_id=sb_id,
                        seq=seq,
                        start=start,
                        duration=dur,
                        visual=visual,
                        image="",
                        narration=narration,
                        caption=caption,
                        camera=camera,
                        transition=transition,
                        shot_type="image",
                        params="{}",
                    )
                )
            print(f"  storyboards: 1 (shots {len(shots)})")

        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def main() -> None:
    print(f"[1/4] 建库 {settings.DB_NAME} ...")
    ensure_database()
    print("[2/4] 建表 ...")
    Base.metadata.create_all(bind=engine)
    print("[3/4] 补列迁移 ...")
    done = migrate()
    print(f"      {done or '无需变更'}")
    print("[4/4] 灌种子数据 ...")
    seed()
    print("完成。启动：python -m app.run")


if __name__ == "__main__":
    main()
