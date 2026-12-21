"""端到端实测：对着真实后端跑一遍「顾客咨询 → 改地址 → 客服处理」全链路。

与单测的区别：这个脚本不 mock，直接打 http://127.0.0.1:3000，
验证的是数据库、路由、状态机、卡片 meta 一起走通的结果。

跑法（后端已启动）：
    python tests/live_flow.py

只读断言 + 会写演示数据（clientId 带 live- 前缀，方便清理）。
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = "http://127.0.0.1:3000"
OK = "\033[32mPASS\033[0m"
BAD = "\033[31mFAIL\033[0m"
results: list[tuple[bool, str]] = []


def call(method: str, path: str, body=None, token: str = "", expect_error: bool = False):
    url = BASE + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("content-type", "application/json")
    if token:
        req.add_header("X-Agent-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            payload = json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        payload = json.loads(exc.read().decode())
        if not expect_error:
            raise
    if not expect_error and payload.get("code") != 0:
        raise RuntimeError(f"{method} {path} -> {payload}")
    return payload


def check(cond: bool, label: str, detail: str = ""):
    results.append((bool(cond), label))
    print(f"{OK if cond else BAD}  {label}" + (f"  [{detail}]" if detail and not cond else ""))


def main() -> int:
    ts = str(int(__import__("time").time()))
    stamp = "live-" + ts[-6:]
    cid = stamp
    conv = "mp-" + stamp
    # 每次跑用独立手机号，避免上一次实测的订单被这一次核身认领进来导致计数串味
    phone1 = "137" + ts[-8:]

    # ---------- 0. 基础：商品与健康 ----------
    prods = call("GET", "/api/products?size=100")["data"]["items"]
    product = next(p for p in prods if p.get("image") and p["stock"] > 5 and p.get("status") == "在售")
    check(True, f"取到在售商品 {product['id']}（有主图、有库存）")

    # ---------- 1. 顾客下单：订单必须落在自己的 clientId 下 ----------
    sub = call(
        "POST",
        "/api/orders/submit",
        {
            "clientId": cid,
            "customer": "实测顾客",
            "items": [{"productId": product["id"], "qty": 1}],
            "remark": "live flow",
        },
    )["data"]
    order_id = sub["id"]
    check(sub["clientId"] == cid and sub["status"] == "待付款", f"下单成功 {order_id}，归属={cid}")
    check(bool(sub.get("image")), "下单返回带商品图", str(sub.get("image")))

    # ---------- 2. 列表隔离：别人/无主订单不能串进来 ----------
    mine = call("GET", f"/api/orders?size=50&clientId={cid}")["data"]
    check([o["id"] for o in mine["items"]] == [order_id], "订单列表只返回本人订单")
    other = call("GET", "/api/orders?size=200&clientId=wx-mxk91e77-pe9por3x")["data"]
    check(other["total"] == 0, "另一个账号看不到本单（原本会串出全库 18 单）", f"total={other['total']}")
    all_orders = call("GET", "/api/orders?size=200")["data"]
    check(all_orders["total"] >= mine["total"], f"后台不带 clientId 仍可看全量（{all_orders['total']} 单）")

    # ---------- 3. 详情归属 ----------
    detail = call("GET", f"/api/orders/{order_id}?clientId={cid}")["data"]
    check(detail["id"] == order_id, "本人可看订单详情")
    bad = call("GET", f"/api/orders/{order_id}?clientId=c-someone-else", expect_error=True)
    check(bad.get("code") == 40307, "他人看详情被拒 40307", str(bad))

    # ---------- 4. 顾客咨询「改地址」：AI 必须给地址卡 ----------
    ai = call(
        "POST",
        "/api/chat/messages",
        {"conversationId": conv, "clientId": cid, "content": f"订单 {order_id} 我要修改收货地址"},
    )["data"]
    card = ai.get("ai", {}).get("card") or {}
    check(bool(card), "AI 回复带卡片")
    check(card.get("kind") == "address_card", "卡片是地址修改卡", str(card.get("kind")))
    check(card.get("canEdit") is True, "未发货 → canEdit=true", str(card.get("canEdit")))
    check(bool(card.get("image")), "地址卡带商品图", str(card.get("image")))

    # ---------- 5. 顾客自助改地址 ----------
    patched = call(
        "PATCH",
        f"/api/orders/{order_id}/address",
        {
            "clientId": cid,
            "name": "张三",
            "phone": phone1,
            "region": "浙江省 杭州市 西湖区",
            "detail": "文三路 100 号 3 幢 502",
            "syncToBook": True,
            "conversationId": conv,
        },
    )["data"]
    check(patched["address"]["detail"] == "文三路 100 号 3 幢 502", "地址已改为新地址")
    check(patched.get("canEditAddress") is True, "返回体带 canEditAddress")

    # ---------- 6. 已发货订单不能改（状态闸） ----------
    call("PATCH", f"/api/orders/{order_id}/status", {"status": "已付款"})
    call("PATCH", f"/api/orders/{order_id}/status", {"status": "已发货"})
    locked = call(
        "PATCH",
        f"/api/orders/{order_id}/address",
        {"clientId": cid, "name": "张三", "phone": phone1, "detail": "x"},
        expect_error=True,
    )
    check(locked.get("code") == 40930, "已发货改地址被拒 40930", str(locked))

    # 已发货订单再问改地址：卡上要锁住，并引导转人工
    ai2 = call(
        "POST",
        "/api/chat/messages",
        {"conversationId": conv, "clientId": cid, "content": "我要改收货地址"},
    )["data"]
    card2 = ai2.get("ai", {}).get("card") or {}
    check(card2.get("canEdit") is False, "已发货：地址卡 canEdit=false", str(card2.get("canEdit")))
    check("转人工" in (ai2.get("ai", {}).get("content") or "") or "客服" in (ai2.get("ai", {}).get("content") or ""),
          "已发货时话术引导联系客服")

    # ---------- 7. 手机号核身找回（换设备场景） ----------
    new_cid = cid + "-new"
    empty = call("GET", f"/api/orders?size=50&clientId={new_cid}")["data"]
    check(empty["total"] == 0, "新设备账号下确实 0 单（复现「客服看不到订单」）")
    claim = call("POST", "/api/orders/claim", {"clientId": new_cid, "phone": phone1})["data"]
    check(claim["total"] >= 1 and claim["claimed"] >= 1, f"核身找回 {claim['claimed']} 笔订单")
    after = call("GET", f"/api/orders?size=50&clientId={new_cid}")["data"]
    check(len(after["items"]) >= 1 and after["items"][0]["id"] == order_id, "找回后订单出现在新账号下")
    check(bool(after["items"][0].get("image")), "找回的订单带商品图")

    # 之后都按「换到新设备的这位顾客」继续：坐席接的也是这台设备的会话
    cid = new_cid
    conv = "mp-" + new_cid

    # 第二单：未付款、未发货，用来验证客服代改地址 / 发卡（第一单已发货，只验状态闸）
    sub2 = call(
        "POST",
        "/api/orders/submit",
        {
            "clientId": cid,
            "customer": "实测顾客",
            "items": [{"productId": product["id"], "qty": 2}],
            "remark": "live flow 2",
        },
    )["data"]
    order2 = sub2["id"]
    check(sub2["status"] == "待付款", f"第二单已创建 {order2}（待付款）")

    # ---------- 8. 人工客服：能看到顾客订单并代改 ----------
    token = call("POST", "/api/chat/agent/quick-login", {"name": "实测客服"})["data"]["token"]
    call("POST", f"/api/chat/handoff?conversationId={conv}&clientId={cid}&reason=live")
    convs = call("GET", "/api/chat/agent/conversations", token=token)["data"]["items"]
    target = next(c for c in convs if c["id"] == conv)
    check(target["clientId"] == cid, "会话列表能认出顾客账号", target.get("clientId"))
    call("POST", f"/api/chat/agent/conversations/{conv}/claim", {"conversationId": conv}, token=token)
    profile = call("GET", f"/api/chat/agent/conversations/{conv}/customer", token=token)["data"]
    check(
        profile["stats"]["orderCount"] == 2,
        f"坐席看得到顾客订单（{profile['stats']['orderCount']} 单）",
        json.dumps(profile["stats"], ensure_ascii=False),
    )
    check(bool(profile["orders"][0].get("image")), "坐席侧订单带商品图")
    check(profile["isOwner"] is True, "当前坐席是接管人")

    # 坐席按手机号查单（顾客报的号码能查出名下订单）
    by_phone = call(
        "GET",
        f"/api/chat/agent/conversations/{conv}/orders-by-phone?phone={phone1}",
        token=token,
    )["data"]
    check(by_phone["count"] >= 1, f"坐席按手机号查到 {by_phone['count']} 单")
    check(by_phone["items"][0]["isCurrentCustomer"] is True, "标注为已属于当前顾客")

    # 顾客把订单号发给坐席 → 坐席挂单，顾客端能看到同一张卡
    call(
        "POST",
        f"/api/chat/agent/conversations/{conv}/attach-order",
        {"conversationId": conv, "orderNo": order2},
        token=token,
    )
    sess = call("GET", f"/api/chat/session?conversationId={conv}&clientId={cid}&since=0")["data"]
    cards = [m for m in sess["messages"] if m.get("card")]
    check(len(cards) >= 1, "顾客端能看到坐席发出的订单卡", str(len(cards)))
    check(any(bool(c["card"].get("image")) for c in cards), "顾客端订单卡显示商品图")

    # 坐席代改地址 → 顾客端有系统消息
    patched2 = call(
        "PATCH",
        f"/api/chat/agent/orders/{order2}/address",
        {
            "conversationId": conv,
            "name": "李四",
            "phone": "138" + ts[-8:],
            "region": "江苏省 南京市 鼓楼区",
            "detail": "中山路 8 号",
            "syncToBook": False,
        },
        token=token,
    )["data"]
    check(patched2["address"]["name"] == "李四", "坐席代改地址成功")

    sess2 = call("GET", f"/api/chat/session?conversationId={conv}&clientId={cid}&since=0")["data"]
    sys_msgs = [m for m in sess2["messages"] if m["role"] == "system" and "地址" in m["content"]]
    check(len(sys_msgs) >= 1, "顾客端收到地址变更系统消息")

    # ---------- 9. 隐私：未接管坐席看不到 ----------
    token2 = call("POST", "/api/chat/agent/quick-login", {"name": "别的客服"})["data"]["token"]
    denied = call(
        "GET", f"/api/chat/agent/conversations/{conv}/customer", token=token2, expect_error=True
    )
    check(denied.get("code") == 40306, "其他坐席看顾客资料被拒 40306", str(denied))

    # ---------- 10. 顾客在会话里直接发手机号，也能核身并拿到订单卡 ----------
    # 放在最后：这一步会把订单归属再挪一次，前面的断言已经跑完
    z_cid = cid + "-z"
    z_conv = "mp-" + z_cid
    ai3 = call(
        "POST",
        "/api/chat/messages",
        {"conversationId": z_conv, "clientId": z_cid, "content": f"我下单手机号是 {phone1}，帮我查订单"},
    )["data"]
    check(ai3.get("source") == "order_claim", "会话里发手机号 → 手机号核验链路", str(ai3.get("source")))
    check(bool(ai3.get("ai", {}).get("card")), "核验后回一张订单卡")
    check(bool(ai3.get("ai", {}).get("card", {}).get("image")), "核验回的卡片带商品图")

    # ---------- 汇总 ----------
    fails = [label for ok, label in results if not ok]
    print("\n" + "=" * 60)
    print(f"共 {len(results)} 项，通过 {len(results) - len(fails)}，失败 {len(fails)}")
    for f in fails:
        print("  失败：" + f)
    print(f"本次实测订单：{order_id}（clientId 前缀 {stamp}）")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
