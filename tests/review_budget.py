"""Compare the actual records delivered by Codex with the original choices."""

import json
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, turn
from long_project import compact, decision
from workspace import focus_graph, graph, reply

METRICS = (
    "Accuracy",
    "Balanced accuracy",
    "Macro F1",
    "Precision",
    "Recall",
    "Specificity",
    "Log loss",
    "AUROC",
    "AUPRC",
    "Brier score",
    "Kappa",
    "Sensitivity at 1% FPR",
    "Calibration error",
    "MCC",
    "Coverage",
)


def metric(name):
    return dict(
        title=name,
        group=["Evaluation", "Holdout cohorts"],
        depends_on=[1],
        decision=f"Calculate {name} per participant and give each site equal weight. "
        "Use the final quarter at each site to measure temporal transfer.",
        reason="Returning participants can have visits on both sides of the split. "
        "A row-level split permits calibration on an earlier visit and evaluation "
        "on a later visit for the same person. Site-level measurement practices "
        "also affect performance. Each site needs an independent evaluation window "
        "to reveal any loss on newly enrolled participants.",
        impact="Record denominators and uncertainty within each site. Resample "
        "participants with all visits intact when forming confidence intervals. "
        "If a site has only one observed class, leave the undefined entry blank "
        "and document the missing class. Downstream thresholds and transformations "
        "must include the original split identifier in their metadata.",
        options=[
            "Weight sites equally",
            "Pool participants",
            "Report each site separately",
        ],
    )


# Stress UTF-8 and escaping on one otherwise valid record.
LARGE = dict(
    metric("Site summary"),
    group=["📊" * 64] * 12,
    decision="Report " + "🎯" * 232,
    reason="📈" * 400,
    impact='"\\' * 200,
    options=[str(i) + "🧪" * 119 for i in range(3)],
    links=[4, 5],
)
ROWS = [
    decision("Split by encounter"),
    *map(metric, METRICS[:6]),
    decision("Store the build manifest", links=[1]),
    LARGE,
    *map(metric, METRICS[6:]),
]
RULES = [
    dict(quote=f"{i:02} " + "📌" * 237, nodes=list(range(2, 10))) for i in range(16)
]


def call(prompt, **args):
    RECORDS[prompt] = args
    turn(prompt)
    return tui.record_result()


def read(prompt, **args):
    result = call(prompt, decisions=[], **args)
    assert len(json.dumps(result, ensure_ascii=False).encode()) <= 8192
    return result


def put_rules():
    for first in (0, 8):
        batch = RULES[first : first + 8]
        text = " ".join(item["quote"] for item in batch)
        RECORDS[text] = dict(decisions=[], intents=batch)
        count = len(tui.requests)
        tui.send("\033[200~" + text + "\033[201~")
        reply(count + 2, text, tool=True)
        assert len(tui.record_result()["saved_intents"]) == 8


def check_rules():
    seen = []
    after = 0
    while True:
        page = read(f"Check the rules after I{after:02}.", after_intent_id=after)
        assert len(json.dumps(page, ensure_ascii=False).encode()) <= 4096
        seen.extend(page["intents"])
        if "next_after_intent_id" not in page:
            break
        assert after < page["next_after_intent_id"] == seen[-1]["id"]
        after = seen[-1]["id"]
    assert seen == [dict(item, id=i, revision=1) for i, item in enumerate(RULES, 1)]


def walk(name, expected, **scope):
    seen = []
    after = 0
    details = 0
    while True:
        page = read(f"Inspect {name} after D{after:02}.", after_id=after, **scope)
        assert page["total"] == len(expected)
        assert 1 <= len(page["records"]) <= 12
        for row in page["records"]:
            current = row.copy()
            while cursor := current.pop("record_cursor", None):
                details += 1
                assert details <= 5
                more = read(f"Read {name} details {details}.", record_cursor=cursor)
                assert (more["id"], more["revision"]) == (
                    current["id"],
                    current["revision"],
                )
                assert current.keys().isdisjoint(more["fields"])
                current.update(more["fields"])
                if "record_cursor" in more:
                    current["record_cursor"] = more["record_cursor"]
            n = current["id"]
            seen.append(n)
            assert seen == expected[: len(seen)]
            for key, value in ROWS[n - 1].items():
                if n != 1:
                    assert current[key] == value, (n, key)
            if scope:
                assert current["needs_review"] and current["revision"] == 2
        if "next_after_id" not in page:
            break
        after = page["next_after_id"]
        assert after == seen[-1]
    assert seen == expected and details > 0


def review_budget():
    inline = "--no-alt-screen" in tui.opts
    tui.start()
    tui.send("/decisions on")
    graph()
    result = call("Prepare a clinical benchmark.", decisions=ROWS)
    all_ids = list(range(1, len(ROWS) + 1))
    assert [r["id"] for r in result["saved"]] == all_ids
    focus_graph("End")
    tui.choose("Work from here")
    tui.wait_for("Working · D18")
    put_rules()
    revised = call(
        "Use a participant split.",
        decisions=[decision("Split by participant", id=1, revision=1)],
    )
    (receipt,) = revised["reviews"]
    assert receipt["review_count"] == 16
    compact()
    (thread,) = (tui.home / "decisions").iterdir()
    tui.check_exit(inline=inline)
    tui.tmux("kill-session", "-t", "test")
    if resume_with:
        tui.switch_installation(resume_with)
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Working · D18")
    walk(
        "affected metrics",
        [i for i in all_ids if i not in (1, 8)],
        review_id=receipt["review_id"],
    )
    walk("the whole map", all_ids)
    check_rules()
    tui.wait_for("Working · D18")
    tui.check_exit(inline=inline)
    print(
        "PASS  all 16 affected choices, 18 whole-map records and 16 exact quotes after resume"
    )


if __name__ == "__main__":
    resume_with = tui.resume_executable()
    with patch.object(tui, "Provider", IntentProvider), patch.dict(RECORDS):
        tui.run(review_budget)
