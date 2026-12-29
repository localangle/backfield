"""Ask a model during a persist without keeping half of the persist.

A persist finds out which questions it has for a model only after it wrote a part of its rows. It
must not keep a transaction open while it waits, because that would hold the row locks.

Most persists commit that part and go on after the answer. A persist that replaces the geography
of an article cannot: its first part deletes the old rows, and a run that fails later, or stops,
could not bring them back. Such a persist is done in passes. A pass that has a question without an
answer is rolled back. The model is asked while no transaction is open. Then the persist starts
again from the beginning, and finds the answer. Only a pass that has all its answers is committed.

An answer belongs to the exact text of its question. When another story changed the candidates in
the meantime, the question is a different one, and it is asked again. The passes give their new
rows the same ids, because a question can name a row that the same pass created.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Hashable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Generic, TypeVar

from backfield_db.model_types import repeat_uuids
from sqlmodel import Session

from worker.substrate.canonical.parallel_llm import (
    canonical_adjudication_max_concurrent,
    commit_session_before_session_free_llm,
    run_callables_parallel,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")

#: A persist needs one pass per kind of question (four), and one to save. More passes are needed
#: only when other stories change the candidates while the model answers.
MAX_ROUNDS_OF_QUESTIONS = 10


@dataclass(frozen=True)
class ModelQuestion(Generic[T]):
    #: Everything that the answer depends on: the kind of question, the model, and the text.
    key: tuple[Hashable, ...]
    #: Must not use a session.
    ask: Callable[[], T]
    #: What ``ask`` returns when the model does not answer.
    no_answer: T


class AnswersMissing(Exception):
    """Ends a pass that cannot go on before the model answers these questions."""

    def __init__(self, questions: Sequence[ModelQuestion[Any]]) -> None:
        super().__init__(f"{len(questions)} question(s) for a model have no answer yet")
        self.questions = tuple(questions)


@dataclass
class ModelAnswers:
    """What the passes of one persist share. Keep it when the persist is retried."""

    _by_key: dict[tuple[Hashable, ...], Any] = field(default_factory=dict)
    _row_ids: list[str] = field(default_factory=list)
    _rounds: int = 0

    @contextmanager
    def one_pass(self) -> Iterator[None]:
        token = _answers.set(self)
        try:
            with repeat_uuids(self._row_ids):
                yield
        finally:
            _answers.reset(token)

    def ask(self, questions: Sequence[ModelQuestion[Any]]) -> None:
        """Call this with no transaction open."""
        self._rounds += 1
        answers = run_callables_parallel(
            [question.ask for question in questions],
            max_workers=canonical_adjudication_max_concurrent(),
        )
        self._by_key.update(
            (question.key, answer) for question, answer in zip(questions, answers, strict=True)
        )

    def look_up(self, questions: Sequence[ModelQuestion[T]]) -> list[T]:
        missing = {q.key: q for q in questions if q.key not in self._by_key}
        if missing and self._rounds < MAX_ROUNDS_OF_QUESTIONS:
            raise AnswersMissing(list(missing.values()))
        if missing:
            logger.warning(
                "The questions of a persist still change after %s rounds; "
                "%s question(s) stay without an answer",
                self._rounds,
                len(missing),
            )
        return [self._by_key.get(q.key, q.no_answer) for q in questions]


_answers: ContextVar[ModelAnswers | None] = ContextVar("model_answers", default=None)


def answers_from_model(session: Session, questions: Sequence[ModelQuestion[T]]) -> list[T]:
    """The answers, in the order of the questions. No transaction is open while a model works.

    Inside ``ModelAnswers.one_pass`` nothing is committed. Elsewhere the session is committed
    first, so the caller must lock its rows again.
    """
    answers = _answers.get()
    if answers is not None:
        return answers.look_up(questions)
    commit_session_before_session_free_llm(session)
    return run_callables_parallel(
        [question.ask for question in questions],
        max_workers=canonical_adjudication_max_concurrent(),
    )
