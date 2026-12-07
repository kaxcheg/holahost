# <svc>. Everything below `include` is the platform's (holahost/make/common.mk); what is
# here is this service's own values and any target nothing else has.

SVC := <svc>

# A tripwire against an order-of-magnitude drift, not a budget to optimise against: what it
# catches is a transitive dependency, a stray cache directory or a model file that started
# riding along.
MAX_IMAGE_MB := 600

# Every web stack the service ships; `ci-image` builds an image of each and checks that it
# carries that stack and nothing of the other. The template ships both — a service that keeps
# one names only that one. Which stack is deployed is not decided here: it is the value of
# `ARG WEB_STACK` in the Dockerfile.
WEB_STACKS := fastapi django

include ../../make/common.mk
