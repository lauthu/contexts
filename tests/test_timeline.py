import tempfile
import unittest
from html.parser import HTMLParser

from contexts.store import SessionStore
from contexts.timeline import write_timeline


class Markup(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []
        self.ids = []
        self.parts = []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        if "id" in dict(attrs):
            self.ids.append(dict(attrs)["id"])

    def handle_data(self, text):
        self.parts.append(text)


class TimelineTests(unittest.TestCase):
    def test_escaped_foldable_offline_records(self):
        with tempfile.TemporaryDirectory() as root:
            store = SessionStore(root, "c", "s")
            payload = '</details><img src="https://example.com"><script>alert(1)</script>'
            store.append("user.message", {"text": payload})
            store.append("item.completed", {"item": {"type": "plan", "text": "Check the directory", "id": "p"}})
            store.append("assistant.delta", {"text": "Some", "item_id": "a"})
            store.append("item.completed", {"item": {
                "type": "agentMessage", "id": "a", "phase": "final_answer", "text": "Some response"}})
            store.append("session.ended", {"status": "completed"})
            path = write_timeline(store)
            markup = Markup()
            raw = path.read_text()
            markup.feed(raw)
            self.assertIn('<html lang="en">', raw)
            self.assertIn("Session timeline", markup.parts)
            self.assertIn("5 events · 0 items without a completion event", raw)
            self.assertEqual(markup.tags.count("details"), 4)
            self.assertNotIn("script", markup.tags)
            self.assertNotIn("img", markup.tags)
            self.assertIn(payload, markup.parts)
            self.assertIn("Plan", markup.parts)
            self.assertIn("Assistant reply", markup.parts)
            self.assertEqual(raw.count("Some response"), 1)
            self.assertEqual(markup.ids, [f"event-{n}" for n in range(1, 6)])
            self.assertEqual(path.read_bytes(), write_timeline(store).read_bytes())

    def test_interrupted_session(self):
        with tempfile.TemporaryDirectory() as root:
            store = SessionStore(root, "c", "s")
            store.append("item.started", {"item": {"type": "mcpToolCall", "id": "m"}})
            text = write_timeline(store).read_text()
            self.assertIn("No session end event", text)
            self.assertIn("1 event · 1 item without a completion event", text)
