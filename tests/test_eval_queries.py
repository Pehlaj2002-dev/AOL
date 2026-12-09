"""The eval set keeps its shape: it is the yardstick for every prompt change."""

import pytest
from pydantic import ValidationError

from aol.evals.queries import EvalQuery, check_set, load_queries


def test_the_eval_set_has_15_queries_5_local_with_angles_sized_to_depth() -> None:
    queries = load_queries()
    assert len(queries) == 15
    assert sum(q.local for q in queries) == 5
    assert {q.depth for q in queries} == {"quick", "standard", "deep"}


def _query(n: int, local: bool = False) -> EvalQuery:
    return EvalQuery(id=f"q{n:02d}", question="A question long enough", depth="quick", local=local,
                     ideal_angles=["a", "b", "c"])  # fmt: skip


def test_too_few_angles_for_the_depth_is_rejected() -> None:
    with pytest.raises(ValidationError, match="needs 4-5 ideal angles"):
        EvalQuery(id="q01", question="A question long enough", depth="standard", local=False,
                  ideal_angles=["a", "b", "c"])  # fmt: skip


def test_repeated_ids_and_wrong_counts_are_rejected() -> None:
    with pytest.raises(ValueError, match="unique"):
        check_set([_query(1), _query(1)])
    with pytest.raises(ValueError, match="expected 15"):
        check_set([_query(n) for n in range(1, 5)])
    with pytest.raises(ValueError, match="local"):
        check_set([_query(n) for n in range(1, 16)])
