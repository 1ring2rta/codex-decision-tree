"""Read a missing winner at the join, then leave without carrying its scores."""

import json
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, turn
from long_project import compact, decision
from workspace import context, focus_graph, graph, reply


SEED = "Compare four classifiers on validation macro F1."
CHECK = "Report the validation score."
QUESTION = "Which classifier won?"
STALE = "Check the previous read on this path."
MODELS = (
    "logistic regression",
    "a boosted tree",
    "a random forest",
    "a neural network",
)
SCORES = ("0.91", "0.83", "0.74", "0.69")


class Provider(IntentProvider):
    def arguments(self, request):
        last = request["input"][-1]
        if last.get("role") == "user" and last["content"][0]["text"] == QUESTION:
            if not tui.portable:
                return dict(
                    decisions=[],
                    reply_cursor=context(request).get("reply_cursor", "missing"),
                )
        return super().arguments(request)

    def answer(self, request, number):
        text = super().answer(request, number)
        last = request["input"][-1]
        if last.get("role") == "user" and last["content"][0]["text"] == CHECK:
            return f"{text} · Macro F1 is {SCORES[int(number) - 3]}."
        return text


def choose(n):
    node = f"D{n:02}"
    if n <= 4:
        focus_graph("Home", *(["Down"] * (n - 1)))
    else:
        focus_graph("End")
    tui.wait_for("┏◇ " + node)
    tui.choose("Work from here")
    tui.wait_for("Working · " + node)
    return node


def results(request):
    """The consumer sees only the actual model input."""
    packet = context(request)
    scores = {}
    for row in packet.get("prior_replies", ()):
        if "Macro F1 is" in row["text"]:
            (node,) = row["nodes"]
            assert node not in scores
            scores[node] = row["text"].split()[-1].rstrip(".")
    return scores


def run(resume_with):
    inline = "--no-alt-screen" in tui.opts
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    (thread,) = (tui.home / "decisions").iterdir()
    tui.wait_for("Working · D05")
    for n in range(1, 5):
        score_request = turn(CHECK, choose(n))
    started_portable = any(
        item.get("name") == "decision_context" for item in score_request["input"]
    )
    assert started_portable == tui.portable
    choose(5)
    compact()
    tui.check_exit(inline=inline)
    tui.tmux("kill-session", "-t", "test")
    if resume_with:
        tui.switch_installation(resume_with)
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Working · D05")

    index = len(tui.requests)
    tui.send(QUESTION)
    reply(index + (1 if tui.portable else 2), QUESTION, "D05", tool=not tui.portable)
    first = tui.requests[index]
    before = context(first)
    if tui.portable:
        assert "reply_cursor" not in before and "prior_replies" not in before
        cursor = "unavailable"
    else:
        cursor = before["reply_cursor"]
        # The portable adapter cannot attribute the setup turn that created
        # the map. Its absence leaves room for a third score on native resume.
        missing = 1 if started_portable else 2
        assert before["omitted_reply_count"] == missing
        assert len(before["prior_replies"]) == 3
        assert results(first) == {
            f"D{i:02}": s for i, s in enumerate(SCORES, 1) if i > missing
        }
        assert tui.record_result() == dict(
            loaded_reply_count=missing, reply_total=missing
        )
        last = tui.requests[-1]
        after = context(last)
        assert after["choices"] == before["choices"]
        assert "reply_cursor" not in after and "omitted_reply_count" not in after
        scores = results(last)
        assert scores == {f"D{i:02}": s for i, s in enumerate(SCORES, 1)}
        winner = max(scores, key=scores.get)
        choices = {r["id"]: r["decision"] for r in after["choices"]}
        assert choices[winner] == "Evaluate logistic regression"
        for score in SCORES:
            assert json.dumps(last["input"]).count(f"Macro F1 is {score}.") == 1
        # Codex itself can show MCP arguments in inline transcript mode.
        # The preview only shows a count, never the transport cursor.
        graph_area, separator, _ = tui.screen().partition("/decision Graph")
        assert separator and cursor not in graph_area

    choose(4)
    RECORDS[STALE] = dict(decisions=[], reply_cursor=cursor)
    index = len(tui.requests)
    tui.send(STALE)
    reply(index + 2, STALE, "D04", tool=True)
    assert "reply_cursor" in tui.record_result()["error"]
    for request in tui.requests[index:]:
        assert "reply_cursor" not in context(request)
        if not tui.portable:
            assert results(request) == {"D04": "0.69"}
            assert all(
                f"Macro F1 is {score}." not in json.dumps(request["input"])
                for score in SCORES[:3]
            )
    tui.check_exit(inline=inline)
    print(
        "PASS  portable isolation"
        if tui.portable
        else "PASS  four scores at D05, winner from D01, isolated D04, expired cursor"
    )


if __name__ == "__main__":
    resume_with = tui.resume_executable()
    batch = [decision("Evaluate " + title) for title in MODELS]
    batch.append(decision("Compare macro F1", 1, 2, 3, 4))
    with patch.object(tui, "Provider", Provider), patch.dict(
        RECORDS, {SEED: dict(decisions=batch)}
    ):
        tui.run(lambda: run(resume_with))
