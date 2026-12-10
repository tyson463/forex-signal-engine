import pytest

from validation import build_walk_forward_folds, run_walk_forward_validation


def test_walk_forward_folds_are_contiguous_and_cover_unseen_tail():
    folds = build_walk_forward_folds(503, min_train_bars=200, folds=3)
    assert folds == [
        {"test_start": 200, "test_end": 301},
        {"test_start": 301, "test_end": 402},
        {"test_start": 402, "test_end": 503},
    ]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"total_bars": 100, "min_train_bars": 200, "folds": 3},
        {"total_bars": 300, "min_train_bars": 200, "folds": 1},
        {"total_bars": 300, "min_train_bars": 50, "folds": 2},
    ],
)
def test_invalid_fold_configuration_is_rejected(kwargs):
    with pytest.raises(ValueError):
        build_walk_forward_folds(**kwargs)


def test_walk_forward_validation_never_marks_research_as_live_approved():
    closes = [1.10 + index * 0.00001 for index in range(503)]
    result = run_walk_forward_validation(
        closes, min_train_bars=200, folds=3
    )
    assert len(result["folds"]) == 3
    assert result["folds"][0]["test_start"] == 200
    assert result["folds"][-1]["test_end"] == 503
    assert result["research_only"] is True
    assert result["live_approved"] is False


@pytest.mark.parametrize("closes", [[1.0, float("nan")], [1.0, 0.0], [1.0, True]])
def test_invalid_price_data_is_rejected(closes):
    with pytest.raises(ValueError):
        run_walk_forward_validation(
            closes, min_train_bars=51, folds=2
        )
