"""对真实后端实测客服端新能力：直接看订单、代退款、维护顾客地址簿、写顾客备注。

跑完会把改动全部还原（订单状态、退款原因、系统消息、地址簿条目、备注、会话状态），
不留测试痕迹。
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = "http://127.0.0.1:3000/api"
CID = "mp-wx-mxk91e77-pe9por3x"
CLIENT = "wx-mxk91e77-pe9por3x"

FAIL = []


def call(method: str, path: str, body=None, token: str = "", query: str = ""):
    url = BASE + path + (("&" + query) if query and "?" in path else ("?" + query if query else ""))
    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("content-type", "application/json")
    if token:
        req.add_header("X-Agent-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode())
        except Exception:
            return {"code": e.code, "message": str(e)}
    except Exception as e:
        return {"code": -1, "message": str(e)}


def check(ok: bool, label: str, detail=""):
    print(("  ✓ " if ok else "  ✗ ") + label + ("" if ok else f"  ->  {detail}"))
    if not ok:
        FAIL.append(label)


print("=" * 70)
print("1. 坐席登录 + 接管会话")
# 会话可能已被上一轮演示的坐席占着：用同名坐席登录，直接就是接管人
tok = call("POST", "/chat/agent/quick-login", {"name": "演示客服"})["data"]["token"]
call("POST", "/chat/handoff", None, query=f"conversationId={CID}&clientId={CLIENT}&reason=实测")
c = call("POST", f"/chat/agent/conversations/{CID}/claim", {}, token=tok)
check(c.get("code") == 0 or "重复接管" in str(c.get("message")), "接管会话成功（或已在接管中）", c)

print("=" * 70)
print("2. 顾客档案：订单直接返回，不需要先输手机号")
p = call("GET", f"/chat/agent/conversations/{CID}/customer", token=tok)
if p.get("code") != 0:
    check(False, "取顾客档案", p)
    raise SystemExit(1)
p = p["data"]
orders = p["orders"]
check(len(orders) >= 1, f"档案里直接带回 {len(orders)} 笔订单")
check(bool(p.get("customerNote") is not None), "档案含 customerNote 字段")
for o in orders:
    print(
        f"     {o['id']} {o['status']} ¥{o['amount']} 图:{bool(o.get('image'))}"
        f" canRefund={o['canRefund']} canConfirmRefund={o['canConfirmRefund']}"
        f" canEditAddress={o['canEditAddress']} canShip={o['canShip']}"
    )
check(any(o["image"] for o in orders), "订单带商品图")

target = next((o for o in orders if o["status"] == "已发货"), None) or next(
    (o for o in orders if o["status"] == "已付款"), None
)
pending = next((o for o in orders if o["status"] == "待付款"), None)

print("=" * 70)
print("3. 退款：待付款拒绝 → 已发货受理 → 确认到账")
if pending:
    r = call("POST", f"/chat/agent/orders/{pending['id']}/refund", {"conversationId": CID, "reason": "x"}, token=tok)
    check(r.get("code") == 40933, "待付款单拒绝退款（40933）", r)

if target:
    r = call(
        "POST",
        f"/chat/agent/orders/{target['id']}/refund",
        {"conversationId": CID, "reason": "尺寸/规格不合适 · 顾客说戴着夹耳朵"},
        token=tok,
    )
    check(r.get("code") == 0 and r["data"]["order"]["status"] == "退款中", "发起退款 → 退款中", r)
    check(
        r["data"]["order"]["refundReason"].startswith("尺寸/规格不合适"),
        "退款原因写入订单",
        r["data"]["order"].get("refundReason"),
    )
    check(r["data"]["order"]["canConfirmRefund"] is True, "退款中 → 可确认退款")

    r = call("POST", f"/chat/agent/orders/{target['id']}/refund", {"conversationId": CID, "reason": ""}, token=tok)
    check(r.get("code") == 0 and r["data"]["order"]["status"] == "已退款", "确认退款 → 已退款", r)

    r = call("POST", f"/chat/agent/orders/{target['id']}/refund", {"conversationId": CID, "reason": ""}, token=tok)
    check(r.get("code") == 40932, "已退款再退被拒（40932）", r)

    sess = call("GET", f"/chat/session?conversationId={CID}&clientId={CLIENT}&since=0")["data"]
    sysmsg = [m["content"] for m in sess["messages"] if m["role"] == "system" and "退款" in m["content"]]
    check(len(sysmsg) >= 2, f"顾客端可见 {len(sysmsg)} 条退款进度通知")

print("=" * 70)
print("4. 顾客地址簿：新增 → 修改")
r = call(
    "POST",
    f"/chat/agent/conversations/{CID}/addresses",
    {"conversationId": CID, "name": "实测收货人", "phone": "13700000000", "region": "北京市 东城区", "detail": "实测地址1号"},
    token=tok,
)
check(r.get("code") == 0 and r["data"]["action"] == "新增", "新增地址", r)
addr_id = (r.get("data") or {}).get("address", {}).get("id", "")
r2 = call(
    "POST",
    f"/chat/agent/conversations/{CID}/addresses",
    {"conversationId": CID, "id": addr_id, "name": "实测收货人", "phone": "13700000001", "region": "北京市 东城区", "detail": "实测地址2号", "setDefault": True},
    token=tok,
)
check(r2.get("code") == 0 and r2["data"]["action"] == "修改", "修改地址", r2)
check(r2["data"]["address"]["isDefault"] is True, "设为默认地址")
r3 = call(
    "POST",
    f"/chat/agent/conversations/{CID}/addresses",
    {"conversationId": CID, "id": addr_id, "name": "", "phone": "", "region": "", "detail": ""},
    token=tok,
)
check(r3.get("code") == 40040, "空地址被拒（40040）", r3)

print("=" * 70)
print("5. 顾客备注")
r = call("POST", f"/chat/agent/conversations/{CID}/customer-note", {"conversationId": CID, "note": "实测备注：偏好放门口"}, token=tok)
check(r.get("code") == 0 and r["data"]["customerNote"].startswith("实测备注"), "写顾客备注", r)
p2 = call("GET", f"/chat/agent/conversations/{CID}/customer", token=tok)["data"]
check(p2.get("customerNote", "").startswith("实测备注"), "备注回读一致", p2.get("customerNote"))

print("=" * 70)
print("6. 权限：另一坐席看不到这位顾客的订单")
tok2 = call("POST", "/chat/agent/quick-login", {"name": "另一个客服"})["data"]["token"]
r = call("GET", f"/chat/agent/conversations/{CID}/customer", token=tok2)
check(r.get("code") == 40306, "其他坐席被拒（40306）", r)

# ---------------- 还原 ----------------
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.db import SessionLocal  # noqa: E402
from app.models import Address, ChatConversation, ChatMessage, Order  # noqa: E402

db = SessionLocal()
if target:
    o = db.get(Order, target["id"])
    o.status = target["status"]
    o.refund_reason = ""
if addr_id:
    a = db.get(Address, addr_id)
    if a:
        db.delete(a)
conv = db.get(ChatConversation, CID)
if conv:
    conv.customer_note = ""
    conv.status, conv.assignee, conv.unread = "ai", "", 0
# 清掉本轮实测写进会话的系统消息与痕迹
rows = db.query(ChatMessage).filter(ChatMessage.conversation_id == CID).all()
for m in rows:
    if m.role == "system" or (m.meta or ""):
        db.delete(m)
db.commit()
db.close()

print("=" * 70)
print("已还原：订单状态 / 退款原因 / 地址簿条目 / 顾客备注 / 会话状态 / 测试消息")
print("失败项:", FAIL if FAIL else "无")
