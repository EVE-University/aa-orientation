"""The orientation page must never wait for EVE."""

from unittest.mock import Mock, patch

import requests

from django.contrib.auth.models import Permission, User
from django.core.cache import cache
from django.http import HttpResponse
from django.test import TestCase
from django.urls import reverse

from allianceauth.authentication.models import CharacterOwnership, State
from allianceauth.eveonline.models import EveCharacter, EveCorporationInfo
from allianceauth.hrapplications.models import Application, ApplicationForm

from orientation import online_status
from orientation.models import NewMembers, OrientationAppConfig
from orientation.tasks import update_online_statuses

MODULE = "orientation.online_status"


def response(status_code=200, online=True):
    result = Mock(status_code=status_code)
    result.json.return_value = {"online": online}
    result.raise_for_status.side_effect = (
        None if status_code < 400 else requests.HTTPError(str(status_code))
    )
    return result


class TestOnlineStatus(TestCase):
    @classmethod
    def setUpTestData(cls):
        state = State.objects.create(name="Test Member", priority=150)
        OrientationAppConfig.objects.create(member_state=state)
        corporation = EveCorporationInfo.objects.create(
            corporation_id=2001, corporation_name="Uni", corporation_ticker="UNI", member_count=1
        )
        form = ApplicationForm.objects.create(corp=corporation)
        for number in range(1, 6):
            user = User.objects.create(username=f"new_member_{number}")
            character = EveCharacter.objects.create(
                character_id=1000 + number,
                character_name=f"New Member {number}",
                corporation_id=2001,
                corporation_name="Uni",
                corporation_ticker="UNI",
            )
            user.profile.main_character = character
            user.profile.save()
            type(user.profile).objects.filter(pk=user.profile.pk).update(state=state)
            application = Application.objects.create(form=form, user=user)
            NewMembers.objects.create(member_app=application)
        cls.ids = [1000 + number for number in range(1, 6)]
        cls.viewer = User.objects.create(username="viewer")
        # Alliance Auth only lets users with a main character open app pages
        viewer_main = EveCharacter.objects.create(
            character_id=1100,
            character_name="Viewer",
            corporation_id=2001,
            corporation_name="Uni",
            corporation_ticker="UNI",
        )
        CharacterOwnership.objects.create(
            user=cls.viewer, character=viewer_main, owner_hash="viewer"
        )
        cls.viewer.profile.main_character = viewer_main
        cls.viewer.profile.save()
        cls.viewer.user_permissions.add(
            Permission.objects.get(
                content_type__app_label="orientation", codename="basic_access"
            )
        )

    def setUp(self):
        cache.delete(online_status.REFRESH_KEY)
        for character_id in self.ids:
            cache.delete(online_status._status_key(character_id))

    def set_tokens(self, objects, valid, existing=None):
        """Fake the token query: valid ones, and all that exist."""
        query = objects.filter.return_value
        query.require_valid.return_value = [
            Mock(character_id=i, access_token="x") for i in valid
        ]
        query.values_list.return_value = valid if existing is None else existing

    def view(self):
        self.client.force_login(
            self.viewer, backend="django.contrib.auth.backends.ModelBackend"
        )
        with patch("orientation.views.render") as render:
            render.return_value = HttpResponse("ok")
            self.client.get(reverse("orientation:index"))
            return render.call_args[0][2]["members"]

    @patch(MODULE + ".requests.get")
    @patch(MODULE + ".Token.objects")
    @patch("orientation.views.update_online_statuses.delay")
    def test_page_does_not_contact_eve_and_queues_one_refresh(self, delay, tokens, get):
        members = self.view()
        self.view()

        self.assertEqual([m.online_status for m in members], ["Checking"] * 5)
        delay.assert_called_once_with()
        get.assert_not_called()
        tokens.filter.assert_not_called()

    @patch(MODULE + ".requests.get")
    @patch(MODULE + ".Token.objects")
    @patch("orientation.views.update_online_statuses.delay")
    def test_task_result_is_shown_on_the_page(self, _, tokens, get):
        self.set_tokens(tokens, [1001, 1002])
        get.side_effect = [response(online=True), response(online=False)]

        update_online_statuses()

        shown = {
            m.member_app.user.profile.main_character.character_id: m.online_status
            for m in self.view()
        }
        self.assertEqual(shown[1001], "Online")
        self.assertEqual(shown[1002], "Offline")
        self.assertEqual(shown[1003], "No Token")
        # All tokens are refreshed in one batch
        tokens.filter.return_value.require_valid.assert_called_once_with()

    @patch(MODULE + ".requests.get", side_effect=requests.ConnectionError)
    @patch(MODULE + ".Token.objects")
    def test_task_gives_up_when_eve_is_down(self, tokens, get):
        self.set_tokens(tokens, self.ids)

        self.assertEqual(online_status.refresh_statuses(self.ids), 0)

        self.assertEqual(get.call_count, online_status.MAX_FAILURES_IN_A_ROW)

    @patch(MODULE + ".requests.get")
    @patch(MODULE + ".Token.objects")
    def test_one_failure_does_not_stop_the_rest(self, tokens, get):
        self.set_tokens(tokens, self.ids)
        get.side_effect = [response(500)] + [response()] * 4

        self.assertEqual(online_status.refresh_statuses(self.ids), 4)

    @patch(MODULE + ".requests.get")
    @patch(MODULE + ".Token.objects")
    def test_last_status_is_kept_when_login_server_is_down(self, tokens, get):
        self.set_tokens(tokens, self.ids)
        get.return_value = response(online=True)
        online_status.refresh_statuses(self.ids)

        self.set_tokens(tokens, [], existing=self.ids)
        online_status.refresh_statuses(self.ids)

        self.assertEqual(
            online_status.get_cached_statuses(self.ids), dict.fromkeys(self.ids, "Online")
        )
