"""Два коротких теста в личном чате Telegram. Хранилище не требуется."""
import asyncio
import json
import logging
import os
import secrets
from collections import OrderedDict
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Annotated, Literal

from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator

Text = Annotated[str, Field(min_length=1, max_length=400)]
LABELS = {
    "correct": "Выбери верный ответ",
    "incorrect": "Выбери неверное утверждение",
    "error": "Найди ошибку",
}
LETTERS = "АБВГ"


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)
    type: Literal["correct", "incorrect", "error"]
    text: Text
    options: list[Text] = Field(min_length=4, max_length=4)
    answer: int = Field(ge=0, le=3)
    why: Text

    @field_validator("options")
    @classmethod
    def unique_options(cls, options):
        if len(set(s.casefold() for s in options)) != 4:
            raise ValueError("Повтор варианта ответа")
        return options


class Quiz(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=40)
    questions: list[Question] = Field(min_length=1, max_length=50)


QUIZZES = TypeAdapter(Annotated[list[Quiz], Field(min_length=1, max_length=20)]).validate_json(
    Path(__file__).with_name("quizzes.json").read_bytes()
)


@dataclass(frozen=True)
class Screen:
    quiz: int | None = None
    index: int = 0
    chosen: int | None = None
    right: int = 0

    def render(self):
        if self.quiz is None:
            rows = [[(f"{q.title} · {len(q.questions)}", Screen(i))]
                    for i, q in enumerate(QUIZZES)]
            return ("📖 Жидкий интеллект · Дэйв Арнольд\n\n"
                    "Выбери тест. После каждого ответа будет короткий разбор.", rows)

        quiz = QUIZZES[self.quiz]
        q = quiz.questions[self.index]
        size = len(quiz.questions)
        title = f"{quiz.title}  ·  {self.index + 1}/{size}"
        menu = [("К тестам", Screen())]
        if self.chosen is None:
            options = "\n\n".join(f"{letter}. {opt}" for letter, opt in zip(LETTERS, q.options))
            text = f"{title}\n{LABELS[q.type]}\n\n{q.text}\n\n{options}"
            buttons = [(letter, replace(self, chosen=i, right=self.right + int(i == q.answer)))
                       for i, letter in enumerate(LETTERS)]
            return text, [buttons, menu]

        verdict = "✅ Верно!" if self.chosen == q.answer else "❌ Есть ошибка"
        text = (f"{title}\n{verdict}  ·  Твой выбор — {LETTERS[self.chosen]}\n\n"
                f"{q.text}\n\n{LABELS[q.type]} → {LETTERS[q.answer]}. {q.options[q.answer]}"
                f"\n\n{q.why}")
        if self.index + 1 == size:
            text += f"\n\nТест завершён. Верных ответов — {self.right} из {size}."
            action = ("Пройти ещё раз", Screen(self.quiz))
        else:
            action = ("Дальше →", replace(self, index=self.index + 1, chosen=None))
        return text, [[action], menu]


def prepare(screen):
    """Каждый экран принимает только нажатия со своей клавиатуры."""
    text, rows = screen.render()
    actions = {}
    keyboard = []
    for row in rows:
        buttons = []
        for label, destination in row:
            key = secrets.token_urlsafe(12)
            actions[key] = destination
            buttons.append(InlineKeyboardButton(text=label, callback_data=key))
        keyboard.append(buttons)
    return text, InlineKeyboardMarkup(inline_keyboard=keyboard), actions


def dispatcher():
    dp = Dispatcher()
    active = OrderedDict()

    @dp.message(F.chat.type == "private", F.text)
    async def start(message: Message):
        text, keyboard, actions = prepare(Screen())
        sent = await message.answer(text, reply_markup=keyboard)
        active[message.chat.id] = (sent.message_id, actions)
        active.move_to_end(message.chat.id)
        if len(active) > 5000:
            active.popitem(last=False)

    @dp.callback_query()
    async def click(query: CallbackQuery):
        message = query.message
        uid = query.from_user.id
        mid, actions = active.get(uid, (None, {}))
        if (not isinstance(message, Message) or message.chat.id != uid
                or message.message_id != mid or query.data not in actions):
            await query.answer("Эта кнопка устарела. Нажми /start для нового теста.")
            return
        try:
            await query.answer()
        except TelegramBadRequest:
            return  # Telegram уже закрыл старый запрос
        text, keyboard, next_actions = prepare(actions[query.data])
        await message.edit_text(text, reply_markup=keyboard)
        active[uid] = (mid, next_actions)
        active.move_to_end(uid)

    return dp


async def run(bot: Bot, dp: Dispatcher):
    if (await bot.get_webhook_info()).url:
        raise SystemExit("Для этого бота активен webhook. Используйте отдельного бота для polling.")
    # Последовательная обработка защищает от двойных нажатий.
    await dp.start_polling(bot, handle_as_tasks=False, close_bot_session=False)


async def main():
    token = os.environ.get("BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("Укажите BOT_TOKEN в окружении.")
    async with Bot(token) as bot:
        await run(bot, dispatcher())


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
