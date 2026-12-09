"""Sentence verification (PRD step 9) against the cited quotes, and the verify stage. Offline."""

from typing import Any

from aol.core.nodes import Stages
from aol.core.writer import ReportParts, Sentence, checked_sentences, drop_sentences, render
from aol.harness.models import Decision, ModelUnavailable, Question
from aol.mcp_server.contracts import ToolResult, ToolStatus
from aol.mcp_server.store import NewFact, NewSnapshot
from aol.mcp_server.tools.verify import missing_numbers, numbers_in, verify_sentences
from tests.fake_model import FakeModels
from tests.fake_store import FakeStore

NUS = "In the late 1960s China offered over US$300 million for Pakistan's development plan."
GWADAR = (
    "In 2013 the concession rights for Gwadar Port were transferred to China Overseas Port Holding Company."
)
NO = Decision("false", 0.1, 0.9, "fake")
YES = Decision("true", 0.9, 0.9, "fake")


def judge(**decisions: Decision) -> FakeModels:
    """A fake judge that finds nothing added unless told otherwise (FakeModels answers yes by default)."""
    return FakeModels(decisions={f"a{n}": NO for n in range(1, 30)} | decisions)


async def _store() -> tuple[FakeStore, dict[str, str]]:
    store = FakeStore()
    ids: dict[str, str] = {}
    for name, quote in {"nus": NUS, "gwadar": GWADAR}.items():
        sid = await store.save(NewSnapshot(url=f"https://{name}.example/p", status=ToolStatus.OK, text=quote))
        fact = NewFact(snapshot_id=sid, statement=quote, quote=quote, quote_start=0, quote_end=len(quote))
        [ids[name]] = await store.save_facts([fact])
    return store, ids


def _sentence(sid: str, text: str, fact_ids: list[str], kind: str = "fact") -> dict[str, Any]:
    return {"id": sid, "text": text, "fact_ids": fact_ids, "kind": kind}


# ---- code checks ----


def test_numbers_are_compared_as_digits() -> None:
    assert numbers_in("US$300 million in 1,963 and 2.5%") == {"300", "1963", "25"}
    assert missing_numbers("China gave $300 million in 1965.", [NUS]) == ["1965"]
    assert missing_numbers("China offered over $300 million.", [NUS]) == []


async def test_a_changed_number_is_removed_without_asking_the_judge() -> None:
    store, ids = await _store()
    models = judge()
    result = await verify_sentences(
        store, models, [_sentence("a", "China offered $350 million.", [ids["nus"]])]
    )
    assert result.data["results"] == [
        {"id": "a", "verdict": "number_not_in_quotes", "reason": "350 not in the cited quotes"}
    ]
    assert models.questions == []


async def test_a_sentence_citing_no_saved_fact_is_removed() -> None:
    store, _ = await _store()
    result = await verify_sentences(
        store, FakeModels(), [_sentence("a", "Pakistan and China are friends.", ["x"])]
    )
    assert result.data["results"][0]["verdict"] == "no_citation"


# ---- the judge ----


async def test_the_judge_sees_each_sentence_with_only_its_own_quotes() -> None:
    store, ids = await _store()
    models = judge(s2=NO)  # "handed over to China" is not what the quote says
    sentences = [
        _sentence("a", "China offered over $300 million for Pakistan's development.", [ids["nus"]]),
        _sentence("b", "Gwadar Port was handed over to China in 2013.", [ids["gwadar"]]),
    ]
    result = await verify_sentences(store, models, sentences)
    verdicts = {r["id"]: r["verdict"] for r in result.data["results"]}
    assert verdicts == {"a": "kept", "b": "not_supported"}
    [state] = models.states
    first, second = state.split("Sentence 2")
    assert "late 1960s" in first
    assert "concession rights" not in first
    assert "concession rights" in second
    question: Question = models.questions[0]["s2"]
    assert "offered is not provided" in question.to_json()["instructions"]


async def test_inferences_get_the_no_new_facts_question() -> None:
    store, ids = await _store()
    models = judge()
    await verify_sentences(
        store, models, [_sentence("i", "China likely values Gwadar.", [ids["gwadar"]], "inference")]
    )
    assert "without stating any new fact" in models.questions[0]["s1"].to_json()["instructions"]


async def test_a_judge_that_is_down_keeps_checked_sentences_marked_unjudged() -> None:
    class Down(FakeModels):
        async def decide(self, state: str, questions: dict[str, Question]) -> dict[str, Decision]:
            raise ModelUnavailable("down")

    store, ids = await _store()
    result = await verify_sentences(store, Down(), [_sentence("a", "China offered aid.", [ids["nus"]])])
    assert result.data["judged"] is False
    assert result.data["results"][0]["verdict"] == "kept"


