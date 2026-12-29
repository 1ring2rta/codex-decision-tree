"""Play the film's project with scripted replies over the normal decision tool."""

import json
from uuid import uuid4


PERSON = "Split by person"
STOP = "Scripted demo · The map changed. Press Ctrl+D and restart the demo."


def context(items):
    for item in reversed(items):
        if item.get("name") == "decision_context":
            return json.loads(item["output"])
        for part in item.get("content") or ():
            if not isinstance(part, dict):
                continue
            text = part.get("text", "")
            if isinstance(text, str) and text.startswith("<external_decision_context>"):
                return json.loads(text.split(">", 1)[1].split("</", 1)[0])
    return {}


def saved(result, expected):
    return [r["id"] for r in result.get("saved", [])] == list(expected)


class MapTour:
    start = "Scripted UCI HAR demo · Load the project behind the validation score."

    def __init__(self, path, rows, window, person):
        spec = json.loads(path.read_text())
        self.cards = [spec["groups"][row["group"][0]] | row for row in spec["choices"]]
        self.window, self.person = window, person

        def overlap(split):
            folds = {}
            for row in rows:
                folds.setdefault(row["participant"], set()).add(row[split + "_fold"])
            return f"{sum(len(ids) > 1 for ids in folds.values())}/{len(folds)}"

        self.overlap = f"{overlap('window')} → {overlap('person')}"
        walks = [r for r in rows if r["participant"] == "14" and r["actual"] == "1"]

        def predictions(key):
            return "".join("●" if row[key] == row["actual"] else "×" for row in walks)

        first, second = predictions("window_prediction"), predictions(
            "person_prediction"
        )
        before = f"{first.count('●')}/{len(first)}"
        after = f"{second.count('●')}/{len(second)}"
        upstairs = sum(r["person_prediction"] == "2" for r in walks)
        self.walk = (
            f"One person walking. Same {len(walks)} samples.\n\n"
            "~~~\n"
            f"Trained with this person     {before:>5} correct  {first}\n"
            f"Trained without this person  {after:>5} correct  {second}\n"
            "~~~\n\n"
            f"It mistook {upstairs} of {len(walks)} for climbing stairs."
        )
        self.pending = self.steps = None
        self.stage = 0

    def reply(self, request, record):
        """Advance the script only on a matching response or a real graph action."""
        items = request["input"]
        last = items[-1]
        if not any(t.get("name") == "mcp__codex_decisions" for t in request["tools"]):
            return "Scripted demo · Tracking is unavailable. Press Ctrl+D to exit."
        try:
            if self.pending and last.get("call_id") == self.pending:
                self.pending = None
                output = last["output"]
                result = json.loads(
                    output if isinstance(output, str) else output[-1]["text"]
                )
                if "content" in result:
                    result = json.loads(result["content"][0]["text"])
                args = self.steps.send(result)
            elif last.get("role") == "user" and not self.pending:
                self.steps = self.play(items, last["content"][0]["text"].strip())
                args = next(self.steps)
            else:
                return STOP
        except StopIteration as end:
            self.steps = None
            return end.value
        except (KeyError, IndexError, TypeError, ValueError):
            self.pending = self.steps = None
            return STOP
        self.pending = uuid4().hex
        return record(self.pending, **args)

    def play(self, items, prompt):
        if self.stage == 0 and prompt == self.start:
            for offset in range(0, len(self.cards), 32):
                batch = self.cards[offset : offset + 32]
                choices = [
                    {k: v for k, v in card.items() if k != "id"} for card in batch
                ]
                result = yield dict(decisions=choices)
                if not saved(result, (card["id"] for card in batch)):
                    return STOP
            self.stage = 1
            return (
                f"Scripted demo · {len(self.cards)} decisions. D52 reports {self.window} accuracy. "
                "Will it work on a new person?\n\n"
                "Run /decision D01. Choose Enter → Zoom out to see the map. "
                "Then Enter → Edit decision → Split by person. Press Enter to preview and again to apply.\n\n"
                "To start from the report, run /decision D52 and choose "
                "Enter → Edit an input. Type D01, press Enter and choose Split by person."
            )

        event = next(
            (
                json.loads(i["output"])
                for i in reversed(items)
                if i.get("name") == "decision_event"
            ),
            {},
        )
        targets = event.get("review_targets", [])
        joined = sorted(targets) == [42, 52]
        if (
            self.stage == 1
            and prompt == "Edit D01\n" + PERSON
            and event.get("action") == "edit"
        ):
            if (
                event.get("id") != 1
                or event.get("previous") != self.cards[0]["decision"]
                or event.get("review_path") not in (None, 52)
                or (targets and not joined)
            ):
                return STOP
            if event.get("review_path") == 52 or joined:
                # Inspect the live path before acknowledging the edit. Changing
                # D01 alone would invalidate this request's comparison cursor.
                self.affected = event["review_count"] + event["outside_count"]
                return (yield from self.review(context(items), event))
            result = yield dict(
                decisions=[dict(id=1, revision=event["revision"], decision=PERSON)]
            )
            if not saved(result, [1]):
                return STOP
            self.stage = 2
            self.affected = event["review_count"]
            self.receipt = event["review_id"]
            return (
                f"D01 · {event['previous']} → {PERSON}. "
                f"{self.affected} decisions need review. {len(self.cards) - 1 - self.affected} unchanged.\n\n"
                "Run /decision D52. Press Enter → Review this path. Confirm to check just the score."
            )

        if (
            self.stage == 2
            and prompt.startswith("Review D01\n")
            and event.get("action") == "review"
            and event.get("id") == 1
            and event.get("review_id") == self.receipt
            and (event.get("review_path") == 52 or joined)
        ):
            return (yield from self.review(context(items), event))
        return (
            "Scripted demo · Follow the last prompt to edit D01 and review D52. "
            "Press Ctrl+D to exit."
        )

    def review(self, plan, event):
        # Read the original edit from the active selection. Confirm the score
        # only if the live review still matches this example's choices.
        cursor = plan.get("review_cursor")
        pending = {}
        previous = None
        while cursor:
            page = yield dict(decisions=[], review_cursor=cursor)
            for change in page.get("review_changes", []):
                if change["id"] == "D01":
                    previous = change.get("previous_decision")
            for row in page.get("pending", []):
                pending[row["id"]] = row.get("previous_decision")
            cursor = page.get("review_cursor")
        records = []
        after = 0
        while after is not None:
            page = yield dict(
                decisions=[], review_id=event["review_id"], after_id=after
            )
            records.extend(page.get("records", []))
            after = page.get("next_after_id")
        changes = []
        if event["action"] == "edit":
            source = records.pop(0)
            if (
                source["id"] != 1
                or source["revision"] != event["revision"]
                or source["correction"] != PERSON
            ):
                return STOP
            changes.append(dict(id=1, revision=source["revision"], decision=PERSON))
        elif event.get("decision") != PERSON:
            return STOP
        expected = {41, *range(43, 53)}
        joined = bool(event.get("review_targets"))
        if joined:
            expected.add(42)
        if (
            previous != self.cards[0]["decision"]
            or event["review_count"] != len(expected)
            or event["outside_count"] + len(expected) != self.affected
            or {r["id"] for r in records} != expected
            or pending != {f"D{n:02}": self.cards[n - 1]["decision"] for n in expected}
            or any(r["decision"] != pending[f"D{r['id']:02}"] for r in records)
            or any(
                r.get("depends_on") != self.cards[r["id"] - 1]["depends_on"]
                for r in records
            )
        ):
            return STOP
        keep = [
            dict(id=r["id"], revision=r["revision"], review="keep") for r in records
        ]
        changes.extend(keep)
        result = yield dict(decisions=changes)
        if not saved(result, (r["id"] for r in changes)):
            return STOP
        self.stage = 3
        if joined:
            return (
                f"D52 · Validation accuracy   {self.window} → {self.person}\n\n"
                f"D42 · People in multiple folds   {self.overlap}\n\n"
                f"Reviewed {len(keep)} decisions together. Both reports use D41. "
                f"{event['outside_count']} decisions still need review. Press Ctrl+D to exit."
            )
        return (
            f"D52 · {previous} → {PERSON}. Recorded accuracy fell from {self.window} to {self.person}.\n\n"
            f"{self.walk}\n\n"
            f"Kept all {len(keep)} scoring steps. {event['outside_count']} decisions still need review. "
            "Press Ctrl+D to exit."
        )
