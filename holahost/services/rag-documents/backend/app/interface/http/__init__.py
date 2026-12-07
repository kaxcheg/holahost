"""This service's HTTP interface, as far as it belongs to no web framework.

What both web stacks serve, stated once: the base path, the edge's values, the error
contract, the process-wide singletons, the MIME sniffer, and what each of the service's
operations does once a framework has handed it its inputs. `interface/fastapi` and
`interface/django` are the two bindings of it — each adds only how its framework parses a
request, shapes an answer and composes its adapters. Nothing here imports FastAPI, Django
or an ORM.
"""
