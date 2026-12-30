"""Changing a branch that Main is about to join to the working selection."""

import asyncio
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import workspace_input
from bridge import encode
from context_pages import tool_bytes
from handoff import change_result, select


def choice(*parents, text="Summarize the two groups"):
    return dict(
        decision=text, reason="Grouping rule", impact="Table", depends_on=list(parents)
    )


class Join(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = client = workspace_input.Input()
        # Register cleanup with the running test's event loop.
        with patch.object(client, "addCleanup", self.addCleanup):
            await client.asyncSetUp()
        self.board, self.c = client.portable_goal()
        self.call = client.tool_call
        self.client.b.native = True
        self.join = choice(2, 1)

    async def project(self):
        return (await self.client.native_request("goal"))["context"]

    async def test_a_map_read_and_reprojection_do_not_deliver_a_new_rule(self):
        await self.project()
        self.assertIs(self.c.prerequisites.initial, self.c.index.path_versions)
        self.client.change_rule(1)
        self.assertNotIn("intents", await self.call(after_id=0))
        self.assertNotIn("user_intent", await self.project())
        rejected = await self.call([self.join])
        data = rejected["prerequisite_context"]
        self.assertEqual(data["user_intent"][0]["nodes"], ["D01"])
        self.assertEqual(self.c.work, (2,))
        self.assertFalse(self.c.owned)
        # Another change after the refresh invalidates the second attempt.
        self.client.change_rule(1, "Leave missing labels blank.")
        await self.project()
        retry = await self.call([self.join])
        self.assertEqual(len(retry["prerequisite_context"]["user_intent"]), 2)
        await self.project()
        self.assertEqual(
            (await self.call([self.join]))["saved"], [dict(id=3, revision=1)]
        )

    async def test_edge_edit_checked_under_the_write_lock(self):
        await self.project()
        write = self.board.write

        def race(**kw):
            self.client.change_rule(1)
            return write(**kw)

        with patch.object(self.board, "write", side_effect=race):
            rejected = await self.call(
                [choice(2), dict(id=2, revision=1, depends_on=[1])]
            )
        self.assertIn("prerequisite_context", rejected)
        self.assertEqual(self.board.seq, 2)
        self.assertFalse(self.c.created)

    async def test_portable_keeps_work_and_accepts_the_original_cursor(self):
        self.client.b.native = False
        cursor = (await self.call(work_cursor="current"))["work_cursor"]
        self.client.change_rule(1)
        rejected = await self.call([self.join], work_cursor=cursor)
        self.assertEqual(rejected["prerequisite_context"]["prerequisites"], ["D01"])
        self.assertNotIn("work_cursor", rejected)
        self.assertTrue(self.c.match_work(cursor))
        accepted = await self.call([self.join], work_cursor=cursor)
        self.assertEqual(accepted["decision_context"]["work"], ["D03"])

    async def test_active_path_reprojects_without_a_second_conflict(self):
        await self.project()
        self.client.change_rule(2)
        self.assertIn("Inputs changed", (await self.call([self.join]))["error"])
        self.assertIn("user_intent", await self.project())
        self.assertIn("saved", await self.call([self.join]))

    async def test_independent_writes_and_navigation_do_not_mask_a_later_join(self):
        await self.project()
        self.client.change_rule(1)
        self.assertIn("saved", await self.call([dict(id=2, revision=1, links=[1])]))
        await self.project()
        self.assertIn("saved", await self.call([choice(2)]))
        self.assertEqual((await self.project())["work"], ["D03"])
        self.assertIn(
            "prerequisite_context",
            await self.call([choice(3, 1, text="Compare the groups")]),
        )

    async def test_link_on_the_other_branch_does_not_change_its_version(self):
        await self.project()
        self.client.another_client().record(
            dict(decisions=[dict(id=1, revision=1, links=[2])])
        )
        self.assertIn("saved", await self.call([self.join]))

    async def test_shared_rule_is_limited_to_the_changed_path(self):
        other = self.client.another_client()
        other.record(dict(decisions=[choice(text="Separate check")]))
        await self.project()
        quote = "Group labels by language."
        other.record(
            dict(decisions=[], intents=[dict(quote=quote, nodes=[1, 3])]),
            texts=(quote,),
            turn="other",
        )
        rejected = await self.call([self.join])
        (item,) = rejected["prerequisite_context"]["user_intent"]
        self.assertEqual(item["nodes"], ["D01"])
        self.assertEqual(item["other_node_count"], 1)
        await self.project()
        # Seeing the rule on one path does not refresh the other owner.
        sibling = await self.call([choice(2, 3)])
        self.assertEqual(sibling["prerequisite_context"]["prerequisites"], ["D03"])
        await self.project()
        self.assertIn("saved", await self.call([choice(1, 2, 3)]))

    async def test_released_rule_does_not_restore_the_initial_snapshot(self):
        await self.project()
        self.client.change_rule(1)
        quote = "Drop the separate grouping requirement."
        self.client.another_client().record(
            dict(
                decisions=[],
                intents=[
                    dict(id=1, revision=1, retire=True, nodes=[1], release_quote=quote)
                ],
            ),
            texts=(quote,),
            turn="release",
        )
        await self.project()
        refreshed = (await self.call([self.join]))["prerequisite_context"]
        self.assertNotIn("user_intent", refreshed)
        self.assertIn(quote, str(refreshed["released_intent"]))
        self.assertIn("saved", await self.call([self.join]))

    async def test_reconsidered_join_can_use_a_delivered_ancestor_directly(self):
        self.board.record(dict(decisions=[choice(1, text="Group the labels")]))
        await self.project()
        self.client.change_rule(1)
        first = await self.call([choice(2, 3)])
        supplied = first["prerequisite_context"]
        self.assertEqual([row["id"] for row in supplied["choices"]], ["D03", "D01"])
        self.assertEqual(supplied["user_intent"][0]["nodes"], ["D01"])
        await self.project()
        revised = await self.call([choice(2, 1, text="Use original labels directly")])
        self.assertIn("saved", revised)

    async def test_join_cannot_use_a_retired_branch(self):
        other = self.client.another_client()
        other.record(dict(decisions=[choice(1, text="Include every label")]))
        await self.project()
        other.record(
            dict(
                decisions=[
                    dict(choice(text="Group labels by language"), id=1, revision=1)
                ]
            ),
            turn="change",
        )
        other.record(
            dict(
                decisions=[
                    dict(id=3, revision=other.rows[3]["revision"], review="retire")
                ]
            ),
            turn="review",
        )
        await self.project()
        rejected = await self.call([choice(2, 3)])
        self.assertIn("D03 is no longer available", rejected["error"])
        self.assertIn("saved", await self.call([choice(2)]))

    async def test_a_withdrawn_result_is_never_returned_as_new_evidence(self):
        plan = dict(thread=self.board.thread, work=["D01"])
        with patch.dict(os.environ, CODEX_HOME=str(self.client.home)):
            change_result(plan, select(plan)["handoff"], "Two duplicate rows.")
            await self.project()
            change_result(plan, select(plan)["handoff"], None)
        rejected = await self.call([dict(self.join, uses_results=[1])])
        data = rejected["prerequisite_context"]
        self.assertNotIn("agent_results", data)
        self.assertEqual(data["choices"][0]["result_status"], "withdrawn")
        await self.project()
        self.assertIn("error", await self.call([dict(self.join, uses_results=[1])]))
        self.assertIn("saved", await self.call([self.join]))

    async def test_failed_tool_delivery_cannot_confirm_a_join(self):
        await self.project()
        self.client.change_rule(1)
        reader = asyncio.StreamReader()
        reader.feed_data(
            encode([self.board.thread, dict(decisions=[self.join])]) + b"\n"
        )
        reader.feed_eof()
        socket = Mock(drain=AsyncMock(side_effect=ConnectionResetError))
        with self.assertRaises(ConnectionResetError):
            await self.client.b.tool(reader, socket)
        self.assertIn(b"prerequisite_context", socket.write.call_args.args[0])
        await self.project()
        self.assertIn("prerequisite_context", await self.call([self.join]))
        self.assertEqual(self.board.seq, 2)

    async def test_pagination_is_scoped_and_requires_the_entire_supplement(self):
        other = self.client.another_client()
        other.record(
            dict(decisions=[choice(text=f"Column {i} " + "x" * 208) for i in range(30)])
        )
        other.record(dict(decisions=[choice(*range(3, 33), text="Select columns")]))
        await self.project()
        quotes = [f"Rule {i} " + "a" * 225 for i in range(24)]
        for i in range(0, 24, 8):
            batch = quotes[i : i + 8]
            other.record(
                dict(decisions=[], intents=[dict(quote=q, nodes=[3]) for q in batch]),
                turn="other",
                texts=tuple(batch),
            )
        self.client.change_rule(1, "Keep this on the other branch.")
        join = choice(2, 33)
        result = await self.call([join])
        self.assertLessEqual(tool_bytes(result), 8192)
        data = result["prerequisite_context"]
        self.assertIn("decision_cursor", data)
        self.assertIn("intent_cursor", data)
        self.assertNotIn("recovery_cursor", data)
        await self.call(intent_cursor=data["intent_cursor"])
        self.assertFalse(self.c.prerequisites.refreshed)
        await self.project()
        result = await self.call([join])
        self.assertNotIn("saved", result)
        data = result["prerequisite_context"]
        found = {item["quote"] for item in data.get("user_intent", ())}
        choices = {item["id"] for item in data["choices"]}
        for field in ("decision_cursor", "intent_cursor"):
            packet = data
            while field in packet:
                await self.project()
                packet = await self.call(**{field: packet[field]})
                self.assertNotIn("error", packet)
                self.assertLessEqual(tool_bytes(packet), 8192)
                found.update(item["quote"] for item in packet.get("intents", ()))
                choices.update(item["id"] for item in packet.get("choices", ()))
        self.assertEqual(found, set(quotes))
        self.assertEqual(choices, {f"D{i:02}" for i in range(3, 34)})
        self.assertIn("saved", await self.call([join]))

    async def test_only_the_changed_result_is_returned_and_can_be_cited(self):
        await self.project()
        plan = dict(thread=self.board.thread, work=["D01"])
        with patch.dict(os.environ, CODEX_HOME=str(self.client.home)):
            change_result(
                plan, select(plan)["handoff"], "The audit found two duplicate rows."
            )
        rejected = await self.call([dict(self.join, uses_results=[1])])
        self.assertEqual(
            rejected["prerequisite_context"]["agent_results"][0]["node"], "D01"
        )
        await self.project()
        self.assertIn("saved", await self.call([dict(self.join, uses_results=[1])]))
        self.assertEqual(self.board.citing, {3})

    async def test_supplement_is_cleared_on_the_next_input(self):
        await self.project()
        self.client.change_rule(1)
        self.assertIn("prerequisite_context", await self.call([self.join]))
        self.client.complete("goal")
        self.assertFalse(self.c.prerequisites.refreshed)
        self.client.event("turn/started", turn=dict(id="later"))
        await self.client.native_request("later")
        self.assertIn("saved", await self.call([self.join]))

    async def test_compaction_loses_the_supplement_but_preserves_the_input_boundary(
        self,
    ):
        await self.project()
        self.client.change_rule(1)
        first = await self.call([self.join])
        self.client.event("thread/compacted")
        await self.project()
        retry = await self.call([self.join])
        self.assertEqual(first["prerequisite_context"], retry["prerequisite_context"])
        self.assertIn("saved", await self.call([self.join]))

    async def test_cyclic_prerequisites_are_read_once_and_do_not_consume_the_preview(
        self,
    ):
        other = self.client.another_client()
        other.record(
            dict(
                decisions=[
                    choice(4, text="Import tables"),
                    choice(3, text="Match row IDs"),
                ]
            )
        )
        await self.project()
        preview = self.client.ui.project.prompt_selection()
        self.client.change_rule(3)
        data = (await self.call([choice(2, 4)]))["prerequisite_context"]
        self.assertEqual(len(data["dependency_groups"]), 1)
        self.assertEqual(set(data["dependency_groups"][0]), {"D03", "D04"})
        self.assertEqual([r["id"] for r in data["choices"]], ["D04", "D03"])
        self.assertEqual(self.client.ui.project.prompt_selection(), preview)
        self.assertEqual(self.c.work, (2,))


if __name__ == "__main__":
    unittest.main()
