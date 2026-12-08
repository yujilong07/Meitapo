"""Small, task-specific working habits for the local model.

The system prompt and tool list stay stable for prompt-cache reuse. A short note is
derived from each user request instead, so the model gets the right workflow without
loading a large generic skill library on every turn.
"""

from __future__ import annotations

import re


_WORDS = {
    "review": re.compile(r"\b(review|reviewing|audit|critique)\b|рев(['’ʼ]?ю|ью|із|ізія)|аудит|переглянь код", re.I),
    "debug": re.compile(
        r"\b(fix|debug|repair|bug|error|failing|failure|broken|doesn't work|does not work)\b"
        r"|виправ|налагод|помил|збій|не працює|зламал",
        re.I,
    ),
    "change": re.compile(
        r"\b(implement|add|build|create|refactor|change|update|feature)\b"
        r"|додай|реаліз|створ|зроби|перероб|онови|впровад",
        re.I,
    ),
    "analyze": re.compile(
        r"\b(analy[sz]e|explain|how does|how do|why does|why do|what happens)\b"
        r"|проаналіз|поясни|чому|як працює|як шукає|розбери",
        re.I,
    ),
}

_GUIDANCE = {
    "review": (
        "Review mode: lead with actionable findings; give file and line evidence, then impact. "
        "Separate confirmed defects from uncertainty.",
        "Режим рев’ю: спочатку конкретні проблеми з файлами, рядками й доказами, потім вплив. "
        "Відділяй підтверджені дефекти від припущень.",
    ),
    "debug": (
        "Debug mode: trace the reported failure to its cause, make the smallest relevant fix, "
        "then run the closest existing check. State exactly what was verified.",
        "Режим налагодження: знайди причину збою, внеси найменше доречне виправлення й запусти "
        "найближчу наявну перевірку. Точно вкажи, що перевірено.",
    ),
    "change": (
        "Change mode: inspect the relevant code and project rules, implement the requested scope, "
        "then verify it. Keep the final report brief and evidence-based.",
        "Режим змін: переглянь потрібний код і правила проєкту, виконай запитаний обсяг і перевір "
        "результат. У підсумку коротко наведи факти й перевірки.",
    ),
    "analyze": (
        "Analysis mode: trace behavior to the relevant code or source; separate what is observed "
        "from recommendations and uncertainty.",
        "Режим аналізу: простеж поведінку за кодом або джерелами; відділяй факти про поточну "
        "реалізацію від порад і невизначеності.",
    ),
    "answer": (
        "Answer mode: answer directly at the requested level of detail; avoid repetition. Use tools only "
        "when they materially improve accuracy; say when a fact is uncertain.",
        "Режим відповіді: відповідай прямо й з потрібною деталізацією, уникай повторів. Використовуй "
        "інструменти, лише якщо вони помітно підвищать точність; позначай невизначеність.",
    ),
}


def mode(request: str) -> str:
    """The request's kind by its words, the most specific first: review, debug, change,
    analyze, or answer."""
    return next((m for m in ("review", "debug", "change", "analyze") if _WORDS[m].search(request)), "answer")


def guidance(request: str) -> str:
    """Return one concise workflow note, prioritizing the most specific task intent."""
    return _localized(mode(request), request)


def _localized(mode: str, request: str) -> str:
    # Keep guidance in the request's language where we can recognize it. Other
    # languages use English guidance; the normal language reminder still applies.
    ukrainian = bool(
        re.search(r"[ІіЇїЄєҐґ]", request)
        or re.search(r"\b(що|щоб|як|зроби|спробуй|будь ласка)\b", request, re.I)
    )
    return _GUIDANCE[mode][1 if ukrainian else 0]
