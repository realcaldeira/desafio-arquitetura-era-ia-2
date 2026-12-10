import re

from . import config

CPF = re.compile(r"\d{3}\.\d{3}\.\d{3}-\d{2}|\b\d{11}\b")
SALARY_LINE = re.compile(r"^(sal[aá]rio\s*:).*$", re.IGNORECASE | re.MULTILINE)
MONEY = re.compile(r"R\$\s*[0-9][0-9.,]*")


def mask_personal_data(text: str) -> str:
    text = SALARY_LINE.sub(r"\1 [salario-redigido]", text)
    text = CPF.sub("[cpf-redigido]", text)
    return MONEY.sub("[valor-redigido]", text)


def record_question(span, question: str) -> None:
    if config.CAPTURE_CONTENT:
        span.set_attribute("app.question", mask_personal_data(question))


def record_prompt(span, messages: list[dict]) -> None:
    if not config.CAPTURE_CONTENT:
        return
    for index, message in enumerate(messages):
        span.set_attribute(f"gen_ai.prompt.{index}.role", message["role"])
        span.set_attribute(f"gen_ai.prompt.{index}.content", mask_personal_data(message["content"]))


def record_answer(span, answer: str, blocked: bool = False) -> None:
    if config.CAPTURE_CONTENT and not blocked:
        span.set_attribute("app.answer", mask_personal_data(answer))
