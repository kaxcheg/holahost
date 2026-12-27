import pytest

from domain.value_objects.document_status import DocumentStatus


class TestDocumentStatus:
    def test_has_exactly_the_three_states_of_an_upload(self) -> None:
        # The stored values: the schema's CHECK constraint names the same three.
        assert {status.value for status in DocumentStatus} == {"pending", "indexed", "failed"}

    def test_is_built_from_its_stored_value(self) -> None:
        assert DocumentStatus("indexed") is DocumentStatus.INDEXED

    def test_rejects_a_value_that_is_not_a_state(self) -> None:
        with pytest.raises(ValueError, match="indexing"):
            DocumentStatus("indexing")
