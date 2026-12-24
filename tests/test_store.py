import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from jarvis.store import MAX_STEPS, MAX_TURNS, ChatTurn, Store


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "jarvis.sqlite"


@pytest.fixture
def store(path: Path) -> Iterator[Store]:
    store = Store(path)
    yield store
    store.close()


def _turn(goal: str, answer: str = "Done.") -> ChatTurn:
    return ChatTurn(id=goal, at="2026-12-23T10:00:00Z", goal=goal, text=answer, via="model")


def _is_on_disk(path: Path, text: str) -> bool:
    return any(text.encode() in file.read_bytes() for file in path.parent.iterdir())


def test_notes_are_found_by_their_words(store: Store) -> None:
    car = store.save_note("  The car is parked on level three. ")
    store.save_note("Anna likes green tea.")
    best = store.find_notes("where did I park the car?")[0]
    assert (best["id"], best["body"]) == (car, "The car is parked on level three.")
    assert [note["body"] for note in store.find_notes()] == [
        "Anna likes green tea.",
        "The car is parked on level three.",
    ]
    assert store.find_notes("zebra") == []


def test_the_same_note_is_kept_once(store: Store) -> None:
    assert store.save_note("One fact.") == store.save_note("One fact.")
    assert len(store.find_notes()) == 1


@pytest.mark.parametrize("text", ["", "  \n", "x" * 4097, "\u20ac" * 1400])
def test_notes_that_are_empty_or_too_long_are_refused(store: Store, text: str) -> None:
    with pytest.raises(ValueError, match="under 4 KB"):
        store.save_note(text)


@pytest.mark.parametrize("query", ['"', "a* OR b", "NEAR(", "-", "body:x", "'; DROP", "\x00", "_"])
def test_search_words_are_never_a_query_language(store: Store, query: str) -> None:
    store.save_note("Something else entirely")
    store.find_notes(query)


def test_words_joined_by_a_hyphen_are_found(store: Store) -> None:
    store.save_note("Send every invoice by e-mail to the accountant in the main office")
    assert store.find_notes("e-mail")


def test_a_removed_note_leaves_nothing_behind(store: Store, path: Path) -> None:
    note = store.save_note("Remember the xylophonist")
    store.save_note("Another one")
    assert _is_on_disk(path, "xylophonist")
    assert store.remove_note(note)
    assert not store.remove_note(note)
    assert store.find_notes("xylophonist") == []
    assert not _is_on_disk(path, "xylophon")


def test_a_chat_keeps_its_newest_turns(store: Store) -> None:
    for number in range(MAX_TURNS + 3):
        store.save_turn(_turn(f"request {number}"))
    goals = [turn.goal for turn in store.conversation()]
    assert len(goals) == MAX_TURNS and goals[-1] == f"request {MAX_TURNS + 2}"


def test_chats_can_be_switched(store: Store) -> None:
    store.save_turn(_turn("first"))
    first = store.chat_index()["active"]
    store.new_chat()
    assert store.conversation() == []
    assert [chat["title"] for chat in store.chat_index()["chats"]] == ["Current chat", "first"]
    store.save_turn(_turn("second"))
    store.switch_chat(first)
    assert [turn.goal for turn in store.conversation()] == ["first"]
    index = store.chat_index()
    assert index["active"] == first
    assert [chat["filled"] for chat in index["chats"]] == [True, True]
    with pytest.raises(ValueError, match="no longer exists"):
        store.switch_chat(999)
    assert store.chat_index()["active"] == first


def test_empty_chats_do_not_pile_up(store: Store) -> None:
    for _ in range(5):
        store.new_chat()
    assert len(store.chat_index()["chats"]) == 1
    store.save_turn(_turn("a"))
    assert [turn.goal for turn in store.conversation()] == ["a"]


def test_clearing_a_chat_leaves_the_others(store: Store, path: Path) -> None:
    store.save_turn(_turn("keep"))
    kept = store.chat_index()["active"]
    store.new_chat()
    store.save_turn(_turn("quicksilver"))
    store.clear_chat()
    assert store.conversation() == []
    assert not _is_on_disk(path, "quicksilver")
    store.switch_chat(kept)
    assert [turn.goal for turn in store.conversation()] == ["keep"]


def test_the_activity_list_is_limited_and_newest_first(store: Store) -> None:
    for number in range(MAX_STEPS + 5):
        store.log_step({"step": number})
    assert [step["step"] for step in store.steps(2)] == [MAX_STEPS + 4, MAX_STEPS + 3]
    assert len(store.steps(10_000)) == MAX_STEPS
    store.clear_steps()
    assert store.steps() == []


def test_everything_is_there_after_a_restart(path: Path) -> None:
    store = Store(path)
    store.save_note("A fact")
    store.save_turn(_turn("hello"))
    store.save_place({"x": 10, "pinned": True})
    store.close()
    store = Store(path)
    assert store.find_notes()[0]["body"] == "A fact"
    assert store.conversation() == [_turn("hello")]
    assert store.place() == {"x": 10, "pinned": True}
    store.close()


def test_a_place_that_was_never_saved_is_empty(store: Store) -> None:
    assert store.place() == {}


def test_turns_are_not_lost_when_another_thread_switches(store: Store) -> None:
    problems: list[Exception] = []

    def work(action: str) -> None:
        try:
            for number in range(40):
                if action == "save":
                    store.save_turn(_turn(str(number)))
                else:
                    store.new_chat()
                    store.chat_index()
        except Exception as exc:
            problems.append(exc)

    threads = [threading.Thread(target=work, args=(action,)) for action in ("save", "switch")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert problems == []
    saved = 0
    for chat in store.chat_index()["chats"]:
        store.switch_chat(chat["id"])
        saved += len(store.conversation())
    assert saved == 40


def test_a_failed_change_is_undone(store: Store) -> None:
    with pytest.raises(TypeError):
        store.log_step({"bad": object()})
    store.log_step({"step": 1})
    assert len(store.steps()) == 1


def test_a_note_can_be_changed(store: Store, path: Path) -> None:
    note = store.save_note("The spare key is under the zebra mat")
    store.save_note("Another note")
    assert store.edit_note(note, "The spare key is with Anna")
    assert not store.edit_note(99, "Nothing there")
    with pytest.raises(ValueError, match="says this already"):
        store.edit_note(note, "Another note")
    assert store.find_notes("zebra") == [] and store.find_notes("Anna")[0]["id"] == note
    assert not _is_on_disk(path, "zebra")
    assert [n["body"] for n in store.all_notes()] == ["The spare key is with Anna", "Another note"]