async def test_bad_input_and_no_store() -> None:
    assert (await verify_sentences(FakeStore(), FakeModels(), [])).status is ToolStatus.INVALID_INPUT
    bad = await verify_sentences(FakeStore(), FakeModels(), [{"id": "a", "text": ""}])
    assert bad.status is ToolStatus.INVALID_INPUT
    none = await verify_sentences(None, FakeModels(), [_sentence("a", "t", ["f"])])
    assert none.status is ToolStatus.ERROR


# ---- removing sentences and rendering ----


def _parts() -> ReportParts:
    return ReportParts(
        title="Ties",
        lead=[Sentence("Gwadar went to China in 2013.", ["g"])],
        findings=[
            ("Aid", [Sentence("China offered over $300 million.", ["n"])]),
            ("Port", [Sentence("x", ["g"])]),
        ],
        inferences=[Sentence("China likely values the port.", ["g"])],
        recommendations=[Sentence("Visit the port.", [])],
    )


def test_recommendations_are_not_checked() -> None:
    kinds = {i: k for i, (_, k) in checked_sentences(_parts()).items()}
    assert kinds == {
        "lead-0": "fact",
        "finding-0-0": "fact",
        "finding-1-0": "fact",
        "inference-0": "inference",
    }


def test_removed_sentences_leave_the_report_and_are_listed_with_why() -> None:
    parts = _parts()
    sentences = checked_sentences(parts)
    verdicts = {"lead-0": {"verdict": "not_supported"}, "finding-1-0": {"verdict": "number_not_in_quotes"}}
    kept = drop_sentences(parts, sentences, set(verdicts), verdicts)
    assert kept.lead == []
    assert [title for title, _ in kept.findings] == ["Aid"]  # the emptied group is gone
    assert kept.removed == [
        ("Gwadar went to China in 2013.", "its sources do not say this"),
        ("x", "a number is not in its sources"),
    ]
    kept.verified = True
    facts = {
        "n": {"id": "n", "url": "https://nus.example/p", "site": "nus.example", "quote": NUS},
        "g": {"id": "g", "url": "https://g.example/p", "site": "g.example", "quote": GWADAR},
    }
    text = render(kept, facts, "markdown")
    assert "## Verified facts" in text
    assert (
        "## Removed by verification\n\n- Gwadar went to China in 2013. (its sources do not say this)" in text
    )
    assert f'1. nus.example — <https://nus.example/p>\n    - "{NUS}"' in text  # the evidence under its source
    assert ReportParts.from_json(kept.to_json()) == kept


def test_an_unverified_report_does_not_claim_verified_facts() -> None:
    assert "## Findings (not yet verified)" in render(_parts(), {}, "markdown")


# ---- the verify stage ----


class VerifyTools:
    def __init__(self, verdicts: dict[str, str]) -> None:
        self.verdicts = verdicts
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call(self, name: str, args: dict[str, Any]) -> ToolResult:
        self.calls.append((name, args))
        if name == "verify_sentences":
            results = [
                {"id": s["id"], "verdict": self.verdicts.get(s["id"], "kept")} for s in args["sentences"]
            ]
            return ToolResult(status=ToolStatus.OK, data={"results": results, "judged": True})
        facts = [
            {"id": i, "url": f"https://{i}.example", "site": f"{i}.example", "quote": "q"}
            for i in args["fact_ids"]
        ]
        return ToolResult(status=ToolStatus.OK, data={"facts": facts})


def _state() -> dict[str, Any]:
    return {"job_id": "j", "request": {"question": "Pakistan and China"}, "report_parts": _parts().to_json()}


async def test_stage_removes_failed_sentences_and_renders_again() -> None:
    tools = VerifyTools({"lead-0": "not_supported"})
    result = await Stages(models=FakeModels(), tools=tools).check_sentences(_state())  # type: ignore[arg-type]
    assert result["removed_share"] == 0.25
    assert "Gwadar went to China" not in result["report"].split("## Removed by verification")[0]
    assert result["report_parts"]["verified"] is True
    assert ("read_facts", {"fact_ids": ["n", "g"], "with_quotes": True}) in tools.calls


async def test_stage_with_a_broken_check_keeps_the_report_and_flags_it() -> None:
    class Broken(VerifyTools):
        async def call(self, name: str, args: dict[str, Any]) -> ToolResult:
            return ToolResult(status=ToolStatus.ERROR, error="no page store")

    result = await Stages(models=FakeModels(), tools=Broken({})).check_sentences(_state())  # type: ignore[arg-type]
    assert "report" not in result
    assert result["flags"] == ["verify: sentences not checked: no page store"]


