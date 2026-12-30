"""Views."""

from django.contrib.auth.decorators import login_required, permission_required
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_POST

from orientation.models import NewMembers
from orientation.online_status import get_cached_statuses, refresh_is_due
from orientation.tasks import update_online_statuses


@login_required
@permission_required("orientation.basic_access")
def index(request):
    """List all NewMembers ordered by creation date."""
    members = list(
        NewMembers.all_new_members_in_corp().select_related(
            "member_app__user__profile__main_character"
        )
    )

    # Only the last known status is shown here. A background task fetches new ones,
    # so the page never has to wait for EVE.
    if members and refresh_is_due():
        update_online_statuses.delay()

    main_characters = {
        member.pk: member.member_app.user.profile.main_character for member in members
    }
    statuses = get_cached_statuses(
        character.character_id for character in main_characters.values() if character
    )
    for member in members:
        character = main_characters[member.pk]
        if character:
            member.online_status = statuses.get(character.character_id, "Checking")
        else:
            member.online_status = "No Character"

    return render(request, "orientation/index.html", {"members": members})


@require_POST
@permission_required("orientation.basic_access")
def mark_talked(request):
    """Mark a member as 'talked to'."""
    member_id = request.POST.get("member_id")
    print(request.POST)
    try:
        member = NewMembers.objects.get(id=member_id)
        member.member_talked_state = NewMembers.MembershipStates.TALKED
        member.save()
        return JsonResponse({"success": True})
    except NewMembers.DoesNotExist:
        return JsonResponse({"success": False, "error": "Member not found"})
