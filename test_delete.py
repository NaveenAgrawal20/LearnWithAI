"""Deleting a message or a topic removes what belongs to it, and nothing else."""

from learnwithai import app
from test_study import client, wait  # noqa: F401  (temporary database fixture)


def make_topic(c, title):
    return c.post("/api/topics", json={"title": title}).json()["id"]


def add_turn(c, topic, question, **extra):
    body = {
        "question": question,
        "provider": "manual",
        "source_mode": "web",
        "brief": question,
        "response": "Answer to " + question,
        **extra,
    }
    state = wait(c, c.post(f"/api/topics/{topic}/ask", json=body))
    assert state["state"] == "done", state


def history(c, topic):
    return c.get(f"/api/topics/{topic}").json()["history"]


def save_file(c, topic, turn):
    item = {"name": "Answer.md", "content": "kept", "turn_id": turn}
    assert c.post(f"/api/topics/{topic}/artifacts", json=item).status_code == 200


def test_deleting_a_message_keeps_the_others_and_saved_files(client):
    topic = make_topic(client, "one")
    add_turn(client, topic, "first")
    add_turn(client, topic, "second")
    first = history(client, topic)[0]["id"]
    save_file(client, topic, first)
    assert client.delete(f"/api/turns/{first}").status_code == 200
    data = client.get(f"/api/topics/{topic}").json()
    assert [t["question"] for t in data["history"]] == ["second"]
    assert [(a["name"], a["turn_id"]) for a in data["artifacts"]] == [
        ("Answer.md", None)
    ]
    assert client.delete(f"/api/turns/{first}").status_code != 200


def test_edited_question_takes_the_same_place(client):
    topic = make_topic(client, "edit")
    add_turn(client, topic, "frist")
    add_turn(client, topic, "later")
    old = history(client, topic)[0]["id"]
    add_turn(client, topic, "first", replaces=old)
    turns = history(client, topic)
    assert [t["question"] for t in turns] == ["first", "later"]
    assert turns[0]["id"] == old and turns[0]["answer"] == "Answer to first"


def test_an_edit_cannot_overwrite_another_topic(client):
    one, two = make_topic(client, "a"), make_topic(client, "b")
    add_turn(client, one, "mine")
    add_turn(client, two, "theirs", replaces=history(client, one)[0]["id"])
    assert [t["question"] for t in history(client, one)] == ["mine"]
    assert [t["question"] for t in history(client, two)] == ["theirs"]


def test_deleting_a_topic_removes_only_its_own_data(client):
    gone, kept = make_topic(client, "gone"), make_topic(client, "kept")
    for topic in (gone, kept):
        add_turn(client, topic, "q")
        save_file(client, topic, None)
    assert client.delete(f"/api/topics/{gone}").status_code == 200
    for table in ("turns", "artifacts", "web_sources", "wiki_drafts"):
        assert not app.rows(f"SELECT 1 FROM {table} WHERE topic=?", gone)
    assert not app.rows("SELECT 1 FROM topics WHERE id=?", gone)
    assert len(history(client, kept)) == 1
    assert len(app.rows("SELECT 1 FROM artifacts WHERE topic=?", kept)) == 1
