"""Офлайн-проверка polling через локальную имитацию Telegram Bot API."""
import asyncio
import json
import unittest

from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiohttp import web
from aiohttp.test_utils import TestServer
from pydantic import ValidationError

from bot import dispatcher, QUIZZES, Question, Screen, prepare, run


class QuestionsTest(unittest.TestCase):
    def test_answers(self):
        for i, quiz in enumerate(QUIZZES):
            for j, q in enumerate(quiz.questions):
                text, keyboard, actions = prepare(Screen(i, j))
                self.assertLess(len(text), 4096)
                for k, button in enumerate(keyboard.inline_keyboard[0]):
                    screen = actions[button.callback_data]
                    self.assertEqual(screen.right, int(k == q.answer))
                    feedback = screen.render()[0]
                    self.assertIn(q.why, feedback)
                    self.assertLess(len(feedback), 4096)

    def test_validation(self):
        data = QUIZZES[0].questions[0].model_dump()
        for change in (dict(answer=4), dict(options=["X"] * 4), dict(type="other")):
            with self.assertRaises(ValidationError):
                Question.model_validate(data | change)


class PollingTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.incoming = asyncio.Queue()
        self.outgoing = asyncio.Queue()
        self.offset = 0
        self.webhook = ""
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
        else:
            assert method in ("sendMessage", "editMessageText")
            rows = json.loads(data["reply_markup"])["inline_keyboard"]
            await self.outgoing.put((data["text"], rows))
            result = self.message(int(data["chat_id"])) | {"text": data["text"]}
        return web.json_response({"ok": True, "result": result})

    async def interact(self, button=None, uid=42):
        self.offset += 1
        user = {"id": uid, "first_name": "Guest", "is_bot": False}
        if button is None:
            event = {"message": self.message(uid) | {"from": user, "text": "/start"}}
        else:
            event = {"callback_query": {"id": str(self.offset), "from": user,
                     "message": self.message(uid), "chat_instance": str(uid),
                     "data": button["callback_data"]}}
        await self.incoming.put({"update_id": self.offset, **event})
        return await asyncio.wait_for(self.outgoing.get(), timeout=5)

    async def test_polling(self):
        self.task = asyncio.create_task(run(self.bot, self.dp))
        text, menu = await self.interact()
        self.assertIn("Жидкий интеллект", text)
        _, other = await self.interact(uid=84)
        for i, quiz in enumerate(QUIZZES):
            text, rows = await self.interact(menu[i][0])
            for j, q in enumerate(quiz.questions):
                self.assertIn(q.text, text)
                choice = rows[0][(q.answer + int(j == 0)) % 4]
                text, rows = await self.interact(choice)
                self.assertIn(q.why, text)
                self.assertIn("устарела", (await self.interact(choice))[0])
                if j + 1 < len(quiz.questions):
                    text, rows = await self.interact(rows[0][0])
            n = len(quiz.questions)
            self.assertIn(f"{n - 1} из {n}", text)
            text, rows = await self.interact(rows[0][0])
            self.assertIn(quiz.questions[0].text, text)
            _, menu = await self.interact(rows[-1][0])
        self.assertIn(QUIZZES[0].title, (await self.interact(other[0][0], uid=84))[0])
        self.assertIn("устарела", (await self.interact({"callback_data": "expired"}))[0])

    async def test_webhook_protected(self):
        self.webhook = "https://example.org/hook"
        with self.assertRaisesRegex(SystemExit, "webhook"):
            await run(self.bot, self.dp)


if __name__ == "__main__":
    unittest.main()
