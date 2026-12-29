"""Access to historical files follows the selection, even when the text is paged."""

import asyncio
from dataclasses import replace
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from patch_path_test import FileProject, changed, choice
from bridge import encode
from components import Components
from context_pages import cursor_bytes, inline_nodes, projected_bytes, reply_cost
from context_selector import evidence_distances
from mcp import TOOL
from patch_paths import TurnPatches


def groups(packet):
    result = []
    for ref in packet.get("past_patches", ()):
        for nodes in (ref["nodes"], *ref.get("also_patched_by", ())):
            result.append((ref["path"], tuple(nodes)))
    return result


class Locations(FileProject):
    def many(self, names, nodes=(1,), turn="files"):
        self.begin(turn, nodes)
        self.item(start=True)
        self.item(edits=[changed(self.cwd / name) for name in names])
        self.finish()

    def read(self, pages, **args):
        return self.board.record(dict(decisions=[], **args), context_pages=pages)

    def call(self, *changes, **args):
        return asyncio.run(
            self.b.record(self.thread, dict(decisions=list(changes), **args))
        )

    def walk(self, initial, pages, field="patch_cursor"):
        cursor = initial[field]
        seen = set()
        while cursor:
            self.assertNotIn(cursor, seen)
            seen.add(cursor)
            page = self.read(pages, **{field: cursor})
            self.assertEqual(page, self.read(pages, **{field: cursor}))
            raw = json.dumps(page, ensure_ascii=False)
            self.assertLessEqual(
                len(json.dumps(raw, ensure_ascii=False).encode()), 8192
            )
            if field == "patch_cursor":
                self.assertNotIn("choices", page)
                self.assertNotIn("material", page)
                self.assertTrue(groups(page))
                self.assertLessEqual(projected_bytes(page), 8192)
            paths = [r["path"] for r in page.get("past_patches", ())]
            self.assertEqual(len(paths), len(set(paths)))
            yield page
            cursor = page.get(field)

    def all_groups(self, first, pages):
        return groups(first) + [
            group for page in self.walk(first, pages) for group in groups(page)
        ]

    def chain(self, size=48):
        tip = 1
        for n in range(size):
            tip = self.add_choice(
                f"Check #{n}. "
                + "Keep observations for each participant together. " * 4,
                tip,
            )
        return tip

    def selections(self, turn="read"):
        yield self.c.project(turn, 128000)["context"], self.c.native_pages
        yield self.c.read_work()["decision_context"], self.c.work_read.pages

    def test_crowded_path_keeps_the_work_after_compaction(self):
        tip = self.chain(86)
        stars = (tip - 4, tip - 20, tip - 68)
        for n in stars:
            self.board.change(self.board.rows[n], key_override=True)
        owners = (tip - 1, tip)
        names = [f"analysis/participant/diagnostic-{n}.py" for n in range(16)]
        self.begin("edit", owners, project=False)
        self.c.project("edit", 270000, 1)
        self.item(start=True)
        self.item(edits=[changed(self.cwd / name) for name in names])
        answer = "Keep the threshold fixed. " * 14 + "Inspect recall by age."
        self.c.reply = answer
        self.finish()
        self.begin("report", (tip,), project=False)
        before = self.c.project(
            "report", 270000, 1, assistant_turns=["edit"], complete_window=True
        )
        after = self.c.project(
            "report", 270000, 2, assistant_turns=[], complete_window=True
        )
        self.assertFalse(before["recalled"])
        self.assertEqual(after["recalled"], [["edit", answer]])
        packet = after["context"]
        for field in (
            "choices",
            "dependency_groups",
            "omitted_count",
            "decision_cursor",
        ):
            self.assertEqual(before["context"][field], packet[field])
        shown = {row["id"] for row in packet["choices"] if "decision" in row}
        self.assertTrue(shown.issuperset(f"D{n}" for n in (*stars, *owners)))
        schedule = [n for group in packet["dependency_groups"] for n in group]
        self.assertCountEqual(schedule, [r["id"] for r in packet["choices"]])
        sources = tuple(f"D{n}" for n in owners)
        self.assertTrue(groups(packet))
        self.assertLessEqual(
            projected_bytes(packet) + reply_cost("edit", sources, answer), 16384
        )
        pages = self.c.native_pages
        self.assertCountEqual(
            self.all_groups(packet, pages), [(name, sources) for name in names]
        )
        rest = [
            r["id"]
            for p in self.walk(packet, pages, "decision_cursor")
            for r in p["choices"]
        ]
        self.assertCountEqual(
            [*shown, *rest], ["D01", *(f"D{n:02}" for n in range(5, tip + 1))]
        )

    def test_file_ranking_is_shared_by_both_reads_and_skipped_until_needed(self):
        tip = self.chain()
        self.many([f"early-{n}.py" for n in range(20)])
        self.begin("read", (tip,), project=False)
        files = self.board.files
        with (
            patch.object(files, "near_work", wraps=files.near_work) as rank,
            patch.object(files, "groups", wraps=files.groups) as rotate,
        ):
            packet = self.c.project("read", 128000)["context"]
            pages = self.c.native_pages
            rank.assert_not_called()
            rotate.assert_not_called()
            choices = list(self.walk(packet, pages, "decision_cursor"))
            self.assertTrue(groups(choices[0]))
            locations = list(self.walk(packet, pages))
            self.assertGreater(len(locations), 1)
            self.assertEqual(groups(choices[0])[0], groups(locations[0])[0])
            rank.assert_called_once()

    def test_search_narrows_before_ranking_and_keeps_each_scope(self):
        self.many(["eval/评估[v1].py", "eval/report.py", "Eval/other.py"], (1,), "eval")
        self.save("eval/report.py", "same", (2,))
        self.save("eval/joint.py", "both", (2, 1))
        self.save("eval/private.py", "elsewhere", (2, 3))
        self.many([f"archive/{n}.py" for n in range(38)], (2,), "other")
        self.begin("read", (2,), project=False)
        self.enterContext(patch("patch_paths.MAX_PATHS", 0))
        for first, pages in self.selections():
            cursor = first["patch_cursor"]

            def find(text):
                return self.read(
                    pages, patch_cursor=dict(cursor=cursor, match_path=text)
                )

            files = self.board.files
            with patch.object(files, "near_work", wraps=files.near_work) as rank:
                self.assertEqual(
                    groups(find("评估[v1]")), [("eval/评估[v1].py", ("D01",))]
                )
                self.assertEqual(
                    find("private"), dict(patch_group_total=0, past_patches=[])
                )
                hit = find("eval/")
                self.assertEqual(hit["patch_group_total"], 4)
                self.assertCountEqual(
                    groups(hit),
                    [
                        ("eval/评估[v1].py", ("D01",)),
                        ("eval/report.py", ("D01",)),
                        ("eval/report.py", ("D02",)),
                        ("eval/joint.py", ("D02", "D01")),
                    ],
                )
                self.assertTrue(
                    all(len(call.args[0]) <= 4 for call in rank.call_args_list)
                )
            all_refs = self.all_groups(first, pages)
            self.assertEqual(len(all_refs), 43)
            self.assertEqual(hit, find("eval/"))
            self.assertNotIn("D03", str(all_refs))

    def test_matching_pages_are_independent_bounded_and_expire_with_the_source(self):
        self.many([f"fold/scores/{n}.py" for n in range(38)])
        self.begin("read")
        first, pages = next(self.selections())
        cursor = first["patch_cursor"]

        def find(value, start=cursor):
            return self.read(pages, patch_cursor=dict(cursor=start, match_path=value))

        unfiltered = self.read(pages, patch_cursor=cursor)
        filtered = find("scores")
        self.assertEqual(find("scores"), filtered)
        self.assertNotEqual(filtered["patch_cursor"], unfiltered["patch_cursor"])
        for bad in ["", " ", 7, None, "\n", "x" * 257, {"match_path": "old"}]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                find(bad)
        for wrong in (unfiltered["patch_cursor"], filtered["patch_cursor"]):
            with self.assertRaises(ValueError):
                find("fold", wrong)
        for bad in [
            {"cursor": cursor},
            {"cursor": cursor, "match_path": "fold", "review_id": 1},
            {"cursor": {}, "match_path": "ok"},
        ]:
            with self.assertRaises(ValueError):
                self.read(pages, patch_cursor=bad)
        self.assertEqual(
            groups(filtered)
            + [x for p in self.walk(filtered, pages) for x in groups(p)],
            [x for p in self.walk(first, pages) for x in groups(p)],
        )
        for text in ["fold", "scores/", "old/sco", ".py", "re"]:
            latest = find(text)
        with self.assertRaises(ValueError):
            self.read(pages, patch_cursor=filtered["patch_cursor"])
        self.assertEqual(unfiltered, self.read(pages, patch_cursor=cursor))
        self.patch_file("move", "fold/scores/2.py", movePath="new.py")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.read(pages, patch_cursor=latest["patch_cursor"])
        with self.assertRaisesRegex(ValueError, "changed"):
            find("no match")

    def test_only_work_or_a_joint_patch_with_immediate_inputs_can_claim_room(self):
        tip = self.chain(86)
        names = [f"diagnostics/participant/step-{n}.py" for n in range(18)]
        self.many(names, (tip, 3), "outside")
        self.many(names, (tip, 1), "distant")
        self.many(names, (tip - 1,), "parent")
        self.begin("read", (tip,), project=False)
        files = self.board.files
        with patch.object(files, "work_bytes", wraps=files.work_bytes) as price:
            packet = self.c.project("read", 270000)["context"]
            price.assert_called_once()
        with patch.object(files, "work_bytes", return_value=0):
            original = self.c.project("read", 270000, 2)["context"]
        self.assertEqual(packet["choices"], original["choices"])
        self.assertNotIn(3, inline_nodes(packet))
        self.assertNotIn("D03", str(self.all_groups(packet, self.c.native_pages)))

    def test_one_small_file_cannot_displace_a_long_decision(self):
        tip = self.chain(86)
        self.save("score.py", nodes=(tip,))
        files = self.board.files
        self.assertEqual(files.work_bytes({tip}, [tip], {"score.py"}, 1024), 0)
        self.assertEqual(files.work_bytes({tip}, [tip], (), 24), 0)
        self.begin("read", (tip,), project=False)
        first = self.c.project("read", 270000)["context"]
        with patch.object(files, "work_bytes", return_value=0):
            original = self.c.project("read", 270000, 2)["context"]
        self.assertEqual(first["choices"], original["choices"])

    def test_keep_the_working_file_without_changing_the_decision_or_reply_budget(self):
        tip = self.chain(56)
        self.board.change(self.board.rows[1], key_override=True)
        rule = "Count incomplete folds."
        self.board.record(
            dict(decisions=[], intents=[dict(quote=rule, project=True)]),
            texts=(rule,),
            turn="rule",
        )
        self.begin("edit", (tip,))
        path = "runs/validation/rolling-mean-report.py"
        self.patch_file("score", path)
        self.c.reply = "Confirm the denominator."
        self.finish()
        self.begin("read", (tip,), project=False)

        def regular(data, room, selection, **options):
            self.board.files.attach(data, room)

        saw_cursor = False
        for window in (32000, 96000, 128000, 258400):
            with patch.object(self.c, "attach_files", regular):
                old, _ = self.c.portable_selection((tip,), window=window)
                history = self.c.request_history(2)
                prior = self.c.plan((tip,), window, history, parts=self.c.parts)
            current, pages = self.c.portable_selection((tip,), window=window)
            plan = self.c.plan((tip,), window, history, parts=self.c.parts)
            self.assertEqual(plan.recalled, prior.recalled)
            self.assertEqual(plan.reply_nodes, prior.reply_nodes)
            self.assertFalse(any(page.field == "patch_cursor" for page in pages))
            saw_cursor |= "patch_cursor" in old
            for before, after in ((old, current), (prior.context, plan.context)):
                for field in ("work", "choices", "dependency_groups", "user_intent"):
                    self.assertEqual(after[field], before[field])
                self.assertEqual(after["user_intent"][0]["quote"], rule)
            self.assertEqual(groups(current), [(path, (f"D{tip}",))])
            self.assertNotIn("patch_cursor", current)
            self.assertLessEqual(projected_bytes(current), min(16384, window // 12))
        self.assertTrue(saw_cursor)

    def test_partial_file_history_cannot_spend_the_cursor(self):
        self.save("input.py")
        self.save("score.py", "score", (2,))
        self.save("private.py", "private", (2, 3))
        self.board.refresh()
        selection, data, _ = self.c.context((2,), 32000)
        data["choices"] = [r for r in data["choices"] if r["id"] == "D02"]
        # D01 is eligible but on a later decision page. The current file
        # alone could fit in the reserved space, leaving no cursor for D01.
        self.c.attach_files(data, 0, selection)
        self.assertNotIn("past_patches", data)
        self.c.patches.replaced.add("input.py")
        hidden = data.copy()
        self.c.attach_files(hidden, 0, selection)
        self.assertEqual(groups(hidden), [("score.py", ("D02",))])
        self.c.patches.replaced.clear()
        self.c.attach_files(data, 0, selection)
        self.assertNotIn("past_patches", data)
        # Pending inputs have a separate review receipt. Neither this file
        # nor a joint file with a sibling can ride along with active work.
        review = data.copy()
        self.c.attach_files(review, 0, replace(selection, review=frozenset({1})))
        self.assertEqual(groups(review), [("score.py", ("D02",))])
        review = dict(choices=[*data["choices"], dict(id="D01", status="review")])
        self.c.attach_files(review, 1024, replace(selection, review=frozenset({1})))
        self.assertEqual(groups(review), [("score.py", ("D02",))])
        self.c.attach_files(data, 0, selection)
        self.assertNotIn("past_patches", data)

    def test_all_shared_owners_must_fit_before_the_cursor_can_be_removed(self):
        path = 'reports/<β>"summary.py'
        for key, owners in enumerate(((1,), (1, 2), (2,), (2, 3))):
            self.save(path, f"file-{key}", owners)
        self.board.refresh()
        selection, packet, _ = self.c.context((2,), 32000)
        files = self.board.files
        full = packet.copy()
        files.attach(full, 1024)
        self.assertCountEqual(
            groups(full), [(path, ("D01",)), (path, ("D02",)), (path, ("D01", "D02"))]
        )
        cost = projected_bytes(dict(past_patches=full["past_patches"]))
        reserve = cursor_bytes("patch_cursor")
        for room in range(cost + 1):
            current, expected = packet.copy(), packet.copy()
            self.c.attach_files(
                current, room, selection, page_replies=True, replies=["kept"]
            )
            files.attach(expected, room)
            if room + reserve < cost:
                self.assertEqual(current, expected)
                self.assertTrue(files.has_active(selection, (), beyond=current))
            else:
                self.assertEqual(current, full)
                self.assertFalse(files.has_active(selection, (), beyond=current))

    def test_replaced_file_index_is_rejected_before_deferred_ranking(self):
        self.many([f"score-{i}.py" for i in range(30)])
        self.begin("read", (1,))
        first = self.c.project("read", 128000)["context"]
        pages = self.c.native_pages
        files = self.board.files
        files.invalidate()
        with patch.object(files, "near_work", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "changed"):
                self.read(pages, patch_cursor=first["patch_cursor"])

    def test_choice_page_and_independent_lookup_both_recover_a_prerequisite(self):
        self.save("folds.py")
        self.save("unrelated.py", "other", (3,))
        tip = self.chain(80)
        self.save("joint.py", "together", (tip, 1))
        self.save("private.py", "unselected", (tip, 3))
        self.begin("read", (tip,))
        expected = [("folds.py", ("D01",)), ("joint.py", (f"D{tip}", "D01"))]
        for first, pages in self.selections():
            self.assertEqual(groups(first), [])
            self.assertNotIn("folds.py", str(first))
            self.assertCountEqual(self.all_groups(first, pages), expected)
            choices = list(self.walk(first, pages, "decision_cursor"))
            self.assertGreater(len(choices), 1)
            self.assertEqual(choices[0]["choices"][0]["id"], "D01")
            self.assertCountEqual(groups(choices[0]), expected)
            self.assertFalse(any(groups(p) for p in choices[1:]))
            self.assertNotIn("D03", str(choices))
        self.assertEqual(self.c.work, (tip,))

    def test_names_alone_can_overflow_with_no_missing_decisions(self):
        self.assertIn("patch_cursor", TOOL["inputSchema"]["properties"])
        names = [f"dir/{n}-" + '<>β"\\' * 36 + ".py" for n in range(48)]
        self.many(names)
        self.begin("read")
        for first, pages in self.selections():
            self.assertNotIn("decision_cursor", first)
            self.assertCountEqual(
                self.all_groups(first, pages), [(path, ("D01",)) for path in names]
            )
        tiny = self.c.project("read", 8192)["context"]
        self.assertLessEqual(projected_bytes(tiny), 1024)
        self.assertCountEqual(
            self.all_groups(tiny, self.c.native_pages),
            [(path, ("D01",)) for path in names],
        )

    def test_file_and_reply_cursors_share_one_walk_only_on_overflow(self):
        self.save("split.py")
        with patch("compose.evidence_distances", wraps=evidence_distances) as measure:
            self.begin("small", (2,))
            first = self.c.project("small", 128000)["context"]
            self.assertEqual(groups(first), [("split.py", ("D01",))])
            self.assertNotIn("patch_cursor", first)
            self.finish()
            measure.assert_not_called()
        self.many([f"fold-{i}.py" for i in range(28)], (2,))
        for i in range(6):
            turn = f"score-{i}"
            self.begin(turn, (2,), project=False)
            self.c.project(turn, 128000, 1)
            self.c.reply = f"Fold {i}"
            self.finish()
        with patch("compose.evidence_distances", wraps=evidence_distances) as measure:
            self.begin("read", (2,), project=False)
            first = self.c.project("read", 128000, 2)["context"]
            self.assertEqual(len(self.all_groups(first, self.c.native_pages)), 29)
            self.c.read_replies(dict(decisions=[], reply_cursor=first["reply_cursor"]))
            self.c.project("read", 128000, 2)
            measure.assert_called_once()

    def test_page_rotates_across_work_then_direct_inputs_without_splitting_sources(
        self,
    ):
        tip = self.chain(60)
        self.many([f"step-{i}.py" for i in range(7)], (tip,), "busy")
        self.save("joint.py", "joined", (1, tip))
        self.save("audit.py", "audit", (3,))
        self.save("direct.py", "direct", (tip - 1,))
        self.save("shared.py", "here", (tip,))
        self.many(["shared.py", "early.py"], (1,), "old")
        self.save("hidden.py", "hidden", (tip, 2))
        self.begin("read", (tip, 3), project=False)
        owner = f"D{tip}"
        expected = [
            ("shared.py", (owner,)),
            ("audit.py", ("D03",)),
            ("joint.py", ("D01", owner)),
        ]
        expected.extend((f"step-{i}.py", (owner,)) for i in reversed(range(7)))
        expected.extend([("direct.py", (f"D{tip-1}",)), ("early.py", ("D01",))])
        # Make the two window sizes start with the same remaining paths.
        self.enterContext(patch("patch_paths.MAX_PATHS", 0))
        for first, pages in self.selections():
            self.assertEqual(groups(first), [])
            (page,) = list(self.walk(first, pages))
            self.assertEqual(
                [(r["path"], tuple(r["nodes"])) for r in page["past_patches"]],
                expected,
            )
            self.assertCountEqual(groups(page), [*expected, ("shared.py", ("D01",))])
            self.assertNotIn("hidden.py", str(page))

    def test_split_groups_for_one_file_remain_whole_and_in_scope(self):
        # One name with more sources than can fit on a file page.
        name = "joint.py"
        expected = []
        with self.board.write() as db:
            for n in range(5, 406):
                self.board.append(
                    db,
                    dict(self.board.rows[1], id=n, value=choice(f"Split {n}", n - 1)),
                )
                patches = TurnPatches()
                patches.begin(dict(id="edit", status="inProgress"), (n, 1, 3))
                patches.complete(
                    self.cwd,
                    dict(id="edit", status="completed", changes=[changed(name)]),
                )
                patches.store(db, f"group{n}", self.board.files.workspace)
                expected.append((name, (f"D{n:02}", "D01", "D03")))
        self.save(name, "single", (1,))
        expected.append((name, ("D01",)))
        self.save("chart.py", "chart", (1, 404))
        expected.append(("chart.py", ("D01", "D404")))
        self.begin("read", (405,))
        for first, pages in self.selections():
            results = list(self.walk(first, pages))
            self.assertGreater(len(results), 1)
            self.assertIn(("chart.py", ("D01", "D404")), groups(results[0]))
            self.assertIn((name, ("D405", "D01", "D03")), groups(results[0]))
            self.assertCountEqual(self.all_groups(first, pages), expected)
        self.steer(2)
        other = self.c.project("read", 128000)["context"]
        self.assertEqual(groups(other), [(name, ("D01",))])
        self.assertNotIn("patch_cursor", other)

    def test_material_page_and_lookup_only_offer_explicit_notes(self):
        parts = self.c.parts
        note = parts.add(1, self.board.rows[1], "Δ" * 1200)
        other = parts.add(1, self.board.rows[1], "Private")
        self.save("notes.py", "notes", (note,))
        self.save("group.py", "pair", (1, note))
        self.save("sibling.py", "side", (other,))
        self.save("secret.py", "shared", (other, note))
        self.begin("read", (note,))
        first = self.c.project("read", 8192)["context"]
        pages = self.c.native_pages
        expected = [("notes.py", ("C01",)), ("group.py", ("D01", "C01"))]
        self.assertNotIn("material", first)
        self.assertCountEqual(self.all_groups(first, pages), expected)
        (text,) = self.walk(first, pages, "material_cursor")
        self.assertCountEqual(groups(text), expected)
        parts.add(3, self.board.rows[3], "Unrelated")
        self.assertCountEqual(self.all_groups(first, pages), expected)
        # A concurrent revision of a selected note invalidates file lookups too.
        writer = Components(self.board)
        writer.refresh()
        writer.finish(note, "interrupted", "changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.read(pages, patch_cursor=first["patch_cursor"])
        with self.assertRaisesRegex(ValueError, "changed"):
            self.read(
                pages,
                patch_cursor=dict(cursor=first["patch_cursor"], match_path="missing"),
            )
        parents, _ = self.c.portable_selection((1,))
        self.assertNotIn("patch_cursor", parents)
        self.assertFalse(groups(parents))

    def test_pending_groups_require_the_review_even_for_a_shared_file(self):
        self.save("valid.py", "split", (1,))
        self.save("valid.py", "combined", (1, 2))
        self.save("old.py", "old", (2,))
        self.save("hidden.py", "outside", (2, 3))
        self.board.correct(self.board.rows[1], "By person")
        self.begin("read", (2,))
        for first, pages in self.selections():
            self.assertEqual(groups(first), [("valid.py", ("D01",))])
            self.assertNotIn("patch_cursor", first)
            (pending,) = self.walk(first, pages, "review_cursor")
            expected = [("valid.py", ("D01", "D02")), ("old.py", ("D02",))]
            self.assertCountEqual(groups(pending), expected)
            match = dict(cursor=pending["patch_cursor"], match_path="valid")
            hit = self.read(pages, patch_cursor=match)
            self.assertTrue(hit["review_only"])
            self.assertEqual(groups(hit), expected[:1])
            self.assertNotIn("D03", str(pending))
            (review,) = self.walk(pending, pages)
            self.assertTrue(review["review_only"])
            self.assertCountEqual(groups(review), expected)

    def test_live_name_replacement_expires_file_cursor_before_next_projection(self):
        self.many([f"src/{n}.py" for n in range(24)])
        self.begin("read")
        first = self.c.project("read", 128000)["context"]
        token = first["patch_cursor"]
        stale = self.c.native_pages
        name = groups(self.read(stale, patch_cursor=token))[0][0]
        self.patch_file("remove", name, "delete")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.read(stale, patch_cursor=token)
        for data, pages in self.selections():
            self.assertNotEqual(data["patch_cursor"], token)
            self.assertNotIn(name, [p for p, _ in self.all_groups(data, pages)])

    def test_large_correction_keeps_the_whole_review_in_its_own_scope(self):
        self.b.tracking = True
        last = self.chain()
        self.save("implementation.py", "source", (1,))
        self.save("cross.py", "outside", (last, 3))
        self.save("end.py", "last", (last,))
        self.save("both.py", "span", (2, last))
        names = [f"report/{i}.py" for i in range(17)]
        self.many(names, (2,))
        self.b.correct(self.board.rows[1], "Use one fold per person")
        req = json.loads(self.b.writer.write.call_args.args[0])
        extra = req["params"]["additionalContext"]
        event = json.loads(extra["decision_event"]["value"])
        self.assertGreater(event["review_count"], len(event["review"]))
        self.assertNotIn(last, [r["id"] for r in event["review"]])
        data = json.loads(extra["decision_continuity"]["value"])
        self.assertLessEqual(projected_bytes(data), 4096)
        self.assertNotIn("end.py", str(data))
        self.b.server(encode(dict(id=req["id"], result=dict(turn=dict(id="edit")))))
        self.notify("turn/started", turn=dict(id="edit"))
        self.notify(
            "item/completed",
            turnId="edit",
            item=dict(type="userMessage", content=req["params"]["input"]),
        )
        context = self.c.project("edit", 128000)["context"]
        self.assertEqual(groups(context), [("implementation.py", ("D01",))])
        self.assertNotIn("patch_cursor", context)
        found = groups(data)
        while token := data.get("patch_cursor"):
            args = dict(decisions=[], patch_cursor=token)
            data = asyncio.run(self.b.record(self.thread, args))
            self.assertTrue(data["review_only"])
            found.extend(groups(data))
        self.assertCountEqual(
            found,
            [
                ("end.py", (f"D{last}",)),
                ("both.py", ("D02", f"D{last}")),
                *((p, ("D02",)) for p in names),
            ],
        )
        self.assertEqual(self.c.focus, (1,))

    def test_each_chat_review_has_its_own_files_outside_the_working_selection(self):
        self.b.tracking = True
        tip = self.add_choice("Keep working on the device driver")
        for i, (scope, path) in enumerate(
            [
                ((1,), "shared.py"),
                ((3,), "shared.py"),
                ((2,), "metric.py"),
                ((4,), "compare.py"),
                ((1, 2), "train.py"),
                ((3, 4), "export.py"),
                ((2, 4), "both.py"),
                ((tip, 2), "driver_metric.py"),
                ((tip,), "driver.py"),
            ]
        ):
            self.save(path, f"patch{i}", scope)
        self.begin("chat", (tip,))
        first, second = self.call(
            dict(choice("Split by person"), id=1, revision=1),
            dict(choice("Export a summary"), id=3, revision=1),
        )["reviews"]
        self.assertEqual([first["id"], second["id"]], [1, 3])
        self.assertNotIn("patch_cursor", self.call(after_id=0))
        self.assertNotIn("patch_cursor", self.call(review_id=999999))
        a, b = first["review_id"], second["review_id"]
        x = self.call(review_id=a, after_id=0)["patch_cursor"]
        y = self.call(review_id=b)["patch_cursor"]
        self.assertNotEqual(x, y)
        self.assertEqual(x, self.call(review_id=a)["patch_cursor"])
        for context, _ in self.selections("chat"):
            self.assertEqual(groups(context), [("driver.py", (f"D{tip:02}",))])
            self.assertNotIn("patch_cursor", context)
            self.assertNotIn("review_cursor", context)
        for token, receipt, wanted in [
            (
                x,
                a,
                [
                    ("shared.py", ("D01",)),
                    ("metric.py", ("D02",)),
                    ("train.py", ("D01", "D02")),
                ],
            ),
            (
                y,
                b,
                [
                    ("shared.py", ("D03",)),
                    ("compare.py", ("D04",)),
                    ("export.py", ("D03", "D04")),
                ],
            ),
        ]:
            data = self.call(patch_cursor=token)
            self.assertTrue(data["review_only"])
            self.assertEqual(data["review_id"], receipt)
            self.assertCountEqual(groups(data), wanted)
            self.assertNotIn("work_cursor", data)
        self.assertEqual(self.c.work, (tip,))
        self.assertEqual(self.c.focus, (tip,))
        with self.assertRaises(ValueError):
            self.call(review_id=b, patch_cursor=x)
        self.steer(1)
        with self.assertRaises(ValueError):
            self.call(patch_cursor=x)
        self.assertNotIn("patch_cursor", self.call(review_id=a))
        self.finish()
        self.begin("later", (tip,))
        self.assertEqual(self.call(review_id=b)["total"], 1)
        self.assertNotIn("patch_cursor", self.call(review_id=b))
        with self.assertRaises(ValueError):
            self.call(patch_cursor=y)

    def test_chat_pages_follow_only_still_pending_files_and_live_names(self):
        self.b.tracking = True
        self.save("split.py")
        self.save("score.py", "score", (2,))
        self.save("compare.py", "compare", (4,))
        self.save("joint.py", "both", (1, 2, 4))
        self.begin("chat", (3,))
        edit = dict(choice("Split by person"), id=1, revision=1)
        receipt = self.call(edit)["reviews"][0]["review_id"]
        token = self.call(review_id=receipt)["patch_cursor"]
        self.assertEqual(len(groups(self.call(patch_cursor=token))), 4)
        self.call(dict(id=2, revision=2, review="keep"), review_id=receipt)
        with self.assertRaises(ValueError):
            self.call(patch_cursor=token)
        current = self.call(review_id=receipt)["patch_cursor"]
        self.assertCountEqual(
            groups(self.call(patch_cursor=current)),
            [("split.py", ("D01",)), ("compare.py", ("D04",))],
        )
        self.patch_file("remove", "compare.py", "delete")
        with self.assertRaises(ValueError):
            self.call(patch_cursor=current)
        remaining = self.call(review_id=receipt)["patch_cursor"]
        self.assertEqual(
            groups(self.call(patch_cursor=remaining)), [("split.py", ("D01",))]
        )
        revised = self.call(dict(choice("Split by site"), id=1, revision=2))
        latest = revised["reviews"][0]["review_id"]
        self.assertNotEqual(receipt, latest)
        self.assertNotIn("patch_cursor", self.call(review_id=receipt))
        self.assertIn("patch_cursor", self.call(review_id=latest))
        self.b.forget_inputs()
        self.assertNotIn("patch_cursor", self.call(review_id=latest))

    def test_retiring_an_input_reopens_only_the_files_of_affected_choices(self):
        self.b.tracking = True
        self.save("score.py", "score", (2,))
        self.save("compare.py", "compare", (4,))
        self.save("joint.py", "both", (2, 4))
        self.save("other.py", "other", (1, 3))
        self.begin("chat", (3,))
        receipt = self.call(dict(choice("Split by person"), id=1, revision=1))[
            "reviews"
        ][0]["review_id"]

        def locations():
            token = self.call(review_id=receipt)["patch_cursor"]
            return groups(self.call(patch_cursor=token))

        self.call(dict(id=4, revision=2, review="keep"), review_id=receipt)
        self.assertEqual(locations(), [("score.py", ("D02",))])
        self.call(dict(id=2, revision=2, review="retire"), review_id=receipt)
        self.assertEqual(locations(), [("compare.py", ("D04",))])
        self.call(dict(id=4, revision=4, review="keep"), review_id=receipt)
        self.assertNotIn("patch_cursor", self.call(review_id=receipt))

    def test_chat_file_and_record_cursors_can_share_a_large_review_page(self):
        self.b.tracking = True
        self.save("score.py", "score", (2,))
        text = "Count each window once."
        self.board.record(
            dict(decisions=[], intents=[dict(quote=text, nodes=[2])]),
            turn="instructions",
            texts=(text,),
        )
        # Force the first dependent across the record size limit. Leave a
        # second record for next_after_id on the same tool response.
        with self.board.write() as db:
            row = self.board.rows[2]
            links = list(range(10**18, 10**18 + 420))
            for n in links:
                self.board.append(db, dict(self.board.rows[1], id=n))
            value = dict(row["value"], links=links)
            self.board.append(db, dict(row, value=value))
        self.begin("chat", (3,))
        receipt = self.call(dict(choice("Split by person"), id=1, revision=1))[
            "reviews"
        ][0]["review_id"]
        page = self.call(review_id=receipt)
        self.assertEqual(page["next_after_id"], 2)
        raw = json.dumps(page, ensure_ascii=False)
        self.assertLessEqual(len(json.dumps(raw, ensure_ascii=False).encode()), 8192)
        detail = page["records"][0]["record_cursor"]
        inputs = self.call(decision_cursor=page["decision_cursor"])
        self.assertTrue(inputs["review_only"])
        self.assertEqual(inputs["review_id"], receipt)
        self.assertEqual([r["id"] for r in inputs["choices"]], ["D03"])
        self.assertNotIn("patch_cursor", inputs)
        rules = self.call(intent_cursor=page["intent_cursor"])
        self.assertEqual(rules["review_id"], receipt)
        self.assertEqual(rules["intents"][0]["quote"], text)
        token = page["patch_cursor"]
        self.assertEqual(
            groups(self.call(patch_cursor=token)), [("score.py", ("D02",))]
        )
        self.assertIn("links", self.call(record_cursor=detail)["fields"])
        self.assertEqual(
            self.call(review_id=receipt, after_id=2)["patch_cursor"], token
        )

    def test_chat_file_paging_does_not_depend_on_the_decision_page(self):
        self.b.tracking = True
        last = self.chain(30)
        names = [f"run/{n}.py" for n in range(36)]
        self.many(names, (last,))
        self.begin("chat", (3,))
        receipt = self.call(dict(choice("Hold out people"), id=1, revision=1))[
            "reviews"
        ][0]
        self.assertNotIn("patch_cursor", receipt)
        first = self.call(review_id=receipt["review_id"])
        self.assertNotIn(last, [row["id"] for row in first["records"]])
        self.assertNotIn("past_patches", first)
        token = first["patch_cursor"]
        page = self.call(patch_cursor=token)
        more = self.call(
            review_id=receipt["review_id"], after_id=first["next_after_id"]
        )
        self.assertEqual(more["patch_cursor"], token)
        found = groups(page)
        while next_page := page.get("patch_cursor"):
            page = self.call(patch_cursor=next_page)
            self.assertEqual(page["review_id"], receipt["review_id"])
            found.extend(groups(page))
        self.assertCountEqual(found, [(name, (f"D{last:02}",)) for name in names])
        self.assertEqual(self.c.work, (3,))

    def test_rewind_expires_only_path_evidence_and_does_not_revive_it_on_text_pages(
        self,
    ):
        self.save("split.py", "old")
        tip = self.chain()
        self.begin("read", (tip,))
        data = self.c.project("read", 128000)["context"]
        pages = self.c.native_pages
        self.board.revert_turns({"old"})
        with self.assertRaisesRegex(ValueError, "changed"):
            self.read(pages, patch_cursor=data["patch_cursor"])
        choices = list(self.walk(data, pages, "decision_cursor"))
        self.assertFalse(any(groups(p) for p in choices))
        updated = self.c.project("read", 128000)["context"]
        self.assertNotIn("patch_cursor", updated)
        self.assertEqual(updated["decision_cursor"], data["decision_cursor"])
        self.assertFalse(
            any(
                groups(p)
                for p in self.walk(updated, self.c.native_pages, "decision_cursor")
            )
        )

    def test_map_edit_invalidates_delivered_pages_and_drops_an_old_parent(self):
        self.many([f"old-{i}.py" for i in range(22)])
        self.begin("read", (2,))
        first, pages = self.c.portable_selection((2,))
        self.board.record(dict(decisions=[dict(id=2, revision=1, depends_on=[3])]))
        with self.assertRaisesRegex(ValueError, "changed"):
            self.read(pages, patch_cursor=first["patch_cursor"])
        for data, current in self.selections():
            self.assertNotIn("patch_cursor", data)
            self.assertEqual(groups(data), [])
            with self.assertRaisesRegex(ValueError, "active request"):
                self.read(current, patch_cursor=first["patch_cursor"])

    def test_portable_goal_updates_files_on_branch_write_before_advancing_work(self):
        self.many([f"origin/{i}.py" for i in range(16)], (3,), "early")
        self.save("validation.py", "validation", (1,))
        tip = self.chain()
        self.b.native = False
        self.b.tool_config = {"command": "/adapter"}
        self.begin("goal", (3,), project=False)

        def call(decisions=None, **kwargs):
            args = dict(decisions=decisions or [], **kwargs)
            return asyncio.run(self.b.record(self.thread, args))

        first = call(work_cursor="current")
        old = first["decision_context"]["patch_cursor"]
        self.assertTrue(groups(call(patch_cursor=old)))
        self.assertEqual(call(work_cursor="current"), first)
        with self.assertRaises(ValueError):
            call([choice("Unrelated")], patch_cursor=old)
        update = call(
            [choice("Check all folds", tip)], work_cursor=first["work_cursor"]
        )
        current = update["decision_context"]
        self.assertEqual(current["work"], [f"D{tip + 1}"])
        self.assertNotIn("origin/", str(current))
        self.assertEqual(self.c.work, (3,))
        with self.assertRaisesRegex(ValueError, "active request"):
            call(patch_cursor=old)
        locations = call(patch_cursor=current["patch_cursor"])
        self.assertEqual(groups(locations), [("validation.py", ("D01",))])
        self.assertNotIn("work_cursor", locations)
        self.assertEqual(self.c.work, (3,))
        self.finish()
        self.assertEqual(self.c.work, (tip + 1,))

    def test_cursor_lifetime_and_separation_from_other_tool_calls(self):
        self.b.tracking = True
        self.many([f"more/{n}.py" for n in range(48)])
        self.begin("read", (self.chain(),))
        original = self.c.project("read", 128000)["context"]
        token = original["patch_cursor"]
        again = self.c.project("read", 128000, 1)["context"]
        self.assertEqual(again["patch_cursor"], token)
        pages = self.c.native_pages
        args = dict(decisions=[], patch_cursor=token)
        for invalid in (
            dict(args, after_id=0),
            dict(args, decisions=[choice("No write")]),
            dict(args, decision_cursor=original["decision_cursor"]),
            dict(args, patch_cursor=original["decision_cursor"]),
            dict(args, patch_cursor=token + "0"),
            dict(args, patch_cursor=token[:-1] + "1"),
            dict(args, patch_cursor=None),
            dict(decisions=[], review_cursor=token),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.board.record(invalid, context_pages=pages)
        with patch("builtins.open", side_effect=AssertionError("project file read")):
            self.assertTrue(asyncio.run(self.b.record(self.thread, args)))
        self.steer(3)
        with self.assertRaisesRegex(ValueError, "active request"):
            asyncio.run(self.b.record(self.thread, args))
        self.finish()
        with self.assertRaisesRegex(ValueError, "active request"):
            asyncio.run(self.b.record(self.thread, args))


if __name__ == "__main__":
    unittest.main()
