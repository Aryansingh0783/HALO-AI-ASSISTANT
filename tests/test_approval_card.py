"""The approval card without a screen, and the provider that waits for it."""

import json
import random
from collections.abc import Iterator
from itertools import pairwise
from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtCore import QEvent, QPoint, QRect, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QWidget

from jarvis.safety.approval import (
    ApprovalRequest,
    ApprovalTimeout,
    CardApprovalProvider,
    PendingApproval,
)
from jarvis.safety.policy import RiskTier
from jarvis.ui.approval_card import ARM_MS, ApprovalCard, describe_arguments
from jarvis.ui.theme import visible

REQUEST = ApprovalRequest(
    tool="type_text", description="d", tier=RiskTier.SENSITIVE, args_json='{"text": "<b>hi</b>"}'
)


@pytest.fixture
def card(qt: QApplication) -> Iterator[ApprovalCard]:
    card = ApprovalCard()
    yield card
    card.close()
    qt.processEvents()


def test_only_a_click_after_the_delay_approves(card: ApprovalCard) -> None:
    pending = PendingApproval(REQUEST, 45)
    card.ask(pending)
    QTest.mouseClick(card.approve, Qt.MouseButton.LeftButton)
    assert card.isVisible() and not pending.approved
    card._arm()
    QTest.mouseClick(card.approve, Qt.MouseButton.LeftButton)
    assert pending.approved and not card.isVisible()


def test_cancel_has_the_focus_and_denies(card: ApprovalCard) -> None:
    pending = PendingApproval(REQUEST, 45)
    card.ask(pending)
    assert card.focusWidget() is card.cancel
    QTest.keyClick(card.cancel, Qt.Key.Key_Return)
    assert pending.wait(0) and not pending.approved


def test_early_clicks_restart_the_delay_and_held_keys_do_nothing(card: ApprovalCard) -> None:
    pending = PendingApproval(REQUEST, 45)
    card.ask(pending)
    QTest.qWait(50)
    before = card._arming.remainingTime()
    QTest.mouseClick(card, Qt.MouseButton.LeftButton)
    assert card._arming.remainingTime() > before
    card._arm()
    held = QKeyEvent(
        QEvent.Type.KeyPress, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier, " ", True
    )
    QApplication.sendEvent(card.approve, held)
    QTest.keyRelease(card.approve, Qt.Key.Key_Space)
    assert not pending.wait(0)


@pytest.mark.parametrize("target", ["approve", "cancel"])
def test_enter_never_approves(card: ApprovalCard, target: str) -> None:
    pending = PendingApproval(REQUEST, 45)
    card.ask(pending)
    card._arm()
    button = getattr(card, target)
    button.setFocus()
    QTest.keyClick(button, Qt.Key.Key_Return)
    assert not pending.approved


def test_escape_closing_and_a_newer_question_deny(card: ApprovalCard) -> None:
    pendings = [PendingApproval(REQUEST, 45) for _ in range(3)]
    card.ask(pendings[0])
    card.ask(pendings[1])
    QTest.keyClick(card, Qt.Key.Key_Escape)
    card.ask(pendings[2])
    card.close()
    assert all(pending.wait(0) and not pending.approved for pending in pendings)


def test_an_old_answer_does_not_remove_the_next_card(card: ApprovalCard) -> None:
    old, new = PendingApproval(REQUEST, 45), PendingApproval(REQUEST, 45)
    card.ask(old)
    card.ask(new)
    card.answered(old)
    assert card.isVisible()
    card.answered(new)
    assert not card.isVisible()


def test_the_card_shows_tier_target_text_and_warning(card: ApprovalCard) -> None:
    args = {"window": {"id": 7, "app": "a.exe", "title": "<i>T</i>"}, "text": "x\u202ey" * 60}
    card.ask(
        PendingApproval(
            REQUEST.model_copy(update={"args_json": json.dumps(args), "irreversible": "Gone."}), 45
        )
    )
    assert card.title.text() == "Jarvis wants to: Type text"
    assert card.tier.text() == "Tier 2: sensitive"
    assert card.warning.text() == "Cannot be undone: Gone." and card.warning.isVisible()
    shown = [box.toPlainText() for box in card.findChildren(QPlainTextEdit)]
    assert shown == ["<i>T</i>\na.exe, window 7", "x⟨U+202E⟩y" * 60]
    card.ask(PendingApproval(REQUEST, 45))
    assert not card.warning.isVisible()


