import sqlite3
import unittest
from unittest.mock import patch

from microvibe.power import PowerModel
from microvibe.usage import UsagePoller


class UsageTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        with patch("sqlite3.connect", return_value=self.db):
            self.poller = UsagePoller("unused", PowerModel())
        self.db.executescript("""
            CREATE TABLE sessions(id,source,model,session_key,title,last_activity_at,
                last_activity_description,started_at,ended_at,parent_session_id);
            CREATE TABLE session_model_usage(session_id,model,input_tokens,
                output_tokens,cache_read_tokens,reasoning_tokens);
            INSERT INTO sessions VALUES ('old','cli','A',NULL,NULL,90,NULL,90,NULL,NULL);
            INSERT INTO session_model_usage VALUES ('old','A',0,1000,0,0);
        """)
        _, state = self.poller.poll(100)
        self.assertEqual(state["cli", "A"]["kw_marginal"], 0)

    def test_new_session(self):
        self.db.executescript("""
            INSERT INTO sessions VALUES ('new','cli','A',NULL,NULL,101,NULL,101,NULL,NULL);
            INSERT INTO session_model_usage VALUES ('new','A',0,1000,0,0);
        """)
        _, state = self.poller.poll(102)
        self.assertGreater(state["cli", "A"]["kw_marginal"], 0)

    def test_switch_and_idle_grace(self):
        self.db.execute("INSERT INTO session_model_usage VALUES ('old','B',0,1000,0,0)")
        for now in (102, 125):
            _, state = self.poller.poll(now)
            self.assertTrue(state["cli", "B"]["active"])
            self.assertEqual(self.poller.agents[0]["model"], "B")
        self.assertFalse(self.poller.poll(200)[1]["cli", "B"]["active"])

    def test_orphan(self):
        self.db.execute("""INSERT INTO sessions VALUES
            ('child','subagent','A',NULL,NULL,101,NULL,101,NULL,'absent')""")
        self.poller.poll(102)
        self.assertEqual([a["session_id"] for a in self.poller.agents], ["child", "old"])
