import sqlite3
import tempfile
import unittest
from contextlib import closing
from email import policy
from email.parser import BytesParser
from pathlib import Path
from unittest.mock import Mock, patch

from bot import flush_outbox, owner_message, run
from telegram_api import Telegram, TelegramError
from vocabulary import handle_message, open_database, parse_entry, status


TERMS = "apple bear cat deer elk fox goat hare ibis jay".split()


class VocabularyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "words.sqlite3"
        self.db = open_database(self.path)
        self.addCleanup(self.db.close)
        self.message_id = 0

    def send(self, text):
        self.message_id += 1
        handle_message(self.db, self.message_id, text)

    def qualify(self, term):
        for _ in range(3):
            self.send(term)

    def test_exact_form_and_validation(self):
        self.assertEqual(parse_entry("  Don’t = не надо "), ("don't", "не надо"))
        for invalid in ("two words", "привет", "hello!", "hello =", "cat = a\tb", "a" * 81):
            with self.subTest(invalid=invalid):
                self.assertIsNone(parse_entry(invalid))
        self.send("Exuberance")
        self.send("exuberated")
        self.send("exuberance")
        self.assertEqual(dict(self.db.execute("SELECT term, hits FROM words")),
                         {"exuberance": 2, "exuberated": 1})

    def test_replay_and_restart(self):
        self.send("Resilient = стойкий")
        with closing(open_database(self.path)) as reopened:
            handle_message(reopened, 1, "resilient")
            handle_message(reopened, 2, "RESILIENT")
        self.message_id = 2
        self.send("resilient")
        self.send("resilient")
        replies = [r[0] for r in self.db.execute("SELECT body FROM outbox ORDER BY id")]
        self.assertEqual(replies, ["«resilient»: 1/3.", "«resilient»: 2/3.",
                                   "«resilient» добавлено в словарь!", "«resilient» уже в словаре."])
        self.assertEqual(self.db.execute("SELECT meaning FROM words").fetchone()[0], "стойкий")

    def test_batches_translation_and_retry(self):
        for term in TERMS[:-1]:
            self.qualify(term)
        self.assertIn("9/10", status(self.db))
        self.assertFalse(self.db.execute("SELECT 1 FROM outbox WHERE filename IS NOT NULL").fetchone())
        self.send("apple = яблоко")
        self.qualify(TERMS[-1])
        api = Mock(spec=Telegram)
        api.send_document.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            flush_outbox(self.db, api, 17)
        args = api.send_document.call_args.args
        self.assertEqual(args[:2], (17, "vocabulary-0001.txt"))
        rows = [line.split("\t") for line in args[2].splitlines()]
        self.assertEqual([term for term, _ in rows], TERMS)
        self.assertEqual(rows[0][1], "яблоко")
        self.assertIn("dictionary.cambridge.org", rows[1][1])
        api.send_document.side_effect = None
        with closing(open_database(self.path)) as reopened:
            flush_outbox(reopened, api, 17)
        self.assertEqual(api.send_document.call_args.args, args)
        self.send("apple")
        for term in TERMS:
            self.qualify(f"new-{term}")
        flush_outbox(self.db, api, 17)
        args = api.send_document.call_args.args
        self.assertEqual(args[1], "vocabulary-0002.txt")
        self.assertTrue(all(line.startswith("new-") for line in args[2].splitlines()))
        self.assertEqual(len(args[2].splitlines()), 10)
        self.assertIn("В словаре: 20", status(self.db))

    def test_polling_routes_only_private_owner_messages(self):
        msg = {"chat": {"id": 17, "type": "private"}, "from": {"id": 17},
               "text": "fern", "message_id": 41}
        group = dict(msg, chat={"id": -4, "type": "group"})
        stranger = dict(msg, chat={"id": 18, "type": "private"}, **{"from": {"id": 18}})
        self.assertIsNone(owner_message({"message": stranger}, 17))
        api = Mock(spec=Telegram)
        api.updates.side_effect = [[{"update_id": 1, "message": group},
                                    {"update_id": 2, "edited_message": msg},
                                    {"update_id": 3, "message": msg}], KeyboardInterrupt]
        with self.assertRaises(KeyboardInterrupt):
            run(api, 17, self.db)
        api.updates.assert_called_with(4)
        api.send_text.assert_called_once_with(17, "«fern»: 1/3.")

    def test_export_and_threshold_roll_back_together(self):
        for term in TERMS[:-1]:
            self.qualify(term)
        self.send("jay")
        self.send("jay")
        with patch("vocabulary.queue_batch", side_effect=sqlite3.OperationalError):
            with self.assertRaises(sqlite3.OperationalError):
                self.send("jay")
        handle_message(self.db, self.message_id, "jay")
        self.assertEqual(self.db.execute(
            "SELECT count(*) FROM outbox WHERE filename IS NOT NULL").fetchone()[0], 1)


class TelegramTests(unittest.TestCase):
    def test_document_upload_format(self):
        api = Telegram("123:example")
        with patch.object(api, "_post") as post:
            api.send_document(17, "vocabulary-0001.txt", "hare\tзаяц\n")
        method, body, content_type = post.call_args.args
        self.assertEqual(method, "sendDocument")
        parsed = BytesParser(policy=policy.default).parsebytes(
            f"Content-Type: {content_type}\r\n\r\n".encode() + body)
        chat, document = list(parsed.iter_parts())
        self.assertEqual(chat.get_content(), "17")
        self.assertEqual(document.get_param("name", header="content-disposition"), "document")
        self.assertEqual(document.get_filename(), "vocabulary-0001.txt")
        self.assertEqual(document.get_payload(decode=True), "hare\tзаяц\n".encode())

    def test_rate_limit(self):
        with patch("telegram_api.http.client.HTTPSConnection") as https:
            reply = https.return_value.getresponse.return_value
            reply.status = 429
            reply.read.return_value = b'{"ok":false,"error_code":429,"parameters":{"retry_after":8}}'
            with self.assertRaises(TelegramError) as error:
                Telegram("123:example").updates(None)
        self.assertEqual(error.exception.retry_after, 8)
        https.return_value.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
