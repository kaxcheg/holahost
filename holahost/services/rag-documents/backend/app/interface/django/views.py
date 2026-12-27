"""Document views: create, replace, search, read and delete — the Django REST Framework
binding. Its peer is `interface/fastapi/router.py`.

What each view *does* is in `interface/http/operations.py`, which both stacks call. What is
here is DRF's own half: parsing the request with a serializer, collecting the view's
collaborators from `dependencies`, and shaping the answer.

Authentication is not here either. The edge validated the caller before Django saw the
request; the platform's default authentication and permission classes (set in the DRF
settings by `holahost_django`) hand it to the view and fail closed without it.

Every view names its methods in `http_method_names`: left to its default, a DRF view
answers `OPTIONS` with a description of itself and `HEAD` as a `GET`, neither of which the
published contract lists.
"""

from __future__ import annotations

import uuid
from typing import cast

from django.core.files.uploadedfile import UploadedFile
from holahost_django.auth import current_token, edge_scope
from holahost_django.parsers import EmptyFormParser
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from application.exceptions import InvalidPayloadError
from interface.django import dependencies
from interface.django.serializers import (
    CreateDocumentForm,
    DocumentSerializer,
    ReplaceDocumentForm,
    SearchRequestSerializer,
    SearchResponseSerializer,
)
from interface.http import operations

# A body that is not a multipart form is read as a form with no fields, so it is refused
# for the first field it lacks — as the FastAPI stack refuses it.
_FORM_PARSERS = (MultiPartParser, EmptyFormParser)


def _document_id(raw: str) -> str:
    """The path's document id, as its canonical UUID string.

    Checked here rather than by a `<uuid:...>` path converter: a converter that does not
    match turns the request into a routing 404, while the contract answers a malformed id
    as a refused field — `422 InvalidPayloadError`, naming `document_id`.
    """
    try:
        return str(uuid.UUID(raw))
    except ValueError:
        raise InvalidPayloadError(field="document_id") from None


def _read_upload(file: UploadedFile) -> bytes:
    """Read the whole upload, then release the request's own copy of it.

    The release is about *when*: the file is stored as `bytes`, so the copy is
    unavoidable, but Django closes an uploaded file only when the request ends — on the far
    side of the write and the publish. Until then a descriptor, and for a larger upload a
    temporary file on disk, is pinned per in-flight request for nothing.

    Safe to close early: nothing downstream touches the file again, and the request's own
    close is a no-op on an already-closed one.
    """
    content: bytes = file.read()
    file.close()
    return content


class DocumentsView(APIView):
    """`POST /documents`"""

    http_method_names = ("post",)
    parser_classes = _FORM_PARSERS

    def post(self, request: Request) -> Response:
        form = CreateDocumentForm(data=request.data)
        form.is_valid(raise_exception=True)
        upload = cast(UploadedFile, form.validated_data["file"])

        uow = dependencies.get_uow()
        scope = edge_scope(request)
        view = operations.create_document(
            scope,
            current_token(request),
            content=_read_upload(upload),
            filename=upload.name,
            name=form.validated_data["name"],
            documents_repo=dependencies.get_documents_repo(),
            document_sources=dependencies.get_document_sources(),
            indexing_queue=dependencies.get_indexing_queue(scope),
            owner_scope=dependencies.get_owner_scope(uow),
            uow=uow,
        )
        # 202: the upload is accepted and stored, its indexing has not happened yet.
        return Response(DocumentSerializer(view).data, status=202)


class DocumentView(APIView):
    """`GET`, `PUT` and `DELETE /documents/{id}`"""

    http_method_names = ("get", "put", "delete")
    parser_classes = _FORM_PARSERS

    def get(self, request: Request, document_id: str) -> Response:
        uow = dependencies.get_uow()
        view = operations.get_document(
            edge_scope(request),
            current_token(request),
            document_id=_document_id(document_id),
            documents_repo=dependencies.get_documents_repo(),
            owner_scope=dependencies.get_owner_scope(uow),
            uow=uow,
        )
        return Response(DocumentSerializer(view).data)

    def put(self, request: Request, document_id: str) -> Response:
        # The id before the form, so a request wrong in both is told about the id — the
        # order the FastAPI stack reports them in.
        canonical_id = _document_id(document_id)
        form = ReplaceDocumentForm(data=request.data)
        form.is_valid(raise_exception=True)
        upload = cast(UploadedFile, form.validated_data["file"])

        uow = dependencies.get_uow()
        scope = edge_scope(request)
        view = operations.replace_document(
            scope,
            current_token(request),
            document_id=canonical_id,
            content=_read_upload(upload),
            filename=upload.name,
            name=form.validated_data.get("name"),
            documents_repo=dependencies.get_documents_repo(),
            document_sources=dependencies.get_document_sources(),
            indexing_queue=dependencies.get_indexing_queue(scope),
            owner_scope=dependencies.get_owner_scope(uow),
            uow=uow,
        )
        return Response(DocumentSerializer(view).data, status=202)

    def delete(self, request: Request, document_id: str) -> Response:
        uow = dependencies.get_uow()
        operations.delete_document(
            edge_scope(request),
            current_token(request),
            document_id=_document_id(document_id),
            documents_repo=dependencies.get_documents_repo(),
            owner_scope=dependencies.get_owner_scope(uow),
            uow=uow,
        )
        return Response(status=204)


class DocumentSearchView(APIView):
    """`POST /documents/{id}/search`"""

    http_method_names = ("post",)
    parser_classes = (JSONParser,)

    def post(self, request: Request, document_id: str) -> Response:
        canonical_id = _document_id(document_id)
        body = SearchRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)

        uow = dependencies.get_uow()
        result = operations.search_document(
            edge_scope(request),
            current_token(request),
            document_id=canonical_id,
            query=body.validated_data["query"],
            documents_repo=dependencies.get_documents_repo(),
            owner_scope=dependencies.get_owner_scope(uow),
            vector_search=dependencies.get_vector_search(),
            embedder=dependencies.get_embedding_model(),
            uow=uow,
            settings=dependencies.get_settings(),
        )
        return Response(SearchResponseSerializer(result).data)
