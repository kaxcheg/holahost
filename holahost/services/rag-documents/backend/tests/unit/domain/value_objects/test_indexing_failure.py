import pytest

from domain.exceptions import DomainValidationError
from domain.value_objects.indexing_failure import IndexingFailure


class TestIndexingFailure:
    def test_holds_the_identity_and_its_details(self) -> None:
        failure = IndexingFailure("TooManyChunksError", {"limit": 500, "actual": 731})
        assert failure.code == "TooManyChunksError"
        assert failure.details == {"limit": 500, "actual": 731}

    def test_details_default_to_empty(self) -> None:
        assert IndexingFailure("DocumentParseError").details == {}

    @pytest.mark.parametrize("code", ["", "   "])
    def test_rejects_a_blank_code(self, code: str) -> None:
        # Nothing a caller sent decides the code — a blank one is a defect of whoever
        # records the failure, so `field` stays unset.
        with pytest.raises(DomainValidationError, match="code") as exc:
            IndexingFailure(code)
        assert exc.value.field is None

    @pytest.mark.parametrize("value", [["a", "list"], {"nested": 1}, object()])
    def test_rejects_a_detail_that_is_not_a_json_scalar(self, value: object) -> None:
        # `details` is stored as JSON and read back by a caller as a flat object.
        with pytest.raises(DomainValidationError, match="details") as exc:
            IndexingFailure("InternalError", {"reason": value})  # type: ignore[dict-item]
        assert exc.value.field is None

    @pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
    def test_rejects_a_float_json_has_no_spelling_for(self, value: float) -> None:
        # Python calls these floats; JSON has no such number, and the column refuses them.
        with pytest.raises(DomainValidationError, match="details"):
            IndexingFailure("InternalError", {"ratio": value})

    def test_rejects_a_key_that_is_not_a_string(self) -> None:
        # JSON object keys are strings: `{1: "x"}` would be read back as `{"1": "x"}`.
        with pytest.raises(DomainValidationError, match="details"):
            IndexingFailure("InternalError", {1: "x"})  # type: ignore[dict-item]

    def test_equal_failures_hash_equal(self) -> None:
        a = IndexingFailure("TooManyChunksError", {"limit": 500, "actual": 731})
        b = IndexingFailure("TooManyChunksError", {"actual": 731, "limit": 500})
        assert hash(a) == hash(b)
        assert len({a, b}) == 1

    @pytest.mark.parametrize("value", ["text", 3, 1.5, True, None])
    def test_accepts_every_json_scalar(self, value: str | int | float | bool | None) -> None:
        assert IndexingFailure("EmptyDocumentError", {"min_chars": value}).details == {
            "min_chars": value
        }

    def test_does_not_share_the_mapping_it_was_built_from(self) -> None:
        source = {"limit": 500}
        failure = IndexingFailure("TooManyChunksError", source)
        source["limit"] = 1
        assert failure.details == {"limit": 500}

    def test_details_cannot_be_changed(self) -> None:
        failure = IndexingFailure("TooManyChunksError", {"limit": 500})
        with pytest.raises(TypeError):
            failure.details["limit"] = 1  # type: ignore[index]

    def test_equal_when_code_and_details_are_equal(self) -> None:
        assert IndexingFailure("A", {"k": 1}) == IndexingFailure("A", {"k": 1})
        assert IndexingFailure("A", {"k": 1}) != IndexingFailure("A", {"k": 2})
        assert IndexingFailure("A") != IndexingFailure("B")
