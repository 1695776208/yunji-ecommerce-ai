"""人工坐席系统单测：鉴权令牌 + 会话状态机 + 独占锁。

用 SQLite 内存库跑状态机，不依赖本机 MySQL；并发抢单用两次连续 claim 模拟
「第二个坐席晚一步点接入」，验证条件 UPDATE 只放一个进来。
"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models import Base, ChatConversation, ChatMessage
from app.services import agent_auth, conversation as conv


class TokenTest(unittest.TestCase):
    def setUp(self):
        self.patcher = patch.object(agent_auth.settings, "AGENT_PASSWORD", "secret-123")
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def test_wrong_password_rejected(self):
        with self.assertRaises(agent_auth.AgentAuthError):
            agent_auth.issue_token("wrong")

    def test_roundtrip_with_custom_agent_name(self):
        token = agent_auth.issue_token("secret-123", "小李")
        self.assertEqual(agent_auth.verify_token(token["token"]), "小李")

    def test_tampered_token_rejected(self):
        token = agent_auth.issue_token("secret-123", "小王")["token"]
        head, issued, name, sig = token.split(".")
        bad = f"{head}.{issued}.{name}.{sig[:-2]}00"
        with self.assertRaises(agent_auth.AgentAuthError):
            agent_auth.verify_token(bad)

    def test_password_rotation_invalidates_token(self):
        token = agent_auth.issue_token("secret-123")["token"]
        with patch.object(agent_auth.settings, "AGENT_PASSWORD", "new-secret"):
            with self.assertRaises(agent_auth.AgentAuthError):
                agent_auth.verify_token(token)

    def test_quick_login_issues_valid_token(self):
        with patch.object(agent_auth.settings, "AGENT_QUICK_LOGIN", True):
            token = agent_auth.issue_demo_token("演示客服")
        self.assertEqual(agent_auth.verify_token(token["token"]), "演示客服")

    def test_quick_login_disabled_by_config(self):
        with patch.object(agent_auth.settings, "AGENT_QUICK_LOGIN", False):
            with self.assertRaises(agent_auth.AgentDisabled):
                agent_auth.issue_demo_token("演示客服")

    def test_disabled_when_no_password(self):
        with patch.object(agent_auth.settings, "AGENT_PASSWORD", ""):
            with self.assertRaises(agent_auth.AgentDisabled):
                agent_auth.issue_token("anything")


class ConversationTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _msgs(self, cid):
        return self.db.query(ChatMessage).filter(ChatMessage.conversation_id == cid).order_by(ChatMessage.created_ms).all()

    def test_full_lifecycle(self):
        cid = "mp-client-1"
        conv.ensure(self.db, cid, "client-1")
        self.assertTrue(conv.is_ai_mode(self.db, cid))

        conv.handoff(self.db, cid, "想找真人")
        self.assertFalse(conv.is_ai_mode(self.db, cid))
        self.assertEqual(conv.status_of(self.db, cid), conv.STATUS_WAITING)

        claim = conv.claim(self.db, cid, "客服A")
        self.assertTrue(claim["changed"])
        self.assertEqual(conv.status_of(self.db, cid), conv.STATUS_HUMAN)

        conv.agent_reply(self.db, cid, "客服A", "您好，我帮您查一下")
        row = self.db.get(ChatConversation, cid)
        self.assertEqual(row.last_role, "agent")
        self.assertIn("您好", row.last_message)

        roles = [m.role for m in self._msgs(cid)]
        self.assertIn("system", roles)
        self.assertIn("agent", roles)

        released = conv.release_to_ai(self.db, cid, "客服A", "已解决")
        self.assertTrue(released["changed"])
        self.assertTrue(conv.is_ai_mode(self.db, cid))
        self.assertEqual(self.db.get(ChatConversation, cid).assignee, "")

    def test_second_agent_cannot_claim(self):
        cid = "mp-client-2"
        conv.ensure(self.db, cid)
        conv.handoff(self.db, cid)
        conv.claim(self.db, cid, "客服A")
        with self.assertRaises(conv.ConversationError):
            conv.claim(self.db, cid, "客服B")
        with self.assertRaises(conv.ConversationError):
            conv.agent_reply(self.db, cid, "客服B", "越权回复")
        with self.assertRaises(conv.ConversationError):
            conv.release_to_ai(self.db, cid, "客服B")

    def test_handoff_is_idempotent(self):
        cid = "mp-client-3"
        conv.ensure(self.db, cid)
        first = conv.handoff(self.db, cid)
        second = conv.handoff(self.db, cid)
        self.assertTrue(first["changed"])
        self.assertFalse(second["changed"])
        self.assertEqual(len([m for m in self._msgs(cid) if m.role == "system"]), 1)

    def test_ai_mode_returns_to_ai_only_after_release(self):
        cid = "mp-client-4"
        conv.ensure(self.db, cid)
        conv.handoff(self.db, cid)
        self.assertFalse(conv.is_ai_mode(self.db, cid))
        conv.claim(self.db, cid, "客服A")
        self.assertFalse(conv.is_ai_mode(self.db, cid))
        conv.release_to_ai(self.db, cid, "客服A")
        self.assertTrue(conv.is_ai_mode(self.db, cid))

    def test_unread_and_summary(self):
        conv.ensure(self.db, "c1")
        conv.ensure(self.db, "c2")
        conv.handoff(self.db, "c1")
        rows = conv.list_conversations(self.db, status="waiting")
        self.assertEqual(len(rows), 1)
        s = conv.summary(self.db)
        self.assertEqual(s["counts"]["waiting"], 1)
        self.assertEqual(s["counts"]["ai"], 1)
        self.assertEqual(s["total"], 2)

    def test_close_blocks_reclaim(self):
        cid = "mp-client-5"
        conv.ensure(self.db, cid)
        conv.handoff(self.db, cid)
        conv.claim(self.db, cid, "客服A")
        conv.close(self.db, cid, "客服A")
        self.assertEqual(conv.status_of(self.db, cid), conv.STATUS_CLOSED)
        with self.assertRaises(conv.ConversationError):
            conv.claim(self.db, cid, "客服B")


if __name__ == "__main__":
    unittest.main()
