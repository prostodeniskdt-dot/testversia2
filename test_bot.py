"""Офлайн-проверка polling через локальную имитацию Telegram Bot API."""
import asyncio
import json
import unittest
from html import escape
from xml.etree import ElementTree as ET
from unittest.mock import patch

from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiohttp import web
from aiohttp.test_utils import TestServer
from pydantic import ValidationError

from library import BOOKS_PER_PAGE, COLLECTION, Book, find_books
from bot import BookCard, Library, Catalog, TwoStep, grade, LETTERS, Quiz, dispatcher, QUIZZES, Question, Screen, prepare, run


def quiz_answer(q, wrong=False):
    key = (q.answer + int(wrong)) % 4
    if isinstance(q, TwoStep):
        return (q.yes != wrong, key)
    return key


class QuestionsTest(unittest.TestCase):
    def check_html(self, screen):
        text = screen.render()[0]
        root = ET.fromstring(f"<root>{text}</root>")
        self.assertTrue(all(tag.tag in ("root", "i", "b", "blockquote") for tag in root.iter()))
        self.assertLessEqual(len("".join(root.itertext()).encode("utf-16-le")) // 2, 4096)
        if screen.image():
            self.assertTrue(screen.image().is_file())
            self.assertLessEqual(len(text.encode("utf-16-le")) // 2, 1024)
        return text

    def test_catalog_filters(self):
        first = QUIZZES[0]
        second = first.model_copy(update={"section": "A & B"})
        third = first.model_copy(update={"book": "A < B"})
        with patch("bot.QUIZZES", [first, second, third, first]):
            _, sections = Catalog().render()
            self.assertEqual(len(sections), 3)
            self.assertIn("A &amp; B", self.check_html(sections[1][0][1]))
            _, books = sections[0][0][1].render()
            self.assertEqual(len(books), 3)
            self.assertIn("A &lt; B", self.check_html(books[1][0][1]))
            for row, indices in zip(books[:2], [[0, 3], [2]]):
                book = row[0][1]
                _, tests = book.render()
                self.assertEqual([r[0][1] for r in tests[:-1]], [Screen(i) for i in indices])
                for i in indices:
                    self.assertEqual(Screen(i).render()[1][-1][0][1], book)

    def test_books(self):
        for key, book in COLLECTION.books.items():
            caption = self.check_html(BookCard(key))
            for part in (book.title, book.author, book.about, book.useful, book.limits):
                self.assertIn(escape(part), caption)
        for query in ("жидк", "ИНТЕЛЛЕКТ  арнольд", "лед", "Dave", "Liquid intelligence", "Дейв"):
            self.assertIn("liquid_intelligence", find_books(query))
        for query in ("<>&", "Ярмарка тщеславия"):
            self.assertFalse(find_books(query))
        for change in ({"cover": "../bad.jpg"}, {"drive": "https://drive.google.com.example.org/file/d/x"}):
            with self.assertRaises(ValidationError):
                Book.model_validate(book.model_dump() | change)

    def test_published_collection(self):
        self.assertGreaterEqual(len(COLLECTION.books), 120)
        for n in range(1, 124):
            keys = find_books(str(n))
            self.assertEqual(len(keys), 1)
            book = COLLECTION.books[keys[0]]
            links = {button.url for row in prepare(BookCard(keys[0]))[1].inline_keyboard for button in row}
            self.assertIn(book.extra_folders.get(n, book.drive), links)
        self.assertIn("liquid_intelligence", find_books("1"))

    def test_library_pages(self):
        base = COLLECTION.books["liquid_intelligence"]
        items = {str(i): base.model_copy(update={"title": f"Книга {i}", "drive": "https://drive.google.com/file/d/123/view"})
                 for i in range(BOOKS_PER_PAGE + 1)}
        with patch.object(COLLECTION, "books", items):
            first = Library("книга")
            text, rows = first.render()
            self.assertIn("1 из 2", text)
            second = rows[BOOKS_PER_PAGE][0][1]
            text, rows = second.render()
            self.assertIn("2 из 2", text)
            self.assertEqual(rows[1][0][1], first)
            card = rows[0][0][1]
            _, keyboard, actions = prepare(card)
            self.assertEqual(keyboard.inline_keyboard[0][0].url, items[card.key].drive)
            self.assertEqual(list(actions.values()), [second])

    def test_answers(self):
        for i, quiz in enumerate(QUIZZES):
            self.assertEqual(len(quiz.questions), 15)
            answers = tuple(quiz_answer(q) for q in quiz.questions)
            for j, q in enumerate(quiz.questions):
                current = Screen(i, answers[:j])
                self.check_html(current)
                text, keyboard, actions = prepare(current)
                self.assertIn(f"<b>{escape(q.text)}</b>", text)
                if isinstance(q, TwoStep):
                    self.check_two_step(current, q, answers)
                    continue
                for k, button in enumerate(keyboard.inline_keyboard[0]):
                    screen = actions[button.callback_data]
                    self.assertEqual(screen.answers, answers[:j] + (k,))
                    feedback = self.check_html(screen)
                    review = self.check_html(Screen(i, screen.answers + answers[j+1:], "review", j))
                    for response in (feedback, review):
                        self.assertIn(escape(q.why), response)
                        self.assertIn(escape(q.options[k]), response)
                        self.assertIn(escape(q.options[q.answer]), response)
                        if k != q.answer:
                            self.assertIn(escape(q.notes[LETTERS[k]]), response)

    def check_two_step(self, current, q, answers):
        j = len(current.answers)
        first, rows = current.render()
        self.assertEqual([label for label, _ in rows[0]], ["Да", "Нет"])
        self.assertIsNone(current.image())
        self.assertNotIn(q.why, first)
        for decision, (_, step) in zip([True, False], rows[0]):
            text = self.check_html(step)
            self.assertEqual(step.answers, current.answers)
            self.assertIsNone(step.image())
            self.assertIn(escape(q.reason), text)
            self.assertNotIn(q.why, text)
            for mark in ("✅", "🟡", "❌"):
                self.assertNotIn(mark, text)
            self.assertEqual(len(step.render()[1][0]), 4)
            for k, (_, feedback) in enumerate(step.render()[1][0]):
                result = (decision, k)
                self.assertEqual(feedback.answers, current.answers + (result,))
                expected = "❌" if decision != q.yes else "✅" if k == q.answer else "🟡"
                self.assertEqual(grade(q, result), expected)
                done = feedback.answers + answers[j+1:]
                review = Screen(current.quiz, done, "review", j)
                for screen in (review, feedback):
                    self.assertEqual(screen.image().name, q.comic)
                    text = self.check_html(screen)
                    for part in (expected, q.options[k], q.options[q.answer], q.why):
                        self.assertIn(escape(part), text)
                    if k != q.answer:
                        self.assertIn(escape(q.notes[LETTERS[k]]), text)
                summary = Screen(current.quiz, done, "summary", j - j % 5)
                report, buttons = summary.render()
                self.assertTrue(buttons[j % 5][0][0].startswith(expected))
                self.assertIn("15 из 15" if expected == "✅" else "14 из 15", report)
                if expected == "🟡":
                    self.assertIn("обосновании — 1", report)
                    self.assertIn("Ошибки в ответах — 0", report)
                self.assertIsNone(feedback.render()[1][0][0][1].decision)

    def test_distribution(self):
        for quiz in QUIZZES:
            kinds = [q.type for q in quiz.questions]
            self.assertEqual({key:kinds.count(key) for key in set(kinds)},
                             {"correct":8, "incorrect":2, "error":2, "two-step":3})

    def test_summary(self):
        for i, quiz in enumerate(QUIZZES):
            for wrong in (True, False):
                answers = tuple(quiz_answer(q, wrong) for q in quiz.questions)
                screen = Screen(i, answers, "summary")
                for start in range(0, 15, 5):
                    self.check_html(screen)
                    text, rows = screen.render()
                    self.assertIn("0 из 15" if wrong else "15 из 15", text)
                    for index, row in enumerate(rows[:5], start):
                        label, review = row[0]
                        self.assertTrue(label.startswith("❌" if wrong else "✅"))
                        self.assertEqual(review.index, index)
                        self.assertEqual(review.render()[1][-1][0][1], screen)
                    self.assertEqual(rows[-2][0][1], Screen(i))
                    self.assertEqual(rows[-1][0][1], Catalog(quiz.section, quiz.book))
                    if start < 10:
                        screen = rows[5][-1][1]

    def test_escape(self):
        q = QUIZZES[0].questions[0]
        with patch.object(q, "text", "A < B & C > D"):
            self.assertIn("A &lt; B &amp; C &gt; D", self.check_html(Screen(0)))

    def test_validation(self):
        data = QUIZZES[0].questions[0].model_dump()
        with self.assertRaises(ValidationError):
            Quiz.model_validate(QUIZZES[0].model_dump() | {"questions": [data]})
        for change in (dict(photo="../file.jpg"), dict(answer=4), dict(options=["X"] * 4), dict(type="other")):
            with self.assertRaises(ValidationError):
                Question.model_validate(data | change)


class PollingTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.incoming = asyncio.Queue()
        self.outgoing = asyncio.Queue()
        self.offset = 0
        self.webhook = ""
        self.messages = {}
        self.photos = []
        self.reject_photo = False
        self.dp = dispatcher()
        app = web.Application()
        app.router.add_post("/{token}/{method}", self.api)
        self.server = TestServer(app)
        await self.server.start_server()
        api = TelegramAPIServer.from_base(str(self.server.make_url("/")).rstrip("/"))
        self.bot = Bot("123456:offline-test", session=AiohttpSession(api=api))

    async def asyncTearDown(self):
        if hasattr(self, "task"):
            if not self.task.done():
                await self.dp.stop_polling()
            await self.task
        await self.bot.session.close()
        await self.server.close()

    @staticmethod
    def message(uid):
        return {"message_id": 25, "date": 1700000000, "chat": {"id": uid, "type": "private"}}

    async def api(self, request):
        method = request.match_info["method"]
        data = await request.post()
        if method == "getWebhookInfo":
            result = {"url": self.webhook, "has_custom_certificate": False, "pending_update_count": 0}
        elif method == "getMe":
            result = {"id": 123456, "first_name": "Quiz", "username": "quiz_bot", "is_bot": True}
            from aiogram.types import BotFullInfo
            for name, field in BotFullInfo.model_fields.items():
                if field.is_required() and field.annotation is bool:
                    result.setdefault(name, False)
        elif method == "getUpdates":
            update = await self.incoming.get()
            result = [update]
        elif method == "answerCallbackQuery":
            if data.get("text"):
                await self.outgoing.put((data["text"], []))
            result = True
        elif method == "deleteMessage":
            result = True
        else:
            assert method in ("sendMessage", "editMessageText", "sendPhoto")
            assert data["parse_mode"] == "HTML"
            uid = int(data["chat_id"])
            result = self.message(uid)
            if method == "editMessageText":
                assert not self.messages[uid].get("photo")
                result["message_id"] = int(data["message_id"])
            else:
                result["message_id"] += self.offset
            if method == "sendPhoto":
                photo = data[data["photo"].removeprefix("attach://")]
                self.photos.append(photo.filename)
                if self.reject_photo:
                    return web.json_response({"ok": False, "error_code": 400,
                                              "description": "Bad Request: invalid photo"}, status=400)
                result["photo"] = [{"file_id":"x", "file_unique_id":"y", "width":300, "height":200}]
            self.messages[uid] = result
            rows = json.loads(data["reply_markup"])["inline_keyboard"]
            await self.outgoing.put((data.get("caption") or data["text"], rows))
        return web.json_response({"ok": True, "result": result})

    async def interact(self, button=None, uid=42, text="/start"):
        self.offset += 1
        user = {"id": uid, "first_name": "Guest", "is_bot": False}
        if button is None:
            event = {"message": self.message(uid) | {"from": user, "text": text}}
        else:
            event = {"callback_query": {"id": str(self.offset), "from": user,
                     "message": self.messages[uid], "chat_instance": str(uid),
                     "data": button["callback_data"]}}
        await self.incoming.put({"update_id": self.offset, **event})
        return await asyncio.wait_for(self.outgoing.get(), timeout=5)

    async def open_book(self, uid=42, section="Миксология", book="Жидкий интеллект"):
        _, home = await self.interact(uid=uid)
        self.assertEqual([row[0]["text"] for row in home], ["📚 Книги", "📝 Тесты"])
        _, sections = await self.interact(home[1][0], uid=uid)
        section_button = next(row[0] for row in sections if row[0]["text"] == section)
        _, books = await self.interact(section_button, uid=uid)
        book_button = next(row[0] for row in books if row[0]["text"] == book)
        text, menu = await self.interact(book_button, uid=uid)
        self.assertIn(escape(book), text)
        self.assertTrue(all(len(row) == 1 for row in menu))
        titles = [q.title for q in QUIZZES if q.section == section and q.book == book]
        self.assertEqual(len(menu), len(titles) + 1)
        for row, title in zip(menu, titles):
            self.assertIn(title, row[0]["text"])
        return menu

    async def test_catalog_back(self):
        self.task = asyncio.create_task(run(self.bot, self.dp))
        menu = await self.open_book()
        _, books = await self.interact(menu[-1][0])
        self.assertEqual(books[0][0]["text"], "Жидкий интеллект")
        _, sections = await self.interact(books[-1][0])
        self.assertEqual(sections[0][0]["text"], "Миксология")
        self.assertIn("устарела", (await self.interact(menu[0][0]))[0])

    async def test_library(self):
        self.task = asyncio.create_task(run(self.bot, self.dp))
        _, home = await self.interact()
        _, books = await self.interact(home[0][0])
        self.assertEqual(books[-2][0]["url"], COLLECTION.folder)
        text, results = await self.interact(text="Liquid")
        self.assertIn("Liquid", text)
        button = next(row[0] for row in results if row[0]["text"] == "Жидкий интеллект")
        card, rows = await self.interact(button)
        self.assertIn("Дэйв Арнольд", card)
        self.assertEqual(self.photos[-1], "book-1.jpg")
        self.assertEqual(rows[0][0]["url"], COLLECTION.books["liquid_intelligence"].drive or COLLECTION.folder)
        self.assertEqual(rows[-2][0]["copy_text"]["text"], "https://t.me/quiz_bot?start=book_liquid_intelligence")
        _, menu = await self.interact(rows[1][0])
        self.assertIn("Лёд и разбавление", menu[0][0]["text"])
        _, quiz = await self.interact(menu[0][0])
        _, menu = await self.interact(quiz[-1][0])
        again, rows = await self.interact(menu[-1][0])
        self.assertEqual(again, card)
        back, results = await self.interact(rows[-1][0])
        self.assertEqual(back, text)
        _, home = await self.interact(results[-1][0])
        self.assertIn("Тесты", home[1][0]["text"])

    async def test_book_links_and_fallback(self):
        self.reject_photo = True
        self.task = asyncio.create_task(run(self.bot, self.dp))
        text, rows = await self.interact(text="/start book_liquid_intelligence")
        self.assertIn("Жидкий интеллект", text)
        self.assertEqual(self.photos, ["book-1.jpg"])
        self.assertIn("тесты", rows[1][0]["text"])
        text, _ = await self.interact(text="/start book_unknown")
        self.assertIn("Выбери книгу", text)
        text, rows = await self.interact(text="/books <нет & книги>")
        self.assertIn("совпадений нет", text)
        self.assertIn("&lt;нет &amp; книги&gt;", text)
        text, _ = await self.interact(rows[0][0])
        self.assertIn("Выбери книгу", text)
        _, rows = await self.interact(text="/tests")
        self.assertEqual(rows[0][0]["text"], "Миксология")
        text, _ = await self.interact(rows[-1][0])
        self.assertIn("Книги и тесты", text)

    async def test_polling(self):
        self.task = asyncio.create_task(run(self.bot, self.dp))
        other = await self.open_book(uid=84)
        for quiz in QUIZZES:
            menu = await self.open_book(section=quiz.section, book=quiz.book)
            button = next(row[0] for row in menu if row[0]["text"] == f"{quiz.icon}  {quiz.title}")
            text, rows = await self.interact(button)
            for j, q in enumerate(quiz.questions):
                self.assertIn(escape(q.text), text)
                if isinstance(q, TwoStep):
                    before = len(self.photos)
                    initial = rows[0][int(not q.yes)]
                    text, rows = await self.interact(initial)
                    self.assertIn("Шаг 2", text)
                    self.assertEqual(len(self.photos), before)
                    self.assertIn("устарела", (await self.interact(initial))[0])
                choice = rows[0][(q.answer + int(j == 0)) % 4]
                text, rows = await self.interact(choice)
                self.assertIn(escape(q.why), text)
                if isinstance(q, TwoStep):
                    self.assertEqual(self.photos[-1], q.comic)
                    self.assertIn("Оба ответа верны", text)
                self.assertIn("устарела", (await self.interact(choice))[0])
                text, rows = await self.interact(rows[0][0])
            n = len(quiz.questions)
            self.assertIn(f"{n - 1} из {n}", text)
            text, rows = await self.interact(rows[0][0])
            self.assertIn("Твой ответ", text)
            text, rows = await self.interact(rows[0][-1])
            self.assertIn(escape(quiz.questions[1].why), text)
            text, rows = await self.interact(rows[-1][0])
            text, rows = await self.interact(rows[5][-1])
            self.assertIn(quiz.questions[5].topic, rows[0][0]["text"])
            text, rows = await self.interact(rows[-2][0])
            self.assertIn(escape(quiz.questions[0].text), text)
            _, returned = await self.interact(rows[-1][0])
            self.assertEqual([r[0]["text"] for r in returned], [r[0]["text"] for r in menu])
        self.assertIn("ice.jpg", self.photos)
        self.assertIn("pulp.jpg", self.photos)
        self.assertIn(QUIZZES[0].title, (await self.interact(other[0][0], uid=84))[0])
        self.assertIn("устарела", (await self.interact({"callback_data": "expired"}))[0])

    async def test_photo_fallback(self):
        self.reject_photo = True
        self.task = asyncio.create_task(run(self.bot, self.dp))
        menu = await self.open_book()
        _, rows = await self.interact(menu[1][0])
        _, rows = await self.interact(rows[0][0])
        text, rows = await self.interact(rows[0][0])
        self.assertIn("pulp.jpg", self.photos)
        self.assertIn(QUIZZES[1].questions[1].text, text)
        self.assertEqual(len(rows[0]), 4)

    async def test_comic_fallback(self):
        self.reject_photo = True
        self.task = asyncio.create_task(run(self.bot, self.dp))
        menu = await self.open_book()
        _, rows = await self.interact(menu[1][0])
        for _ in range(2):
            _, rows = await self.interact(rows[0][0])
            _, rows = await self.interact(rows[0][0])
        q = QUIZZES[1].questions[2]
        _, rows = await self.interact(rows[0][int(not q.yes)])
        text, rows = await self.interact(rows[0][(q.answer + 1) % 4])
        self.assertIn(q.comic, self.photos)
        self.assertIn("🟡", text)
        self.assertIn(escape(q.why), text)
        self.assertIn("4 из 15", (await self.interact(rows[0][0]))[0])

    async def test_webhook_protected(self):
        self.webhook = "https://example.org/hook"
        with self.assertRaisesRegex(SystemExit, "webhook"):
            await run(self.bot, self.dp)


if __name__ == "__main__":
    unittest.main()
