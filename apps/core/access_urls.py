from django.urls import path

from .access_api import MemberAccess, RoleDetail, Roles


urlpatterns = [
    path("team/roles/", Roles.as_view()),
    path("team/roles/<int:pk>/", RoleDetail.as_view()),
    path("team/members/<int:pk>/access/", MemberAccess.as_view()),
]
