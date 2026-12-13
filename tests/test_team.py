from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse



class TeamTests(TestCase):
    def test_owners_can_add_and_disable_members(self):
        users = get_user_model().objects
        self.client.force_login(users.create_superuser("owner", password="password"))
        result = self.client.post(reverse("core:team"), {"username": "new-operator", "is_staff": "on"})
        self.assertContains(result, "shown once")
        self.assertIn("no-store", result["Cache-Control"])
        member = users.get(username="new-operator")
        self.assertTrue(member.is_staff)
        self.assertFalse(member.is_superuser)
        self.client.post(reverse("core:team_member", args=[member.pk]), {"action": "disable"})
        member.refresh_from_db()
        self.assertFalse(member.is_active)

    def test_viewers_can_read_projects_but_cannot_create_services_or_access_team(self):
        users = get_user_model().objects
        self.client.force_login(users.create_user("viewer"))
        self.assertContains(self.client.get(reverse("deployments:index")), "Projects")
        self.assertEqual(self.client.post(reverse("deployments:new_project"), {"name": "Forbidden"}).status_code, 302)
        self.assertEqual(self.client.get(reverse("core:team")).status_code, 403)

    def test_owner_can_create_roles_and_change_one_member_without_changing_their_peer(self):
        from apps.core.access import effective_permissions, has_permission
        from apps.core.models import TeamMemberAccess, TeamRole

        users = get_user_model().objects
        owner = users.create_superuser("role-owner", password="password")
        first = users.create_user("first", is_staff=True)
        second = users.create_user("second", is_staff=True)
        self.client.force_login(owner)
        response = self.client.post(
            "/api/ui/v1/team/roles/",
            {"name": "Deploy operator", "description": "Deploys", "permissions": ["projects.manage"]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201)
        role = TeamRole.objects.get(slug="deploy-operator")
        for member in (first, second):
            TeamMemberAccess.objects.create(user=member, role=role)
        response = self.client.patch(
            f"/api/ui/v1/team/members/{first.pk}/access/",
            {"role": role.pk, "overrides": {"servers.view": True}},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertTrue(has_permission(first, "servers.view"))
        self.assertFalse(has_permission(second, "servers.view"))
        self.assertIn("projects.manage", effective_permissions(second))

    def test_non_owner_cannot_manage_roles(self):
        user = get_user_model().objects.create_user("member", is_staff=True)
        self.client.force_login(user)
        response = self.client.get("/api/ui/v1/team/roles/")
        self.assertEqual(response.status_code, 403)

    def test_granular_service_permissions_are_independent(self):
        from apps.core.access import has_permission, permission_catalog
        from apps.core.models import TeamMemberAccess, TeamRole

        user = get_user_model().objects.create_user("deployer", is_staff=True)
        role = TeamRole.objects.create(
            name="Deploy only", slug="deploy-only", permissions=["services.add_deployment"],
        )
        TeamMemberAccess.objects.create(user=user, role=role)
        self.assertTrue(has_permission(user, "services.add_deployment"))
        self.assertFalse(has_permission(user, "services.delete_environment_variable"))
        self.assertIn("Services", {item["group"] for item in permission_catalog()})
