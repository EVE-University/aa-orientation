"""Tasks."""

import logging
from datetime import timedelta

from celery import shared_task

from django.utils.timezone import now

from orientation.app_settings import ORIENTATIONDAYS
from orientation.models import NewMembers
from orientation.online_status import refresh_statuses

logger = logging.getLogger(__name__)


@shared_task
def delete_old_members():
    """Delete NewMembers entries older than X days."""
    threshold_date = now() - timedelta(days=ORIENTATIONDAYS)
    old_entries = NewMembers.objects.filter(created_date__lt=threshold_date)

    count = old_entries.count()
    if count > 0:
        old_entries.delete()
        logger.debug(
            f"Deleted {count} NewMembers entries older than {ORIENTATIONDAYS} days."
        )
    else:
        logger.debug("No old NewMembers entries to delete.")


@shared_task
def update_online_statuses():
    """Refresh the online status of all new members. Queued by the orientation page."""
    character_ids = (
        NewMembers.all_new_members_in_corp()
        .filter(member_app__user__profile__main_character__isnull=False)
        .values_list(
            "member_app__user__profile__main_character__character_id", flat=True
        )
    )
    fetched = refresh_statuses(character_ids)
    logger.debug("Updated the online status of %d new members", fetched)