async def test_a_supported_sentence_about_another_subject_is_removed_as_off_topic() -> None:
    store, ids = await _store()
    models = judge(r2=NO)
    sentences = [
        _sentence("a", "China offered over $300 million for Pakistan's development.", [ids["nus"]]),
        _sentence("b", "A port company runs Gwadar since 2013.", [ids["gwadar"]]),
    ]
    result = await verify_sentences(store, models, sentences, goal="Explain the aid", subject="Foreign aid")
    verdicts = {r["id"]: r["verdict"] for r in result.data["results"]}
    assert verdicts == {"a": "kept", "b": "off_topic"}
    assert models.states[0].startswith("Report goal: Explain the aid\nSubject: Foreign aid")
    assert set(models.questions[0]) == {"s1", "s2", "a1", "a2", "r1", "r2"}  # one call for all three checks


async def test_without_a_goal_there_is_no_relevance_question() -> None:
    store, ids = await _store()
    models = judge()
    await verify_sentences(store, models, [_sentence("a", "China offered aid.", [ids["nus"]])])
    assert set(models.questions[0]) == {"s1", "a1"}


# ---- source kinds ----


async def test_a_site_is_labelled_once_and_the_label_is_reused() -> None:
    from aol.mcp_server.tools.sources import label_source

    store = FakeStore()
    await store.save(
        NewSnapshot(url="https://notes.example/a", status=ToolStatus.OK, text="Study notes", title="t")
    )
    models = FakeModels(decisions={"kind": Decision("education", 0.9, 0.9, "fake")})
    snapshot = store.snapshots[0]
    assert await label_source(store, models, snapshot) == "education"
    assert await label_source(store, models, snapshot) == "education"
    assert len(models.questions) == 1  # one model call per site, ever
    assert "Website: notes.example" in models.states[0]


async def test_an_unlabelled_site_is_tried_again_later() -> None:
    from aol.mcp_server.tools.sources import label_source

    class Down(FakeModels):
        async def decide(self, state: str, questions: dict[str, Question]) -> dict[str, Decision]:
            raise ModelUnavailable("down")

    store = FakeStore()
    await store.save(NewSnapshot(url="https://x.example/a", status=ToolStatus.OK, text="x"))
    assert await label_source(store, Down(), store.snapshots[0]) is None
    assert store.kinds == {}


def test_a_lead_sentence_resting_only_on_weak_sources_moves_to_the_findings() -> None:
    from aol.core.writer import move_weak_lead

    parts = ReportParts(
        title="t",
        lead=[
            Sentence("Weak claim.", ["w"]),
            Sentence("Mixed claim.", ["w", "s"]),
            Sentence("Unlabelled.", ["u"]),
        ],
    )
    facts = {"w": {"source_kind": "blog"}, "s": {"source_kind": "news"}, "u": {"source_kind": None}}
    moved = move_weak_lead(parts, facts)
    assert [s.text for s in moved.lead] == ["Mixed claim.", "Unlabelled."]
    assert moved.findings == [("Other findings", [Sentence("Weak claim.", ["w"])])]


def test_sources_show_their_kind() -> None:
    parts = ReportParts(title="t", lead=[Sentence("A.", ["a"])])
    facts = {
        "a": {"id": "a", "url": "https://n.example/p", "site": "n.example", "source_kind": "user_generated"}
    }
    assert "1. n.example (user generated) — <https://n.example/p>" in render(parts, facts, "markdown")


async def test_a_sentence_that_adds_a_reading_is_removed_even_when_its_facts_match() -> None:
    store = FakeStore()
    await store.save(
        NewSnapshot(url="https://n.example/a", status=ToolStatus.OK, text="The two ministers met.")
    )
    [fid] = await store.save_facts(
        [NewFact(snapshot_id=store.snapshots[0].id, statement="They met", quote="The two ministers met.",
                 quote_start=0, quote_end=22)]
    )  # fmt: skip
    sentences = [_sentence("a", "The ministers met, a sign of a thaw.", [fid])]
    result = await verify_sentences(store, judge(a1=YES), sentences)
    assert result.data["results"][0]["verdict"] == "not_supported"
    assert "adds a reading" in result.data["results"][0]["reason"]


async def test_read_facts_labels_a_site_saved_before_labelling_existed() -> None:
    from aol.mcp_server.tools.facts import read_facts

    store = FakeStore()
    await store.save(NewSnapshot(url="https://old.example/a", status=ToolStatus.OK, text="Old page text"))
    [fid] = await store.save_facts(
        [
            NewFact(
                snapshot_id=store.snapshots[0].id, statement="s", quote="Old page", quote_start=0, quote_end=8
            )
        ]
    )
    models = FakeModels(decisions={"kind": Decision("news", 0.9, 0.9, "fake")})
    first = await read_facts(store, [fid, fid], models=models)
    assert first.data["facts"][0]["source_kind"] == "news"
    await read_facts(store, [fid], models=models)
    assert len(models.questions) == 1  # labelled once, then read from the store
    assert (await read_facts(store, [fid])).data["facts"][0]["source_kind"] == "news"
