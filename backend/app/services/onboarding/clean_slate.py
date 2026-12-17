"""What the Onboarding page lists when ONBOARDING_HIDE_BEFORE is set.

The page then behaves as if nothing before that instant exists. These helpers narrow the page-wide
lists and nothing else: a plan, a sitting or a form response is still read and written by id, and a
candidate's own card still shows their onboarding. No row is deleted or changed, so unsetting the
variable puts every one of them back.

Each takes a SELECT over its table and returns it narrowed, or untouched when no cutoff is set.
"""
from __future__ import annotations

from sqlalchemy import or_, select

from ... import models
from ...config import settings


def plans_on_page(stmt):
    """The joiners the page counts as being on onboarding.

    A plan from before the cutoff comes back once a letter drafted since is marked "Move to
    onboarding". There is only ever one plan per application (documents._ensure_onboarding_plan
    returns early when it finds one), so without this the people hidden by the cutoff could never
    be put back on the board the way everybody else gets there.
    """
    cutoff = settings.onboarding_cutoff
    if cutoff is None:
        return stmt
    plan, doc = models.OnboardingPlan, models.Document
    moved_since = select(doc.application_id).where(
        doc.application_id.is_not(None),
        doc.move_to_onboarding.is_(True),
        doc.created_at >= cutoff,
    )
    return stmt.where(or_(plan.created_at >= cutoff, plan.application_id.in_(moved_since)))


def sittings_on_page(stmt):
    """The sittings the calendar shows: the ones put on it since the cutoff."""
    cutoff = settings.onboarding_cutoff
    if cutoff is None:
        return stmt
    return stmt.where(models.SessionOccurrence.created_at >= cutoff)


def submissions_on_page(stmt):
    """The onboarding-form responses the responses popup lists: the ones sent in since the cutoff."""
    cutoff = settings.onboarding_cutoff
    if cutoff is None:
        return stmt
    return stmt.where(models.OnboardingSubmission.submitted_at >= cutoff)