@pytest.mark.parametrize("height", [420, 680, 1040])
def test_a_long_request_fits_and_its_fields_do_not_overlap(
    card: ApprovalCard, monkeypatch: pytest.MonkeyPatch, height: int
) -> None:
    screen = SimpleNamespace(availableGeometry=lambda: QRect(0, 0, 1280, height))
    monkeypatch.setattr(QApplication, "primaryScreen", lambda: screen)
    args = {"path": "C:/" + "long folder/" * 30, "new_name": "n" * 200, "roots": ["x" * 60] * 9}
    warned = REQUEST.model_copy(update={"args_json": json.dumps(args), "irreversible": "Gone."})
    card.ask(PendingApproval(warned, 45))
    QApplication.processEvents()
    assert card.height() <= height
    for widget in (card.title, card.tier, card.warning, card.approve, card.cancel):
        assert card.rect().contains(QRect(widget.mapTo(card, QPoint()), widget.size()))
        assert widget.height() >= widget.heightForWidth(widget.width())
    content = card.arguments.parentWidget()
    assert content is not None
    rows = [
        child.geometry()
        for child in content.children()
        if isinstance(child, QWidget) and child.isVisible()
    ]
    assert len(rows) == 6
    assert all(above.bottom() < below.top() for above, below in pairwise(rows))
    assert content.height() >= rows[-1].bottom()
    parts = [w.geometry() for w in (card.description, card._scroll, card.warning, card.approve)]
    assert all(above.bottom() < below.top() for above, below in pairwise(parts))
    if height == 1040:
        assert not card._scroll.verticalScrollBar().isVisible()


def test_no_line_of_a_short_value_is_hidden(card: ApprovalCard) -> None:
    pick = random.Random(4)  # noqa: S311
    for _ in range(60):
        words = ["".join(pick.choices("aimw", k=pick.randint(1, 12))) for _ in range(40)]
        text = " ".join(words)[: pick.randint(1, 180)]
        args = json.dumps({"window": "w", "text": text})
        card.ask(PendingApproval(REQUEST.model_copy(update={"args_json": args}), 45))
        assert [box.verticalScrollBar().maximum() for box in card._boxes] == [0, 0], text


def test_the_delay_is_long_enough_to_read_something() -> None:
    assert ARM_MS >= 1000


def test_nothing_presses_the_button_before_it_is_ready(card: ApprovalCard) -> None:
    pending = PendingApproval(REQUEST, 45)
    card.ask(pending)
    card._approve()
    assert not pending.approved


def test_the_card_leaves_the_focus_to_other_programs(
    card: ApprovalCard, monkeypatch: pytest.MonkeyPatch
) -> None:
    activated: list[bool] = []
    monkeypatch.setattr(card, "activateWindow", lambda: activated.append(True))
    monkeypatch.setattr(QApplication, "activeWindow", lambda: None)
    card.ask(PendingApproval(REQUEST, 45))
    assert card.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating) and activated == []
    monkeypatch.setattr(QApplication, "activeWindow", lambda: card)
    card.ask(PendingApproval(REQUEST, 45))
    assert activated == [True]


@pytest.mark.parametrize("answer", [1, "yes", object()])
def test_only_true_itself_approves(answer: Any) -> None:
    pending = PendingApproval(REQUEST, 45)
    pending.decide(answer)
    assert pending.wait(0) and not pending.approved


@pytest.mark.parametrize(
    "code", [0x34F, 0x115F, 0x1160, 0x180B, 0x200B, 0x202E, 0x2800, 0x3164, 0xFE0F, 0xFFA0, 0xE0101]
)
def test_characters_without_a_shape_are_spelled_out(code: int) -> None:
    assert visible(f"a{chr(code)}é👋") == f"a⟨U+{code:04X}⟩é👋"


def test_arguments_are_shown_exactly() -> None:
    assert describe_arguments('{"text": "a\\u200bb<b>"}') == [("Text", "a⟨U+200B⟩b<b>")]


def test_an_answer_after_the_deadline_does_not_count() -> None:
    pending = PendingApproval(REQUEST, 0)
    pending.decide(True)
    assert not pending.approved


def test_the_provider_times_out_or_stops_without_approval() -> None:
    hidden: list[PendingApproval] = []
    provider = CardApprovalProvider(lambda _: None, hidden.append, lambda: False, timeout=0.05)
    with pytest.raises(ApprovalTimeout):
        provider.request(REQUEST)
    stopped = CardApprovalProvider(lambda p: p.decide(True), hidden.append, lambda: True)
    assert stopped.request(REQUEST) is False
    assert len(hidden) == 2


def test_the_provider_returns_true_only_for_a_yes() -> None:
    for answer in (True, False):
        provider = CardApprovalProvider(
            lambda p, a=answer: p.decide(a),  # type: ignore[misc]
            lambda _: None,
            lambda: False,
        )
        assert provider.request(REQUEST) is answer
