"""Session-authenticated account endpoints used by the React shell."""

from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.forms import PasswordChangeForm
from rest_framework.response import Response

from apps.deployments.ui_api import SessionView


class PasswordChange(SessionView):
    """Validate and update the signed-in user's password without rendering HTML."""

    def post(self, request):
        form = PasswordChangeForm(request.user, data=request.data)
        if not form.is_valid():
            errors = {
                field: [{"message": str(message)} for message in messages]
                for field, messages in form.errors.items()
            }
            return Response({"errors": errors}, status=400)

        user = form.save()
        update_session_auth_hash(request, user)
        return Response({"message": "Password updated successfully."})
