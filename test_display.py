import unittest

from microvibe.tui import PrivateDisplay, _outlet_rows


class DisplayTest(unittest.TestCase):
    def test_private_labels_follow_sessions_and_hide_child_text(self):
        def card(sid, children=()):
            return dict(session_id=sid, title="private title", blurb="private text",
                        source="cli", model="model", children=children)

        display = PrivateDisplay()
        child = card("private child")
        parent = card("private parent", [child])
        cards = display.cards([parent])
        self.assertNotIn("private", str(_outlet_rows({}, cards)))
        self.assertEqual(cards[0]["title"], "Agent 1")
        self.assertEqual(display.cards([child])[0]["title"], "Agent 2")
        self.assertEqual(parent["title"], "private title")
